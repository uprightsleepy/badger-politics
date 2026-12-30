"""A clock cannot authorize lock takeover or choose incompatible checkpoints."""
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from test_nightly import REV, Store, runner
from test_nightly import seeded as seeded

from nightly.runner import LOCK
from nightly.storage import Conflict


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "unknown"])
def test_recovery_requires_terminal_exact_attempt(tmp_path, status):
    from nightly.coordinator import recover_lock
    r = runner(tmp_path, Store())
    lock = {"execution": "789-1", "repository": "owner/repo", "revision": REV,
            "acquired_at": "2000-01-01T00:00:00+00:00"}
    r.store.put_json(LOCK, lock, r.scratch)
    proof = {"id": 789, "run_attempt": 1, "status": status, "head_sha": REV,
             "repository": {"full_name": "owner/repo"},
             "path": ".github/workflows/nightly-parser.yml"}
    with pytest.raises(Conflict):
        recover_lock(r, "owner/repo", lambda *a: proof)
    assert r.store.read_json(LOCK)[0] == lock


def test_terminal_owner_recovery_is_audited_and_fences_old_writer(tmp_path):
    from nightly.coordinator import recover_lock
    r = runner(tmp_path, Store())
    old = {"execution": "789-1", "repository": "owner/repo", "revision": REV}
    r.store.put_json(LOCK, old, r.scratch)
    proof = {"id": 789, "run_attempt": 1, "status": "completed", "head_sha": REV,
             "repository": {"full_name": "owner/repo"},
             "path": ".github/workflows/nightly-parser.yml"}
    recover_lock(r, "owner/repo", lambda *a: proof)
    assert r.store.read_json(LOCK)[0]["execution"] == r.execution
    assert any("recovery-" in name for name in r.store.objects)
    r.execution = "789-1"
    with pytest.raises(Conflict):
        r.check_lock()


def test_health_detects_no_run_and_stale_sources_without_new_events():
    from nightly.health import assess
    now = datetime(2026, 12, 23, tzinfo=UTC)
    report = assess({}, now=now)
    assert report["healthy"] is False and "no successful run" in report["issues"]
    report = assess({"completed_at": "2026-12-22T23:00:00+00:00",
                     "source_checks": {"councils": "2026-09-15T00:00:00+00:00"}}, now=now)
    assert not report["healthy"]
    assert any("councils" in issue for issue in report["issues"])


def test_one_policy_first_schedule_and_saved_collector_progress():
    folder = Path(__file__).resolve().parents[2] / ".github/workflows"
    nightly = yaml.load((folder / "nightly-parser.yml").read_text(), Loader=yaml.BaseLoader)
    stage = yaml.load((folder / "parser-stage.yml").read_text(), Loader=yaml.BaseLoader)
    assert nightly["on"]["schedule"] == [{"cron": "17 1 * * *"}]
    assert nightly["jobs"]["legislature"]["needs"] == "policies"
    assert "NIGHTLY_PARSER_ENABLED" in nightly["jobs"]["validate"]["if"]
    steps = stage["jobs"]["stage"]["steps"]
    save = next(s for s in steps if "nightly save-progress" in s.get("run", ""))
    assert "always()" in save["if"]


@pytest.mark.parametrize("cycle,as_of", [("2025", "2025-09-01"), ("2026", "2028-01-01"),
                                        ("2028", "2027-01-01")])
def test_unreviewed_or_stale_cycle_fails_before_collection(cycle, as_of):
    from nightly.stages import validate_cycle
    with pytest.raises(ValueError, match="cycle"):
        validate_cycle(cycle, as_of)


def test_compatible_plan_selection_preserves_frozen_collection_date(tmp_path, seeded):
    from nightly.coordinator import choose_run
    r = runner(tmp_path, seeded)
    r.acquire()
    r.restore("legislature")
    now = datetime(2025, 4, 1, tzinfo=UTC)
    assert choose_run(seeded, REV, "456", now=now) == "123"
    assert choose_run(seeded, "b" * 40, "456", now=now) == "456"
    with pytest.raises(Conflict):
        choose_run(seeded, "b" * 40, "456", requested="123", now=now)
