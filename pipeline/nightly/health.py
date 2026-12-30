"""Read-only health output; suitable for an independently scheduled local watchdog."""
import argparse
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from nightly.runner import LATEST, recovery_refs, validate_manifest, validate_snapshot
from nightly.storage import GCS


def assess(manifest, *, now=None, max_age_hours=48):
    now = now or datetime.now(UTC)
    issues = []
    conditions = set()
    evidence_complete = True

    def issue(message, condition="pipeline_unhealthy", *, unavailable=False):
        nonlocal evidence_complete
        issues.append(message)
        conditions.add(condition)
        if unavailable:
            evidence_complete = False

    if not isinstance(manifest, dict):
        manifest = {}
    valid = False
    try:
        validate_manifest(manifest)
        validate_snapshot(manifest.get("snapshot"))
        run_id = manifest.get("run_id")
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9]+", run_id):
            raise ValueError("Invalid accepted snapshot run")
        valid = True
    except (ValueError, KeyError, TypeError, AttributeError):
        issue("accepted manifest is invalid or incomplete", unavailable=True)
    if "history" not in manifest:
        issue("historical baseline missing; explicit adoption required", unavailable=True)
    if not manifest.get("snapshot") or not manifest.get("run_id"):
        issue("accepted snapshot evidence missing", unavailable=True)

    def age(value, label, limit=max_age_hours, condition="source_stale"):
        try:
            stamp = datetime.fromisoformat(value)
            hours = (now - stamp).total_seconds() / 3600
            if not 0 <= hours <= limit:
                issue(f"{label}: stale or future timestamp", condition)
            return hours
        except (TypeError, ValueError):
            issue(f"{label}: missing or invalid timestamp", condition, unavailable=True)
            return None

    completed = manifest.get("completed_at")
    run_age = None
    deadline = None
    if not completed:
        issue("no successful run", "missed_run", unavailable=True)
    else:
        # Daily cadence plus six hours for the bounded nightly job.
        run_age = age(completed, "successful run", 30, "missed_run")
        if run_age is not None:
            try:
                deadline = (datetime.fromisoformat(completed) + timedelta(hours=30)).isoformat()
            except OverflowError:
                pass  # The future timestamp is already an issue; still write the report.
    checks = manifest.get("source_checks", {})
    if not isinstance(checks, dict):
        issue("source freshness evidence invalid", "source_stale", unavailable=True)
        checks = {}
    sources = {name: {"last_success": stamp, "age_hours": age(stamp, name)}
               for name, stamp in checks.items()}
    if not sources:
        issue("source freshness evidence missing", "source_stale", unavailable=True)
    required = {"wi", "people", "cfis", "subjects", "contacts", "local", "federal",
                "wec", "wec-results"}
    for name in sorted(required - sources.keys()):
        issue(f"{name}: freshness evidence missing", "source_stale", unavailable=True)
    retained = manifest.get("source_retention", {})
    if (not isinstance(retained, dict) or not all(isinstance(name, str) and isinstance(value, dict)
                                                for name, value in retained.items())):
        issue("retained source evidence invalid", unavailable=True)
        retained = {}
    for name in sorted(retained):
        issue(f"{name}: retained historical inputs; current coverage requires review",
              "coverage_retained")
    held = None
    if valid:
        try:
            refs = {ref["object"]: ref for ref in [*recovery_refs(manifest),
                                                  *manifest.get("retained_previous", [])]}
            if any(type(ref["bytes"]) is not int or ref["bytes"] <= 0
                   for ref in refs.values()):
                raise ValueError("Invalid retained size")
            held = sum(ref["bytes"] for ref in refs.values())
        except (ValueError, KeyError, TypeError, AttributeError):
            issue("recovery inventory is invalid", unavailable=True)
    return {"version": 1, "checked_at": now.isoformat(), "healthy": not issues,
            "conditions": sorted(conditions), "evidence_complete": evidence_complete,
            "issues": issues, "run_id": manifest.get("run_id"), "sources": sources,
            "run_age_hours": run_age, "run_deadline": deadline, "max_run_age_hours": 30,
            "max_source_age_hours": max_age_hours,
            "source_retention": retained,
            "retained_bytes": held, "downloaded_bytes": manifest.get("downloaded_bytes"),
            "next_action": "none" if not issues else "inspect source report and execution host"}


def coverage(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        fields = ("tenant", "meetings", "first_date", "last_date")
        councils = [dict(zip(fields, row, strict=True)) for row in db.execute(
            "SELECT tenant,count(*),min(date),max(date) FROM local_events GROUP BY tenant")]
        for council in councils:
            row = db.execute("SELECT value FROM meta WHERE key=?",
                             (f"local_coverage_{council['tenant']}",)).fetchone()
            details = json.loads(row[0]) if row else {}
            for key in ("checked_at", "listed_meetings", "pending_meetings", "since", "start_date"):
                council[key] = details.get(key)
        return {"councils": councils,
                "state_votes_latest": db.execute("SELECT max(date) FROM vote_events").fetchone()[0],
                "contributions_latest": db.execute(
                    "SELECT max(date) FROM contributions").fetchone()[0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--bucket", default="badgerpolitics-prod-snapshots")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        doc = (json.loads(args.manifest.read_text(encoding="utf-8")) if args.manifest
               else GCS(args.bucket).read_json(LATEST)[0])
        report = assess(doc)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
        report = assess({})
        report["issues"].append("accepted manifest unavailable; inspect storage and authentication")
    if args.database:
        try:
            report["observed_coverage"] = coverage(args.database)
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            report["issues"].append("database coverage unavailable; inspect the accepted database")
            report["conditions"] = sorted({*report["conditions"], "pipeline_unhealthy"})
            report["evidence_complete"] = False
    report["healthy"] = not report["issues"]
    if not report["healthy"]:
        report["next_action"] = "inspect source report and execution host"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent,
                                prefix=".health-", suffix=".json", delete=False) as stream:
            pending = Path(stream.name)
            json.dump(report, stream, indent=2)
        pending.replace(args.output)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    print("Pipeline healthy" if report["healthy"] else "Needs attention; see private report")
    return 0 if report["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
