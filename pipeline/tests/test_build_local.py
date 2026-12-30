"""Offline assembly must never turn partial source receipts into a nightly."""

import json
import shutil
import sqlite3
import subprocess
from contextlib import closing

import pytest
from test_checks import db_path as checked_database  # noqa: F401
from test_civicclerk import archive
from test_collect_available import CURRENT, PREFIX, saved_run  # noqa: F401
from test_import_local import event_file, item, vote, write_tenant
from test_nightly import seeded  # noqa: F401

import build_local
import collect_available
import resume_legistar
from importer import import_local
from importer.checks import check_local, run_checks
from importer.local_registry import TENANTS
from nightly.runner import LOCK
from nightly.storage import StorageError, digest

HISTORICAL = {"milwaukee", "westalliswi", "madison", "cityofappleton", "waukesha"}
CHECKED = "2026-09-15T07:00:00+00:00"


@pytest.fixture
def history(tmp_path, make_db, monkeypatch):
    path = tmp_path / "previous.sqlite"
    data = tmp_path / "old"
    with closing(make_db(path)) as db, db:
        db.execute("INSERT INTO meta VALUES ('unrelated', 'old')")
        db.execute("INSERT INTO meta VALUES ('local_profiles_milwaukee', 'retained')")
        for spec in TENANTS:
            tenant = spec["tenant"]
            if tenant not in HISTORICAL:
                green_bay(data / tenant, {9710: "2026-07-07", 9722: "2026-07-21"})
                import_local.import_tenant(db, spec, data)
                continue
            meeting = event_file(1, "2026-09-01", [item(42)], {"42": [vote(7, "A Example", "No")]})
            write_tenant(data, tenant, [], [meeting])
            (data / tenant / "coverage.json").write_text(json.dumps({
                "since": spec["since"], "checked_at": CHECKED,
                "listed_meetings": 3, "pending_meetings": 2,
            }))
            import_local.import_tenant(db, spec, data)
            db.execute("INSERT INTO local_upcoming VALUES (?, 2, '2026-09-20', NULL, NULL, 'old')",
                       (tenant,))
    monkeypatch.setattr(build_local, "HISTORY_SHA256", digest(path))
    return path


def green_bay(folder, dates=None):
    folder.mkdir(parents=True)
    spec = next(s for s in TENANTS if s["tenant"] == "greenbaywi")
    curated = json.loads(import_local.SEATS_PATH.read_text(encoding="utf-8"))["greenbaywi"]
    stamp = CHECKED if dates else "2026-12-22T18:00:00+00:00"
    dates = dates or {11: "2026-12-01"}
    (folder / "roster.json").write_text(json.dumps({
        "checked_at": stamp, "source_url": spec["roster_url"],
        "members": [dict(name=m["name"], seat=m["seat"]) for m in curated.values()],
    }))
    (folder / "coverage.json").write_text(json.dumps({
        "checked_at": stamp, "since": spec["since"], "start_date": spec["start_date"],
        "listed_meetings": len(dates), "pending_meetings": 0,
    }))
    for event_id, day in dates.items():
        meeting = archive(event_id)
        meeting["event"]["eventDate"] = f"{day}T18:00:00Z"
        text = json.dumps(meeting).replace("Patrick Example", curated["1"]["name"])
        text = text.replace("Pat Example", curated["1"]["name"]).replace(
            "Lee Another", curated["2"]["name"])
        (folder / f"event_{event_id}.json").write_text(text)


@pytest.fixture
def collected(saved_run, monkeypatch):  # noqa: F811
    def run(args, timeout, *, cwd, **kwargs):
        if args[3] == "scraper.fetch_local_votes":
            green_bay(cwd / "_data/local/greenbaywi")
        if args[3] == "scraper.fetch_court_dockets":
            (cwd / "_data/federal/final").touch()
        if args[3] == "importer.import_openstates":
            (cwd.parent / "data/wi.sqlite").touch()

    monkeypatch.setattr(collect_available, "run_local_command", run)
    resume_legistar.resume(saved_run, "123", CURRENT, available_only=True)
    monkeypatch.setattr(collect_available.policies, "refresh", lambda *_: pytest.fail("network"))
    return saved_run


def fingerprint(store):
    return {str(p): digest(p) for p in store.root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("success", [False, True])
def test_local_build_keeps_source_dates_and_never_publishes(
        tmp_path, collected, history, checked_database, monkeypatch, success):  # noqa: F811
    before = fingerprint(collected)
    calls = []
    output = tmp_path / "out"
    output.mkdir()

    def run(args, timeout, *, cwd, env, **kwargs):
        name = args[3]
        calls.append(name)
        assert name.startswith("importer.") and name != "importer.import_local"
        assert json.loads((cwd / "scraper/source_policies.json").read_text()) == {"sources": {}}
        assert "GITHUB_TOKEN" not in env
        assert (cwd / "_data/federal/final").exists()
        db_path = cwd.parent / "data/wi.sqlite"
        if name == "importer.import_openstates":
            shutil.copyfile(checked_database, db_path)
            if success:
                with closing(sqlite3.connect(db_path)) as db, db:
                    db.executemany(
                        "INSERT INTO bills (id, session_id, identifier, source)"
                        " VALUES (?, '2025', ?, 'openstates')",
                        [(f"2025-ab{i}", f"AB {i}") for i in range(2, 101)])
        if name == "importer.checks":
            floor = db_path.parent / ".bill_counts.json"
            assert json.loads(floor.read_text()) == {"2025": 100}
            failures = run_checks(db_path, floor)
            if failures:
                assert len(failures) == 1 and "bill count fell 100 -> 1" in failures[0]
                raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(build_local, "run_local_command", run)
    if success:
        build_local.build(collected, "123", CURRENT, history, output)
        with closing(sqlite3.connect(output / "wi-local.sqlite")) as db:
            assert not check_local(db)
            meta = dict(db.execute("SELECT * FROM meta"))
            assert "unrelated" not in meta and meta["local_votes_through"] == "2026-12-01"
            assert meta["local_profiles_milwaukee"] == "retained"
            assert not db.execute("SELECT * FROM local_upcoming").fetchall()
            counts = dict(db.execute("SELECT tenant,COUNT(*) FROM local_votes GROUP BY tenant"))
            assert counts == {**dict.fromkeys(HISTORICAL, 1), "greenbaywi": 12}
            for tenant in HISTORICAL:
                coverage = json.loads(meta["local_coverage_" + tenant])
                assert coverage["checked_at"] == CHECKED and coverage["pending_meetings"] == 2
            assert json.loads(meta["local_build"])["historical_councils"] == sorted(HISTORICAL)
        report = json.loads((output / "validation.json").read_text())
        assert report["database_sha256"] == digest(output / "wi-local.sqlite")
        assert report["councils"]["greenbaywi"]["checked_at"].startswith("2026-12-22")
        assert report["recovery"]["greenbaywi"]["events"] == [9710, 9722]
    else:
        with pytest.raises(subprocess.CalledProcessError):
            build_local.build(collected, "123", CURRENT, history, output)
        assert not list(output.glob("*.sqlite")) and not (output / "validation.json").exists()
    assert calls[0] == "importer.import_openstates"
    assert calls[-4:] == ["importer.enrich_lrb", "importer.enrich_companions",
                          "importer.import_amendments", "importer.checks"]
    assert fingerprint(collected) == before
    assert digest(history) == build_local.HISTORY_SHA256


def test_rejects_incomplete_or_untrusted_inputs(tmp_path, collected, history):
    output = tmp_path / "out"
    output.mkdir()
    with pytest.raises(ValueError, match="revision"):
        build_local.build(collected, "123", "f" * 40, history, output)
    collected.path(LOCK).write_text("{}")
    with pytest.raises(RuntimeError, match="lock"):
        build_local.build(collected, "123", CURRENT, history, output)
    collected.path(LOCK).unlink()
    wrong_file = collected.path(PREFIX + "scraper.fetch_wec.json")
    with pytest.raises(StorageError, match="digest"):
        build_local.build(collected, "123", CURRENT, wrong_file, output)
    receipt = PREFIX + "scraper.fetch_court_dockets.json"
    ref = collected.read_json(receipt)[0]["output"]
    collected.source(ref).write_bytes(b"corrupt")
    with pytest.raises(StorageError, match="digest"):
        build_local.build(collected, "123", CURRENT, history, output)
    collected.path(receipt).unlink()
    with pytest.raises(ValueError, match="scraper.fetch_court_dockets"):
        build_local.build(collected, "123", CURRENT, history, output)
    assert not list(output.glob("*.sqlite"))


def test_reconciled_import_uses_inputs_without_a_post_import_database_repair(
    tmp_path, history, checked_database, monkeypatch,  # noqa: F811
):
    from importer.history import inventory, write_inventory
    from importer.retained_local import export_meetings

    root = tmp_path / "rebuild/pipeline"
    (root / "_data/sessions/2025").mkdir(parents=True)
    council = root / "_data/local/greenbaywi"
    green_bay(council)
    (council / "retained-meetings.json").write_text(json.dumps(
        export_meetings(history, "greenbaywi", [9710, 9722], digest(history))))
    listing = [json.loads((council / "event_11.json").read_text())["event"]]
    listing.extend(json.loads((history.parent / f"old/greenbaywi/event_{event}.json").read_text())
                   ["event"] for event in (9710, 9722))
    (council / "events.json").write_text(json.dumps(listing))
    baseline = tmp_path / "baseline.json.gz"
    write_inventory(inventory(checked_database), baseline)
    output = tmp_path / "out"
    output.mkdir()

    def run(args, timeout, *, cwd, **kwargs):
        candidate = cwd.parent / "data/wi.sqlite"
        if args[3] == "importer.import_openstates":
            shutil.copyfile(checked_database, candidate)
        elif args[3] == "importer.checks":
            assert not run_checks(candidate, candidate.parent / ".bill_counts.json")

    monkeypatch.setattr(build_local, "run_local_command", run)
    result, provenance = build_local.import_database(
        root, {"bill_counts": {"2025": 1}, "finance_as_of": "2026-12-22"},
        {"local_only": True, "post_import_repair": False}, history, output, baseline=baseline)
    with closing(sqlite3.connect(result)) as db:
        assert db.execute("SELECT event_id FROM local_events WHERE tenant='greenbaywi'"
                          " ORDER BY event_id").fetchall() == [(11,), (9710,), (9722,)]
    assert provenance["post_import_repair"] is False and "recovery" not in provenance
    assert json.loads((output / "history-verification.json").read_text())["changes"] == {}
