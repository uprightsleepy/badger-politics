"""Approved historical inputs must survive the ordinary council importer."""
import json
import sqlite3
from contextlib import closing

import pytest
from test_build_local import HISTORICAL, green_bay, history  # noqa: F401

from importer import import_local
from nightly.storage import digest


def test_normal_council_import_accepts_sealed_history(tmp_path, history, make_db, monkeypatch):  # noqa: F811
    from importer import historical_local

    monkeypatch.setattr(historical_local, "SOURCE_SHA256", digest(history))
    folder = tmp_path / "local"
    green_bay(folder / "greenbaywi")
    historical_local.seal(folder, history)
    path = tmp_path / "rebuilt.sqlite"
    with closing(make_db(path)):
        pass
    import_local.run(folder, path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("ATTACH DATABASE ? AS old", (str(history),))
        assert db.execute("SELECT count(*) FROM local_events").fetchone() == (6,)
        assert db.execute("SELECT count(*) FROM local_votes").fetchone() == (9,)
        for tenant in HISTORICAL:
            for table in import_local.TABLES:
                if table == "local_upcoming":
                    assert not db.execute("SELECT 1 FROM local_upcoming WHERE tenant=?",
                                          (tenant,)).fetchone()
                    continue
                actual = db.execute(f"SELECT * FROM {table} WHERE tenant=?", (tenant,)).fetchall()
                expected = db.execute(f"SELECT * FROM old.{table} WHERE tenant=?",
                                      (tenant,)).fetchall()
                assert actual == expected
            assert db.execute("SELECT value FROM meta WHERE key=?",
                              ("local_coverage_" + tenant,)).fetchone() == db.execute(
                                  "SELECT value FROM old.meta WHERE key=?",
                                  ("local_coverage_" + tenant,)).fetchone()
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("change", ["source", "sidecar", "raw", "new-raw", "profile", "manifest"])
def test_historical_input_change_never_replaces_existing_data(
    tmp_path, history, make_db, monkeypatch, change,  # noqa: F811
):
    from importer import historical_local

    monkeypatch.setattr(historical_local, "SOURCE_SHA256", digest(history))
    folder = tmp_path / "local"
    green_bay(folder / "greenbaywi")
    (folder / "madison").mkdir()
    raw = folder / "madison/events.json"
    raw.write_text("[]")
    historical_local.seal(folder, history)
    if change == "source":
        (folder / "historical.sqlite").write_bytes(b"changed")
    elif change == "sidecar":
        (folder / "historical.sqlite-wal").write_bytes(b"uncheckpointed")
    elif change == "raw":
        raw.write_text('[{"EventId": 99}]')
    elif change == "new-raw":
        (folder / "madison/event_99.json").write_text("{}")
    elif change == "profile":
        (folder / "profiles.json").write_text('{"madison": {"1": {"name": "Changed"}}}')
    else:
        manifest = folder / "historical-councils.json"
        doc = json.loads(manifest.read_text())
        doc["tenants"].remove("madison")
        manifest.write_text(json.dumps(doc))
    path = tmp_path / "existing.sqlite"
    with closing(make_db(path)) as db, db:
        db.execute("INSERT INTO meta VALUES ('local_original', 'keep')")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="historical|Historical|changed|review"):
        import_local.run(folder, path)
    assert path.read_bytes() == before


def test_failure_importing_green_bay_rolls_back_historical_replacement(
    tmp_path, history, make_db, monkeypatch,  # noqa: F811
):
    from importer import historical_local

    monkeypatch.setattr(historical_local, "SOURCE_SHA256", digest(history))
    folder = tmp_path / "local"
    green_bay(folder / "greenbaywi")
    historical_local.seal(folder, history)
    (folder / "greenbaywi/coverage.json").unlink()
    path = tmp_path / "existing.sqlite"
    with closing(make_db(path)) as db, db:
        db.execute("INSERT INTO meta VALUES ('local_original', 'keep')")
    with pytest.raises(ValueError, match="coverage"):
        import_local.run(folder, path)
    with closing(sqlite3.connect(path)) as db:
        original = db.execute("SELECT value FROM meta WHERE key='local_original'").fetchone()
        assert original == ("keep",)
        assert db.execute("SELECT count(*) FROM local_events").fetchone() == (0,)


def test_unreviewed_historical_source_cannot_be_sealed(tmp_path, history):  # noqa: F811
    from importer import historical_local

    folder = tmp_path / "local"
    folder.mkdir()
    with pytest.raises(ValueError, match="historical|Historical|review"):
        historical_local.seal(folder, history)
    assert not (folder / "historical-councils.json").exists()


@pytest.mark.parametrize("change", ["valid", "missing-date", "unknown-tenant"])
def test_historical_import_preserves_and_validates_current_green_bay_profile_evidence(
    tmp_path, history, make_db, monkeypatch, change,  # noqa: F811
):
    from importer import historical_local

    monkeypatch.setattr(historical_local, "SOURCE_SHA256", digest(history))
    folder = tmp_path / "local"
    green_bay(folder / "greenbaywi")
    historical_local.seal(folder, history)
    status = {"state": "refreshed", "last_success_at": "2026-12-22T18:00:00+00:00"}
    refresh = {"greenbaywi": status}
    if change == "missing-date":
        status.pop("last_success_at")
    elif change == "unknown-tenant":
        refresh["unknown-council"] = status
    (folder / "profiles.json").write_text(json.dumps({"_refresh": refresh}))
    path = tmp_path / "rebuilt.sqlite"
    with closing(make_db(path)):
        pass
    if change != "valid":
        with pytest.raises(ValueError, match="profile|Profile|date"):
            import_local.run(folder, path)
    else:
        import_local.run(folder, path)
        with closing(sqlite3.connect(path)) as db:
            row = db.execute("SELECT value FROM meta WHERE key='local_profiles_greenbaywi'")
            row = row.fetchone()
            assert row is not None and json.loads(row[0]) == status
