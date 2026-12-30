"""Run the hosted parser stages sequentially against private local files."""

import argparse
import hashlib
import json
import os
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from nightly import policies
from nightly.__main__ import run_stage
from nightly.archive import unpack
from nightly.finance import months_for
from nightly.local_store import LocalStore, import_seed, verify_seed
from nightly.month import MonthRunner
from nightly.progress import restore_progress, save_progress
from nightly.runner import LATEST, Runner, validate_bundle
from nightly.stages import STAGES, configured_cycle, historical_councils
from nightly.storage import Conflict
from scraper.scrape import preflight
from scraper.source_access import SourceAccess

SOURCE = Path(__file__).resolve().parents[1]
MODULES = ("nightly", "scraper", "importer", "patches")
FINANCE_HOSTS = (
    "docs.legis.wisconsin.gov", "committeeschedule.legis.wisconsin.gov",
    "api.github.com", "raw.githubusercontent.com", "campaignfinance.wi.gov",
)


def source_revision(pin: str) -> str:
    # Bind resume to the actual staged files, including uncommitted local fixes.
    content = hashlib.sha256(pin.encode())
    for name in (*MODULES, "uv.lock", "pyproject.toml"):
        path = SOURCE / name
        for item in sorted(path.rglob("*")) if path.is_dir() else [path]:
            if item.is_file() and "__pycache__" not in item.parts:
                content.update(item.relative_to(SOURCE).as_posix().encode() + b"\0")
                content.update(hashlib.sha256(item.read_bytes()).digest())
    return content.hexdigest()[:40]


def prepare_stage(root: Path, stage: str):
    for name in MODULES:
        shutil.copytree(SOURCE / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
    if stage == "legislature":
        # run-local.sh exports the pinned Git tree without working data or patches.
        if not shutil.which("os-update"):
            raise RuntimeError("The separate pinned scraper environment is missing")
        vendor = Path("vendor/openstates-scrapers")
        shutil.copytree(SOURCE / vendor, root / vendor, dirs_exist_ok=True)


def verify_retained_inputs(runner, current):
    """Verify retained inputs, including saved resume outputs, before policy probes."""
    if not historical_councils(current):
        return
    from importer.historical_local import verify

    documents = [current]
    manifests = {"plan.json", *(stage + ".json" for stage in STAGES)}
    for name in runner.store.list_names(runner.run_prefix):
        if name.endswith(".json"):
            # Month/unit receipts and retention journals have their own schemas.
            document = (runner.load(name) if name.removeprefix(runner.run_prefix) in manifests
                        else runner.store.read_json(name)[0])
            if not isinstance(document, dict):
                raise ValueError("Invalid retained-input checkpoint document")
            documents.append(document)
    checked = set()
    for document in documents:
        for mapping in ("bundles", "outputs", "inputs"):
            ref = document.get(mapping, {}).get("local")
            if ref is None:
                continue
            validate_bundle("local", ref)
            identity = (ref["object"], ref["generation"], ref["sha256"])
            if identity in checked:
                continue
            with TemporaryDirectory(dir=runner.scratch) as work:
                root = Path(work)
                archive = root / "local.tar.gz"
                runner.store.download(ref, archive)
                unpack(archive, "local", root, ref["expanded_bytes"])
                verify(root / "local")
            checked.add(identity)


def execute(store, manifest, run_id, revision, *, resume=False, finance_only=False):
    execution = f"{run_id}-{time.time_ns()}"
    store.root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=store.root) as work:
        coordinator = Runner(store, Path(work) / "pipeline", run_id, revision, execution)
        coordinator.acquire()
        try:
            if not store.path(LATEST).exists():
                if resume or store.path("parser-state/checkpoints/runs").exists():
                    raise Conflict("Missing current state. Inspect local files before recovery")
                import_seed(store, manifest)
            current = coordinator.load(LATEST)
            if current.get("run_id") == run_id:
                coordinator.same_run(current)
                store.verify_manifest(current)
                return current["snapshot"]["object"]
            if "history" not in current:
                raise ValueError("Missing history baseline; explicitly adopt a reviewed database "
                                 "first")
            as_of = datetime.now(UTC).date().isoformat()
            if resume:
                try:
                    first = coordinator.load(coordinator.run_prefix + STAGES[0] + ".json")
                except FileNotFoundError:
                    first = coordinator.load(coordinator.run_prefix + "plan.json")
                coordinator.same_run(first)
                coordinator.current_base(first)
                as_of = first["finance_as_of"]
            configured_cycle(as_of)
            preflight(as_of)
            verify_retained_inputs(coordinator, current)
            access = SourceAccess(use_report=False)
            if finance_only:
                # Only restrict the inputs for this invocation. Full resume checks every host.
                access.policies = {host: access.policies[host] for host in FINANCE_HOSTS}
            if not policies.refresh(coordinator, access, show_reasons=True):
                print("Some source policies are blocked; affected collectors remain gated",
                      flush=True)
            logs = store.root / "logs" / execution
            logs.mkdir(parents=True)
            print(f"Local run {run_id}. Private diagnostics in {logs}", flush=True)

            def stage_step(stage, month=None):
                with TemporaryDirectory(dir=work) as directory:
                    root = Path(directory) / "pipeline"
                    root.mkdir()
                    args = store, root, run_id, revision, execution
                    runner = MonthRunner(*args, month=month) if month else Runner(*args)
                    if not runner.restore(stage):
                        print(f"Reusing {runner.log_name(stage)}", flush=True)
                        return
                    report = runner.scratch / "report.json"
                    policies.restore(store, report, access.policies, scoped=True)
                    prepare_stage(root, stage)
                    if finance_only:
                        # Child processes must enforce the same, narrower report digest.
                        (root / "scraper/source_policies.json").write_text(
                            json.dumps({"sources": access.policies}), encoding="utf-8")
                    log = runner.scratch / f"{runner.log_name(stage)}.log"
                    context = json.loads(runner.context.read_text(encoding="utf-8"))
                    cycle = configured_cycle(context["finance_as_of"])
                    restore_progress(runner, stage, cycle)
                    try:
                        run_stage(runner, stage, cycle, report=report)
                    finally:
                        save_progress(runner, stage, cycle)
                        if log.exists():
                            log.replace(logs / log.name)
                    try:
                        runner.checkpoint(stage)
                    finally:
                        history_report = runner.scratch / "history-report.json"
                        if history_report.exists():
                            target = logs / f"{runner.log_name(stage)}-history-report.json"
                            history_report.replace(target)

            stages = STAGES[:STAGES.index("finance-committees") + 1] if finance_only else STAGES
            for stage in stages:
                stage_step(stage)
                if stage == "finance-audit":
                    for month in months_for(coordinator.finance_plan()):
                        stage_step("finance-month", month)
            if finance_only:
                return None
            coordinator.publish()
            store.prune()
            return coordinator.load(LATEST)["snapshot"]["object"]
        finally:
            coordinator.release()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--verify-seed", action="store_true")
    mode.add_argument("--run", action="store_true")
    mode.add_argument("--resume-run")
    mode.add_argument("--finance", nargs="?", const="", metavar="RUN_ID",
                      help="Start or resume through the finance merge without publishing")
    ap.add_argument("--seed", type=Path,
                    default=SOURCE.parent / ".private/nightly-seed/manifest-upload.json")
    ap.add_argument("--pin", help="Pinned OpenStates commit exported by run-local.sh")
    args = ap.parse_args()
    if args.verify_seed:
        bundles = verify_seed(args.seed)["bundles"]
        print(f"Verified {len(bundles)} seed archives, {sum(r['bytes'] for r in bundles.values())} "
              "compressed bytes")
        return
    if os.name != "posix" or not args.pin:
        ap.error("Use run-local.sh on Linux or WSL for collection")
    os.umask(0o077)
    store = LocalStore(Path.home() / ".local/state/badger-politics")
    resume_id = args.resume_run or args.finance
    run_id = resume_id or str(time.time_ns())
    revision = source_revision(args.pin)
    resume = bool(resume_id)
    if args.run and store.path(LATEST).exists():
        from nightly.coordinator import choose_run

        selected = choose_run(store, revision, run_id, now=datetime.now(UTC))
        resume = selected != run_id
        run_id = selected
    snapshot = execute(store, args.seed, run_id, revision,
                       resume=resume, finance_only=args.finance is not None)
    if snapshot is None:
        print(f"Finance complete for run {run_id}. Checkpoints saved. No snapshot published.")
    else:
        print(f"Validated local snapshot in {store.path(snapshot)}")


if __name__ == "__main__":
    main()
