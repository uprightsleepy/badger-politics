"""Only fresh, coherent checker evidence may resolve an incident."""
import copy
import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from test_nightly import seeded as seeded
from test_nightly_health import fresh_manifest as fresh_manifest

from nightly import alerts, health, watchdog

NOW = datetime(2026, 12, 23, tzinfo=UTC)


def consume(queue, report, *, code=None, started=NOW, now=NOW):
    return watchdog.consume(queue, "nightly", report,
                            exit_code=int(not report.get("healthy")) if code is None else code,
                            started=started, now=now)


def test_daily_deadline_and_separate_source_deadline(tmp_path, fresh_manifest):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    at = NOW + timedelta(hours=25)
    report = health.assess(fresh_manifest, now=at)
    assert consume(queue, report, started=at, now=at)["healthy"]
    at = NOW + timedelta(hours=31)
    report = health.assess(fresh_manifest, now=at)
    assert not consume(queue, report, started=at, now=at)["healthy"]
    assert queue.status()["active"]["nightly"] == ["missed_run"]
    at = NOW + timedelta(hours=49)
    consume(queue, health.assess(fresh_manifest, now=at), started=at, now=at)
    assert queue.status()["active"]["nightly"] == ["missed_run", "source_stale"]


@pytest.mark.parametrize("mutation,code", [
    ({"checked_at": "2020-01-01T00:00:00Z"}, 0),
    ({"checked_at": "2030-01-01T00:00:00Z"}, 0),
    ({"checked_at": "2026-12-23T00:00:00"}, 0),
    ({"checked_at": None}, 0),
    ({"healthy": "true"}, 0),
    ({"issues": ["private donor information"]}, 0),
    ({"issues": []}, 1),
    ({"max_run_age_hours": 48}, 0),
    ({"max_source_age_hours": 72}, 0),
    ({"run_age_hours": float("nan")}, 0),
    ({"run_deadline": "2020-01-01T00:00:00Z"}, 0),
    ({"sources": {}}, 0),
    ({"run_id": None}, 0),
    ({"source_retention": {"local": {}}}, 0),
    ({"version": True}, 0),
    ({"conditions": ["untrusted text"]}, 0),
    ({"conditions": []}, 1),
    ({"evidence_complete": False}, 0),
    ({"evidence_complete": "yes"}, 0),
    ({}, 2),
])
def test_invalid_or_inconsistent_report_preserves_known_failure(
    tmp_path, fresh_manifest, mutation, code,
):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"missed_run"}, NOW - timedelta(seconds=1))
    report = health.assess(fresh_manifest, now=NOW)
    report.update(mutation)
    result = consume(queue, report, code=code)
    assert not result["healthy"]
    assert queue.status()["active"]["nightly"] == ["checker_unavailable", "missed_run"]
    assert "private donor" not in json.dumps(result) + json.dumps(queue.status())


def test_healthy_report_cannot_lie_about_source_age(tmp_path, fresh_manifest):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    report = health.assess(fresh_manifest, now=NOW)
    report["sources"]["wi"]["last_success"] = "2020-01-01T00:00:00Z"
    assert not consume(queue, report)["healthy"]
    assert queue.status()["active"]["nightly"] == ["checker_unavailable"]


def test_historical_coverage_does_not_hide_new_missed_run(tmp_path, fresh_manifest):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    fresh_manifest["source_retention"] = {"local": {"reason": "private details"}}
    report = health.assess(fresh_manifest, now=NOW)
    consume(queue, report)
    at = NOW + timedelta(hours=31)
    consume(queue, health.assess(fresh_manifest, now=at), started=at, now=at)
    assert queue.status()["active"]["nightly"] == ["coverage_retained", "missed_run"]
    assert queue.status()["pending"] == 2


def test_valid_recovery_clears_checker_failure_and_old_result_cannot_override_it(
    tmp_path, fresh_manifest,
):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", None, NOW - timedelta(seconds=1))
    report = health.assess(fresh_manifest, now=NOW)
    assert consume(queue, report)["healthy"]
    older = NOW - timedelta(milliseconds=500)
    assert not consume(queue, copy.deepcopy(report), started=older)["healthy"]
    assert not queue.status()["active"]


def test_real_checker_only_reads_local_inputs(tmp_path, fresh_manifest):
    now = datetime.now(UTC)
    fresh_manifest["completed_at"] = now.isoformat()
    fresh_manifest["source_checks"] = dict.fromkeys(fresh_manifest["source_checks"],
                                                   now.isoformat())
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(fresh_manifest))
    before = manifest.read_bytes()
    queue = tmp_path / "alerts.sqlite"
    assert watchdog.check(manifest, queue, "nightly")["healthy"]
    assert manifest.read_bytes() == before
    manifest.unlink()
    assert not watchdog.check(manifest, queue, "nightly")["healthy"]
    assert not manifest.exists()


@pytest.mark.parametrize("failure", ["timeout", "no_output", "malformed", "oversized", "stale"])
def test_checker_failure_always_queues_without_raw_output(tmp_path, monkeypatch, failure):
    queue = tmp_path / "alerts.sqlite"

    def failed(command, **kwargs):
        assert kwargs["timeout"] == 60
        assert "--manifest" in command
        assert kwargs["stdout"] == subprocess.DEVNULL
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, 60, output="secret")
        output = command[command.index("--output") + 1]
        if failure != "no_output":
            from pathlib import Path

            Path(output).write_text("x" * (1024 * 1024 + 1) if failure == "oversized" else
                                    '{"healthy": true, "checked_at": "2020-01-01"}'
                                    if failure == "stale" else "private donor record")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(watchdog.subprocess, "run", failed)
    result = watchdog.check(tmp_path / "manifest.json", queue, "nightly")
    assert not result["healthy"]
    assert alerts.Queue(queue).status()["active"]["nightly"] == ["checker_unavailable"]
    assert "secret" not in json.dumps(result)
    assert "donor" not in json.dumps(result)


@pytest.mark.parametrize("age", [None, 121, -1])
def test_independent_observer_detects_missing_stale_or_future_heartbeat(tmp_path, age):
    source = tmp_path / "source.sqlite"
    if age is not None:
        alerts.Queue(source).observe("nightly", set(), NOW - timedelta(minutes=age))
    before = source.read_bytes() if source.exists() else None
    observer = tmp_path / "observer.sqlite"
    result = watchdog.observe_heartbeat(source, observer, "nightly", now=NOW)
    assert not result["healthy"]
    assert alerts.Queue(observer).status()["active"] == {"nightly": ["watchdog_unavailable"]}
    assert (source.read_bytes() if source.exists() else None) == before


def test_heartbeat_recovery_and_source_corruption(tmp_path):
    source = tmp_path / "source.sqlite"
    observer = tmp_path / "observer.sqlite"
    source.write_bytes(b"corrupt source")
    assert not watchdog.observe_heartbeat(source, observer, "nightly", now=NOW)["healthy"]
    assert source.read_bytes() == b"corrupt source"
    # Recovery uses a separate valid fixture; the corrupt evidence remains intact.
    repaired = tmp_path / "repaired.sqlite"
    alerts.Queue(repaired).observe("nightly", set(), NOW)
    assert watchdog.observe_heartbeat(repaired, observer, "nightly",
                                      now=NOW + timedelta(minutes=1))["healthy"]
    assert not alerts.Queue(observer).status()["active"]
    assert alerts.Queue(observer).status()["pending"] == 2


def test_aliases_are_refused_before_input_mutation(tmp_path):
    source = tmp_path / "manifest.json"
    source.write_text("{}")
    with pytest.raises(ValueError):
        watchdog.check(source, source, "nightly")
    with pytest.raises(ValueError):
        watchdog.observe_heartbeat(source, source, "nightly", now=NOW)
    with pytest.raises(ValueError):
        watchdog.check(tmp_path / "other.json", source, "nightly", database=source)
    assert source.read_text() == "{}"


def test_cli_failure_does_not_expose_private_paths_or_diagnostics(tmp_path, monkeypatch, capsys):
    queue = tmp_path / "private-token.sqlite"
    queue.write_text("private donor information")
    monkeypatch.setattr(sys, "argv", ["watchdog", "status", "--queue", str(queue)])
    assert watchdog.main() == 2
    captured = capsys.readouterr()
    assert "private" not in captured.out + captured.err
    assert "token" not in captured.out + captured.err
    assert queue.read_text() == "private donor information"


def test_observer_and_primary_queues_have_no_integrity_errors(tmp_path):
    source = tmp_path / "source.sqlite"
    observer = tmp_path / "observer.sqlite"
    alerts.Queue(source).observe("nightly", None, NOW)
    assert watchdog.observe_heartbeat(source, observer, "nightly", now=NOW)["healthy"]
    for path in (source, observer):
        with sqlite3.connect(path) as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("command", ["status", "deliver"])
def test_read_or_delivery_command_cannot_create_a_missing_queue(tmp_path, monkeypatch, command):
    queue = tmp_path / "missing.sqlite"
    args = ["watchdog", command, "--queue", str(queue)]
    if command == "deliver":
        args += ["--endpoint", "http://127.0.0.1:1/alerts"]
    monkeypatch.setattr(sys, "argv", args)
    assert watchdog.main() == 2
    assert not queue.exists()


def test_observer_detects_stalled_delivery_even_while_checker_is_alive(tmp_path):
    source = tmp_path / "source.sqlite"
    observer = tmp_path / "observer.sqlite"
    primary = alerts.Queue(source)
    primary.observe("nightly", {"missed_run"}, NOW - timedelta(minutes=16))
    primary.observe("nightly", {"missed_run"}, NOW)
    result = watchdog.observe_heartbeat(source, observer, "nightly", now=NOW)
    assert not result["healthy"]
    assert alerts.Queue(observer).status()["active"]["nightly"] == ["delivery_stalled"]
    # Losing access to the primary must not falsely resolve the delivery incident.
    missing = tmp_path / "unavailable.sqlite"
    watchdog.observe_heartbeat(missing, observer, "nightly", now=NOW + timedelta(seconds=1))
    assert alerts.Queue(observer).status()["active"]["nightly"] == [
        "delivery_stalled", "watchdog_unavailable"]
    event = primary.claim(NOW)
    primary.ack(event, NOW + timedelta(seconds=2))
    assert watchdog.observe_heartbeat(source, observer, "nightly",
                                      now=NOW + timedelta(seconds=3))["healthy"]


def test_stalled_delivery_uses_event_time_after_repeated_failed_attempts(tmp_path):
    source = tmp_path / "source.sqlite"
    observer = tmp_path / "observer.sqlite"
    primary = alerts.Queue(source)
    primary.observe("nightly", {"missed_run"}, NOW - timedelta(minutes=16))
    primary.observe("nightly", {"missed_run"}, NOW)
    event = primary.claim(NOW)
    primary.fail(event, NOW, "transport")
    assert not watchdog.observe_heartbeat(source, observer, "nightly", now=NOW)["healthy"]


def test_lost_manifest_evidence_cannot_resolve_known_coverage_or_integrity(tmp_path):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    known = {"coverage_retained", "pipeline_unhealthy"}
    queue.observe("nightly", known, NOW - timedelta(seconds=1))
    consume(queue, health.assess({}, now=NOW))
    assert known <= set(queue.status()["active"]["nightly"])
    assert "checker_unavailable" in queue.status()["active"]["nightly"]
    with sqlite3.connect(queue.path) as db:
        resolved = db.execute("SELECT count(*) FROM outbox "
                              "WHERE transition='resolved'").fetchone()[0]
        assert resolved == 0


def test_integrity_incident_survives_a_new_freshness_failure(tmp_path, fresh_manifest):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    del fresh_manifest["history"]
    consume(queue, health.assess(fresh_manifest, now=NOW))
    assert "pipeline_unhealthy" in queue.status()["active"]["nightly"]
    at = NOW + timedelta(hours=31)
    consume(queue, health.assess(fresh_manifest, now=at), started=at, now=at)
    assert {"pipeline_unhealthy", "missed_run"} <= set(queue.status()["active"]["nightly"])
    with sqlite3.connect(queue.path) as db:
        assert db.execute("SELECT count(*) FROM outbox WHERE condition='pipeline_unhealthy' "
                          "AND transition='resolved'").fetchone()[0] == 0


@pytest.mark.parametrize("table", ["monitors", "outbox"])
def test_invalid_heartbeat_scalar_records_outage_without_clearing_delivery(tmp_path, table):
    source = tmp_path / "source.sqlite"
    observer = tmp_path / "observer.sqlite"
    alerts.Queue(source).observe("nightly", {"missed_run"}, NOW)
    alerts.Queue(observer).observe("nightly", {"delivery_stalled"}, NOW - timedelta(seconds=1))
    with sqlite3.connect(source) as db:
        db.execute(f"UPDATE {table} SET observed='invalid timestamp'")
    before = source.read_bytes()
    result = watchdog.observe_heartbeat(source, observer, "nightly", now=NOW)
    assert not result["healthy"]
    assert alerts.Queue(observer).status()["active"]["nightly"] == [
        "delivery_stalled", "watchdog_unavailable"]
    assert source.read_bytes() == before


def test_only_complete_recovery_resolves_incidents_after_evidence_loss(tmp_path, fresh_manifest):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"coverage_retained", "pipeline_unhealthy"},
                  NOW - timedelta(seconds=1))
    consume(queue, health.assess({}, now=NOW))
    at = NOW + timedelta(seconds=1)
    assert consume(queue, health.assess(fresh_manifest, now=at), started=at, now=at)["healthy"]
    assert not queue.status()["active"]
