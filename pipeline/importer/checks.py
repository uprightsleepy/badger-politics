"""Integrity gates run after every import; a failure aborts the deploy.
Hard rule: never weaken a gate to make a run pass.

Usage: python -m importer.checks <sqlite_path> [--counts-file PATH]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from importer import import_census
from importer.court_challenges import CURATION, curated
from importer.elections import general_election_date
from importer.import_wec import family_key, same_person
from importer.roster import OPEN_END

TOLERANCE_FRACTION = 0.02  # allow a 2% dip (e.g. scraper-side dedupe changes)


def check_vote_counts(conn: sqlite3.Connection) -> list[str]:
    failures = []
    rows = conn.execute(
        """
        SELECT e.id, e.yes_count, e.no_count, e.nv_count,
               SUM(CASE WHEN r.option = 'yes' THEN 1 ELSE 0 END),
               SUM(CASE WHEN r.option = 'no' THEN 1 ELSE 0 END),
               SUM(CASE WHEN r.option NOT IN ('yes', 'no') THEN 1 ELSE 0 END)
        FROM vote_events e
        JOIN vote_records r ON r.vote_event_id = e.id
        GROUP BY e.id
        """
    ).fetchall()
    for event_id, yes_c, no_c, nv_c, yes_r, no_r, nv_r in rows:
        # yes/no reconcile exactly (they decide outcomes); NV is all-or-none
        # because docs.legis sometimes omits the NV name list entirely
        # (2013 sv0012) — partial NV parses still fail, see patches/0002
        problems = (yes_c or 0) != yes_r or (no_c or 0) != no_r
        if nv_r != 0 and nv_r != (nv_c or 0):
            problems = True
        if problems:
            failures.append(
                f"vote {event_id}: stored counts y/n/nv="
                f"{(yes_c or 0, no_c or 0, nv_c or 0)} but records="
                f"{(yes_r, no_r, nv_r)}"
            )
    if not rows:
        failures.append("no vote events have individual vote records at all")
    return failures


def check_bill_counts(conn: sqlite3.Connection, counts_file: Path) -> list[str]:
    current = dict(
        conn.execute("SELECT session_id, COUNT(*) FROM bills GROUP BY session_id")
    )
    if not current:
        return ["bills table is empty"]
    previous = {}
    if counts_file.exists():
        previous = json.loads(counts_file.read_text(encoding="utf-8"))
    failures = []
    for session_id, prev_count in previous.items():
        now = current.get(session_id, 0)
        floor = math.ceil(prev_count * (1 - TOLERANCE_FRACTION))
        if now < floor:
            failures.append(
                f"session {session_id}: bill count fell {prev_count} -> {now}"
                f" (floor {floor}) — scrape looks broken"
            )
    return failures


def check_referential_integrity(conn: sqlite3.Connection) -> list[str]:
    queries = {
        "vote_records -> people": (
            "SELECT COUNT(*) FROM vote_records r"
            " LEFT JOIN people p ON p.id = r.person_id WHERE p.id IS NULL"
        ),
        "vote_records -> vote_events": (
            "SELECT COUNT(*) FROM vote_records r"
            " LEFT JOIN vote_events e ON e.id = r.vote_event_id WHERE e.id IS NULL"
        ),
        "vote_events -> bills": (
            "SELECT COUNT(*) FROM vote_events e"
            " LEFT JOIN bills b ON b.id = e.bill_id WHERE b.id IS NULL"
        ),
        "bills -> sessions": (
            "SELECT COUNT(*) FROM bills b"
            " LEFT JOIN sessions s ON s.id = b.session_id WHERE s.id IS NULL"
        ),
        "actions -> bills": (
            "SELECT COUNT(*) FROM actions a"
            " LEFT JOIN bills b ON b.id = a.bill_id WHERE b.id IS NULL"
        ),
        "sponsorships -> bills": (
            "SELECT COUNT(*) FROM sponsorships sp"
            " LEFT JOIN bills b ON b.id = sp.bill_id WHERE b.id IS NULL"
        ),
        "sponsorships -> people (when resolved)": (
            "SELECT COUNT(*) FROM sponsorships sp LEFT JOIN people p ON p.id = sp.person_id"
            " WHERE sp.person_id IS NOT NULL AND p.id IS NULL"
        ),
        "contributions -> people": (
            "SELECT COUNT(*) FROM contributions c"
            " LEFT JOIN people p ON p.id = c.person_id WHERE p.id IS NULL"
        ),
        # every receipt must trace to a live (committee, person) mapping;
        # a stale archive after a map change is a misattribution risk
        "contributions -> committee mapping": (
            "SELECT COUNT(*) FROM contributions c LEFT JOIN cfis_committees m"
            " ON m.entity_id = c.committee_entity_id AND m.person_id = c.person_id"
            " WHERE m.entity_id IS NULL"
        ),
        "one committee mapped to two people": (
            "SELECT COUNT(*) FROM (SELECT entity_id FROM cfis_committees"
            " GROUP BY entity_id HAVING COUNT(DISTINCT person_id) > 1)"
        ),
        "same person twice on one roll call": (
            "SELECT COUNT(*) FROM (SELECT vote_event_id, person_id FROM vote_records"
            " GROUP BY vote_event_id, person_id HAVING COUNT(*) > 1)"
        ),
        "hearing chairs -> people": (
            "SELECT COUNT(*) FROM committees c LEFT JOIN people p ON p.id = c.chair_person_id"
            " WHERE c.chair_person_id IS NOT NULL AND p.id IS NULL"
        ),
        # the official history names cosponsors at introduction; every such
        # bill must carry cosponsor rows (derived when the scraper drops them)
        "bills whose introduction names cosponsors but carry none": (
            "SELECT COUNT(DISTINCT a.bill_id) FROM actions a"
            " WHERE a.description LIKE 'Introduced by%cosponsored by%'"
            " AND NOT EXISTS (SELECT 1 FROM sponsorships s"
            "   WHERE s.bill_id = a.bill_id AND s.classification = 'cosponsor')"
            " AND NOT EXISTS (SELECT 1 FROM actions w WHERE w.bill_id = a.bill_id"
            "   AND w.description LIKE '%withdrawn as a cosponsor%')"
        ),
        # an event with no counts and no records shows nothing and can only
        # cite a document that isn't a vote (see import_vote_event)
        "vote events with all-zero counts and no records": (
            "SELECT COUNT(*) FROM vote_events e"
            " WHERE COALESCE(yes_count,0)=0 AND COALESCE(no_count,0)=0"
            " AND COALESCE(nv_count,0)=0 AND NOT EXISTS"
            " (SELECT 1 FROM vote_records r WHERE r.vote_event_id = e.id)"
        ),
        # every committee transaction must trace to a known filer, or the
        # money is attributed to a committee we cannot name
        "cf transactions -> committee registry": (
            "SELECT COUNT(*) FROM cf_transactions t LEFT JOIN cf_committees c"
            " ON c.entity_id = t.filer_entity_id WHERE c.entity_id IS NULL"
        ),
        # For third-party stanced spending, candidate and race must appear together.
        # Referendum/vendor rows may have neither; candidate-committee spending is excluded.
        # The Commission names the race in either field: usually related_office
        # ("Supreme Court"), sometimes only related_district ("State Senate,
        # District No. 23", first seen on four 2026-09-08 filings by entity
        # 30614). Either identifies the race; neither does not.
        # Two filings in the 2026 September reports name no race because the
        # related entity is not a person: SEIU's IE committee named the
        # registered candidate committee "Tiffany for Wisconsin" (entity 16621,
        # whose registration is the race), and Grassroots North Shore named the
        # Commission's "Unregistered Referendums" placeholder (entity 9681528)
        # for a ballot question. Both are kept and shown as filed; neither is a
        # candidate named without a race.
        "advocacy naming a race but not the candidate": (
            "SELECT COUNT(*) FROM cf_transactions WHERE stance IS NOT NULL"
            " AND (related_office IS NOT NULL OR related_district IS NOT NULL)"
            " AND (related_name IS NULL OR related_name = '')"
            " AND COALESCE(filer_type, '') NOT IN ('State Candidate', 'Federal Candidate')"
        ),
        "advocacy naming a candidate but not the race": (
            "SELECT COUNT(*) FROM cf_transactions WHERE stance IS NOT NULL"
            " AND related_name IS NOT NULL"
            " AND related_office IS NULL AND related_district IS NULL"
            " AND COALESCE(filer_type, '') NOT IN ('State Candidate', 'Federal Candidate')"
            " AND related_name != 'Unregistered Referendums'"
            " AND related_name NOT IN (SELECT name FROM cf_committees"
            "   WHERE committee_type IN ('State Candidate', 'Federal Candidate'))"
        ),
        # a conduit pass-through whose final recipient is missing would be
        # shown as the conduit's own money
        "conduit rows with no final recipient": (
            "SELECT COUNT(*) FROM cf_transactions"
            " WHERE filer_type = 'Conduit' AND direction = 'OUTGOING'"
            " AND (final_recipient_name IS NULL OR final_recipient_name = '')"
        ),
        # statewide rows only ever carry the five constitutional offices,
        # and a parsed statewide contest below real turnout is a bad parse
        "statewide races carry only known offices": (
            "SELECT COUNT(*) FROM statewide_races WHERE office NOT IN"
            " ('GOVERNOR', 'LIEUTENANT GOVERNOR', 'ATTORNEY GENERAL',"
            "  'SECRETARY OF STATE', 'STATE TREASURER')"
        ),
        "statewide history contests look like real canvasses": (
            "SELECT COUNT(*) FROM (SELECT year, office FROM statewide_history"
            " GROUP BY year, office"
            " HAVING COUNT(*) < 2 OR SUM(votes) < 500000)"
        ),
        # resolutions never go to the governor; a governor-implying status
        # on one is a derivation bug (compound classifications fail loudly)
        "resolutions never carry governor statuses": (
            "SELECT COUNT(*) FROM bills WHERE classification != 'bill'"
            " AND status IN ('enacted', 'vetoed', 'passed')"
        ),
        "no vote outside a recorded term": (
            "SELECT COUNT(*) FROM vote_records r"
            " JOIN vote_events e ON e.id = r.vote_event_id"
            " WHERE e.date IS NOT NULL AND NOT EXISTS ("
            "   SELECT 1 FROM person_terms t WHERE t.person_id = r.person_id"
            f"   AND e.date >= t.start AND e.date <= COALESCE(t.end, '{OPEN_END}'))"
        ),
        "person_terms -> people": (
            "SELECT COUNT(*) FROM person_terms t"
            " LEFT JOIN people p ON p.id = t.person_id WHERE p.id IS NULL"
        ),
        # office contacts come from docs.legis member pages; a sitting member
        # without one means the contact fetch or parse broke
        "sitting members missing office contact info": (
            "SELECT COUNT(*) FROM people WHERE current_role IN"
            " ('Representative', 'Senator')"
            " AND (email IS NULL OR office_phone IS NULL)"
        ),
        "every sitting member has a live term": (
            "SELECT COUNT(*) FROM people WHERE current_role IN"
            " ('Representative', 'Senator') AND id NOT IN"
            " (SELECT person_id FROM person_terms"
            "  WHERE end IS NULL OR end >= date('now'))"
        ),
        "hearing_videos -> hearings": (
            "SELECT COUNT(*) FROM hearing_videos v"
            " LEFT JOIN hearings h ON h.id = v.hearing_id WHERE h.id IS NULL"
        ),
        "bill_subjects -> bills": (
            "SELECT COUNT(*) FROM bill_subjects s"
            " LEFT JOIN bills b ON b.id = s.bill_id WHERE b.id IS NULL"
        ),
        "bill_documents -> bills": (
            "SELECT COUNT(*) FROM bill_documents d"
            " LEFT JOIN bills b ON b.id = d.bill_id WHERE b.id IS NULL"
        ),
        "bill_versions -> bills": (
            "SELECT COUNT(*) FROM bill_versions v"
            " LEFT JOIN bills b ON b.id = v.bill_id WHERE b.id IS NULL"
        ),
        "committee_members -> committees": (
            "SELECT COUNT(*) FROM committee_members m"
            " LEFT JOIN committees c ON c.id = m.committee_id WHERE c.id IS NULL"
        ),
        "committee_members -> people": (
            "SELECT COUNT(*) FROM committee_members m"
            " LEFT JOIN people p ON p.id = m.person_id WHERE p.id IS NULL"
        ),
    }
    failures = []
    for label, query in queries.items():
        orphans = conn.execute(query).fetchone()[0]
        if orphans:
            failures.append(f"{label}: {orphans} orphaned rows")
    return failures


def check_results(conn: sqlite3.Connection) -> list[str]:
    """Certified results keep the shape of the elections they come from: one
    row per candidate per contest, every Assembly seat each general election,
    Senate seats only in their own cycle (odd districts in midterm years,
    even in presidential years), candidates within the official ballots cast,
    and each referendum's yes + no equal to its votes cast."""
    queries = {
        "a candidate listed twice in one legislative contest": (
            "SELECT COUNT(*) FROM (SELECT 1 FROM election_history"
            " GROUP BY year, chamber, district, candidate HAVING COUNT(*) > 1)"
        ),
        "general elections missing Assembly seats": (
            "SELECT COUNT(*) FROM (SELECT year FROM election_history WHERE chamber = 'lower'"
            " GROUP BY year HAVING COUNT(DISTINCT district) != 99)"
        ),
        "Senate results for a seat not on that year's ballot": (
            "SELECT COUNT(*) FROM election_history WHERE chamber = 'upper'"
            " AND district % 2 != CASE WHEN year % 4 = 2 THEN 1 ELSE 0 END"
        ),
        "legislative contests above their official ballots cast": (
            "SELECT COUNT(*) FROM (SELECT 1 FROM election_history"
            " GROUP BY year, chamber, district"
            " HAVING MIN(total_cast) != MAX(total_cast) OR MIN(total_cast) < SUM(votes))"
        ),
        "a candidate listed twice in one judicial contest": (
            "SELECT COUNT(*) FROM (SELECT 1 FROM judicial_history"
            " GROUP BY year, election, office, district, candidate HAVING COUNT(*) > 1)"
        ),
        "judicial contests above their official ballots cast": (
            "SELECT COUNT(*) FROM (SELECT 1 FROM judicial_history"
            " GROUP BY year, election, office, district"
            " HAVING MIN(total_cast) != MAX(total_cast) OR MIN(total_cast) < SUM(votes))"
        ),
        "referendum yes + no differs from votes cast": (
            "SELECT COUNT(*) FROM referendum_history WHERE yes + no != total_cast"
        ),
    }
    failures = []
    for label, query in queries.items():
        bad = conn.execute(query).fetchone()[0]
        if bad:
            failures.append(f"{label}: {bad}")
    return failures


def check_federal(conn: sqlite3.Connection) -> list[str]:
    """Federal tables must hold the invariants the importer enforced: stated
    tallies equal counted positions, and every Senate vote carries exactly
    two WI senators."""
    # nothing imported yet (an older snapshot): nothing to hold to account
    if not conn.execute("SELECT 1 FROM federal_members").fetchone():
        return []
    failures = []
    # senate rows hold the full chamber, so tallies can be recounted; house
    # rows are WI-only by design, so only their bounds can be checked here
    # (their tallies were reconciled against the full roll at import)
    bad = conn.execute(
        """SELECT v.id FROM federal_votes v JOIN federal_vote_records r
             ON r.vote_id = v.id
           WHERE v.chamber = 'senate'
           GROUP BY v.id
           HAVING SUM(r.vote_cast IN ('Yea', 'Guilty')) != v.yeas
               OR SUM(r.vote_cast IN ('Nay', 'Not Guilty')) != v.nays
               OR SUM(r.state = 'WI') != 2"""
    ).fetchall()
    bad += conn.execute(
        """SELECT v.id FROM federal_votes v JOIN federal_vote_records r
             ON r.vote_id = v.id
           WHERE v.chamber = 'house'
           GROUP BY v.id
           HAVING COUNT(*) < 1 OR COUNT(*) > 10 OR SUM(r.state != 'WI') > 0"""
    ).fetchall()
    for (vote_id,) in bad:
        failures.append(f"federal vote {vote_id}: tally or WI-count mismatch")
    members = conn.execute("SELECT COUNT(*) FROM federal_members").fetchone()[0]
    if members != 10:
        failures.append(f"federal_members holds {members} rows, expected 10")
    return failures


def check_local(conn: sqlite3.Connection) -> list[str]:
    """Local council votes, when any body is loaded, must hold what the
    importer promised: every vote traces to the tenant's own member id and
    vocabulary, every record links its public page, and every sitting
    alderperson has a seat."""
    if not conn.execute("SELECT 1 FROM local_bodies").fetchone():
        return []
    queries = {
        "local votes -> actions": (
            "SELECT COUNT(*) FROM local_votes v LEFT JOIN local_actions a"
            " ON a.tenant = v.tenant AND a.event_item_id = v.event_item_id"
            " WHERE a.event_item_id IS NULL"
        ),
        "local votes -> members": (
            "SELECT COUNT(*) FROM local_votes v LEFT JOIN local_members m"
            " ON m.tenant = v.tenant AND m.person_id = v.person_id"
            " WHERE m.person_id IS NULL"
        ),
        "local actions -> events": (
            "SELECT COUNT(*) FROM local_actions a LEFT JOIN local_events e"
            " ON e.tenant = a.tenant AND e.event_id = a.event_id"
            " WHERE e.event_id IS NULL"
        ),
        # a value outside the tenant's own VoteTypes is platform drift
        "local vote values outside the tenant's vocabulary": (
            "SELECT COUNT(*) FROM local_votes v LEFT JOIN local_vote_types t"
            " ON t.tenant = v.tenant AND t.value = v.value WHERE t.value IS NULL"
        ),
        "local events missing their public page": (
            "SELECT COUNT(*) FROM local_events"
            " WHERE insite_url IS NULL OR insite_url = ''"
        ),
        # Some tenants label the mayor as Member; the active office title proves the role.
        "sitting council members missing a seat": (
            "SELECT COUNT(*) FROM local_members m WHERE m.is_current = 1"
            " AND m.member_type = 'Member' AND m.seat IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM local_member_terms t"
            " WHERE t.tenant = m.tenant AND t.person_id = m.person_id AND t.title = 'Mayor'"
            " AND t.start <= date('now') AND t.end >= date('now'))"
        ),
        "local memberships -> members": (
            "SELECT COUNT(*) FROM local_memberships s LEFT JOIN local_members m"
            " ON m.tenant = s.tenant AND m.person_id = s.person_id"
            " WHERE m.person_id IS NULL"
        ),
        "local upcoming meetings missing their public page": (
            "SELECT COUNT(*) FROM local_upcoming"
            " WHERE insite_url IS NULL OR insite_url = '' OR date IS NULL"
        ),
        "local roll calls -> events": (
            "SELECT COUNT(*) FROM local_rollcalls r LEFT JOIN local_events e"
            " ON e.tenant = r.tenant AND e.event_id = r.event_id"
            " WHERE e.event_id IS NULL"
        ),
        "local roll calls -> members": (
            "SELECT COUNT(*) FROM local_rollcalls r LEFT JOIN local_members m"
            " ON m.tenant = r.tenant AND m.person_id = r.person_id"
            " WHERE m.person_id IS NULL"
        ),
        "local roll-call values outside the tenant's vocabulary": (
            "SELECT COUNT(*) FROM local_rollcalls r LEFT JOIN local_vote_types t"
            " ON t.tenant = r.tenant AND t.value = r.value WHERE t.value IS NULL"
        ),
        "duplicate local member slugs": (
            "SELECT COUNT(*) FROM (SELECT tenant, slug FROM local_members"
            " GROUP BY tenant, slug HAVING COUNT(*) > 1)"
        ),
        # a tenant with only Ayes means the fetch stopped at consent items
        "local tenants with no dissenting vote on record": (
            "SELECT COUNT(*) FROM local_bodies b WHERE NOT EXISTS"
            " (SELECT 1 FROM local_votes v WHERE v.tenant = b.tenant"
            "  AND v.value IN ('No', 'Nay'))"
        ),
    }
    failures = []
    for label, query in queries.items():
        bad = conn.execute(query).fetchone()[0]
        if bad:
            failures.append(f"{label}: {bad} rows")
    return failures


def check_campaign_finance(conn: sqlite3.Connection) -> list[str]:
    from importer.federal_finance import AMOUNTS

    queries = {
        "FEC summaries without verified candidate coverage": (
            "SELECT COUNT(*) FROM federal_finance f LEFT JOIN federal_finance_coverage c"
            " ON c.bioguide=f.bioguide AND c.candidate_id=f.candidate_id AND c.cycle=f.cycle"
            " WHERE c.bioguide IS NULL"),
        "FEC amounts not stored as integer cents": (
            "SELECT COUNT(*) FROM federal_finance WHERE "
            + " OR ".join(f"typeof({key}) NOT IN ('integer', 'null')" for key in AMOUNTS)),
        "state campaign transactions without a verified committee": (
            "SELECT COUNT(*) FROM state_campaign_transactions t"
            " LEFT JOIN state_campaigns c ON c.entity_id=t.filer_entity_id"
            " LEFT JOIN cf_committees r ON r.entity_id=t.filer_entity_id"
            " WHERE c.entity_id IS NULL OR r.entity_id IS NULL"
            " OR t.filer_type != 'State Candidate' OR t.direction NOT IN ('INCOMING', 'OUTGOING')"
            " OR t.amount IS NULL"),
    }
    return [f"{label}: {bad} rows" for label, query in queries.items()
            if (bad := conn.execute(query).fetchone()[0])]


def candidate_cycle(conn: sqlite3.Connection) -> int | None:
    recorded = dict(conn.execute("SELECT key,value FROM meta"
                                 " WHERE key IN ('wec_cycle','elections_cycle')"))
    if "wec_cycle" not in recorded:
        return conn.execute("SELECT MIN(cycle_year) FROM elections").fetchone()[0]
    if any(not re.fullmatch(r"20\d[02468]", recorded.get(key, ""))
           for key in ("wec_cycle", "elections_cycle")):
        raise ValueError("WEC candidate/election cycle metadata is invalid")
    cycle, upcoming = int(recorded["wec_cycle"]), int(recorded["elections_cycle"])
    if upcoming not in (cycle, cycle + 2):
        raise ValueError("WEC candidate records do not match the recorded election period")
    return cycle


def check_ballot(conn: sqlite3.Connection) -> list[str]:
    """After the primary, a November race has at most one candidate per party
    and every seat on the cycle carries the Commission's overlay: a primary
    loser or a stale pre-primary list can never reach a race page."""
    phase = conn.execute("SELECT value FROM meta WHERE key = 'wec_ballot_phase'").fetchone()
    if not phase or phase[0] != "general":
        return []
    failures = []
    doubled = conn.execute(
        "SELECT office, party FROM statewide_races WHERE party != 'Independent'"
        " GROUP BY office, party HAVING COUNT(*) > 1").fetchall()
    failures += [f"statewide {o}: two {p} candidates on the November ballot" for o, p in doubled]
    doubled = conn.execute(
        "SELECT district, party FROM congressional_races WHERE party != 'Independent'"
        " GROUP BY district, party HAVING COUNT(*) > 1").fetchall()
    failures += [f"House district {d}: two {p} candidates on the November ballot"
                 for d, p in doubled]
    try:
        cycle = candidate_cycle(conn)
    except ValueError as error:
        return [*failures, str(error)]
    unverified = conn.execute(
        "SELECT p.name FROM elections e JOIN people p ON p.id=e.person_id"
        " WHERE e.cycle_year > ? AND (e.source != 'manual' OR e.source IS NULL"
        " OR e.on_ballot IS NOT NULL OR e.opponents_json IS NOT NULL)", (cycle,)).fetchall()
    failures += [f"{name}: future ballot claims details beyond the {cycle} candidate records"
                 for (name,) in unverified]
    for person, party, on_ballot, opponents, source in conn.execute(
        "SELECT p.name, p.party, e.on_ballot, e.opponents_json, e.source FROM elections e"
        " JOIN people p ON p.id = e.person_id WHERE e.cycle_year = ?", (cycle,),
    ):
        if source != "wec" or opponents is None:
            failures.append(f"{person}: seat on the {cycle} ballot has no Commission overlay")
            continue
        parties = [o["party"] for o in json.loads(opponents) if o["party"] != "Independent"]
        if on_ballot:
            parties.append(party)
        if len(parties) != len(set(parties)):
            failures.append(f"{person}'s seat: two candidates of one party in November")
    return failures


def check_court_challenges(conn: sqlite3.Connection, curation: Path = CURATION) -> list[str]:
    """Every curated case resolves to its docket on every curated act, and
    nothing else is shown as a challenge."""
    wanted = {(e["docket"], b) for e in curated(curation) for b in e["bills"]}
    stored = set(conn.execute(
        "SELECT c.docket_id, c.bill_id FROM court_challenges c JOIN bills b"
        " ON b.id = c.bill_id WHERE b.status = 'enacted'"))
    total = conn.execute("SELECT COUNT(*) FROM court_challenges").fetchone()[0]
    failures = [f"court challenge docket {d} on {b} did not resolve"
                for d, b in sorted(wanted - stored)]
    if stored - wanted or total != len(stored):
        failures.append("court_challenges holds rows that are not curated enacted acts")
    return failures


def check_congress(conn: sqlite3.Connection) -> list[str]:
    """The Commission's House incumbents are the members serving on election
    day, district for district: a misread report can never put a race under
    the wrong member."""
    try:
        cycle = candidate_cycle(conn)
    except ValueError as error:
        return [str(error)]
    races = dict(conn.execute("SELECT DISTINCT district, incumbent FROM congressional_races"))
    if not races or cycle is None:
        return []
    election = general_election_date(cycle)
    members = dict(conn.execute(
        "SELECT district, name FROM federal_members WHERE chamber = 'house'"
        " AND term_start <= ? AND ? < term_end", (election, election)))
    if not members:
        return []  # federal roster not imported: nothing to hold to account
    if set(races) != set(members):
        return [f"House districts {sorted(races)} differ from serving members {sorted(members)}"]
    return [f"House district {d}: Commission incumbent {races[d]!r} is not {members[d]!r}"
            for d in sorted(races)
            if not (races[d] and (same_person(races[d], members[d])
                                  or family_key(races[d]) == family_key(members[d])))]


def check_executive_orders(conn: sqlite3.Connection) -> list[str]:
    """The governors' orders are listed, every link is the official archive
    PDF that its own year, number and letter name, and every order falls in its
    governor's tenure: from the folder's start year through the year the
    next governor's folder starts (both governors issue orders that year)."""
    if not conn.execute("SELECT 1 FROM executive_orders").fetchone():
        return ["executive_orders: no orders imported"]
    failures = []
    bad = conn.execute(
        "SELECT COUNT(*) FROM executive_orders WHERE NOT (suffix = '' OR suffix GLOB '[A-Z]')"
        " OR url != 'https://docs.legis.wisconsin.gov/document/"
        "executiveorders/' || year || '/' || number || lower(suffix) || '.pdf'"
    ).fetchone()[0]
    if bad:
        failures.append(f"executive_orders: {bad} links outside the official archive")
    outside = conn.execute(
        "WITH tenure AS (SELECT folder, CAST(substr(folder, 1, 4) AS INTEGER) AS first,"
        " LEAD(CAST(substr(folder, 1, 4) AS INTEGER)) OVER (ORDER BY folder) AS last"
        " FROM (SELECT DISTINCT folder FROM executive_orders))"
        " SELECT COUNT(*) FROM executive_orders JOIN tenure USING (folder)"
        " WHERE year < first OR year > coalesce(last, year)"
    ).fetchone()[0]
    if outside:
        failures.append(f"executive_orders: {outside} orders outside their governor's tenure")
    return failures


# Plausible bounds, not expectations: a value outside them is a misread
# column or a release on another geography, never a real district.
DEMOGRAPHIC_RANGES = {
    "population": {"lower": (45_000, 75_000), "upper": (140_000, 220_000)},
    "median_age": (18, 70),
    "median_household_income": (15_000, 250_001),  # Census top-codes at 250,001
    "age_65_plus_pct": (0, 100),
    "bachelors_pct": (0, 100),
    "owner_occupied_pct": (0, 100),
}


def check_demographics(conn: sqlite3.Connection) -> list[str]:
    """When the imported ACS release is on the current map, every district has
    every figure with its margin of error, inside plausible bounds."""
    imported = conn.execute("SELECT value FROM meta WHERE key = 'census_acs'").fetchone()
    if not imported:
        return []  # an older snapshot; the import itself fails without its input
    doc = json.loads(imported[0])
    rows = conn.execute("SELECT chamber, district, acs_year, map_year, measure, estimate, moe"
                        " FROM district_demographics").fetchall()
    if doc["map_year"] != import_census.CURRENT_MAP:
        return ["district figures from another map are loaded"] if rows else []
    failures = []
    have = {(c, d, m) for c, d, *_, m, _, _ in rows}
    for chamber, seats in import_census.SEATS.items():
        missing = sorted({d for d in range(1, seats + 1) for m in DEMOGRAPHIC_RANGES
                          if (chamber, d, m) not in have})
        if missing:
            failures.append(f"district_demographics: {chamber} districts {missing} lack figures")
    for chamber, district, acs_year, map_year, measure, estimate, moe in rows:
        where = f"{chamber} {district} {measure}"
        bounds = DEMOGRAPHIC_RANGES.get(measure)
        if bounds is None or (acs_year, map_year) != (doc["acs_year"], doc["map_year"]):
            failures.append(f"district_demographics: unexpected {where} ({acs_year}, {map_year})")
            continue
        low, high = bounds[chamber] if isinstance(bounds, dict) else bounds
        if not low <= estimate <= high:
            failures.append(f"district_demographics: {where} = {estimate} outside {low}-{high}")
        if moe is None or not 0 <= moe < max(estimate, 1):
            failures.append(f"district_demographics: {where} margin {moe} implausible")
    return failures


# order matters: callers and tests read failures in this sequence
CHECKS = (
    check_vote_counts, check_bill_counts, check_referential_integrity, check_results,
    check_federal, check_local, check_campaign_finance, check_ballot, check_congress,
    check_court_challenges, check_executive_orders, check_demographics,
)


def record_results(conn: sqlite3.Connection, results: dict[str, list[str]]) -> None:
    """Publish what ran and how it went; the API's meta.json carries every meta key."""
    doc = {
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "passed": not any(results.values()),
        "checks": {name: {"ok": not found, "issues": len(found)}
                   for name, found in results.items()},
    }
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('integrity_checks', ?)",
                 (json.dumps(doc),))
    conn.commit()


def run_checks(db_path: Path, counts_file: Path) -> list[str]:
    conn = sqlite3.connect(db_path)
    try:
        results = {
            check.__name__.removeprefix("check_"):
                check(conn, counts_file) if check is check_bill_counts else check(conn)
            for check in CHECKS
        }
        failures = [line for found in results.values() for line in found]
        record_results(conn, results)
        # the floor only moves on a fully clean run; saving after a failed
        # one would let repeated small dips ratchet it down
        if not failures:
            current = dict(
                conn.execute("SELECT session_id, COUNT(*) FROM bills GROUP BY session_id")
            )
            previous = json.loads(counts_file.read_text(encoding="utf-8")) \
                if counts_file.exists() else {}
            for session, count in previous.items():
                current[session] = max(count, current.get(session, 0))
            pending = counts_file.with_suffix(".pending")
            pending.write_text(json.dumps(current, indent=1), encoding="utf-8")
            pending.replace(counts_file)
    finally:
        conn.close()
    return failures


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db_path", type=Path)
    parser.add_argument("--counts-file", type=Path)
    ns = parser.parse_args(argv)
    counts_file = ns.counts_file or ns.db_path.parent / ".bill_counts.json"
    failures = run_checks(ns.db_path, counts_file)
    if failures:
        for failure in failures:
            print(f"CHECK FAILED: {failure}", file=sys.stderr)
        return 1
    print("all integrity checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
