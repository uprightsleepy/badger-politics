"""Offline regressions for collector integration and adoption crash boundaries."""
import hashlib
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
import yaml
from test_nightly import REV, Store, runner
from test_nightly import seeded as seeded

from nightly.runner import LATEST
from nightly.storage import Conflict, StorageError


def test_workflow_rejects_collector_diagnostics_without_unit_identity():
    from check_workflows import validate

    path = Path(__file__).resolve().parents[2] / ".github/workflows/parser-stage.yml"
    workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert validate(workflow, path.name) == []
    step = next(step for job in workflow["jobs"].values() for step in job["steps"]
                if "nightly logs" in step.get("run", ""))
    step["run"] = step["run"].replace(' --unit "$COLLECTOR_UNIT"', "")
    assert validate(workflow, path.name)


def test_cli_preserves_each_collector_units_private_diagnostics(tmp_path, monkeypatch):
    from nightly import __main__ as cli

    root = tmp_path / "pipeline"
    root.mkdir()
    store = Store()
    r = runner(tmp_path, store)
    r.acquire()
    monkeypatch.setattr(cli, "__file__", str(root / "nightly/__main__.py"))
    monkeypatch.setattr(cli, "GCS", lambda bucket: store)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    log = tmp_path / ".private/nightly/community.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    for unit in (0, 1):
        log.write_text(f"Private diagnostics for unit {unit}")
        monkeypatch.setattr(sys, "argv", ["nightly", "logs", "--stage", "community",
                                          "--unit", str(unit), "--run-id", "123",
                                          "--revision", REV])
        assert cli.main() == 0
    saved = [data.decode() for name, (data, _) in store.objects.items()
             if name.endswith(".log")]
    assert sorted(saved) == [f"Private diagnostics for unit {unit}" for unit in (0, 1)]


def adoption(tmp_path, store):
    doc, generation = store.read_json(LATEST)
    doc.pop("history")
    store.put_json(LATEST, doc, tmp_path, generation)
    r = runner(tmp_path, store)
    r.acquire()
    database = tmp_path / "seed/data/wi.sqlite"
    return r, database, store.read_json(LATEST)[1]


def test_adoption_rejects_unreviewed_wal_content(tmp_path, seeded):
    r, database, generation = adoption(tmp_path, seeded)
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        sha = hashlib.sha256(database.read_bytes()).hexdigest()
        writer.execute("DELETE FROM bills WHERE id='b1'")
        writer.execute("INSERT INTO bills (id,session_id,identifier)"
                       " VALUES ('unreviewed','2025','NEW')")
        writer.commit()
        assert hashlib.sha256(database.read_bytes()).hexdigest() == sha
        with pytest.raises(ValueError, match="self-contained|changed"):
            r.adopt_history(database, sha, generation, "Reviewed main file")
    assert "history" not in seeded.read_json(LATEST)[0]


def test_adoption_rejects_database_changed_during_inventory(tmp_path, seeded, monkeypatch):
    from nightly import runner as protocol

    r, database, generation = adoption(tmp_path, seeded)
    sha = hashlib.sha256(database.read_bytes()).hexdigest()
    original = protocol.inventory

    def mutate_source(path):
        with closing(sqlite3.connect(database)) as writer, writer:
            writer.execute("DELETE FROM bills WHERE id='b1'")
            writer.execute("INSERT INTO bills (id,session_id,identifier)"
                           " VALUES ('unreviewed','2025','NEW')")
        return original(path)

    monkeypatch.setattr(protocol, "inventory", mutate_source)
    with pytest.raises(ValueError, match="changed"):
        r.adopt_history(database, sha, generation, "Reviewed main file")
    assert "history" not in seeded.read_json(LATEST)[0]


@pytest.mark.parametrize("failure", ["archive_hold", "manifest", "lost_response"])
def test_adoption_holds_reconcile_after_crash(tmp_path, seeded, monkeypatch, failure):
    r, database, generation = adoption(tmp_path, seeded)
    sha = hashlib.sha256(database.read_bytes()).hexdigest()
    original_put, original_hold = seeded.put_json, seeded.hold

    def fail_put(name, *args, **kwargs):
        if name == LATEST:
            if failure == "lost_response":
                original_put(name, *args, **kwargs)
            raise StorageError("interrupted manifest response")
        return original_put(name, *args, **kwargs)

    def fail_hold(ref, held):
        original_hold(ref, held)
        if "/baseline-" in ref["object"]:
            raise StorageError("interrupted hold response")

    monkeypatch.setattr(seeded, "hold" if failure == "archive_hold" else "put_json",
                        fail_hold if failure == "archive_hold" else fail_put)
    with pytest.raises(StorageError):
        r.adopt_history(database, sha, generation, "Reviewed main file")
    orphaned = set(seeded.holds)
    assert orphaned
    monkeypatch.setattr(seeded, "hold", original_hold)
    monkeypatch.setattr(seeded, "put_json", original_put)
    if failure == "lost_response":
        # A retry reconciles even if latest already accepted the adoption.
        r.adopt_history(database, sha, generation, "Reviewed main file")
    r.release()
    next_run = runner(tmp_path, seeded, run_id="124", execution="124-1")
    next_run.acquire()
    next_run.reconcile_holds()
    accepted = seeded.read_json(LATEST)[0].get("history", {}).get("object")
    assert seeded.holds == ({accepted} if accepted else set())


def test_local_resume_reuses_first_stage_units_without_complete_stage(
    tmp_path, seeded, monkeypatch,
):
    from nightly import local
    from nightly.local_store import LocalStore

    store = LocalStore(tmp_path / "store")
    manifest = tmp_path / "scratch/upload.json"
    called = []

    def execute(args, remaining, **kwargs):
        command = args[3:]
        called.append(command)
        if command[:2] == ["scraper.scrape", "events"] and called.count(command) == 1:
            raise subprocess.CalledProcessError(1, args)

    original = local.run_stage

    def stop_after_legislature(r, stage, *args, **kwargs):
        if stage != "legislature":
            raise RuntimeError("Reached next stage")
        return original(r, stage, *args, **kwargs)

    monkeypatch.setattr(local.SourceAccess, "verify_robots", lambda *args: None)
    monkeypatch.setattr(local, "prepare_stage", lambda *args: None)
    monkeypatch.setattr("nightly.__main__.run_local_command", execute)
    monkeypatch.setattr(local, "run_stage", stop_after_legislature)
    with pytest.raises(subprocess.CalledProcessError):
        local.execute(store, manifest, "123", REV)
    prefix = "parser-state/checkpoints/runs/123/"
    assert store.path(prefix + "units/legislature/0.json").exists()
    assert not store.path(prefix + "legislature.json").exists()
    with pytest.raises(FileNotFoundError):
        local.execute(store, manifest, "124", REV, resume=True)
    with pytest.raises(ValueError, match="revision"):
        local.execute(store, manifest, "123", "b" * 40, resume=True)
    with pytest.raises(RuntimeError, match="Reached next stage"):
        local.execute(store, manifest, "123", REV, resume=True)
    assert store.path(prefix + "legislature.json").exists()
    bills = [cmd for cmd in called if cmd[:2] == ["scraper.scrape", "bills"]]
    events = [cmd for cmd in called if cmd[:2] == ["scraper.scrape", "events"]]
    assert len(bills) == 1 and len(events) == 2
    assert bills[0][2:] == events[0][2:] == events[1][2:] == ["--as-of", "2025-03-31"]
    doc, generation = store.read_json(LATEST)
    doc["bill_counts"]["2025"] = 101
    store.put_json(LATEST, doc, tmp_path, generation)
    with pytest.raises(Conflict, match="newer successful"):
        local.execute(store, manifest, "123", REV, resume=True)
