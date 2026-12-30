"""The independent watchdog must replace stale success with an actionable failure."""
import gzip
import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from test_nightly import seeded as seeded

from nightly import health
from nightly.runner import LATEST
from nightly.storage import StorageError


@pytest.mark.parametrize("content", [None, "{broken", "[]", '{"source_checks": []}'])
def test_unreadable_or_malformed_manifest_replaces_previous_healthy_report(
    tmp_path, monkeypatch, content,
):
    manifest = tmp_path / "latest.json"
    if content is not None:
        manifest.write_text(content)
    output = tmp_path / "health.json"
    output.write_text('{"healthy": true, "checked_at": "2020-01-01T00:00:00+00:00"}')
    monkeypatch.setattr(sys, "argv", ["health", "--manifest", str(manifest),
                                      "--output", str(output)])
    assert health.main() == 1
    report = json.loads(output.read_text())
    assert report["healthy"] is False
    assert report["checked_at"] != "2020-01-01T00:00:00+00:00"
    assert report["issues"]
    assert manifest.name not in json.dumps(report)


def test_database_failure_still_writes_watchdog_report(tmp_path, monkeypatch):
    manifest = tmp_path / "latest.json"
    manifest.write_text("{}")
    output = tmp_path / "reports/health.json"
    monkeypatch.setattr(sys, "argv", ["health", "--manifest", str(manifest),
                                      "--database", str(tmp_path / "absent.sqlite"),
                                      "--output", str(output)])
    assert health.main() == 1
    report = json.loads(output.read_text())
    assert not report["healthy"]
    assert any("database" in issue for issue in report["issues"])
    assert not (tmp_path / "absent.sqlite").exists()


@pytest.mark.parametrize("failure", [StorageError, KeyError])
def test_cloud_read_failure_writes_sanitized_watchdog_report(
    tmp_path, monkeypatch, capsys, failure,
):
    def unavailable(_bucket):
        raise failure("credentials-secret must not appear in diagnostics")

    monkeypatch.setattr(health, "GCS", unavailable)
    output = tmp_path / "health.json"
    monkeypatch.setattr(sys, "argv", ["health", "--output", str(output)])
    assert health.main() == 1
    report = json.loads(output.read_text())
    assert not report["healthy"]
    assert any("authentication" in issue for issue in report["issues"])
    captured = capsys.readouterr()
    assert "credentials-secret" not in output.read_text() + captured.out + captured.err


@pytest.mark.parametrize("error", [
    subprocess.TimeoutExpired(["gcloud", "auth"], 60, output="credentials-secret"),
    subprocess.CalledProcessError(1, ["gcloud", "auth"], stderr="credentials-secret"),
])
def test_cloud_authentication_is_bounded_and_sanitized(monkeypatch, error):
    from nightly import storage

    def unavailable(*args, **kwargs):
        assert 0 < kwargs.get("timeout", 0) <= 60
        raise error

    monkeypatch.setattr(storage.shutil, "which", lambda name: "/tools/" + name)
    monkeypatch.setattr(storage.subprocess, "run", unavailable)
    with pytest.raises(StorageError, match="authentication") as caught:
        storage.GCS("fixture-bucket")
    assert "credentials-secret" not in str(caught.value)


@pytest.fixture
def fresh_manifest(tmp_path, seeded):
    now = datetime(2026, 12, 23, tzinfo=UTC)
    doc = seeded.read_json(LATEST)[0]
    snapshot = tmp_path / "snapshot.sqlite.gz"
    snapshot.write_bytes(gzip.compress((tmp_path / "seed/data/wi.sqlite").read_bytes()))
    doc.update(run_id="123", completed_at=now.isoformat(),
               snapshot=seeded.upload("snapshots/wi-20261223-123.sqlite.gz", snapshot),
               source_checks=dict.fromkeys(("wi", "people", "cfis", "subjects", "contacts",
                                             "local", "federal", "wec", "wec-results"),
                                           now.isoformat()))
    return doc


def test_complete_fresh_manifest_is_healthy(fresh_manifest):
    assert health.assess(fresh_manifest, now=datetime(2026, 12, 23, tzinfo=UTC))["healthy"]


@pytest.mark.parametrize("hours,healthy", [(25, True), (30, True), (30+1/3600, False),
                                         (31, False), (49, False), (-1, False)])
def test_daily_run_deadline_allows_six_hours_grace(fresh_manifest, hours, healthy):
    now = datetime(2026, 12, 23, tzinfo=UTC)
    completed = now - timedelta(hours=hours)
    fresh_manifest["completed_at"] = completed.isoformat()
    report = health.assess(fresh_manifest, now=now)
    assert report["healthy"] is healthy
    assert report["run_deadline"] == (completed+timedelta(hours=30)).isoformat()
    assert report["run_age_hours"] == pytest.approx(hours)
    assert report["max_run_age_hours"] == 30


def test_source_freshness_remains_independent_of_run_deadline(fresh_manifest):
    now = datetime(2026, 12, 23, tzinfo=UTC)
    fresh_manifest["source_checks"]["wi"] = (now-timedelta(hours=40)).isoformat()
    assert health.assess(fresh_manifest, now=now)["healthy"]
    fresh_manifest["source_checks"]["wi"] = (now-timedelta(hours=49)).isoformat()
    assert not health.assess(fresh_manifest, now=now)["healthy"]


def test_extreme_future_completion_still_produces_a_failure_report(fresh_manifest):
    fresh_manifest["completed_at"] = "9999-12-31T23:59:59+00:00"
    report = health.assess(fresh_manifest, now=datetime(2026, 12, 23, tzinfo=UTC))
    assert not report["healthy"]
    assert report["run_deadline"] is None


def test_cli_reports_first_missed_daily_run(tmp_path, monkeypatch, fresh_manifest):
    now = datetime.now(UTC)
    fresh_manifest["completed_at"] = (now-timedelta(hours=31)).isoformat()
    fresh_manifest["source_checks"] = dict.fromkeys(
        fresh_manifest["source_checks"], now.isoformat())
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(fresh_manifest))
    output = tmp_path / "health.json"
    monkeypatch.setattr(sys, "argv", ["health", "--manifest", str(manifest),
                                      "--output", str(output)])
    assert health.main() == 1
    report = json.loads(output.read_text())
    assert not report["healthy"] and report["run_age_hours"] >= 31
    assert report["max_run_age_hours"] == 30 and report["max_source_age_hours"] == 48


@pytest.mark.parametrize(("field", "value"), [
    ("object", "snapshots/missing"), ("object", 123),
    ("generation", "invalid"), ("generation", 123),
    ("sha256", "invalid"), ("sha256", None),
    ("bytes", 0), ("bytes", 1024**3 + 1), ("bytes", True), ("bytes", "123"),
])
def test_invalid_snapshot_cannot_report_healthy(fresh_manifest, field, value):
    fresh_manifest["snapshot"][field] = value
    report = health.assess(fresh_manifest, now=datetime(2026, 12, 23, tzinfo=UTC))
    assert not report["healthy"]
    assert any("snapshot" in issue or "manifest" in issue for issue in report["issues"])


@pytest.mark.parametrize("run_id", ["invalid", 123, True])
def test_invalid_snapshot_run_cannot_report_healthy(fresh_manifest, run_id):
    fresh_manifest["run_id"] = run_id
    assert not health.assess(fresh_manifest, now=datetime(2026, 12, 23, tzinfo=UTC))["healthy"]


def test_report_write_failure_preserves_previous_report_and_cleans_temporary_file(
    tmp_path, monkeypatch,
):
    manifest = tmp_path / "latest.json"
    manifest.write_text("{}")
    output = tmp_path / "health.json"
    output.write_text('{"healthy": false, "checked_at": "previous"}')
    before = output.read_bytes()

    def unavailable(*args):
        raise OSError("output storage unavailable")

    monkeypatch.setattr(type(output), "replace", unavailable)
    monkeypatch.setattr(sys, "argv", ["health", "--manifest", str(manifest),
                                      "--output", str(output)])
    with pytest.raises(OSError, match="output storage"):
        health.main()
    assert output.read_bytes() == before
    assert not list(tmp_path.glob(".health-*.json"))


def test_fresh_timestamps_cannot_make_an_unrecoverable_manifest_healthy():
    now = datetime(2026, 12, 23, tzinfo=UTC)
    stamp = now.isoformat()
    doc = {"completed_at": stamp, "source_checks": dict.fromkeys(
        ("wi", "people", "cfis", "subjects", "contacts", "local", "federal", "wec",
         "wec-results"), stamp)}
    report = health.assess(doc, now=now)
    assert not report["healthy"]
    assert any("manifest" in issue or "baseline" in issue for issue in report["issues"])


def test_observed_coverage_preserves_pending_meetings_and_original_check_date(tmp_path):
    database = tmp_path / "accepted.sqlite"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE local_events (tenant TEXT, date TEXT);
            CREATE TABLE vote_events (date TEXT);
            CREATE TABLE contributions (date TEXT);
            CREATE TABLE meta (key TEXT, value TEXT);
            INSERT INTO local_events VALUES ('madison','2026-09-01');
        """)
        db.execute("INSERT INTO meta VALUES (?, ?)", ("local_coverage_madison", json.dumps({
            "checked_at": "2026-09-15T12:00:00+00:00", "listed_meetings": 100,
            "pending_meetings": 9, "since": "2025-01-01", "start_date": None,
        })))
    council = health.coverage(database)["councils"][0]
    assert council["pending_meetings"] == 9
    assert council["checked_at"] == "2026-09-15T12:00:00+00:00"
    assert council["meetings"] == 1
    assert council["last_date"] == "2026-09-01"


def test_finance_merge_preserves_the_original_source_check_time(tmp_path, seeded, monkeypatch):
    from test_nightly import complete, complete_month, month_runner, prepare_finance, runner

    from nightly.finance import months_for

    prep = prepare_finance(tmp_path, seeded)
    plan = prep.finance_plan()
    assert plan["source_checks"]["cfis"] == "2025-03-31T23:59:00+00:00"
    for month in months_for(plan):
        part = month_runner(tmp_path, seeded, month)
        part.restore("finance-month")
        complete_month(part)

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2025, 4, 2, tzinfo=UTC)

    monkeypatch.setattr("nightly.runner.datetime", Later)
    merged = runner(tmp_path, seeded, "finance-committees")
    merged.restore("finance-committees")
    complete(merged, "finance-committees")
    result = merged.load(merged.run_prefix + "finance-committees.json")
    assert result["source_checks"]["cfis"] == "2025-03-31T23:59:00+00:00"
