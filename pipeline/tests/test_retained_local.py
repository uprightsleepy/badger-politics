"""Normalized historical meetings remain inputs, without hiding fresh-source changes."""
import json
import sqlite3
from contextlib import closing

import pytest
from test_build_local import green_bay, history  # noqa: F401

from importer import import_local
from importer.local_registry import TENANTS
from nightly.storage import digest


@pytest.fixture
def retained(tmp_path, history):  # noqa: F811
    folder = tmp_path / "input/local/greenbaywi"
    green_bay(folder)
    tables = {}
    with closing(sqlite3.connect(history)) as db:
        for table in ("local_events", "local_actions", "local_votes", "local_rollcalls"):
            tables[table] = {
                "columns": [row[1] for row in db.execute(f"PRAGMA table_info({table})")],
                "rows": db.execute(f"SELECT * FROM {table} WHERE tenant='greenbaywi'").fetchall(),
            }
        members = db.execute("SELECT person_id,name,slug,seat FROM local_members"
                             " WHERE tenant='greenbaywi'").fetchall()
    doc = {"version": 1, "tenant": "greenbaywi", "event_ids": [9710, 9722],
           "source_sha256": digest(history), "source_checked_at": "2026-09-15T07:00:00+00:00",
           "members": members, "tables": tables}
    (folder / "retained-meetings.json").write_text(json.dumps(doc))
    listing = [json.loads((folder / "event_11.json").read_text())["event"]]
    for event in (9710, 9722):
        listing.append(json.loads((history.parent / f"old/greenbaywi/event_{event}.json")
                                  .read_text())["event"])
    (folder / "events.json").write_text(json.dumps(listing))
    return folder, doc, history


def test_clean_council_import_keeps_retained_meetings_and_original_coverage(retained, make_db):
    folder, doc, _ = retained
    spec = next(s for s in TENANTS if s["tenant"] == "greenbaywi")
    with closing(make_db(folder.parent.parent / "candidate.sqlite")) as db, db:
        stats = import_local.import_tenant(db, spec, folder.parent)
        assert db.execute("SELECT event_id FROM local_events ORDER BY event_id").fetchall() == [
            (11,), (9710,), (9722,)]
        assert stats["events"] == 3 and stats["votes"] == 12
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        coverage = json.loads(db.execute(
            "SELECT value FROM meta WHERE key='local_coverage_greenbaywi'").fetchone()[0])
        assert coverage["checked_at"] == "2026-12-22T18:00:00+00:00"
        assert coverage["listed_meetings"] == 1 and coverage["pending_meetings"] == 0
        provenance = json.loads(db.execute(
            "SELECT value FROM meta WHERE key='local_retained_greenbaywi'").fetchone()[0])
        assert provenance["source_sha256"] == doc["source_sha256"]
        assert provenance["source_checked_at"] == "2026-09-15T07:00:00+00:00"


@pytest.mark.parametrize("mutation", ["identity", "tenant", "relationship", "schema", "date"])
def test_invalid_retained_input_rolls_back_the_import(retained, make_db, mutation):
    folder, original, _ = retained
    doc = json.loads(json.dumps(original))
    if mutation == "identity":
        doc["members"][0][1] = "Different person"
    elif mutation == "tenant":
        doc["tables"]["local_votes"]["rows"][0][0] = "madison"
    elif mutation == "relationship":
        doc["tables"]["local_votes"]["rows"][0][1] = 123456789
    elif mutation == "schema":
        doc["tables"]["local_events"]["columns"][0] = "another"
    else:
        doc["source_checked_at"] = "not-a-date"
    (folder / "retained-meetings.json").write_text(json.dumps(doc))
    spec = next(s for s in TENANTS if s["tenant"] == "greenbaywi")
    with closing(make_db(folder.parent.parent / "candidate.sqlite")) as db:
        with pytest.raises(ValueError), db:
            import_local.import_tenant(db, spec, folder.parent)
        assert db.execute("SELECT COUNT(*) FROM local_events").fetchone() == (0,)


def test_fresh_payload_cannot_silently_drop_a_retained_vote(retained, make_db):
    folder, _, _ = retained
    fresh = folder.parent.parent / "fresh/greenbaywi"
    green_bay(fresh, {9710: "2026-07-07"})
    payload = json.loads((fresh / "event_9710.json").read_text())
    # A freshly observed empty meeting must not be filled back in from history.
    payload["meeting"]["items"] = []
    (folder / "event_9710.json").write_text(json.dumps(payload))
    spec = next(s for s in TENANTS if s["tenant"] == "greenbaywi")
    with closing(make_db(folder.parent.parent / "candidate.sqlite")) as db:
        with pytest.raises(ValueError, match="fresh|retained"), db:
            import_local.import_tenant(db, spec, folder.parent)


def test_export_is_bound_to_the_historical_file_and_selected_meetings(retained):
    from importer.retained_local import export_meetings

    _, _, historical_db = retained
    doc = export_meetings(historical_db, "greenbaywi", [9710, 9722], digest(historical_db))
    assert doc["source_checked_at"] == "2026-09-15T07:00:00+00:00"
    assert [row[1] for row in doc["tables"]["local_events"]["rows"]] == [9710, 9722]
    assert len(doc["tables"]["local_votes"]["rows"]) == 8
    with pytest.raises(ValueError, match="digest|hash"):
        export_meetings(historical_db, "greenbaywi", [9710, 9722], "0" * 64)


@pytest.mark.parametrize("change", ["omitted", "date"])
@pytest.mark.parametrize("cached", [False, True])
def test_current_listing_cannot_drop_or_redate_retained_meetings(retained, make_db, change, cached):
    folder, _, historical_db = retained
    if cached:
        original = historical_db.parent / "old/greenbaywi/event_9710.json"
        (folder / original.name).write_bytes(original.read_bytes())
    listing = json.loads((folder / "events.json").read_text())
    if change == "omitted":
        listing = [event for event in listing if event["id"] != 9710]
    else:
        changed = next(event for event in listing if event["id"] == 9710)
        changed["eventDate"] = "2026-07-08T18:00:00Z"
    (folder / "events.json").write_text(json.dumps(listing))
    spec = next(s for s in TENANTS if s["tenant"] == "greenbaywi")
    with closing(make_db(folder.parent.parent / "candidate.sqlite")) as db:
        with pytest.raises(ValueError, match="listing"), db:
            import_local.import_tenant(db, spec, folder.parent)
        assert db.execute("SELECT COUNT(*) FROM local_events").fetchone() == (0,)
