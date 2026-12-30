"""Import council votes from reviewed local archives into SQLite.

Usage: python -m importer.import_local <local_data_dir> <sqlite_path>

Legistar attribution uses source person IDs. CivicClerk uses verified full
names and explicit aliases. Unknown term dates remain unknown.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

from importer.civicclerk import (
    VOTE_FIELDS,
    adapt_meeting,
    event_record,
    name_key,
    portrait_url,
    roster_members,
)
from importer.local_registry import TENANTS
from importer.person_slugs import slugify
from importer.retained_local import import_meetings
from importer.roster import OPEN_END, load_curation

SEATS_PATH = Path(__file__).resolve().parent / "local_seats.json"
MERGES_PATH = Path(__file__).resolve().parent / "local_person_merges.json"
COURTESY = {"ms.", "mr.", "mrs.", "dr."}
# Milwaukee office-record titles carry the seat: '3rd District'
TITLE_SEAT_RE = re.compile(r"^(\d+)(?:st|nd|rd|th) District$")
NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}

TABLES = (
    "local_upcoming", "local_rollcalls", "local_votes", "local_actions", "local_events",
    "local_memberships", "local_member_terms", "local_members", "local_vote_types",
    "local_bodies",
)


def _letters(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower())


def surname(name: str) -> str:
    """'ALD. CHAMBERS JR.' -> 'chambers'; 'Daniel J. Roadt' -> 'roadt'."""
    words = name.split()
    while words and words[-1].lower().strip(".") in NAME_SUFFIXES:
        words.pop()
    return _letters(words[-1]) if words else ""


def fmt_phone(digits: str) -> str | None:
    d = re.sub(r"[^\d]", "", digits or "")[-10:]
    return f"{d[:3]}-{d[3:6]}-{d[6:]}" if len(d) == 10 else None


def strip_template_phones(seats: dict) -> dict:
    """A number on every district page is the site template's (Milwaukee's
    Unified Call Center), not any member's; only numbers particular to a
    page can be attributed."""
    if len(seats) < 2:
        return seats
    common = set.intersection(*(set(page["tel"]) for page in seats.values()))
    return {
        seat: {**page, "tel": [t for t in page["tel"] if t not in common]}
        for seat, page in seats.items()
    }


def attribute_profile(
    spec: dict, name: str, seat: int | None, curated_name: str | None,
    profiles: dict, person: dict | None, person_id: int | None = None,
) -> tuple[str | None, str | None, str | None, str | None]:
    """(image_url, image_basis, email, phone) for one sitting member, each
    attributed only under an exact rule; None otherwise.

    The tenant's own person record comes first for contacts. The city's
    district page then fills gaps: a Milwaukee headshot counts only when
    its alt text names this seat's district; a West Allis portrait only
    when the heading above it is the curated name; a mailto only when
    the member's surname is in the address; a phone only when the page
    shows exactly one for the seat."""
    email = (person or {}).get("PersonEmail", "").strip() or None
    phone = fmt_phone((person or {}).get("PersonPhone", "")) if person else None
    image = basis = None
    sn = surname(name)
    found = profiles.get(spec["tenant"], {})
    if seat is None:
        return image, basis, email, phone
    refresh = profiles.get("_refresh", {}).get(spec["tenant"], {})
    if (refresh.get("state") == "retained"
            and refresh.get("person_ids", {}).get(str(seat)) != person_id):
        return image, basis, email, phone
    if spec.get("profile_url") and found.get("page") == spec["profile_url"]:
        hits = [m for m in found.get("members", []) if m["seat"] == seat
                and name_key(m["name"]) == name_key(curated_name or name)]
        if len(hits) == 1 and hits[0].get("image"):
            if not portrait_url(hits[0]["image"], found["page"]):
                raise ValueError("Invalid municipal portrait origin")
            image, basis = hits[0]["image"], found["page"]
    if spec["tenant"] == "milwaukee":
        page = (found.get("seats") or {}).get(str(seat))
        if page:
            hits = [x for x in page["photos"]
                    if re.search(rf"\bDistrict\s*{seat}\b", x["alt"], re.I)]
            if len(hits) == 1:
                image, basis = hits[0]["src"], page["page"]
            mails = [m for m in page["mailto"] if sn and sn in _letters(m.split("@")[0])]
            if email is None and len(mails) == 1:
                email = mails[0]
            if phone is None and len(page["tel"]) == 1:
                phone = fmt_phone(page["tel"][0])
    elif spec["tenant"] == "westalliswi" and curated_name:
        page = (found.get("districts") or {}).get(str(seat))
        if page:
            key = _letters(curated_name)
            hits = [e for e in page["entries"]
                    if _letters(e["heading"].split(" - ")[0]) == key]
            if len(hits) == 1:
                entry = hits[0]
                if entry.get("image"):
                    image, basis = entry["image"], page["page"]
                mails = [m for m in entry["emails"] if sn and sn in _letters(m.split("@")[0])]
                if email is None and len(mails) == 1:
                    email = mails[0]
                if phone is None and len(entry["phones"]) == 1:
                    phone = fmt_phone(entry["phones"][0])
    return image, basis, email, phone


def matter_url(links: dict, item: dict) -> str | None:
    """The item's own InSite page as the meeting's page lists it for the
    file number. The API's matter id is not InSite's, so none is built."""
    file = item.get("EventItemMatterFile")
    return links.get(file.strip()) if file else None


def title_case(text: str) -> str:
    """'ALD. CHAMBERS JR.' -> 'Ald. Chambers Jr.'; numerals stay as they are."""
    return " ".join(
        w if w.strip(".") in {"II", "III", "IV"}
        else re.sub(r"[A-Za-z]+", lambda m: m.group(0).capitalize(), w)
        for w in text.split()
    )


def display_name(record: str, person: dict | None) -> str:
    """The name shown. A record name that already reads as a name stays
    ("Martin J. Weigel"); an abbreviated one ("ALD. A. PRATT") gives way to
    the same record's first and last name, and where the tenant holds no
    person record, to the abbreviation in title case ("Ald. A. Pratt")."""
    record = " ".join(record.split())
    words = record.split()
    if words and words[0].lower() in COURTESY:  # "Ms. Sandra Hoeh-Lyon"
        record = " ".join(words[1:])
    if record != record.upper():
        return record
    first = " ".join(((person or {}).get("PersonFirstName") or "").split())
    last = " ".join(((person or {}).get("PersonLastName") or "").split())
    if first and last:
        full = f"{first} {last}"
        return title_case(full) if full == full.upper() else full
    return title_case(record)


def is_placeholder(record_name: str | None) -> bool:
    """The clerk lists an empty seat as a person named VACANCY."""
    return (record_name or "").strip().upper() == "VACANCY"


def load_merges(tenant: str) -> dict[int, int]:
    """Curated from-id -> into-id for one person the clerk carries under
    two ids; every entry states its basis in local_person_merges.json."""
    entries = load_curation(MERGES_PATH).get(tenant, []) if MERGES_PATH.exists() else []
    return {int(e["from"]): int(e["into"]) for e in entries}


def ensure_member(
    conn: sqlite3.Connection, tenant: str, names: dict[int, str], person_id: int,
    record_name: str, record_only: set[int],
) -> None:
    """A person in the votes or roll calls but not the body's office
    records: keep the tenant's own id and name, invent nothing."""
    if person_id in names:
        return
    record_only.add(person_id)
    names[person_id] = display_name(record_name, None)
    conn.execute(
        "INSERT INTO local_members (tenant, person_id, name, record_name,"
        " slug, seat, seat_basis, member_type, is_current)"
        " VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, 0)",
        (tenant, person_id, names[person_id], record_name,
         f"{slugify(names[person_id]) or 'member'}-{person_id}"),
    )


def member_seat(
    records: list[dict], curated: dict, person_id: int,
    person: dict | None = None, seat_url_pattern: str | None = None,
) -> tuple[int | None, str | None]:
    for record in reversed(records):
        match = TITLE_SEAT_RE.match(record.get("OfficeRecordTitle") or "")
        if match:
            return int(match.group(1)), None
    if str(person_id) in curated:
        entry = curated[str(person_id)]
        return entry["seat"], entry["basis"]
    if seat_url_pattern and person:
        url = person.get("PersonWWW") or ""
        match = re.fullmatch(seat_url_pattern, url)
        if match:
            return int(match.group(1)), re.sub(r"^http:", "https:", url)
    return None, None


def milwaukee_profile_owners(local_dir: Path) -> dict[str, int]:
    """Bind legacy profiles to the archived roster before collecting a newer roster."""
    office = json.loads((local_dir / "milwaukee/officerecords.json").read_text(encoding="utf-8"))
    curated = load_curation(SEATS_PATH).get("milwaukee", {})
    merges = load_merges("milwaukee")
    grouped: dict[int, list[dict]] = {}
    for record in office:
        if not is_placeholder(record.get("OfficeRecordFullName")):
            pid = record["OfficeRecordPersonId"]
            grouped.setdefault(merges.get(pid, pid), []).append(record)
    owners = {}
    today = date.today().isoformat()
    for pid, records in grouped.items():
        records.sort(key=lambda r: r.get("OfficeRecordStartDate") or "")
        if not any((r.get("OfficeRecordEndDate") or "")[:10] >= today for r in records):
            continue
        seat, _ = member_seat(records, curated, pid)
        if seat is not None:
            if str(seat) in owners:
                raise ValueError("Ambiguous archived Milwaukee profile owner")
            owners[str(seat)] = pid
    if set(owners) != {str(n) for n in range(1, 16)}:
        raise ValueError("Archived Milwaukee roster must identify all 15 profile owners")
    return owners


def import_members(
    conn: sqlite3.Connection, spec: dict, office: list[dict], curated: dict,
    profiles: dict, persons: dict, current_members: set[int] | None = None,
) -> tuple[dict[int, str], dict[str, int]]:
    """Insert members and terms; returns (person_id -> name, profile counts)."""
    tenant = spec["tenant"]
    today = date.today().isoformat()
    by_person: dict[int, list[dict]] = {}
    for r in office:
        by_person.setdefault(r["OfficeRecordPersonId"], []).append(r)

    names: dict[int, str] = {}
    used_slugs: set[str] = set()
    counts = {"photos": 0, "emails": 0, "phones": 0}
    for person_id, records in sorted(by_person.items()):
        records.sort(key=lambda r: r.get("OfficeRecordStartDate") or "")
        latest = records[-1]
        record_name = latest["OfficeRecordFullName"].strip()
        name = display_name(record_name, persons.get(str(person_id)))
        is_current = (person_id in current_members if current_members is not None
                      else any((r.get("OfficeRecordEndDate") or "")[:10] >= today
                               for r in records))
        seat, seat_basis = member_seat(
            records, curated, person_id, persons.get(str(person_id)), spec.get("seat_url_pattern"),
        )
        if seat is not None and not 1 <= seat <= spec["seats"]:
            raise RuntimeError(f"{tenant} person {person_id}: seat {seat} out of range")
        slug = slugify(name) or str(person_id)
        if slug in used_slugs:  # two members sharing a name: id, never a guess
            slug = f"{slug}-{person_id}"
        used_slugs.add(slug)
        image = basis = email = phone = None
        if is_current:
            identity = curated.get(str(person_id), {})
            image, basis, email, phone = attribute_profile(
                spec, name, seat, identity.get("profile_name", identity.get("name")),
                profiles, persons.get(str(person_id)), person_id,
            )
            if current_members is not None and latest.get("OfficeRecordImageUrl"):
                image, basis = latest["OfficeRecordImageUrl"], latest["OfficeRecordImageBasis"]
            counts["photos"] += image is not None
            counts["emails"] += email is not None
            counts["phones"] += phone is not None
        conn.execute(
            "INSERT INTO local_members (tenant, person_id, name, record_name, slug, seat,"
            " seat_basis, member_type, is_current, image_url, image_basis, email, phone)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (tenant, person_id, name, record_name, slug, seat, seat_basis,
             latest.get("OfficeRecordMemberType"), int(is_current),
             image, basis, email, phone),
        )
        names[person_id] = name
        if current_members is not None:
            continue  # A dated current roster does not establish term dates.
        for r in records:
            conn.execute(
                "INSERT INTO local_member_terms (tenant, person_id, title, start, end)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    tenant, person_id, r.get("OfficeRecordTitle"),
                    (r.get("OfficeRecordStartDate") or "")[:10],
                    (r.get("OfficeRecordEndDate") or "")[:10] or None,
                ),
            )
    return names, counts


def import_memberships(
    conn: sqlite3.Connection, spec: dict, memberships: dict, departments: list[dict],
    bodies: list[dict],
) -> int:
    """Every body a sitting member currently serves on besides the council
    itself, linked to the tenant's public page for the body. InSite's page
    ids are not the API's body ids, so the link is by exact name against
    the tenant's own Departments listing; a name listed twice links nowhere.
    Bodies of a legislative-body type are the council itself and the
    clerk's notice pseudo-body (West Allis files "Notice of Informal
    Gathering" as one); neither is an assignment."""
    tenant = spec["tenant"]
    today = date.today().isoformat()
    seen: dict[str, str | None] = {}
    for d in departments:
        key = d["name"].strip().lower()
        seen[key] = None if key in seen else d["url"]
    legislative = {
        b["BodyId"] for b in bodies if "Legislative Body" in (b.get("BodyTypeName") or "")
    }
    n = 0
    for pid, records in memberships.items():
        for r in records:
            if (r.get("OfficeRecordBodyName") == spec["body_name"]
                    or r.get("OfficeRecordBodyId") in legislative):
                continue
            if (r.get("OfficeRecordEndDate") or "")[:10] < today:
                continue
            body_name = r["OfficeRecordBodyName"]
            conn.execute(
                "INSERT INTO local_memberships (tenant, person_id, body_id, body_name,"
                " role, start, end, body_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tenant, int(pid), r["OfficeRecordBodyId"], body_name,
                    r.get("OfficeRecordTitle") or r.get("OfficeRecordMemberType"),
                    (r.get("OfficeRecordStartDate") or "")[:10] or None,
                    (r.get("OfficeRecordEndDate") or "")[:10] or None,
                    seen.get(body_name.strip().lower()),
                ),
            )
            n += 1
    return n


def _optional_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def import_tenant(conn: sqlite3.Connection, spec: dict, local_dir: Path) -> dict:
    tenant = spec["tenant"]
    src = local_dir / tenant
    civicclerk = spec.get("provider") == "civicclerk"
    curated = load_curation(SEATS_PATH).get(tenant, {})
    coverage = _optional_json(src / "coverage.json", None)
    if coverage is None and spec.get("max_new_per_run") is not None:
        raise ValueError(f"{tenant}: council coverage metadata is required")
    if coverage is not None:
        if (not isinstance(coverage, dict) or coverage.get("since") != spec["since"]
                or coverage.get("start_date") != spec.get("start_date")
                or any(type(coverage.get(k)) is not int or coverage[k] < 0
                       for k in ("listed_meetings", "pending_meetings"))
                or coverage["pending_meetings"] > coverage["listed_meetings"]
                or not isinstance(coverage.get("checked_at"), str)
                or datetime.fromisoformat(coverage["checked_at"]).tzinfo is None):
            raise ValueError(f"{tenant}: invalid council coverage metadata")
        conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)",
                     (f"local_coverage_{tenant}", json.dumps(coverage)))
    current_members = None
    if civicclerk:
        roster = json.loads((src / "roster.json").read_text(encoding="utf-8"))
        office, current_members = roster_members(roster, spec, curated)
        vote_types = [{"VoteTypeName": value} for value in VOTE_FIELDS.values()]
        conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)",
                     (f"local_roster_{tenant}", json.dumps(roster)))
    else:
        office = json.loads((src / "officerecords.json").read_text(encoding="utf-8"))
        vote_types = json.loads((src / "votetypes.json").read_text(encoding="utf-8"))
    merges = load_merges(tenant)
    canon = lambda pid: merges.get(pid, pid)  # noqa: E731 - one-liner by design
    # a placeholder "member" the clerk uses for an empty seat is no person
    office = [
        {**r, "OfficeRecordPersonId": canon(r["OfficeRecordPersonId"])}
        for r in office if not is_placeholder(r.get("OfficeRecordFullName"))
    ]
    profiles = _optional_json(local_dir / "profiles.json", {})
    if profiles.get(tenant, {}).get("seats"):
        profiles[tenant]["seats"] = strip_template_phones(profiles[tenant]["seats"])
    persons = _optional_json(src / "persons.json", {})
    memberships = _optional_json(src / "memberships.json", {})
    for old_id, new_id in merges.items():
        persons.setdefault(str(new_id), persons.pop(str(old_id), None))
        memberships.setdefault(str(new_id), []).extend(memberships.pop(str(old_id), []))
    departments = _optional_json(src / "departments.json", [])
    api_bodies = _optional_json(src / "bodies.json", [])

    conn.execute(
        "INSERT INTO local_bodies (tenant, slug, city, name, insite_url, seats)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (tenant, spec["slug"], spec["city"], spec["body_display"],
         spec["insite"], spec["seats"]),
    )
    for vt in vote_types:
        conn.execute(
            "INSERT INTO local_vote_types (tenant, value) VALUES (?, ?)",
            (tenant, vt["VoteTypeName"]),
        )
    names, profile_counts = import_members(
        conn, spec, office, curated, profiles, persons, current_members,
    )
    membership_rows = import_memberships(conn, spec, memberships, departments, api_bodies)
    # meetings not held yet: date, time and place for the calendar
    n_upcoming = 0
    for e in _optional_json(src / "upcoming.json", []):
        if civicclerk:
            e = event_record(e, spec)
        if not e.get("EventInSiteURL"):
            continue
        if "INFORMAL GATHERING" in (e.get("EventComment") or "").upper():
            continue  # the clerk's open-meetings notice, not a sitting
        conn.execute(
            "INSERT OR REPLACE INTO local_upcoming (tenant, event_id, date, time,"
            " location, insite_url) VALUES (?, ?, ?, ?, ?, ?)",
            (tenant, e["EventId"], e["EventDate"][:10], e.get("EventTime"),
             " ".join((e.get("EventLocation") or "").split()) or None,
             e["EventInSiteURL"]),
        )
        n_upcoming += 1

    events = actions = votes = unvalued = duplicated = conflicting = 0
    rollcalls = unvalued_rollcalls = notices = 0
    vote_only_members: set[int] = set()
    voter_names: dict[int, str] = {}
    for path in sorted(src.glob("event_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if civicclerk:
            data = adapt_meeting(data, spec, curated)
        event, items, links = data["event"], data["items"], data.get("links", {})
        if not items:
            continue  # duplicate or empty event records carry nothing
        if (not any(i.get("EventItemActionName") for i in items)
                and not data.get("rollcalls")):
            # nothing acted and no roll called: the clerk's notice of an
            # informal gathering, or a sitting that never happened
            notices += 1
            continue
        if not event.get("EventInSiteURL"):
            raise RuntimeError(f"{tenant} event {event['EventId']}: no InSite URL")
        conn.execute(
            "INSERT INTO local_events (tenant, event_id, date, minutes_status,"
            " insite_url) VALUES (?, ?, ?, ?, ?)",
            (tenant, event["EventId"], event["EventDate"][:10],
             event.get("EventMinutesStatusName"), event["EventInSiteURL"]),
        )
        events += 1
        for item in items:
            if not item.get("EventItemActionName"):
                continue
            conn.execute(
                "INSERT INTO local_actions (tenant, event_item_id, event_id,"
                " matter_id, matter_file, matter_type, matter_status, title,"
                " action, passed, agenda_number, matter_url, mover_id, seconder_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tenant, item["EventItemId"], event["EventId"],
                    item.get("EventItemMatterId"), item.get("EventItemMatterFile"),
                    item.get("EventItemMatterType"), item.get("EventItemMatterStatus"),
                    item.get("EventItemTitle"), item["EventItemActionName"],
                    item.get("EventItemPassedFlag"), item.get("EventItemAgendaNumber"),
                    matter_url(links, item),
                    item.get("EventItemMoverId"), item.get("EventItemSeconderId"),
                ),
            )
            actions += 1
            # Keep equal repeats once per (item, person); count repeats and conflicts.
            # Omit conflicting positions; conflicts involving merged IDs abort.
            positions: dict[int, str] = {}
            conflicted: set[int] = set()
            for v in data["votes"].get(str(item["EventItemId"]), []):
                if not v.get("VoteValueName"):
                    # Count missing positions without attributing a vote.
                    unvalued += 1
                    continue
                pid, value = canon(v["VotePersonId"]), v["VoteValueName"]
                if is_placeholder(v.get("VotePersonName")) or value == "VACANCY":
                    continue  # an empty seat casts nothing
                if pid in positions:
                    if positions[pid] == value:
                        duplicated += 1
                    else:
                        conflicted.add(pid)
                    continue
                positions[pid] = value
                voter_names[pid] = v["VotePersonName"].strip()
            if conflicted & set(merges.values()):
                raise RuntimeError(
                    f"{tenant} item {item['EventItemId']}: a merged person voted under"
                    " both ids; revisit local_person_merges.json"
                )
            conflicting += len(conflicted)
            for person_id, value in positions.items():
                if person_id in conflicted:
                    continue
                ensure_member(conn, tenant, names, person_id, voter_names[person_id],
                              vote_only_members)
                conn.execute(
                    "INSERT INTO local_votes (tenant, event_item_id, person_id, value)"
                    " VALUES (?, ?, ?, ?)",
                    (tenant, item["EventItemId"], person_id, value),
                )
                votes += 1
        # Skip unvalued attendance and keep equal repeats once per person.
        # Omit conflicts, including merged IDs; attendance conflicts do not abort.
        for item_id, rows in data.get("rollcalls", {}).items():
            attendance: dict[int, str] = {}
            disputed: set[int] = set()
            for r in rows:
                value = r.get("RollCallValueName")
                if not value:
                    unvalued_rollcalls += 1
                    continue
                pid = canon(r["RollCallPersonId"])
                if is_placeholder(r.get("RollCallPersonName")) or value == "VACANCY":
                    continue  # an empty seat is not anyone's attendance
                if pid in attendance and attendance[pid] != value:
                    disputed.add(pid)
                attendance.setdefault(pid, value)
                voter_names.setdefault(pid, (r.get("RollCallPersonName") or "").strip()
                                       or str(pid))
            for pid, value in attendance.items():
                if pid in disputed:
                    continue
                ensure_member(conn, tenant, names, pid, voter_names[pid], vote_only_members)
                conn.execute(
                    "INSERT INTO local_rollcalls (tenant, event_item_id, event_id,"
                    " person_id, value) VALUES (?, ?, ?, ?, ?)",
                    (tenant, int(item_id), event["EventId"], pid, value),
                )
                rollcalls += 1
    retained = import_meetings(conn, spec, src)
    events += retained["local_events"]
    actions += retained["local_actions"]
    votes += retained["local_votes"]
    rollcalls += retained["local_rollcalls"]
    # Report votes outside office-record dates without rejecting them:
    # historical office records are incomplete; vote IDs remain authoritative.
    outside = conn.execute(
        f"""SELECT COUNT(*) FROM local_votes v
           JOIN local_actions a ON a.tenant = v.tenant AND a.event_item_id = v.event_item_id
           JOIN local_events e ON e.tenant = a.tenant AND e.event_id = a.event_id
           WHERE v.tenant = ? AND NOT EXISTS (
             SELECT 1 FROM local_member_terms t WHERE t.tenant = v.tenant
             AND t.person_id = v.person_id AND e.date >= t.start
             AND e.date <= COALESCE(t.end, '{OPEN_END}'))""",
        (tenant,),
    ).fetchone()[0]
    return {
        "events": events, "actions": actions, "votes": votes,
        "rollcalls": rollcalls, "unvalued_rollcalls": unvalued_rollcalls,
        "upcoming": n_upcoming, "notices": notices,
        "members": len(names), "vote_only": len(vote_only_members),
        "unvalued": unvalued, "outside_terms": outside,
        "duplicated": duplicated, "conflicting": conflicting,
        "memberships": membership_rows, **profile_counts,
    }


def profile_refresh(local_dir: Path) -> dict:
    refresh = _optional_json(local_dir / "profiles.json", {}).get("_refresh", {})
    if not isinstance(refresh, dict) or set(refresh) - {s["tenant"] for s in TENANTS}:
        raise ValueError("Invalid local profile refresh metadata")
    for tenant, status in refresh.items():
        if not isinstance(status, dict) or status.get("state") not in ("refreshed", "retained"):
            raise ValueError("Invalid local profile refresh status")
        stamp = status.get("last_success_at")
        if stamp is not None:
            if not isinstance(stamp, str) or datetime.fromisoformat(stamp).tzinfo is None:
                raise ValueError("Invalid local profile refresh date")
        elif status["state"] == "refreshed":
            raise ValueError("Refreshed local profiles require a collection date")
        if status["state"] == "retained":
            owners = status.get("person_ids")
            if (tenant != "milwaukee" or not isinstance(owners, dict)
                    or set(owners) != {str(n) for n in range(1, 16)}
                    or any(type(pid) is not int or pid <= 0 for pid in owners.values())
                    or len(set(owners.values())) != 15):
                raise ValueError("Retained profiles require their archived member identities")
    return refresh


def run(local_dir: Path, db_path: Path) -> None:
    if (local_dir / "historical-councils.json").exists():
        from importer.historical_local import run as import_historical

        import_historical(local_dir, db_path)
        return
    refresh = profile_refresh(local_dir)
    conn = sqlite3.connect(db_path)
    with conn:
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed list above
        conn.execute("DELETE FROM meta WHERE key LIKE 'local_%'")
        conn.executemany(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            [(f"local_profiles_{tenant}", json.dumps(status))
             for tenant, status in refresh.items()],
        )
        for spec in TENANTS:
            stats = import_tenant(conn, spec, local_dir)
            print(
                f"{spec['tenant']}: {stats['events']} meetings, {stats['actions']}"
                f" actions, {stats['votes']} votes, {stats['members']} members"
                + (f" ({stats['vote_only']} known only from vote records)"
                   if stats["vote_only"] else "")
            )
            print(f"  sitting members: {stats['photos']} portraits, {stats['emails']} emails,"
                  f" {stats['phones']} phones attributed; {stats['memberships']} committee seats")
            print(f"  {stats['upcoming']} upcoming meetings kept for the calendar")
            if stats["notices"]:
                print(f"  {stats['notices']} notice or never-held records skipped"
                      " (no action, no roll call)")
            print(f"  {stats['rollcalls']} attendance rows from the clerk's roll calls"
                  + (f"; {stats['unvalued_rollcalls']} listed no value: skipped"
                     if stats["unvalued_rollcalls"] else ""))
            if stats["unvalued"]:
                print(f"  {stats['unvalued']} vote rows carried no recorded value: skipped")
            if stats["duplicated"]:
                print(f"  {stats['duplicated']} rows repeated a member's recorded value: kept once")
            if stats["conflicting"]:
                print(f"  {stats['conflicting']} member positions recorded two ways on one item:"
                      " no position attributed")
            if stats["outside_terms"]:
                print(f"  {stats['outside_terms']} votes fall outside the member's recorded"
                      " office dates (term records incomplete; reported, not gated)")
        through = conn.execute("SELECT MAX(date) FROM local_events").fetchone()[0]
        if through:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('local_votes_through', ?)",
                (through,),
            )
    conn.close()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("local_dir", type=Path)
    parser.add_argument("db_path", type=Path)
    ns = parser.parse_args(argv)
    run(ns.local_dir, ns.db_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
