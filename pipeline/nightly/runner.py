"""Checkpoint protocol shared by the CLI and offline failure-path tests."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from importer.history import inventory, verify_history, write_inventory
from nightly.archive import MAX_EXPANDED, pack, unpack
from nightly.finance import coverage_gaps, months_for, require_complete
from nightly.stages import READS, SOURCES, STAGES, WRITES
from nightly.storage import Conflict, digest

PREFIX = "parser-state/"
LATEST = PREFIX + "latest.json"
LOCK = PREFIX + "lock.json"
MAX_STATE = 1024**3
MAX_DOWNLOAD = 50 * 1024**3 // 30


def recovery_refs(doc: dict) -> list[dict]:
    refs = [*doc["bundles"].values()]
    if "snapshot" in doc:
        refs.append(doc["snapshot"])
    if "history" in doc:
        refs.append(doc["history"])
    return [ref for ref in refs if not ref["object"].startswith(PREFIX + "seed/")]


def source_path(root: Path, name: str) -> Path:
    if name == "scraper_cache":
        return root / "vendor/openstates-scrapers/_cache"
    return root / "_data" / name


def validate_bundle(name: str, ref: dict):
    obj = ref.get("object", "")
    if (not obj.startswith((PREFIX + "seed/", PREFIX + "checkpoints/"))
            or not re.fullmatch(r"[a-zA-Z0-9_./-]+", obj) or ".." in obj.split("/")
            or not re.fullmatch(r"[0-9]+", str(ref.get("generation", "")))
            or not re.fullmatch(r"[0-9a-f]{64}", ref.get("sha256", ""))
            or not 0 < ref.get("bytes", 0) <= MAX_STATE
            or not 0 <= ref.get("expanded_bytes", -1) <= MAX_EXPANDED):
        raise ValueError(f"Invalid bundle descriptor: {name}")


def validate_snapshot(ref: dict):
    if (not isinstance(ref, dict)
            or any(not isinstance(ref.get(key), str)
                   for key in ("object", "generation", "sha256"))
            or not re.fullmatch(r"snapshots/wi-[\w-]+\.sqlite\.gz", ref["object"])
            or not re.fullmatch(r"\d+", ref["generation"])
            or not re.fullmatch(r"[a-f0-9]{64}", ref["sha256"])
            or type(ref.get("bytes")) is not int or not 0 < ref["bytes"] <= MAX_STATE):
        raise ValueError("Invalid published snapshot descriptor")


def validate_manifest(doc: dict):
    if doc.get("version") != 1 or set(doc.get("bundles", {})) - {*SOURCES, "database"}:
        raise ValueError("Unknown checkpoint format or source bundle")
    if not set(SOURCES).issubset(doc["bundles"]):
        raise ValueError("Source manifest is incomplete; seed all source directories")
    counts = doc.get("bill_counts")
    if not isinstance(counts, dict) or not counts or any(
        not isinstance(value, int) or value < 0 for value in counts.values()
    ):
        raise ValueError("Missing bill-count baseline; never reset the historical integrity gate")
    for name, ref in doc["bundles"].items():
        validate_bundle(name, ref)
    if "history" in doc:
        validate_bundle("history", doc["history"])
    if sum(ref["bytes"] for name, ref in doc["bundles"].items()
           if name != "database") + doc.get("history", {}).get("bytes", 0) > MAX_STATE:
        raise ValueError("Compressed source state exceeds 1 GiB budget")


class Runner:
    def __init__(self, store, root: Path, run_id: str, revision: str, execution: str):
        if not re.fullmatch(r"[0-9]+", run_id) or not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Run ID and revision must be immutable GitHub identifiers")
        if not re.fullmatch(r"[0-9]+-[0-9]+", execution):
            raise ValueError("Invalid execution identifier")
        self.store, self.root = store, root
        self.run_id, self.revision, self.execution = run_id, revision, execution
        self.scratch = root.parent / ".private" / "nightly"
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.context = self.scratch / "context.json"
        self.run_prefix = f"{PREFIX}checkpoints/runs/{run_id}/"
        if store is not None:
            store.reserve_retry = self.reserve_download

    def check_download_budget(self, amount):
        """Check the durable ledger without charging work that has not started."""
        self.check_lock()
        prefix = self.run_prefix + "downloads/"
        used = 0
        for name in self.store.list_names(prefix):
            receipt, _ = self.store.read_json(name)
            value = receipt.get("bytes")
            if (receipt.get("run_id") != self.run_id or receipt.get("revision") != self.revision
                    or type(value) is not int or value < 0):
                raise ValueError("Invalid transfer budget reservation")
            used += value
        if used + amount > MAX_DOWNLOAD:
            raise ValueError("Run transfer budget exhausted; review before retrying")
        return used + amount

    def reserve_download(self, amount):
        """Persist reservations before transfer; retries/restarts cannot reset the cap."""
        projected = self.check_download_budget(amount)
        prefix = self.run_prefix + "downloads/"
        self.store.put_json(prefix + f"{self.execution}-{uuid4().hex}.json",
                            {"run_id": self.run_id, "revision": self.revision, "bytes": amount},
                            self.scratch)
        return projected

    def acquire(self):
        try:
            self.store.put_json(LOCK, {"execution": self.execution, "run_id": self.run_id,
                                      "revision": self.revision,
                                      "repository": os.environ.get("GITHUB_REPOSITORY"),
                                      "acquired_at": datetime.now(UTC).isoformat()}, self.scratch)
        except Conflict:
            self.check_lock()

    def check_lock(self):
        lock, _ = self.store.read_json(LOCK)
        if lock.get("execution") != self.execution:
            raise Conflict("Another execution owns the parser lock; recover it explicitly")

    def release(self):
        try:
            lock, generation = self.store.read_json(LOCK)
        except FileNotFoundError:
            return
        if lock.get("execution") == self.execution:
            self.store.delete(LOCK, generation)

    def adopt_history(self, database: Path, expected_sha: str, expected_generation: str,
                      reason: str):
        """Explicit, generation-bound migration; never trust a new candidate as history."""
        self.check_lock()
        if (not re.fullmatch(r"[0-9a-f]{64}", expected_sha) or not reason.strip()
                or digest(database) != expected_sha):
            raise ValueError("Adoption requires the exact reviewed database and a reason")
        doc, generation = self.store.read_json(LATEST)
        validate_manifest(doc)
        approval = {"sha256": expected_sha, "previous_generation": expected_generation,
                    "reason": reason, "revision": self.revision}
        if doc.get("history_adoption") == approval and "history" in doc:
            self.reconcile_holds()
            return
        if generation != expected_generation:
            raise Conflict("The reviewed manifest changed before history adoption")
        if "history" in doc:
            raise ValueError("History already exists; use a reviewed correction instead")
        def verify_source():
            for suffix in ("-wal", "-journal"):
                sidecar = Path(str(database) + suffix)
                if sidecar.exists() and sidecar.stat().st_size:
                    raise ValueError("Adoption requires a self-contained reviewed SQLite export")
            if digest(database) != expected_sha:
                raise ValueError("Reviewed database changed during adoption")

        verify_source()
        with TemporaryDirectory(dir=self.scratch) as directory:
            snapshot = Path(directory) / "reviewed.sqlite"
            shutil.copyfile(database, snapshot)
            if digest(snapshot) != expected_sha:
                raise ValueError("Reviewed database changed while copying")
            verify_source()
            baseline = inventory(snapshot)
            if digest(snapshot) != expected_sha:
                raise ValueError("Reviewed database copy changed during inventory")
            verify_source()
        counts = baseline["groups"]["bills"]
        if any(counts.get(session, {}).get("rows", 0) < count
               for session, count in doc["bill_counts"].items()):
            raise ValueError("Reviewed baseline is below the existing bill-count baseline")
        target = self.scratch / "history-adoption.json.gz"
        expanded = write_inventory(baseline, target)
        name = self.run_prefix + f"baseline-{self.execution}.json.gz"
        try:
            ref = self.store.upload(name, target)
        except Conflict:
            meta = self.store.metadata(name)
            ref = {"object": name, "generation": str(meta["generation"]),
                   "sha256": meta.get("sha256", meta.get("metadata", {}).get("sha256")),
                   "bytes": int(meta.get("bytes", meta.get("size", 0)))}
            if ref["sha256"] != digest(target) or ref["bytes"] != target.stat().st_size:
                raise
        doc["history"] = {**ref, "expanded_bytes": expanded}
        doc["history_adoption"] = approval
        validate_manifest(doc)
        self.check_lock()
        self.prepare_retention([doc["history"]], suffix="-adoption")
        self.store.hold(doc["history"], True)
        self.store.put_json(LATEST, doc, self.scratch, generation)
        self.reconcile_holds()

    def load(self, name: str) -> dict:
        document, _ = self.store.read_json(name)
        validate_manifest(document)
        return document

    def same_run(self, doc: dict):
        if doc.get("run_id") != self.run_id or doc.get("revision") != self.revision:
            raise ValueError("Resume requires the original run ID and exact source revision")

    def current_base(self, doc: dict):
        latest, generation = self.store.read_json(LATEST)
        if latest.get("run_id") == self.run_id:
            self.same_run(latest)
            return True
        if generation != doc["base_generation"]:
            raise Conflict("A newer successful run exists; stale checkpoints cannot be resumed")
        return False

    def receipt(self, stage: str) -> dict:
        return {"stage": stage, "revision": self.revision, "execution": self.execution}

    def log_name(self, stage: str) -> str:
        return stage

    def finance_plan(self) -> dict:
        latest, _ = self.store.read_json(LATEST)
        if latest.get("run_id") == self.run_id:
            validate_manifest(latest)
            self.same_run(latest)
            require_complete(latest)
            return latest
        doc = self.load(self.run_prefix + "finance-audit.json")
        self.same_run(doc)
        self.current_base(doc)
        if doc.get("stage") != "finance-audit":
            raise ValueError("Finance preparation has not completed")
        months_for(doc)
        return doc

    def load_finance_month(self, doc: dict, month: str) -> dict:
        if month not in months_for(doc):
            raise ValueError("Unexpected finance month")
        receipt, _ = self.store.read_json(self.run_prefix + f"months/{month}.json")
        self.same_run(receipt)
        if (receipt.get("version") != 1 or receipt.get("stage") != "finance-month"
                or receipt.get("month") != month
                or receipt.get("base_generation") != doc["base_generation"]
                or receipt.get("finance_as_of") != doc["finance_as_of"]):
            raise ValueError("Monthly finance checkpoint does not match this run's plan")
        ref = receipt["bundle"]
        validate_bundle("cfis", ref)
        if not ref["object"].startswith(self.run_prefix + f"months/{month}-"):
            raise ValueError("Monthly finance bundle belongs to a different month/run")
        return ref

    def build_plan(self, latest, generation):
        from nightly.adoption import validate_adopted
        from nightly.local_store import LocalStore

        if (not isinstance(self.store, LocalStore) or not latest.get("input_adoption")
                or not isinstance(latest.get("offline_finance"), dict)):
            raise ValueError("Offline build requires explicitly adopted local inputs")
        name = self.run_prefix + "plan.json"
        try:
            planned = self.load(name)
        except FileNotFoundError:
            planned = None
        if planned:
            self.same_run(planned)
            self.current_base(planned)
            if not planned.get("offline_build"):
                raise ValueError("An existing collection plan cannot become an offline build")
            self.validate_replay(planned, None)
            return planned
        validate_adopted(self.store, latest)
        self.store.verify_manifest(latest)
        require_complete(latest["offline_finance"])
        doc = copy.deepcopy(latest)
        for key in ("snapshot", "completed_at", "stage"):
            doc.pop(key, None)
        now = datetime.now(UTC)
        doc.update(doc["offline_finance"])
        doc.update(run_id=self.run_id, revision=self.revision, base_generation=generation,
                   started_at=now.strftime("%Y-%m-%dT%H%M%S"), planned_at=now.isoformat(),
                   downloaded_bytes=0, offline_build=True)
        self.store.put_json(name, doc, self.scratch)
        return doc

    def validate_replay(self, doc, completed_stage):
        from nightly.adoption import FINANCE_FIELDS, validate_adopted

        latest, _ = self.store.read_json(LATEST)
        validate_adopted(self.store, latest)
        self.same_run(doc)
        self.current_base(doc)
        require_complete(doc)
        if (doc.get("offline_build") is not True or any(
            doc.get(key) != value for key, value in latest.items()
            if key not in ("revision", "bundles", "history")
        ) or any(doc.get(key) != latest["offline_finance"].get(key) for key in FINANCE_FIELDS)):
            raise ValueError("Offline replay source or finance evidence differs from adoption")
        outputs = {}
        if completed_stage in ("import", "enrich"):
            outputs.update(dict.fromkeys(WRITES["import"], "import"))
        if completed_stage == "enrich":
            outputs.update(dict.fromkeys(WRITES["enrich"], "enrich"))
        if set(doc["bundles"]) != set(latest["bundles"]) | set(outputs):
            raise ValueError("Offline replay source inventory changed")
        prefix = re.escape(self.run_prefix)
        execution = re.escape(self.run_id) + r"-\d+"
        for name, ref in doc["bundles"].items():
            if name in outputs:
                pattern = prefix + outputs[name] + "-" + execution + "-" + name + r"\.tar\.gz"
                if not re.fullmatch(pattern, ref["object"]):
                    raise ValueError("Offline replay output belongs to a different source run")
            elif ref != latest["bundles"][name]:
                raise ValueError("Offline replay source bundle differs from adoption")
        if completed_stage == "enrich":
            if (not re.fullmatch(prefix + "history-" + execution + r"\.json\.gz",
                                 doc["history"]["object"])
                    or not re.fullmatch(prefix + "validated-" + execution + r"\.sqlite\.gz",
                                        doc.get("snapshot", {}).get("object", ""))):
                raise ValueError("Offline replay validation outputs belong to a different run")
        elif doc["history"] != latest["history"]:
            raise ValueError("Offline replay historical baseline differs from adoption")

    def restore(self, stage: str, *, collection_only=False, build_only=False) -> bool:
        if build_only and (stage != "import" or collection_only):
            raise ValueError("Offline build starts at import only")
        if collection_only and stage not in ("community", "federal"):
            raise ValueError("Independent recovery is limited to community/federal collectors")
        self.check_lock()
        latest, generation = self.store.read_json(LATEST)
        validate_manifest(latest)
        if latest.get("run_id") == self.run_id:
            self.same_run(latest)
            return False  # Idempotent rerun after successful publication.
        if "history" not in latest:
            raise ValueError("Missing history baseline; explicitly adopt a reviewed database first")
        try:
            cached = self.load(self.run_prefix + stage + ".json")
        except FileNotFoundError:
            cached = None
        if cached:
            self.same_run(cached)
            self.current_base(cached)
            if cached.get("stage") != stage:
                raise ValueError("Checkpoint stage mismatch")
            if build_only and not cached.get("offline_build"):
                raise ValueError("A collection checkpoint cannot become an offline build")
            if cached.get("offline_build"):
                self.validate_replay(cached, stage)
            return False
        position = STAGES.index(stage)
        if build_only:
            doc = self.build_plan(latest, generation)
        elif collection_only:
            doc = self.load(self.run_prefix + "plan.json")
            for earlier in STAGES[:position]:
                try:
                    completed = self.load(self.run_prefix + earlier + ".json")
                except FileNotFoundError:
                    continue
                self.same_run(completed)
                self.current_base(completed)
                doc = completed
            self.same_run(doc)
            self.current_base(doc)
            if stage == "community":
                # Profiles consume the refreshed people bundle, unlike finance/federal.
                self.load(self.run_prefix + "legislature.json")
            doc["collection_only"] = True
        elif position:
            doc = self.load(self.run_prefix + STAGES[position - 1] + ".json")
            self.same_run(doc)
            self.current_base(doc)
            if doc.get("stage") != STAGES[position - 1]:
                raise ValueError("Checkpoint stages must execute in order")
            if doc.get("offline_build"):
                if stage != "enrich":
                    raise ValueError("Offline replay cannot resume as source collection")
                self.validate_replay(doc, "import")
        else:
            doc = copy.deepcopy(latest)
            for key in ("snapshot", "completed_at", "finance_completed_months",
                        "finance_backfill", "input_adoption", "offline_finance"):
                doc.pop(key, None)
            now = datetime.now(UTC)
            doc.update(run_id=self.run_id, revision=self.revision, base_generation=generation,
                       started_at=now.strftime("%Y-%m-%dT%H%M%S"),
                       finance_as_of=now.date().isoformat(),
                       downloaded_bytes=0)
            months_for(doc)
            plan_name = self.run_prefix + "plan.json"
            try:
                planned = self.load(plan_name)
            except FileNotFoundError:
                doc["planned_at"] = now.isoformat()
                self.store.put_json(plan_name, doc, self.scratch)
            else:
                self.same_run(planned)
                self.current_base(planned)
                if planned.get("offline_build"):
                    raise ValueError("An offline replay cannot resume as source collection")
                doc = planned
        if not collection_only and position > STAGES.index("finance-committees"):
            require_complete(doc)
        month_refs = {month: self.load_finance_month(doc, month) for month in months_for(doc)} \
            if stage == "finance-committees" else {}
        from nightly.progress import cache_progress, load_progress
        from nightly.stages import configured_cycle
        doc["stage"] = stage
        doc.pop("progress_restored", None)
        self.context.write_text(json.dumps(doc), encoding="utf-8")
        progress, completed_refs = load_progress(
            self, stage, configured_cycle(doc["finance_as_of"]))
        restored_refs = {**doc["bundles"], **completed_refs}
        required = READS[stage]
        download = (sum(restored_refs[name]["bytes"] for name in required)
                    + sum(ref["bytes"] for ref in month_refs.values())
                    + (doc["history"]["bytes"] if stage == "enrich" else 0))
        if doc["downloaded_bytes"] + download > MAX_DOWNLOAD:
            raise ValueError("Projected nightly downloads exceed 50 GiB/month; review shard sizing")
        self.check_download_budget(download)
        self.root.joinpath("_data").mkdir(exist_ok=True)
        for name in required:
            ref = restored_refs[name]
            target = self.scratch / f"{name}.tar.gz"
            self.reserve_download(ref["bytes"])
            self.store.download(ref, target)
            unpack(target, name, self.root / "_data", ref["expanded_bytes"])
            target.unlink()
        for month, ref in month_refs.items():
            target = self.scratch / f"{month}.tar.gz"
            self.reserve_download(ref["bytes"])
            self.store.download(ref, target)
            unpack(target, "cfis", self.scratch / "finance-months" / month, ref["expanded_bytes"])
            target.unlink()
        if stage == "enrich":
            self.reserve_download(doc["history"]["bytes"])
            self.store.download(doc["history"], self.scratch / "history-baseline.json.gz")
        if "scraper_cache" in required:
            cache = source_path(self.root, "scraper_cache")
            if cache.exists():
                raise ValueError("Refusing to replace an existing scraper cache")
            cache.parent.mkdir(parents=True, exist_ok=True)
            (self.root / "_data/scraper_cache").rename(cache)
        if "database" in required:
            self.root.parent.joinpath("data").mkdir(exist_ok=True)
            target = self.root.parent / "data/wi.sqlite"
            if target.exists():
                raise ValueError("Refusing to replace an existing working SQLite file")
            shutil.copyfile(self.root / "_data/database/wi.sqlite", target)
            (target.parent / ".bill_counts.json").write_text(
                json.dumps(doc["bill_counts"]), encoding="utf-8")
        doc["downloaded_bytes"] = self.check_download_budget(0)
        doc["stage"] = stage
        cache_progress(progress)
        doc["progress_restored"] = stage
        self.context.write_text(json.dumps(doc), encoding="utf-8")
        return True

    def checkpoint_context(self, stage: str) -> dict:
        self.check_lock()
        doc = json.loads(self.context.read_text(encoding="utf-8"))
        self.same_run(doc)
        self.current_base(doc)
        if doc.get("collection_only"):
            raise ValueError("Independent collector receipts cannot complete a pipeline stage")
        receipt = json.loads((self.scratch / "success.json").read_text(encoding="utf-8"))
        if receipt != self.receipt(stage):
            raise ValueError("Stage did not complete successfully in this execution")
        if doc["stage"] != stage:
            raise ValueError("Stage mismatch")
        if doc.get("offline_build"):
            if stage not in ("import", "enrich"):
                raise ValueError("Offline replay cannot checkpoint collection")
            self.validate_replay(doc, "import" if stage == "enrich" else None)
        return doc

    def checkpoint(self, stage: str):
        doc = self.checkpoint_context(stage)
        checks = doc.setdefault("source_checks", {})
        from nightly.progress import Progress
        from nightly.stages import configured_cycle, historical_councils
        cycle = configured_cycle(doc["finance_as_of"])
        progress = (Progress(self, stage, cycle)
                    if stage in ("legislature", "community", "federal") else None)
        retained = doc.get("source_retention", {})
        if not isinstance(retained, dict):
            raise ValueError("Invalid retained source evidence")
        keep_councils = stage == "community" and historical_councils(doc)
        if keep_councils:
            from importer.historical_local import verify

            retained["local"] = {**verify(self.root / "_data/local"),
                                 "reason": "Approved historical councils; Legistar held"}
            green_bay = ["scraper.fetch_local_votes", "--tenant", "greenbaywi"]
            completed = [unit["checked_at"] for unit in progress.done.values()
                         if unit["command"] == green_bay]
            if completed:
                checks["local:greenbaywi"] = datetime.fromtimestamp(min(completed), UTC).isoformat()
        elif stage == "community":
            retained.pop("local", None)
        year = date.fromisoformat(doc["finance_as_of"]).year
        keep_wec = stage == "import" and not doc.get("offline_build") and int(cycle) < year
        if keep_wec:
            retained["wec"] = {"data_cycle": cycle, "upcoming_cycle": str(year + year % 2),
                               "reason": "Off-year: retained reviewed candidate/referendum files"}
        elif stage == "import" and not doc.get("offline_build"):
            retained.pop("wec", None)
        if stage == "finance-committees":
            retained.pop("cfis", None)
        if retained or "source_retention" in doc:
            doc["source_retention"] = retained
        if stage == "import":
            finance_date = (date.fromisoformat(retained["cfis"]["finance_as_of"]).isoformat()
                            if "cfis" in retained else None)
            with closing(sqlite3.connect(self.root.parent / "data/wi.sqlite")) as db, db:
                db.execute("DELETE FROM meta WHERE key='finance_retained_as_of'")
                if finance_date:
                    db.execute("INSERT INTO meta VALUES ('finance_retained_as_of', ?)",
                               (finance_date,))
        for name in WRITES[stage]:
            # Combining saved finance files is not a new source check.
            if (not doc.get("offline_build") and name != "database"
                    and stage != "finance-committees" and not (keep_councils and name == "local")
                    and not (keep_wec and name == "wec")):
                completed = [unit["checked_at"] for unit in progress.done.values()
                             if name in unit["outputs"]] if progress else []
                checks[name] = (datetime.fromtimestamp(min(completed), UTC).isoformat()
                                if completed else datetime.now(UTC).isoformat())
        if stage == "enrich":
            approval = self.root / "importer/history-correction.json"
            accepted = verify_history(
                self.root.parent / "data/wi.sqlite", self.scratch / "history-baseline.json.gz",
                self.scratch / "history-report.json",
                approval=approval if approval.exists() else None)
            target = self.scratch / "history.json.gz"
            expanded = write_inventory(accepted, target)
            doc["history"] = {**self.store.upload(
                self.run_prefix + f"history-{self.execution}.json.gz", target),
                "expanded_bytes": expanded}
        if stage == "finance-audit":
            # The archive is on disk here: freeze the coverage gaps into the plan.
            doc["finance_backfill"] = coverage_gaps(
                self.root / "_data/cfis", date.fromisoformat(doc["finance_as_of"]))
        if stage == "finance-committees":
            marker = self.scratch / "finance-complete.json"
            merged = json.loads(marker.read_text(encoding="utf-8"))
            if merged != {"run_id": self.run_id, "revision": self.revision,
                          "months": months_for(doc)}:
                raise ValueError("Finance merge did not complete every planned month")
            doc["finance_completed_months"] = months_for(doc)
        for name in WRITES[stage]:
            source = source_path(self.root, name)
            if name == "database":
                source = self.scratch / "database"
                source.mkdir(exist_ok=True)
                # SQLite backup captures a consistent database, including WAL.
                database_uri = (self.root.parent / "data/wi.sqlite").resolve().as_uri() + "?mode=ro"
                with closing(sqlite3.connect(database_uri, uri=True)) as db:
                    with closing(sqlite3.connect(source / "wi.sqlite")) as backup:
                        db.backup(backup)
            target = self.scratch / f"{name}.tar.gz"
            expanded = pack(source, name, target)
            if target.stat().st_size > MAX_STATE:
                raise ValueError("Bundle exceeds 1 GiB budget")
            obj = self.run_prefix + f"{stage}-{self.execution}-{name}.tar.gz"
            doc["bundles"][name] = {**self.store.upload(obj, target), "expanded_bytes": expanded}
            target.unlink()
        validate_manifest(doc)
        if stage == "enrich":
            doc["bill_counts"] = json.loads(
                (self.root.parent / "data/.bill_counts.json").read_text(encoding="utf-8"))
            # The existing deployment workflow consumes sqlite.gz, not tar.
            import gzip
            snapshot = self.scratch / "wi.sqlite.gz"
            with (self.scratch / "database/wi.sqlite").open("rb") as src:
                with gzip.open(snapshot, "wb", compresslevel=6) as dst:
                    shutil.copyfileobj(src, dst)
            doc["snapshot"] = self.store.upload(
                self.run_prefix + f"validated-{self.execution}.sqlite.gz", snapshot)
            snapshot.unlink()
        self.store.put_json(self.run_prefix + stage + ".json", doc, self.scratch)

    def publish(self):
        self.check_lock()
        current = self.load(LATEST)
        if current.get("offline_build"):
            raise ValueError("An offline replay cannot be published as a collected nightly")
        if current.get("run_id") == self.run_id:
            self.same_run(current)
            require_complete(current)
            self.release_obsolete_holds(current)
            self.bind_release(current)
            return
        doc = self.load(self.run_prefix + "enrich.json")
        if doc.get("offline_build"):
            raise ValueError("An offline replay cannot be published as a collected nightly")
        self.same_run(doc)
        if self.current_base(doc):
            self.release_obsolete_holds(self.load(LATEST))
            return
        if doc.get("stage") != "enrich":
            raise ValueError("Final integrity stage is incomplete")
        require_complete(doc)
        ref = doc["snapshot"]
        if (not ref["object"].startswith(self.run_prefix)
                or not re.fullmatch(r"[0-9]+", ref["generation"])):
            raise ValueError("Invalid final snapshot")
        name = f"snapshots/wi-{doc['started_at']}-{self.run_id}.sqlite.gz"
        doc["snapshot"] = self.store.copy(ref, name)
        doc["completed_at"] = datetime.now(UTC).isoformat()
        doc["bundles"].pop("database")
        previous = self.load(LATEST)
        doc["retained_previous"] = recovery_refs(previous)
        doc["retention_release"] = previous.get("retained_previous", [])
        self.prepare_retention([*recovery_refs(doc), *doc["retained_previous"]])
        # Holds are placed before advancing latest. A failure leaves extra
        # protected objects, never a published manifest with expiring inputs.
        for ref in [*recovery_refs(doc), *doc["retained_previous"]]:
            self.check_lock()
            self.store.hold(ref, True)
        self.store.put_json(LATEST, doc, self.scratch, doc["base_generation"])
        self.release_obsolete_holds(doc)
        self.bind_release(doc)

    def bind_release(self, doc):
        name = f"snapshots/parser-{self.execution}.json"
        receipt = {"version": 1, "run_id": self.run_id, "execution": self.execution,
                   "revision": self.revision, "snapshot": doc["snapshot"]}
        try:
            self.store.put_json(name, receipt, self.scratch)
        except Conflict:
            if self.store.read_json(name)[0] != receipt:
                raise

    def release_obsolete_holds(self, doc):
        keep = {ref["object"] for ref in [*recovery_refs(doc),
                                         *doc.get("retained_previous", [])]}
        for ref in doc.get("retention_release", []):
            if ref["object"] not in keep:
                self.check_lock()
                if not self.current_base(doc):
                    raise Conflict("Retention cleanup requires the published run")
                self.store.hold(ref, False)
        self.reconcile_holds()

    def object_ref(self, name):
        meta = self.store.metadata(name)
        return {"object": name, "generation": str(meta["generation"]),
                "sha256": meta.get("sha256", meta.get("metadata", {}).get("sha256")),
                "bytes": int(meta.get("bytes", meta.get("size", 0)))}

    def prepare_retention(self, refs, *, suffix=""):
        journal = self.run_prefix + f"retention-{self.execution}{suffix}.json"
        record = {"run_id": self.run_id, "refs": refs}
        try:
            ref = self.store.put_json(journal, record, self.scratch)
        except Conflict:
            if self.store.read_json(journal)[0] != record:
                raise
            ref = self.object_ref(journal)
        # Journal protection precedes archive holds so crashes remain recoverable.
        self.check_lock()
        self.store.hold(ref, True)

    def reconcile_holds(self):
        self.check_lock()
        latest, generation = self.store.read_json(LATEST)
        validate_manifest(latest)
        keep = {ref["object"] for ref in [*recovery_refs(latest),
                                         *latest.get("retained_previous", [])]}
        pattern = re.compile(re.escape(PREFIX)
                             + r"checkpoints/runs/(\d+)/retention-\d+-\d+(-adoption)?\.json")
        for name in self.store.list_names(PREFIX + "checkpoints/runs/"):
            match = pattern.fullmatch(name)
            if not match or (not match[2] and match[1] == self.run_id
                             and latest.get("run_id") != self.run_id):
                continue  # A compatible unfinished plan may still need its prepared inputs.
            journal, _ = self.store.read_json(name)
            if journal.get("run_id") != match[1] or not isinstance(journal.get("refs"), list):
                raise ValueError("Invalid retention journal")
            for ref in journal["refs"]:
                self.check_lock()
                if self.store.read_json(LATEST)[1] != generation:
                    raise Conflict("Accepted manifest changed during retention cleanup")
                if ref["object"] not in keep:
                    self.store.hold(ref, False)
            self.store.hold(self.object_ref(name), False)


def seed(store, root: Path, scratch: Path, revision: str):
    """Operator-only bootstrap. Never replaces an existing current manifest."""
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Seed needs a source revision")
    try:
        store.metadata(LATEST)
    except FileNotFoundError:
        pass
    else:
        raise Conflict("Current state already exists; seed cannot replace it")
    counts = json.loads((root.parent / "data/.bill_counts.json").read_text(encoding="utf-8"))
    doc = {"version": 1, "revision": revision, "bundles": {}, "bill_counts": counts}
    scratch.mkdir(parents=True, exist_ok=True)
    history = scratch / "history.json.gz"
    history_expanded = write_inventory(inventory(root.parent / "data/wi.sqlite"), history)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H%M%S")
    # Pack and check the ENTIRE budget before creating any cloud objects.
    for name in SOURCES:
        target = scratch / f"{name}.tar.gz"
        expanded = pack(source_path(root, name), name, target)
        doc["bundles"][name] = {"bytes": target.stat().st_size, "expanded_bytes": expanded}
    if sum(ref["bytes"] for ref in doc["bundles"].values()) + history.stat().st_size > MAX_STATE:
        raise ValueError("Source seed exceeds 1 GiB compressed; review storage budget")
    for name, ref in doc["bundles"].items():
        uploaded = store.upload(f"{PREFIX}seed/{stamp}-{revision}/{name}.tar.gz",
                                scratch / f"{name}.tar.gz")
        ref.update(uploaded)
    doc["history"] = {**store.upload(f"{PREFIX}seed/{stamp}-{revision}/history.json.gz", history),
                      "expanded_bytes": history_expanded}
    validate_manifest(doc)
    store.put_json(LATEST, doc, scratch)
    return doc
