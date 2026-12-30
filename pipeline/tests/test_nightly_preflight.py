"""Known baseline or cycle blockers must stop before contacting source hosts."""
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from test_nightly import REV, runner
from test_nightly import seeded as seeded

from nightly import local
from nightly.coordinator import choose_run
from nightly.local_store import LocalStore, import_seed
from nightly.runner import LATEST, LOCK
from scraper.source_access import SourceAccessError


def test_local_history_failure_preserves_its_report_and_accepted_state(
    tmp_path, seeded, monkeypatch,
):
    from test_nightly import complete, complete_month, month_runner, simulate_stage

    from nightly.finance import months_for
    from nightly.stages import STAGES

    store = LocalStore(tmp_path / "store")
    manifest = tmp_path / "scratch/upload.json"
    import_seed(store, manifest)
    saved = None
    for stage in STAGES[:-1]:
        if stage == "finance-committees":
            for month in months_for(saved.finance_plan()):
                monthly = month_runner(tmp_path, store, month)
                monthly.restore("finance-month")
                complete_month(monthly)
        saved = runner(tmp_path, store, stage)
        saved.acquire()
        saved.restore(stage)
        complete(saved, stage)
    saved.release()
    before = store.read_json(LATEST)

    def remove_historical_record(runner, stage, *args, **kwargs):
        assert stage == "enrich"
        simulate_stage(runner, stage)
        with closing(sqlite3.connect(runner.root.parent / "data/wi.sqlite")) as db, db:
            db.execute("DELETE FROM bills WHERE id='b0'")

    monkeypatch.setattr(local.SourceAccess, "verify_robots", lambda *args: None)
    monkeypatch.setattr(local, "prepare_stage", lambda *args: None)
    monkeypatch.setattr(local, "run_stage", remove_historical_record)
    with pytest.raises(ValueError, match="Historical records disappeared"):
        local.execute(store, manifest, "123", REV, resume=True)
    reports = list((store.root / "logs").glob("*/enrich-history-report.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text())
    assert report["changes"]["bills"]["missing_ids"] == ['["b0"]']
    assert report["approved_correction"] is False
    assert store.read_json(LATEST) == before
    assert not store.path(LOCK).exists()
    assert not store.path("parser-state/checkpoints/runs/123/enrich.json").exists()


@pytest.mark.parametrize("blocker", ["history", "cycle"])
def test_local_preflight_stops_before_source_requests(tmp_path, seeded, monkeypatch, blocker):
    store = LocalStore(tmp_path / "store")
    manifest = tmp_path / "scratch/upload.json"
    import_seed(store, manifest)
    if blocker == "history":
        current, generation = store.read_json(LATEST)
        current.pop("history")
        store.put_json(LATEST, current, tmp_path, generation)
    else:
        monkeypatch.setenv("CYCLE", "2028")
    before = store.read_json(LATEST)

    def unexpected_request(*args, **kwargs):
        pytest.fail("A known preflight blocker must stop before source policy requests")

    monkeypatch.setattr(local.policies, "refresh", unexpected_request)
    with pytest.raises(ValueError, match=blocker):
        local.execute(store, manifest, "123", REV)
    assert store.read_json(LATEST) == before
    assert not store.path(LOCK).exists()


def test_resume_preflight_uses_the_original_frozen_date(tmp_path, seeded, monkeypatch):
    store = LocalStore(tmp_path / "store")
    manifest = tmp_path / "scratch/upload.json"
    import_seed(store, manifest)
    first = runner(tmp_path, store)
    first.acquire()
    first.restore("legislature")
    first.release()

    class NextCycle(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, 1, tzinfo=UTC)

    monkeypatch.setattr(local, "datetime", NextCycle, raising=False)
    monkeypatch.setenv("CYCLE", "2026")
    def stopped(*args, **kwargs):
        raise SourceAccessError("Policy refresh failed")

    monkeypatch.setattr(local.policies, "refresh", stopped)
    with pytest.raises(SourceAccessError, match="Policy refresh failed"):
        local.execute(store, manifest, "123", REV, resume=True)
    assert not store.path(LOCK).exists()


@pytest.mark.parametrize("filename,job", [("nightly-parser.yml", "policies"),
                                         ("parser-stage.yml", "stage")])
def test_workflow_guard_rejects_a_different_cycle_configuration(filename, job):
    from check_workflows import validate

    path = Path(__file__).resolve().parents[2] / ".github/workflows" / filename
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    workflow["jobs"][job]["env"]["CYCLE"] = "2028"
    assert any("cycle" in issue.lower() for issue in validate(workflow, filename))


def test_coordinator_rejects_invalid_cycle_before_resuming(tmp_path, seeded, monkeypatch):
    first = runner(tmp_path, seeded)
    first.acquire()
    first.restore("legislature")
    monkeypatch.setenv("CYCLE", "2028")
    with pytest.raises(ValueError, match="cycle"):
        choose_run(seeded, REV, "456", now=datetime(2025, 4, 1, tzinfo=UTC))
