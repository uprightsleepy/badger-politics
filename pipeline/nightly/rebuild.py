"""Build adopted local inputs through ordinary stages, without collection or publication."""
import argparse
import gzip
import json
import os
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from nightly.__main__ import run_stage
from nightly.archive import MAX_EXPANDED
from nightly.local import prepare_stage, source_revision
from nightly.local_store import LocalStore, verify
from nightly.runner import LATEST, Runner
from nightly.stages import configured_cycle
from nightly.storage import digest


def execute(store, run_id, revision, output):
    if not isinstance(store, LocalStore):
        raise ValueError("Offline rebuild is local only")
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("Use a new private build output directory")
    output.mkdir(parents=True, exist_ok=True)
    execution = f"{run_id}-{time.time_ns()}"
    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        coordinator = Runner(store, work / "coordinator/pipeline", run_id, revision, execution)
        coordinator.acquire()
        try:
            for stage in ("import", "enrich"):
                root = work / stage / "pipeline"
                root.mkdir(parents=True)
                runner = Runner(store, root, run_id, revision, execution)
                if runner.restore(stage, build_only=stage == "import"):
                    prepare_stage(root, stage)
                    (root / "scraper/source_policies.json").write_text('{"sources": {}}',
                                                                       encoding="utf-8")
                    context = json.loads(runner.context.read_text(encoding="utf-8"))
                    try:
                        run_stage(runner, stage, configured_cycle(context["finance_as_of"]))
                        runner.checkpoint(stage)
                    finally:
                        for name in (f"{stage}.log", "history-report.json"):
                            if (runner.scratch / name).exists():
                                shutil.copyfile(runner.scratch / name, output / name)
            completed = runner.load(runner.run_prefix + "enrich.json")
            runner.same_run(completed)
            runner.current_base(completed)
            if not completed.get("offline_build"):
                raise ValueError("Expected an offline rebuild checkpoint")
            runner.validate_replay(completed, "enrich")
            store.verify_manifest(completed)
            ref = completed["snapshot"]
            source = store.source(ref)
            verify(source, ref)
            pending = output / "wi-local.pending"
            try:
                size = 0
                with gzip.open(source, "rb") as src, pending.open("xb") as dest:
                    while block := src.read(1024**2):
                        size += len(block)
                        if size > MAX_EXPANDED:
                            raise ValueError("Offline database exceeds expanded archive limit")
                        dest.write(block)
                with closing(sqlite3.connect(pending.resolve().as_uri() + "?mode=ro",
                                             uri=True)) as db:
                    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise ValueError("SQLite integrity check failed")
                    if db.execute("PRAGMA foreign_key_check").fetchone():
                        raise ValueError("SQLite foreign key check failed")
                    counts = dict(db.execute("SELECT session_id, count(*) FROM bills"
                                             " GROUP BY session_id"))
                    if counts != completed["bill_counts"]:
                        raise ValueError("Validated bill-count baseline differs")
                active, generation = store.read_json(LATEST)
                runner.current_base(completed)
                report = {
                    "local_only": True, "run_id": run_id, "revision": revision,
                    "database_sha256": digest(pending), "database_bytes": size,
                    "post_import_repair": False, "published": False,
                    "finance_as_of": completed["finance_as_of"], "bill_counts": counts,
                    "source_checks": completed.get("source_checks", {}),
                    "input_manifest_sha256": active["input_adoption"]["manifest_sha256"],
                    "adopted_latest_generation": generation,
                    "checks_passed": ["importer.checks", "history_reconciliation",
                                      "integrity_check", "foreign_key_check", "bill_counts"],
                }
                pending.rename(output / "wi-local.sqlite")
                (output / "validation.json").write_text(json.dumps(report, indent=2),
                                                        encoding="utf-8")
            finally:
                pending.unlink(missing_ok=True)
        finally:
            coordinator.release()
    print("Normal offline build passed; no collection, publication or pruning performed.",
          flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=Path("/state"))
    parser.add_argument("--output", type=Path, default=Path("/out"))
    parser.add_argument("--pin", required=True)
    parser.add_argument("--build-state", required=True, dest="run_id")
    args = parser.parse_args()
    os.umask(0o077)
    execute(LocalStore(args.store), args.run_id, source_revision(args.pin), args.output)


if __name__ == "__main__":
    main()
