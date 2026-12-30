"""Seal private recovery inputs for an offline rebuild; never change active checkpoints."""
import argparse
import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import build_local
from collect_available import verified_progress
from importer.history import inventory, write_inventory
from importer.import_cfis import run as import_receipts
from importer.import_local import TABLES as LOCAL_TABLES
from importer.import_local import import_tenant
from importer.local_registry import TENANTS
from importer.retained_local import export_meetings
from nightly.archive import pack, unpack
from nightly.local import source_revision
from nightly.local_store import LocalStore, verify, verify_seed
from nightly.stages import READS, SOURCES
from nightly.storage import digest
from recover_local import restore_receipts
from resume_legistar import COMMUNITY_FIX

REFERENCE_SHA256 = "9d6115b87db99fc51ecb3bb37fd490cc706b7828350f3691471aff45036b51dd"


def normalize_receipts(folder, reference, history, as_of):
    """Apply the already reviewed recovery once to ordinary monthly source files."""
    with TemporaryDirectory() as directory:
        candidate = Path(directory) / "receipts.sqlite"
        shutil.copyfile(reference, candidate)
        import_receipts(folder, candidate)
        with closing(sqlite3.connect(candidate, uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("ATTACH DATABASE ? AS old", (history.resolve().as_uri() + "?mode=ro",))
            db.execute("ATTACH DATABASE ? AS reference",
                       (reference.resolve().as_uri() + "?mode=ro",))
            before = {row[0] for row in db.execute("SELECT id FROM contributions")}
            count = restore_receipts(db, as_of)
            for table in ("contributions", "cfis_committees"):
                if (db.execute(f"SELECT * FROM main.{table} EXCEPT SELECT * FROM reference.{table}"
                               " LIMIT 1").fetchone()
                        or db.execute(f"SELECT * FROM reference.{table} EXCEPT SELECT * FROM"
                                      f" main.{table} LIMIT 1").fetchone()):
                    raise ValueError("Normalized finance differs from the reviewed reference")
            missing = [dict(row) for row in db.execute("SELECT * FROM contributions ORDER BY id")
                       if row["id"] not in before]
        months = {}
        for row in missing:
            months.setdefault(row["date"][:7], []).append(row)
        files = {}
        for month, added in months.items():
            path = folder / f"tx-{month}.json"
            original = digest(path) if path.exists() else None
            existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            path.write_text(json.dumps([*existing, *added]), encoding="utf-8")
            files[path.name] = {"previous_sha256": original, "sha256": digest(path),
                                "restored_rows": len(added)}
        result = {"version": 1, "source_date": "2026-09-15", "source_sha256": digest(history),
                  "finance_as_of": as_of, "contributions": count, "files": files,
                  "format": "normalized monthly CFIS inputs; no new source collection"}
        (folder / "reconciliation.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return result


def copy_database(source, target, expected):
    if any(source.with_name(source.name + suffix).exists()
           and source.with_name(source.name + suffix).stat().st_size
           for suffix in ("-wal", "-journal")):
        raise ValueError("Use a closed, self-contained historical database")
    shutil.copyfile(source, target)
    if digest(target) != expected:
        raise ValueError("Unexpected database digest")


def verify_inputs(package, expected_digest):
    manifest = package / "manifest.json"
    if digest(manifest) != expected_digest:
        raise ValueError("Input manifest digest mismatch")
    doc = verify_seed(manifest)
    if "history" not in doc:
        raise ValueError("Missing recovered historical baseline")
    if (doc.get("historical_database", {}).get("sha256") != build_local.HISTORY_SHA256
            or doc.get("reconciliation", {}).get("finance_as_of") != "2026-12-22"
            or doc["reconciliation"].get("source_sha256") != build_local.HISTORY_SHA256
            or doc["reconciliation"].get("reference_sha256") != REFERENCE_SHA256):
        raise ValueError("Unexpected historical archive, reference binding or frozen finance date")
    verify(package / "historical.sqlite", doc["historical_database"])
    return doc


def validate_council_inputs(folder, reference):
    """Verify the merged council inputs before any package is sealed."""
    with TemporaryDirectory() as directory:
        with closing(sqlite3.connect(Path(directory) / "council.sqlite", uri=True)) as db, db:
            db.executescript((Path(__file__).parent / "importer/schema.sql").read_text())
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("ATTACH DATABASE ? AS reference",
                       (reference.resolve().as_uri() + "?mode=ro",))
            spec = next(spec for spec in TENANTS if spec["tenant"] == "greenbaywi")
            import_tenant(db, spec, folder)
            for table in LOCAL_TABLES:
                before = f"SELECT * FROM reference.{table} WHERE tenant='greenbaywi'"
                after = f"SELECT * FROM main.{table} WHERE tenant='greenbaywi'"
                if (db.execute(before + " EXCEPT " + after).fetchone()
                        or db.execute(after + " EXCEPT " + before).fetchone()):
                    raise ValueError(f"Reconciled council input differs from reference: {table}")
            for key in ("local_coverage_greenbaywi", "local_roster_greenbaywi"):
                actual = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
                expected = db.execute("SELECT value FROM reference.meta WHERE key=?", (key,))
                if actual != expected.fetchone():
                    raise ValueError("Reconciled council coverage or roster metadata changed")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Reconciled council relationships failed validation")


def prepare(store, run_id, reference, history, output, pin):
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory() as directory, TemporaryDirectory(dir=output.parent) as staging:
        root = Path(directory) / "pipeline"
        root.mkdir()
        stage = Path(staging) / "package"
        stage.mkdir()
        historical = stage / "historical.sqlite"
        reviewed = root.parent / "reference.sqlite"
        copy_database(history, historical, build_local.HISTORY_SHA256)
        copy_database(reference, reviewed, REFERENCE_SHA256)
        runner, finance = build_local.restore(store, root, run_id, COMMUNITY_FIX[1])
        _, generation = store.read_json(f"parser-state/checkpoints/runs/{run_id}/"
                                        "finance-committees.json")
        refs, pending, _ = verified_progress(runner, finance, generation)
        if pending:
            raise ValueError("Missing collection inputs")
        reconciled = normalize_receipts(root / "_data/cfis", reviewed, historical,
                                        finance["finance_as_of"])
        local_root = root.parent / "local-input"
        unpack(store.source(refs["local"]), "local", local_root, refs["local"]["expanded_bytes"])
        shutil.copytree(root / "_data/local/greenbaywi", local_root / "local/greenbaywi",
                        dirs_exist_ok=True)
        retained = export_meetings(historical, "greenbaywi", [9710, 9722],
                                   build_local.HISTORY_SHA256)
        (local_root / "local/greenbaywi/retained-meetings.json").write_text(
            json.dumps(retained), encoding="utf-8")
        validate_council_inputs(local_root / "local", reviewed)
        prefix = "parser-state/seed/reconciled-" + REFERENCE_SHA256[:12] + "/"
        bundles = {}
        for name in SOURCES:
            target = stage / f"{name}.tar.gz"
            expanded = refs[name]["expanded_bytes"]
            if name in ("cfis", "local"):
                source = root / "_data/cfis" if name == "cfis" else local_root / "local"
                expanded = pack(source, name, target)
            else:
                shutil.copyfile(store.source(refs[name]), target)
                verify(target, refs[name])
            sha = digest(target)
            bundles[name] = {"object": prefix + target.name, "sha256": sha,
                             "generation": str(int(sha, 16)), "bytes": target.stat().st_size,
                             "expanded_bytes": expanded}
        baseline = stage / "history.json.gz"
        expanded = write_inventory(inventory(reviewed), baseline)
        sha = digest(baseline)
        reconciliation = {**reconciled, "reference_sha256": REFERENCE_SHA256,
                          "finance_run_id": run_id, "collection_run_id": runner.run_id,
                          "collection_revision": COMMUNITY_FIX[1],
                          "finance_revision": finance["revision"],
                          "finance_generation": generation, "input_refs": refs,
                          "greenbaywi": {"event_ids": [9710, 9722],
                                         "source_checked_at": retained["source_checked_at"]}}
        doc = {"version": 1, "revision": source_revision(pin), "bundles": bundles,
               "bill_counts": finance["bill_counts"], "reconciliation": reconciliation,
               "history": {"object": prefix + baseline.name, "sha256": sha,
                           "generation": str(int(sha, 16)), "bytes": baseline.stat().st_size,
                           "expanded_bytes": expanded},
               "historical_database": {"sha256": build_local.HISTORY_SHA256,
                                       "bytes": historical.stat().st_size}}
        manifest = stage / "manifest.json"
        manifest.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        manifest_sha = digest(manifest)
        verify_inputs(stage, manifest_sha)
        build_local.check_state(runner, finance)
        (stage / "manifest.sha256").write_text(manifest_sha + "\n", encoding="utf-8")
        stage.rename(output)
        print(f"Reconciled inputs sealed. Manifest SHA256: {manifest_sha}", flush=True)


def build(package, expected_digest, output, pin):
    if output.exists():
        raise FileExistsError(output)
    doc = verify_inputs(package, expected_digest)
    output.mkdir()
    with TemporaryDirectory() as directory:
        root = Path(directory) / "pipeline"
        root.mkdir()
        for name in dict.fromkeys((*READS["import"], *READS["enrich"])):
            if name == "database":
                continue
            unpack(package / f"{name}.tar.gz", name, root / "_data",
                   doc["bundles"][name]["expanded_bytes"])
        history = root.parent / "history.sqlite"
        copy_database(package / "historical.sqlite", history, build_local.HISTORY_SHA256)
        recovery = doc["reconciliation"]
        provenance = {"local_only": True, "finance_run_id": recovery["finance_run_id"],
                      "collection_run_id": recovery["collection_run_id"],
                      "revision": recovery["collection_revision"],
                      "finance_as_of": recovery["finance_as_of"],
                      "historical_councils": build_local.HISTORICAL,
                      "historical_sha256": build_local.HISTORY_SHA256,
                      "historical_calendar_included": False,
                      "reconciled_inputs_sha256": expected_digest,
                      "rebuild_revision": source_revision(pin),
                      "post_import_repair": False}
        context = {**doc, "finance_as_of": recovery["finance_as_of"]}
        database, provenance = build_local.import_database(
            root, context, provenance, history, output, baseline=package / "history.json.gz")
        pending = output / "wi-local.pending"
        try:
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as src:
                with closing(sqlite3.connect(pending)) as dest:
                    src.backup(dest)
            report = build_local.validation_report(pending, provenance)
            report["checks_passed"].append("recovered_record_inventory")
            report["reference_sha256"] = recovery["reference_sha256"]
            verify_inputs(package, expected_digest)
            pending.rename(output / "wi-local.sqlite")
            (output / "validation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        finally:
            pending.unlink(missing_ok=True)
    print("Complete offline rebuild passed; original checkpoints remain unchanged.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    prep = actions.add_parser("prepare")
    prep.add_argument("--store", type=Path, required=True)
    prep.add_argument("--run-id", required=True)
    prep.add_argument("--reference", type=Path, required=True)
    prep.add_argument("--history", type=Path, required=True)
    rebuild = actions.add_parser("build")
    rebuild.add_argument("--inputs", type=Path, required=True)
    rebuild.add_argument("--manifest-sha256", required=True)
    for command in (prep, rebuild):
        command.add_argument("--output", type=Path, required=True)
        command.add_argument("--pin", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "prepare":
        prepare(LocalStore(args.store), args.run_id, args.reference, args.history,
                args.output, args.pin)
    else:
        build(args.inputs, args.manifest_sha256, args.output, args.pin)


if __name__ == "__main__":
    main()
