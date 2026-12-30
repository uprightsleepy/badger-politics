"""CLI boundaries let Actions refresh OIDC credentials after long collection."""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

from nightly.finance import months_for
from nightly.month import MonthRunner
from nightly.progress import Progress, restore_progress, save_progress
from nightly.runner import Runner, seed
from nightly.stages import STAGES, commands, configured_cycle, validate_cycle
from nightly.storage import GCS
from scraper.source_access import SourceAccessError

CLOUD_CREDENTIALS = {
    "ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS", "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE",
    "GOOGLE_GHA_CREDS_PATH",
}


def run_local_command(args, timeout, **kwargs):
    # scraper.scrape starts os-update. Stop both before releasing the local lock.
    process = subprocess.Popen(args, start_new_session=True, **kwargs)
    try:
        status = process.wait(timeout=timeout)
        if status:
            raise subprocess.CalledProcessError(status, args)
    except BaseException:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        raise


def run_stage(runner: Runner, stage: str, cycle: str, *, report: Path | None = None, unit=-1):
    if not re.fullmatch(r"20[0-9]{2}", cycle):
        raise ValueError("CYCLE must be a four-digit election year")
    context = json.loads(runner.context.read_text(encoding="utf-8"))
    validate_cycle(cycle, context["finance_as_of"])
    runner.same_run(context)
    if context.get("stage") != stage:
        raise ValueError("Restore this stage before running it")
    success = runner.scratch / "success.json"
    success.unlink(missing_ok=True)
    runner.root.parent.joinpath("data").mkdir(exist_ok=True)
    started = time.monotonic()
    progress = Progress(runner, stage, cycle)
    if unit != -1 and (not progress.enabled or not 0 <= unit < len(progress.commands)):
        raise ValueError("Invalid collector unit")
    selected = set()
    if unit != -1:
        selected.add(unit)
        for index in range(unit, -1, -1):
            if index in selected:
                selected.update(progress.dependencies(index))
    failed_hosts = {host for i in progress.failed for host in progress.hosts(i)}
    failures = []
    policy_report = report or (Path(os.environ["SOURCE_POLICY_REPORT"])
                               if os.environ.get("SOURCE_POLICY_REPORT") else None)
    # Collectors run third-party code and need no cloud access; withhold the
    # Actions OIDC minting endpoint and the federated credential paths.
    excluded = CLOUD_CREDENTIALS | {"GITHUB_TOKEN", "GH_TOKEN", "COURTLISTENER_TOKEN"}
    base = {k: v for k, v in os.environ.items() if k not in excluded}
    if report is not None:
        base = {k: v for k, v in base.items() if k in {"PATH", "LANG", "LC_ALL", "TZ"}}
        base["HOME"] = str(runner.scratch)
        base["SOURCE_POLICY_REPORT"] = str(report)
    # Subprocess output can contain private source data. Keep it off public
    # Actions logs. It is uploaded to the private checkpoint prefix separately.
    with (runner.scratch / f"{runner.log_name(stage)}.log").open("wb") as log:
        for index, command in enumerate(commands(stage, runner.root, cycle, context)):
            if unit != -1 and index not in selected:
                continue
            if index in progress.done:
                print(f"Reusing verified {command[0]}", flush=True)
                continue
            hosts = set(progress.hosts(index)) if progress.enabled else set()
            if progress.enabled and (index in progress.failed or hosts & failed_hosts or any(
                i not in progress.done for i in progress.dependencies(index)
            )):
                continue
            env = base.copy()
            if command[0] in ("scraper.fetch_people", "scraper.fetch_committees"):
                env["GITHUB_TOKEN"] = os.environ.get("GITHUB_TOKEN", "")
            elif command[0] == "scraper.fetch_court_dockets":
                env["COURTLISTENER_TOKEN"] = os.environ.get("COURTLISTENER_TOKEN", "")
            command_started = time.monotonic()
            print(f"Running {command[0]} ({runner.log_name(stage)})", flush=True)
            remaining = 5 * 3600 - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError("Stage reached its five-hour collection budget")
            args = [sys.executable, "-u", "-m", *command]
            options = dict(cwd=runner.root, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                progress.check_policy(index, policy_report)
                if report is None:
                    subprocess.run(args, **options, check=True, timeout=remaining)
                else:
                    run_local_command(args, remaining, **options)
            except (subprocess.SubprocessError, SourceAccessError) as error:
                if not progress.enabled:
                    raise
                failures.append(error)
                failed_hosts.update(hosts)
                progress.fail(index)
                continue
            progress.record(index)
            elapsed = time.monotonic() - command_started
            print(f"Completed {command[0]} in {elapsed:.0f}s", flush=True)
    if failures:
        raise failures[0]
    if progress.enabled and len(progress.done) != len(progress.commands):
        if unit in progress.done:
            print("Collector unit complete; stage still awaits remaining units", flush=True)
            return
        raise ValueError("Required collector commands are incomplete")
    success.write_text(json.dumps(runner.receipt(stage)), encoding="utf-8")
    print(f"Stage completed in {time.monotonic() - started:.0f}s", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=("seed", "acquire", "restore", "run", "checkpoint",
                                       "logs", "publish", "release", "finance-plan",
                                       "adopt-history", "save-progress", "restore-progress"))
    ap.add_argument("--stage", choices=(*STAGES, "finance-month"))
    ap.add_argument("--month", default=os.environ.get("FINANCE_MONTH", ""))
    ap.add_argument("--bucket", default="badgerpolitics-prod-snapshots")
    ap.add_argument("--revision", default=os.environ.get("GITHUB_SHA", ""))
    ap.add_argument("--run-id", default=os.environ.get("NIGHTLY_RUN_ID", ""))
    ap.add_argument("--database", type=Path)
    ap.add_argument("--database-sha256")
    ap.add_argument("--expected-generation")
    ap.add_argument("--reason")
    ap.add_argument("--unit", type=int, default=-1)
    ap.add_argument("--if-ready", action="store_true")
    ap.add_argument("--collection-only", action="store_true")
    args = ap.parse_args()
    root = Path(__file__).resolve().parents[1]
    if args.action in ("restore", "run", "checkpoint", "logs", "save-progress",
                       "restore-progress") and not args.stage:
        ap.error("This action requires --stage")
    # The pure execution step needs no cloud credentials in its process.
    store = None if args.action == "run" else GCS(args.bucket)
    if args.action == "seed":
        seed(store, root, root.parent / ".private/nightly-seed", args.revision)
        print("Private source seed created")
        return 0
    execution = f"{os.environ.get('GITHUB_RUN_ID', '')}-{os.environ.get('GITHUB_RUN_ATTEMPT', '')}"
    if args.month and args.stage != "finance-month":
        ap.error("--month is only valid for finance-month")
    if args.stage == "finance-month":
        runner = MonthRunner(store, root, args.run_id, args.revision, execution, month=args.month)
    else:
        runner = Runner(store, root, args.run_id, args.revision, execution)
    if args.action == "adopt-history":
        if not all((args.database, args.database_sha256, args.expected_generation, args.reason)):
            ap.error("Adoption requires database, database-sha256, expected-generation and reason")
        runner.adopt_history(args.database, args.database_sha256, args.expected_generation,
                             args.reason)
    elif args.action == "acquire":
        runner.acquire()
    elif args.action == "release":
        runner.release()
    elif args.action == "restore":
        needed = (runner.restore(args.stage, collection_only=True) if args.collection_only
                  else runner.restore(args.stage))
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with Path(output).open("a", encoding="utf-8") as stream:
                stream.write(f"needed={'true' if needed else 'false'}\n")
        print("Restored stage inputs" if needed else "Using completed checkpoint")
    elif args.action == "run":
        context = json.loads(runner.context.read_text(encoding="utf-8"))
        run_stage(runner, args.stage, configured_cycle(context["finance_as_of"]), unit=args.unit)
    elif args.action in ("save-progress", "restore-progress"):
        operation = save_progress if args.action == "save-progress" else restore_progress
        context = json.loads(runner.context.read_text(encoding="utf-8"))
        operation(runner, args.stage, configured_cycle(context["finance_as_of"]))
    elif args.action == "checkpoint":
        context = json.loads(runner.context.read_text(encoding="utf-8"))
        if args.if_ready and (context.get("collection_only")
                             or not (runner.scratch / "success.json").exists()):
            print("Stage remains incomplete; only collector receipts can be saved")
            return 0
        runner.checkpoint(args.stage)
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as stream:
                stream.write("complete=true\n")
        print("Private checkpoint saved")
    elif args.action == "publish":
        runner.publish()
        print("Validated snapshot published; dev release follows successful workflow completion")
    elif args.action == "finance-plan":
        months = months_for(runner.finance_plan())
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with Path(output).open("a", encoding="utf-8") as stream:
                stream.write(f"months={json.dumps(months)}\n")
        print(f"Planned {len(months)} sequential monthly jobs", flush=True)
    elif args.action == "logs":
        label = runner.log_name(args.stage)
        path = runner.scratch / f"{label}.log"
        if path.exists():
            # Bound failure diagnostics; they remain private and expire with checkpoints.
            limit = 10 * 1024**2
            tail = runner.scratch / "diagnostic.log"
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - limit))
                tail.write_bytes(stream.read(limit))
            runner.check_lock()
            if args.unit >= 0:
                label += f"-unit-{args.unit}"
            store.upload(runner.run_prefix + f"{label}-{execution}.log", tail)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        # No raw subprocess output, credentials, HTTP response bodies, or source records.
        print(f"Nightly parser stopped: {error}", file=sys.stderr)
        sys.exit(1)
