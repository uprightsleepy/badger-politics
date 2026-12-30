"""Local health consumer, durable alert delivery, and independent heartbeat observer."""
import argparse
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from nightly import alerts

REQUIRED_SOURCES = {"wi", "people", "cfis", "subjects", "contacts", "local", "federal",
                    "wec", "wec-results"}


def _date(value):
    stamp = datetime.fromisoformat(value)
    alerts.timestamp(stamp)
    return stamp


def _number(value):
    return type(value) in {int, float} and math.isfinite(value)


def _conditions(report, exit_code, started, now):
    if (not isinstance(report, dict) or type(report.get("version")) is not int
            or report["version"] != 1 or type(report.get("healthy")) is not bool
            or type(exit_code) is not int or exit_code not in (0, 1)
            or report["healthy"] != (exit_code == 0)
            or report.get("max_run_age_hours") != 30 or report.get("max_source_age_hours") != 48):
        raise ValueError("Invalid health report")
    checked = _date(report["checked_at"])
    if not started <= checked <= now or not 0 <= (now - started).total_seconds() <= 120:
        raise ValueError("Health report is outside this invocation")
    issues = report["issues"]
    if (not isinstance(issues, list) or len(issues) > 1000
            or not all(isinstance(issue, str) for issue in issues)
            or report["healthy"] != (not issues)):
        raise ValueError("Inconsistent health result")
    reported = report["conditions"]
    if (not isinstance(reported, list) or len(reported) != len(set(reported))
            or not set(reported) <= {"missed_run", "source_stale", "coverage_retained",
                                     "pipeline_unhealthy"}
            or type(report.get("evidence_complete")) is not bool
            or report["healthy"] != (not reported)
            or (report["healthy"] and not report["evidence_complete"])):
        raise ValueError("Invalid incident evidence")
    age = report["run_age_hours"]
    if age is not None:
        if not _number(age):
            raise ValueError("Invalid run age")
        deadline = _date(report["run_deadline"])
        if abs((deadline - checked).total_seconds() / 3600 - (30 - age)) > 0.00001:
            raise ValueError("Inconsistent run deadline")
    sources, retention = report["sources"], report["source_retention"]
    if not isinstance(sources, dict) or not isinstance(retention, dict):
        raise ValueError("Invalid source evidence")
    bad_sources = len(REQUIRED_SOURCES - sources.keys())
    for source in sources.values():
        if not isinstance(source, dict):
            raise ValueError("Invalid source check")
        source_age = source["age_hours"]
        if source_age is not None:
            if (not _number(source_age) or abs(
                    (checked - _date(source["last_success"])).total_seconds() / 3600
                    - source_age) > 0.00001):
                raise ValueError("Inconsistent source age")
        if source_age is None or not 0 <= source_age <= 48:
            bad_sources += 1
    conditions = set()
    if age is None or not 0 <= age <= 30:
        conditions.add("missed_run")
    if bad_sources:
        conditions.add("source_stale")
    if retention:
        conditions.add("coverage_retained")
    if report["healthy"]:
        if (conditions or not isinstance(report.get("run_id"), str)
                or not re.fullmatch(r"[0-9]{1,64}", report["run_id"])):
            raise ValueError("Healthy result lacks required evidence")
    if not conditions <= set(reported):
        raise ValueError("Missing incident classification")
    return set(reported), report["evidence_complete"]


def consume(queue, monitor, report, *, exit_code, started, now):
    alerts.timestamp(started)
    alerts.timestamp(now)
    try:
        conditions, complete = _conditions(report, exit_code, started, now)
    except (ValueError, TypeError, KeyError, OverflowError):
        conditions, complete = None, False
    applied = queue.observe(monitor, conditions, started, complete=complete)
    return {"healthy": applied and complete and conditions == set(), "observed": applied,
            "diagnostic": "superseded" if not applied else
                          "checker_unavailable" if not complete else
                          "needs_attention" if conditions else "ok"}


def _separate(queue, *inputs):
    queue = Path(queue)
    for source in inputs:
        if source is not None:
            source = Path(source)
            if (queue.resolve() == source.resolve() or
                    (queue.exists() and source.exists() and queue.samefile(source))):
                raise ValueError("Use a separate alert queue")


def check(manifest, queue_path, monitor, *, database=None):
    _separate(queue_path, manifest, database)
    alerts.monitor_name(monitor)
    queue = alerts.Queue(queue_path)
    started = datetime.now(UTC)
    report, code = None, None
    try:
        with TemporaryDirectory(prefix="badger-watchdog-") as folder:
            output = Path(folder) / "health.json"
            command = [sys.executable, "-m", "nightly.health", "--manifest", str(manifest),
                       "--output", str(output)]
            if database is not None:
                command += ["--database", str(database)]
            result = subprocess.run(command, timeout=60, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, check=False)
            code = result.returncode
            with output.open("rb") as stream:
                data = stream.read(1024 * 1024 + 1)
            if len(data) <= 1024 * 1024:
                report = json.loads(data)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return consume(queue, monitor, report, exit_code=code, started=started, now=datetime.now(UTC))


def observe_heartbeat(source, queue_path, monitor, *, now=None):
    _separate(queue_path, source)
    alerts.monitor_name(monitor)
    now = now or datetime.now(UTC)
    conditions = None
    try:
        evidence = alerts.heartbeat(source, monitor)
        stamp, pending = evidence["observed_at"], evidence["pending_since"]
        conditions = set()
        if stamp is None or not 0 <= (now - stamp).total_seconds() <= 7200:
            conditions.add("watchdog_unavailable")
        if pending is not None and not 0 <= (now - pending).total_seconds() <= 900:
            conditions.add("delivery_stalled")
    except (OSError, ValueError, TypeError, sqlite3.Error, OverflowError):
        pass
    queue = alerts.Queue(queue_path)
    applied = queue.observe(monitor, conditions, now, unavailable="watchdog_unavailable")
    return {"healthy": conditions == set() and applied, "observed": applied,
            "diagnostic": "superseded" if not applied else
                          "ok" if conditions == set() else "observer_needs_attention"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    checker = commands.add_parser("check", help="Read local accepted state and queue incidents")
    checker.add_argument("--manifest", type=Path, required=True)
    checker.add_argument("--database", type=Path)
    observer = commands.add_parser("heartbeat", help="Independently inspect another consumer")
    observer.add_argument("--watchdog-db", type=Path, required=True)
    sender = commands.add_parser("deliver", help="Deliver a bounded batch with acknowledgement")
    sender.add_argument("--endpoint", required=True)
    sender.add_argument("--token-env", default="BADGER_ALERT_TOKEN")
    status = commands.add_parser("status", help="Show pending deliveries and active incidents")
    for command in (checker, observer, sender, status):
        command.add_argument("--queue", type=Path, required=True)
    for command in (checker, observer):
        command.add_argument("--monitor", default="nightly")
    args = parser.parse_args()
    try:
        if args.command == "check":
            result = check(args.manifest, args.queue, args.monitor, database=args.database)
        elif args.command == "heartbeat":
            result = observe_heartbeat(args.watchdog_db, args.queue, args.monitor)
        elif args.command == "deliver":
            result = alerts.deliver(alerts.Queue(args.queue, create=False), args.endpoint,
                                    token=os.environ.get(args.token_env, ""))
        else:
            result = alerts.Queue(args.queue, create=False).status()
    except (OSError, ValueError, sqlite3.Error, TypeError, OverflowError):
        print(json.dumps({"healthy": False, "diagnostic": "watchdog_failed"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    if args.command in {"check", "heartbeat"}:
        return 0 if result["healthy"] else 1
    return 1 if (result["pending"] or result.get("active") or
                 (args.command == "status" and not result["observed_at"])) else 0


if __name__ == "__main__":
    raise SystemExit(main())
