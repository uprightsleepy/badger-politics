"""Offline recovery only extends the reviewed local build and preserves fresh scans."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest
from test_checks import db_path as checked_database  # noqa: F401

import build_local
import recover_local
from nightly.storage import digest


def insert_meeting(db, tenant, event, day):
    db.execute("INSERT INTO local_events VALUES (?, ?, ?, NULL, 'minutes')", (tenant, event, day))
    db.execute("INSERT INTO local_actions (tenant, event_item_id, event_id, action)"
               " VALUES (?, ?, ?, 'motion')", (tenant, event, event))
    db.execute("INSERT INTO local_votes VALUES (?, ?, 1, 'No')", (tenant, event))


@pytest.fixture
def pair(tmp_path, checked_database, make_db, monkeypatch):  # noqa: F811
    previous = tmp_path / "previous.sqlite"
    folder = tmp_path / "original"
    folder.mkdir()
    current = folder / "wi-local.sqlite"
    checked_database.rename(current)
    meta = {"local_only": True, "finance_as_of": "2026-12-22",
            "finance_run_id": "123", "collection_run_id": "12301",
            "revision": build_local.COMMUNITY_FIX[1]}
    for path in (previous, current):
        old = path == previous
        with closing(make_db(path) if old else sqlite3.connect(path)) as db, db:
            if old:
                db.execute("INSERT INTO people (id, name) VALUES ('p1', 'A')")
                db.execute("INSERT INTO meta VALUES ('imported_at', '2026-09-15T07:45:10+00:00')")
                db.execute("INSERT INTO cf_transactions (id,filer_entity_id,amount)"
                           " VALUES (3,9,10)")
            else:
                db.execute("INSERT INTO meta VALUES ('local_build', ?)", (json.dumps(meta),))
            db.execute("INSERT INTO cfis_committees VALUES ('p1', 7, 'committee')")
            db.execute("INSERT INTO contributions (id,person_id,committee_entity_id,date,amount)"
                       " VALUES (1,'p1',7,'2016-02-19',19)")
            db.execute("INSERT INTO contributions (id,person_id,committee_entity_id,date,amount)"
                       " VALUES (?,'p1',7,?,23)", (2, "2016-02-20") if old else (4, "2026-11-01"))
            for t in (*build_local.HISTORICAL, "greenbaywi"):
                db.execute("INSERT INTO local_bodies VALUES (?, ?, 'city', 'council', 'url', 1)",
                           (t, t))
                db.execute("INSERT INTO local_members (tenant,person_id,name,slug,seat)"
                           " VALUES (?, 1, 'A', 'a', 1)", (t,))
                db.execute("INSERT INTO local_vote_types VALUES (?, 'No')", (t,))
                checked = "2026-12-22" if t == "greenbaywi" and not old else "2026-09-15"
                db.execute("INSERT INTO meta VALUES (?, ?)", ("local_coverage_" + t, json.dumps({
                    "checked_at": checked, "listed_meetings": 10, "pending_meetings": 8,
                })))
                insert_meeting(db, t, 9565, "2026-08-18")
                if old:
                    insert_meeting(db, t, 9710, "2026-07-07")
                    insert_meeting(db, t, 9722, "2026-07-21")
                elif t == "greenbaywi":
                    insert_meeting(db, t, 9569, "2026-12-15")
            if old:
                db.execute("INSERT INTO local_upcoming VALUES ('greenbaywi', 7, '2026-09-20',"
                           " NULL, NULL, 'obsolete')")
    monkeypatch.setattr(recover_local, "RECEIPTS_SHA256", hashlib.sha256(b"2").hexdigest())
    monkeypatch.setattr(build_local, "HISTORY_SHA256", digest(previous))
    monkeypatch.setattr(build_local, "REVIEWED_BUILD_SHA256", digest(current))
    return folder, previous, tmp_path / "recovered"


def test_recover_preserves_fresh_rows_and_reports_historical_coverage(pair):
    source, previous, out = pair
    build_local.recover_existing(source, previous, out)
    assert digest(source / "wi-local.sqlite") == build_local.REVIEWED_BUILD_SHA256
    assert digest(previous) == build_local.HISTORY_SHA256
    report = json.loads((out / "validation.json").read_text())
    assert report["local_only"] is True
    assert report["database_sha256"] == digest(out / "wi-local.sqlite")
    assert report["councils"]["greenbaywi"]["pending_meetings"] == 8
    assert report["councils"]["greenbaywi"]["votes"] == 4
    with closing(sqlite3.connect(out / "wi-local.sqlite")) as db:
        assert [r[0] for r in db.execute("SELECT id FROM contributions ORDER BY id")] == [1, 2, 4]
        assert not db.execute("SELECT * FROM cf_transactions").fetchall()
        assert not db.execute("SELECT * FROM local_upcoming").fetchall()
        assert db.execute("SELECT COUNT(*) FROM local_events").fetchone() == (9,)
        meta = json.loads(dict(db.execute("SELECT * FROM meta"))["local_build"])
        assert meta["recovery"] == report["recovery"]
        assert meta["recovery"]["contributions"] == 1
        assert meta["recovery"]["greenbaywi"]["events"] == [9710, 9722]
        assert meta["recovery"]["greenbaywi"]["votes"] == 2
    with pytest.raises(FileExistsError):
        build_local.recover_existing(source, previous, out)


@pytest.mark.parametrize("change,reason", [
    ("DELETE FROM contributions WHERE id=1", "receipt"),
    ("UPDATE contributions SET amount=0 WHERE id=1", "contribution"),
    ("DELETE FROM cfis_committees", "mapping"),
    ("INSERT INTO cfis_committees VALUES ('p2',7,'another person')", "mapped to two people"),
    ("UPDATE meta SET value=replace(value,'2026-12-22','2026-12-23')"
     " WHERE key='local_build'", "finance date"),
    ("UPDATE local_members SET name='Other' WHERE tenant='greenbaywi'", "identity"),
    ("DELETE FROM local_events WHERE event_id=9565 AND tenant='greenbaywi'", "meeting"),
    ("DELETE FROM executive_orders", "executive_orders"),
    ("UPDATE meta SET value='{}' WHERE key='local_build'", "local"),
])
def test_recovery_fails_closed(pair, monkeypatch, change, reason):
    source, previous, out = pair
    current = source / "wi-local.sqlite"
    with closing(sqlite3.connect(current)) as db, db:
        db.execute(change)
    monkeypatch.setattr(build_local, "REVIEWED_BUILD_SHA256", digest(current))
    with pytest.raises(ValueError, match=reason):
        build_local.recover_existing(source, previous, out)
    assert not out.exists()
    assert digest(current) == build_local.REVIEWED_BUILD_SHA256


def test_conflicting_vote_rolls_back_receipt_and_meeting_restoration(pair):
    source, previous, _ = pair
    current = source / "wi-local.sqlite"
    with closing(sqlite3.connect(current)) as db, db:
        db.execute("UPDATE local_votes SET value='Yes' WHERE tenant='greenbaywi'")
    with pytest.raises(ValueError, match="local_votes"):
        recover_local.reconcile(current, previous, build_local.HISTORY_SHA256)
    with closing(sqlite3.connect(current)) as db:
        assert not db.execute("SELECT 1 FROM contributions WHERE id=2").fetchone()
        events = db.execute("SELECT COUNT(*) FROM local_events WHERE tenant='greenbaywi'")
        votes = db.execute("SELECT value FROM local_votes WHERE tenant='greenbaywi'")
        assert events.fetchone() == (2,)
        assert votes.fetchall() == [("Yes",), ("Yes",)]


@pytest.mark.parametrize("target", ["current", "previous"])
def test_recovery_refuses_unreviewed_inputs(pair, target):
    source, previous, out = pair
    with (previous if target == "previous" else source / "wi-local.sqlite").open("ab") as stream:
        stream.write(b"unreviewed")
    with pytest.raises(ValueError, match="digest"):
        build_local.recover_existing(source, previous, out)
    assert not out.exists()
