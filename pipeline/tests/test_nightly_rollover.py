"""Off-year election handling keeps the source period and future ballot facts distinct."""
import csv
import json
import sqlite3
from contextlib import closing

import pytest
from test_nightly import REV, runner, write_history_database
from test_nightly import seeded as seeded
from test_wec_primary import rulings as rulings
from test_wec_primary import workbook

from importer import checks, elections, import_wec
from nightly.runner import LATEST
from nightly.stages import commands, configured_cycle, validate_cycle
from scraper.fetch_wec import CYCLES


@pytest.mark.parametrize("as_of", ["2027-01-01", "2027-07-01", "2027-12-31"])
def test_off_year_uses_reviewed_2026_records_without_demanding_2028_files(monkeypatch, as_of):
    monkeypatch.delenv("CYCLE", raising=False)
    assert configured_cycle(as_of) == "2026"
    assert validate_cycle("2026", as_of) == "2026"


@pytest.mark.parametrize("cycle,as_of", [("2028", "2027-01-01"), ("2026", "2028-01-01"),
                                        ("2026", "2029-01-01"), ("2025", "2027-01-01")])
def test_unknown_or_expired_candidate_cycle_still_blocks_collection(cycle, as_of):
    with pytest.raises(ValueError, match="cycle"):
        validate_cycle(cycle, as_of)


def test_reviewed_new_cycle_retires_the_off_year_fallback(monkeypatch):
    monkeypatch.setitem(CYCLES, 2028, {"reviewed": "fixture"})
    monkeypatch.delenv("CYCLE", raising=False)
    assert configured_cycle("2027-12-31") == "2028"
    with pytest.raises(ValueError, match="cycle"):
        validate_cycle("2026", "2027-12-31")


def test_future_pins_do_not_change_a_frozen_2026_resume(monkeypatch):
    monkeypatch.setitem(CYCLES, 2028, {"reviewed": "fixture"})
    monkeypatch.delenv("CYCLE", raising=False)
    assert configured_cycle("2026-12-31") == "2026"


def test_2027_commands_keep_2026_candidate_and_referendum_identity(tmp_path):
    (tmp_path / "_data/sessions/2023").mkdir(parents=True)
    context = {"finance_as_of": "2027-01-01"}
    selected = commands("import", tmp_path, "2026", context)
    assert ["importer.elections", "../data/wi.sqlite", "--cycle", "2028",
            "--candidate-cycle", "2026"] in selected
    assert ["importer.import_wec", "_data/wec/candidates-2026.csv", "../data/wi.sqlite",
            "--cycle", "2026", "--primary", "_data/wec/primary-2026.xlsx"] in selected
    assert not any(command[0] == "scraper.fetch_wec" for command in selected)
    assert ["importer.import_amendments", "../data/wi.sqlite", "--cycle", "2026"] in commands(
        "enrich", tmp_path, "2026", context)


def test_2026_command_plan_remains_bound_to_2026(tmp_path):
    (tmp_path / "_data/sessions/2023").mkdir(parents=True)
    selected = commands("import", tmp_path, "2026", {"finance_as_of": "2026-12-31"})
    assert ["importer.elections", "../data/wi.sqlite", "--cycle", "2026"] in selected
    assert ["scraper.fetch_wec", "--cycle", "2026"] in selected


def test_future_elections_do_not_receive_old_candidates(tmp_path, make_db, rulings):
    path = tmp_path / "wi.sqlite"
    with closing(make_db(path)) as db, db:
        db.execute("INSERT INTO people (id,name,chamber,district,current_role,party)"
                   " VALUES ('p','New Member','lower',7,'Representative','Democratic')")
        db.execute("INSERT INTO people (id,name,chamber,district,current_role,party)"
                   " VALUES ('old','Old Member','lower',7,'Former Representative','Democratic')")
        db.execute("INSERT INTO person_terms (person_id,chamber,district,start,end)"
                   " VALUES ('old','lower',7,'2025-01-06','2027-01-04')")
    elections.populate(path, 2028, candidate_cycle=2026)
    report = tmp_path / "candidates-2026.csv"
    with report.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=import_wec.EXPECTED_COLUMNS)
        writer.writeheader()
        for office, name in (("REPRESENTATIVE TO THE ASSEMBLY DISTRICT 7", "Old Member"),
                             ("REPRESENTATIVE IN CONGRESS DISTRICT 1", "Old Federal")):
            writer.writerow({"office": office, "incumbent": name, "incumbent_noncandidacy": "0",
                             "candidate": name, "party": "Democratic", "ballot_status": "Approve"})
    primary = workbook(tmp_path, [
        ("REPRESENTATIVE TO THE ASSEMBLY DISTRICT 7 - Democratic", ["Old Member"], [[100]]),
        ("REPRESENTATIVE IN CONGRESS DISTRICT 1 - Democratic", ["Old Federal"], [[100]])])
    assert import_wec.overlay(report, path, 2026, primary) == 0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT cycle_year,on_ballot,opponents_json,source FROM elections"
                          " WHERE person_id='p'").fetchone() == (2028, None, None, "manual")
        assert db.execute("SELECT cycle_year,on_ballot,source FROM elections"
                          " WHERE person_id='old'").fetchall() == [(2026, 1, "wec")]
        from dataproducts.queries import election_for
        db.row_factory = sqlite3.Row
        assert election_for(db, "p")["cycle_year"] == 2028
        assert election_for(db, "old") is None
        db.row_factory = None
        assert db.execute("SELECT value FROM meta WHERE key='wec_cycle'").fetchone() == ("2026",)
        upcoming = db.execute("SELECT value FROM meta WHERE key='elections_cycle'").fetchone()
        assert upcoming == ("2028",)
        assert checks.check_ballot(db) == []


@pytest.fixture
def off_year_db(tmp_path, make_db):
    with closing(make_db(tmp_path / "offyear.sqlite")) as db:
        db.execute("INSERT INTO people (id,name,party) VALUES ('p','New Member','Democratic')")
        db.executemany("INSERT INTO meta VALUES (?,?)", [
            ("wec_ballot_phase", "general"), ("wec_cycle", "2026"), ("elections_cycle", "2028")])
        db.execute("INSERT INTO elections (person_id,cycle_year,source) VALUES ('p',2028,'manual')")
        yield db


def test_future_unknown_ballot_does_not_require_a_nonexistent_2028_overlay(off_year_db):
    assert checks.check_ballot(off_year_db) == []


@pytest.mark.parametrize("mutation", ["on_ballot=1", "opponents_json='[]'", "source='wec'"])
def test_future_ballot_cannot_claim_2026_source_verification(off_year_db, mutation):
    off_year_db.execute("UPDATE elections SET " + mutation)
    assert checks.check_ballot(off_year_db)


def test_actual_candidate_cycle_still_requires_verified_nominations(off_year_db):
    off_year_db.execute("UPDATE meta SET value='2026' WHERE key='elections_cycle'")
    off_year_db.execute("UPDATE elections SET cycle_year=2026")
    assert checks.check_ballot(off_year_db)


def test_congress_incumbent_check_uses_candidate_year_not_next_election(off_year_db):
    off_year_db.execute("INSERT INTO federal_members (bioguide,name,slug,party,chamber,district,"
                       "term_start,term_end) VALUES ('F1','Old Federal','old-federal','Democratic',"
                       "'house',1,'2025-01-03','2027-01-03')")
    off_year_db.execute("INSERT INTO congressional_races (district,incumbent,"
                       "incumbent_noncandidacy,candidate,party,source)"
                       " VALUES (1,'Wrong Person',0,'Candidate','Democratic','wec')")
    assert checks.check_congress(off_year_db), "The 2026 incumbent mismatch must not vanish in 2027"


def test_off_year_checkpoint_does_not_refresh_the_retained_wec_date(tmp_path, seeded):
    r = runner(tmp_path, seeded, "import")
    r.acquire()
    doc, generation = seeded.read_json(LATEST)
    old = "2026-12-22T00:00:00+00:00"
    doc.update(run_id=r.run_id, revision=REV, stage="import", base_generation=generation,
               finance_as_of="2027-01-01", source_checks={"wec": old})
    r.context.write_text(json.dumps(doc))
    for name in ("wec", "wec-results"):
        folder = r.root / "_data" / name
        folder.mkdir(parents=True)
        (folder / "fixture").write_text("retained")
    (r.root.parent / "data").mkdir()
    write_history_database(r.root.parent / "data/wi.sqlite")
    (r.scratch / "success.json").write_text(json.dumps(r.receipt("import")))
    r.checkpoint("import")
    completed = seeded.read_json(r.run_prefix + "import.json")[0]
    assert completed["source_checks"]["wec"] == old
    assert completed["source_retention"]["wec"]["data_cycle"] == "2026"
    assert completed["source_retention"]["wec"]["upcoming_cycle"] == "2028"


def test_congress_uses_the_actual_general_election_date(off_year_db):
    off_year_db.execute("UPDATE meta SET value='2028' WHERE key='wec_cycle'")
    off_year_db.execute("INSERT INTO federal_members (bioguide,name,slug,party,chamber,district,"
                       "term_start,term_end) VALUES ('F1','New Federal','new-federal','Democratic',"
                       "'house',1,'2028-11-05','2031-01-03')")
    off_year_db.execute("INSERT INTO congressional_races (district,incumbent,"
                       "incumbent_noncandidacy,candidate,party,source)"
                       " VALUES (1,'Wrong Person',0,'Candidate','Democratic','wec')")
    assert checks.check_congress(off_year_db), "November 7 incumbents must be checked in 2028"
