"""Offline, mixed-date SQLite build. Never create a nightly checkpoint or snapshot."""

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from collect_available import verified_progress
from importer.checks import run_checks
from importer.history import verify_history
from importer.local_registry import TENANTS
from nightly import local
from nightly.__main__ import run_local_command
from nightly.archive import unpack
from nightly.finance import require_complete
from nightly.local_store import LocalStore, verify
from nightly.runner import LOCK, Runner, validate_manifest
from nightly.stages import READS, commands
from nightly.storage import StorageError, digest
from recover_local import reconcile
from resume_legistar import COMMUNITY_FIX

# Use the original private database for internal aggregation, never a public export.
HISTORY_SHA256 = "f622b593a3e75458fa9bea70dc67756a70596e608c338f41ab0315c79ab6069f"
REVIEWED_BUILD_SHA256 = "0e0d00dade1d9dd41a4eaa347da49ead07844fcffdd70bdd0d9e30247df75b43"
HISTORICAL = ("cityofappleton", "madison", "milwaukee", "waukesha", "westalliswi")


def check_state(runner, finance):
    if runner.store.path(LOCK).exists():
        raise RuntimeError("Local parser lock present. Wait for the active run to finish.")
    if runner.current_base(finance):
        raise ValueError("The full nightly already completed")


def restore(store, root, run_id, revision):
    # Read only the reviewed finance parent and its exact continuation.
    execution = f"{run_id}-{time.time_ns()}"
    parent = Runner(store, root, run_id, COMMUNITY_FIX[0], execution)
    finance, generation = store.read_json(parent.run_prefix + "finance-committees.json")
    validate_manifest(finance)
    parent.same_run(finance)
    if revision != COMMUNITY_FIX[1]:
        raise ValueError("Expected the exact saved collection revision")
    if finance.get("stage") != "finance-committees":
        raise ValueError("Missing merged finance checkpoint")
    require_complete(finance)
    runner = Runner(store, root, run_id + "01", revision, execution)
    check_state(runner, finance)
    refs, pending, _ = verified_progress(runner, finance, generation)
    if pending:
        missing = [task["command"][0] for _, tasks in pending for _, task in tasks]
        raise ValueError("Missing saved collection: " + ", ".join(missing))

    data = root / "_data"
    for name in dict.fromkeys((*READS["import"], *READS["enrich"], "greenbaywi")):
        if name in ("database", "local"):
            # Rebuild from scratch. The profile bundle contains old Legistar
            # inputs and newer profiles that cannot be attributed to old seats.
            continue
        ref = refs[name]
        source = store.source(ref)
        if ref == finance["bundles"].get(name):
            verify(source, ref)  # verified_progress already checked every new receipt.
        unpack(source, name, data / "local" if name == "greenbaywi" else data,
               ref["expanded_bytes"])
    return runner, finance


def import_councils(db_path, history, local_dir, provenance):
    from importer.historical_local import copy_councils
    from importer.import_local import import_tenant

    specs = {s["tenant"]: s for s in TENANTS}
    if set(specs) != {*HISTORICAL, "greenbaywi"} or specs["greenbaywi"]["provider"] != "civicclerk":
        raise ValueError("Review council coverage before using this local fallback")
    with closing(sqlite3.connect(db_path, uri=True)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("ATTACH DATABASE ? AS old", (history.as_uri() + "?mode=ro&immutable=1",))
        with db:
            copy_councils(db)
        db.execute("DETACH DATABASE old")
        with db:
            import_tenant(db, specs["greenbaywi"], local_dir)
            db.execute("INSERT INTO meta SELECT 'local_votes_through', MAX(date) FROM local_events")
            db.execute("INSERT INTO meta VALUES ('local_build', ?)", (json.dumps(provenance),))


def validate(db_path):
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("SQLite foreign key check failed")
        councils = {}
        for tenant in (*HISTORICAL, "greenbaywi"):
            record = db.execute("SELECT value FROM meta WHERE key = ?",
                                (f"local_coverage_{tenant}",)).fetchone()
            meetings, last = db.execute("SELECT COUNT(*), MAX(date) FROM local_events"
                                        " WHERE tenant = ?", (tenant,)).fetchone()
            votes, = db.execute("SELECT COUNT(*) FROM local_votes WHERE tenant = ?",
                                (tenant,)).fetchone()
            if not (record and meetings and votes):
                raise ValueError(f"Missing council records for {tenant}")
            coverage = json.loads(record[0])
            checked = coverage["checked_at"][:10]
            if ((tenant in HISTORICAL and checked != "2026-09-15")
                    or (tenant == "greenbaywi" and checked <= "2026-09-15")):
                raise ValueError(f"Unexpected council coverage date for {tenant}")
            councils[tenant] = {**coverage, "meetings": meetings, "last_meeting": last,
                                "votes": votes}
        return councils


def validation_report(path, provenance):
    councils = validate(path)
    return {
        **provenance, "councils": councils, "database_sha256": digest(path),
        "checks_passed": ["history_reconciliation", "importer.checks", "integrity_check",
                          "foreign_key_check"],
        "validated_at": datetime.now(UTC).isoformat(),
    }


def recover_existing(source, archive, output):
    """Repair a copy of the exact validated build without touching Docker or saved state."""
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent) as directory:
        root = Path(directory).resolve()
        stage = root / "candidate"
        stage.mkdir()
        candidate = stage / "wi-local.sqlite"
        history = root / "history.sqlite"
        shutil.copyfile(source / candidate.name, candidate)
        shutil.copyfile(archive, history)
        if digest(candidate) != REVIEWED_BUILD_SHA256 or digest(history) != HISTORY_SHA256:
            raise ValueError("Unexpected local build or archive digest")
        # The reviewed database already passed the seed floor. Require all its bills again.
        with closing(sqlite3.connect(candidate)) as db:
            counts = dict(db.execute("SELECT session_id, COUNT(*) FROM bills GROUP BY session_id"))
        floor = root / ".bill_counts.json"
        floor.write_text(json.dumps(counts), encoding="utf-8")
        provenance = reconcile(candidate, history, HISTORY_SHA256)
        failures = run_checks(candidate, floor)
        if failures:
            raise ValueError("\n".join(failures))
        report = validation_report(candidate, provenance)
        report["original_database_sha256"] = REVIEWED_BUILD_SHA256
        (stage / "validation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        stage.rename(output)


def import_database(root, finance, provenance, history, output, *, baseline=None):
    """Run the full import/enrichment sequence against verified, staged inputs."""
    local.prepare_stage(root, "import")
    # A cache miss must never trigger a source request, even outside Docker.
    (root / "scraper/source_policies.json").write_text('{"sources": {}}', encoding="utf-8")
    scratch = root.parent / ".private/nightly"
    scratch.mkdir(parents=True, exist_ok=True)
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TZ") if k in os.environ}
    env["HOME"] = str(scratch)
    db = root.parent / "data/wi.sqlite"
    db.parent.mkdir()
    (db.parent / ".bill_counts.json").write_text(json.dumps(finance["bill_counts"]),
                                                encoding="utf-8")
    steps = commands("import", root, "2026", finance) + commands("enrich", root, "2026", finance)
    if steps[-1][0] != "importer.checks":
        raise ValueError("Missing final integrity checks")
    for command in steps:
        name = command[0]
        if name in ("scraper.fetch_wec", "scraper.fetch_wec_results"):
            continue  # already collected and verified
        if not name.startswith("importer."):
            raise ValueError(f"Unexpected offline command {name}")
        print(f"Running {name}", flush=True)
        if name == "importer.import_local":
            import_councils(db, history, root / "_data/local", provenance)
            continue
        if name == "importer.checks":
            if baseline is None:
                provenance = reconcile(db, history, HISTORY_SHA256)
            else:
                verify_history(db, baseline, output / "history-verification.json")
        with (output / f"{name}.log").open("xb") as log:
            run_local_command([sys.executable, "-u", "-m", *command], 5 * 3600,
                              cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT)
    return db, provenance


def build(store, run_id, revision, archive, output):
    if any(output.iterdir()):
        raise ValueError("Use a fresh private output directory")
    with TemporaryDirectory() as directory:
        root = Path(directory) / "pipeline"
        root.mkdir()
        history = root.parent / "history.sqlite"
        shutil.copyfile(archive, history)
        if digest(history) != HISTORY_SHA256:
            raise StorageError("Unexpected September 15 archive digest")
        runner, finance = restore(store, root, run_id, revision)
        provenance = {
            "local_only": True, "finance_run_id": run_id, "collection_run_id": runner.run_id,
            "revision": revision, "finance_as_of": finance["finance_as_of"],
            "historical_councils": HISTORICAL, "historical_sha256": HISTORY_SHA256,
            "historical_calendar_included": False,
        }
        db, provenance = import_database(root, finance, provenance, history, output)

        print("Checking standalone SQLite database and council coverage", flush=True)
        pending = output / "wi-local.pending"
        try:
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as src:
                with closing(sqlite3.connect(pending)) as dest:
                    src.backup(dest)
            report = validation_report(pending, provenance)
            check_state(runner, finance)
            pending.rename(output / "wi-local.sqlite")
            (output / "validation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        finally:
            pending.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--build-local")
    modes.add_argument("--recover-existing", type=Path, metavar="LOCAL_BUILD_DIRECTORY")
    parser.add_argument("--pin")
    args = parser.parse_args()
    os.umask(0o077)
    if args.recover_existing:
        private = Path(__file__).resolve().parents[1] / ".private"
        output = private / "nightly-builds" / f"recovered-{time.time_ns()}"
        recover_existing(args.recover_existing, private / "deploy-failed.sqlite", output)
        print(f"Recovered database and report in {output}")
    else:
        if not args.pin:
            parser.error("--build-local requires --pin")
        build(LocalStore(Path("/state")), args.build_local, local.source_revision(args.pin),
              Path("/history.sqlite"), Path("/out"))
    print("Local database validated. Five councils retain September 15 data. Nothing published.")
