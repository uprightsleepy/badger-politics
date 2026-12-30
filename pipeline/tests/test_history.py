"""Historical omissions and corrections must be decided before publication."""
import json
import sqlite3

import pytest


@pytest.fixture
def history_db(tmp_path, make_db):
    path = tmp_path / "history.sqlite"
    with make_db(path) as db:
        db.execute("INSERT INTO sessions (id,identifier) VALUES ('2025','2025')")
        db.execute("INSERT INTO bills (id,session_id,identifier) VALUES ('b1','2025','AB 1')")
        db.execute("INSERT INTO people (id,name) VALUES ('p1','Example')")
        db.execute("INSERT INTO contributions"
                   " (id,person_id,committee_entity_id,date,amount,from_name)"
                   " VALUES (1,'p1',10,'2025-02-01',12.34,'Private donor')")
        db.execute("INSERT INTO contributions (id,person_id,committee_entity_id,date,amount)"
                   " VALUES (2,'p1',10,'2025-03-01',50)")
    return path


def test_inventory_detects_missing_history_and_reports_month_totals(history_db):
    from importer.history import compare, inventory
    before = inventory(history_db)
    with sqlite3.connect(history_db) as db:
        db.execute("DELETE FROM contributions WHERE id=1")
    after = inventory(history_db)
    report = compare(before, after)
    assert report["contributions"]["missing"] == 1
    assert before["groups"]["contributions"]["2025-02"]["cents"] == 1234
    assert "Private donor" not in json.dumps(before)


def test_additions_are_allowed_but_changed_amounts_require_review(history_db):
    from importer.history import compare, inventory
    before = inventory(history_db)
    with sqlite3.connect(history_db) as db:
        db.execute("INSERT INTO bills (id,session_id,identifier) VALUES ('b2','2025','AB 2')")
    assert compare(before, inventory(history_db)) == {}
    with sqlite3.connect(history_db) as db:
        db.execute("UPDATE contributions SET amount=99 WHERE id=1")
    assert compare(before, inventory(history_db))["contributions"]["changed"] == 1


def test_history_verification_requires_exact_reviewed_correction(history_db, tmp_path):
    from importer.history import fingerprint, inventory, verify_history, write_inventory
    baseline, report = tmp_path / "baseline.json.gz", tmp_path / "report.json"
    before = inventory(history_db)
    write_inventory(before, baseline)
    with sqlite3.connect(history_db) as db:
        db.execute("DELETE FROM contributions WHERE id=1")
    with pytest.raises(ValueError, match="Historical records"):
        verify_history(history_db, baseline, report)
    assert json.loads(report.read_text())["changes"]["contributions"]["missing"] == 1
    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({"version": 1, "before": fingerprint(before),
                                   "after": fingerprint(inventory(history_db)),
                                   "reason": "Reviewed source correction",
                                   "source": "https://example.gov/correction"}))
    verify_history(history_db, baseline, report, approval=approval)
    with sqlite3.connect(history_db) as db:
        db.execute("DELETE FROM contributions WHERE id=2")
    with pytest.raises(ValueError, match="Historical records"):
        verify_history(history_db, baseline, report, approval=approval)


def test_missing_baseline_does_not_bootstrap_from_candidate(history_db, tmp_path):
    from importer.history import verify_history
    with pytest.raises(FileNotFoundError):
        verify_history(history_db, tmp_path / "missing.gz", tmp_path / "report.json")


@pytest.mark.parametrize("document", [[], None, "approval"])
def test_nonobject_approval_is_rejected_with_the_history_report(history_db, tmp_path, document):
    from importer.history import inventory, verify_history, write_inventory
    baseline, report = tmp_path / "baseline.gz", tmp_path / "report.json"
    write_inventory(inventory(history_db), baseline)
    with sqlite3.connect(history_db) as db:
        db.execute("UPDATE contributions SET amount=25 WHERE id=1")
    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="Historical records"):
        verify_history(history_db, baseline, report, approval=approval)
    assert not json.loads(report.read_text())["approved_correction"]


def test_inventory_requires_all_protected_tables_and_nonempty_bills(history_db):
    from importer.history import inventory
    with sqlite3.connect(history_db) as db:
        db.execute("DROP TABLE local_votes")
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        inventory(history_db)


def test_malformed_inventory_cannot_erase_protected_rows(history_db, tmp_path):
    from importer.history import inventory, read_inventory, write_inventory
    doc = inventory(history_db)
    doc["tables"]["contributions"] = []
    path = tmp_path / "bad.gz"
    write_inventory(doc, path)
    with pytest.raises(ValueError, match="Invalid historical inventory"):
        read_inventory(path)


def test_inventory_reads_all_tables_in_one_consistent_transaction(history_db, monkeypatch):
    from contextlib import closing

    from importer.history import inventory

    connect = sqlite3.connect
    with closing(connect(history_db)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")

        class ConcurrentWriter(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):
                if sql.endswith("FROM vote_events"):
                    writer.execute("DELETE FROM bills WHERE id='b1'")
                    writer.execute("DELETE FROM contributions WHERE id=1")
                    writer.commit()
                return super().execute(sql, *args, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs:
                            connect(*args, **kwargs, factory=ConcurrentWriter))
        doc = inventory(history_db)
    assert '["b1"]' in doc["tables"]["bills"]
    assert '[1]' in doc["tables"]["contributions"]
