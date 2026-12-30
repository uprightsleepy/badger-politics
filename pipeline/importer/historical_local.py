"""Explicit September council inputs for the reviewed local recovery."""
import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from importer.local_registry import TENANTS

SOURCE_SHA256 = "f622b593a3e75458fa9bea70dc67756a70596e608c338f41ab0315c79ab6069f"
HISTORICAL = ("cityofappleton", "madison", "milwaukee", "waukesha", "westalliswi")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_source(path):
    if (path.is_symlink() or any(Path(str(path) + suffix).exists()
                               and Path(str(path) + suffix).stat().st_size
                               for suffix in ("-wal", "-journal"))
            or digest(path) != SOURCE_SHA256):
        raise ValueError("Historical source differs from the reviewed standalone archive")


def input_digest(folder):
    """A later refresh must be reviewed, never silently replaced by old rows."""
    records = {}
    for tenant in HISTORICAL:
        root = folder / tenant
        if root.is_symlink():
            raise ValueError("Unexpected link in historical council inputs")
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise ValueError("Unexpected link in historical council inputs")
            if path.is_file():
                records[path.relative_to(folder).as_posix()] = digest(path)
    path = folder / "profiles.json"
    profiles = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(profiles, dict) or not isinstance(profiles.get("_refresh", {}), dict):
        raise ValueError("Invalid historical profile inputs")
    records["profiles"] = {tenant: {"profiles": profiles.get(tenant),
                                    "refresh": profiles.get("_refresh", {}).get(tenant)}
                           for tenant in HISTORICAL}
    return hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()


def seal(folder, source):
    target = folder / "historical.sqlite"
    manifest = folder / "historical-councils.json"
    if target.exists() or manifest.exists():
        raise FileExistsError("Historical council inputs already exist")
    check_source(source)
    fingerprint = input_digest(folder)
    shutil.copyfile(source, target)
    check_source(target)
    doc = {"version": 1, "source_sha256": SOURCE_SHA256, "source_date": "2026-09-15",
           "tenants": list(HISTORICAL), "input_sha256": fingerprint}
    manifest.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def verify(folder):
    path = folder / "historical-councils.json"
    if path.is_symlink() or path.stat().st_size > 1024**2:
        raise ValueError("Invalid historical council manifest")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(doc, dict) or doc.get("version") != 1
            or doc.get("tenants") != list(HISTORICAL)
            or doc.get("source_sha256") != SOURCE_SHA256
            or doc.get("source_date") != "2026-09-15"
            or doc.get("input_sha256") != input_digest(folder)):
        raise ValueError("Historical council inputs changed; review the source update")
    check_source(folder / "historical.sqlite")
    return doc


def copy_councils(db):
    """The caller attaches the approved source as old and owns the transaction."""
    from importer.import_local import TABLES

    placeholders = ",".join("?" for _ in HISTORICAL)
    for table in reversed(TABLES):
        if table == "local_upcoming":
            continue
        if (db.execute(f"PRAGMA main.table_info({table})").fetchall()
                != db.execute(f"PRAGMA old.table_info({table})").fetchall()):
            raise ValueError(f"Historical schema mismatch for {table}")
        db.execute(f"INSERT INTO main.{table} SELECT * FROM old.{table}"
                   f" WHERE tenant IN ({placeholders})", HISTORICAL)
    for tenant in HISTORICAL:
        db.execute("INSERT INTO main.meta SELECT key, value FROM old.meta WHERE key IN (?, ?)",
                   (f"local_coverage_{tenant}", f"local_profiles_{tenant}"))


def run(folder, db_path):
    from importer.import_local import TABLES, import_tenant, profile_refresh

    provenance = verify(folder)
    refresh = profile_refresh(folder)
    specs = {spec["tenant"]: spec for spec in TENANTS}
    if set(specs) != {*HISTORICAL, "greenbaywi"} or specs["greenbaywi"]["provider"] != "civicclerk":
        raise ValueError("Review council coverage before using historical inputs")
    with closing(sqlite3.connect(db_path, uri=True)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("ATTACH DATABASE ? AS old",
                   ((folder / "historical.sqlite").resolve().as_uri() + "?mode=ro",))
        with db:
            for table in TABLES:
                db.execute(f"DELETE FROM {table}")
            db.execute("DELETE FROM meta WHERE key LIKE 'local_%'")
            copy_councils(db)
            if "greenbaywi" in refresh:
                db.execute("INSERT INTO meta VALUES ('local_profiles_greenbaywi', ?)",
                           (json.dumps(refresh["greenbaywi"]),))
            import_tenant(db, specs["greenbaywi"], folder)
            db.execute("INSERT INTO meta SELECT 'local_votes_through', MAX(date) FROM local_events")
            db.execute("INSERT INTO meta VALUES ('local_historical_inputs', ?)",
                       (json.dumps(provenance),))
            verify(folder)
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Historical council relationships failed validation")
    print("Imported approved historical councils and current Green Bay inputs")


def main(argv):
    parser = argparse.ArgumentParser(description="Verify approved retained council inputs offline")
    parser.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    verify(args.folder)
    print("Verified September 15 council inputs; no source requests or freshness changes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
