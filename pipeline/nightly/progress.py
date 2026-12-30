"""Private collector receipts, separate from the all-or-nothing stage gate."""
import json
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from nightly.archive import pack, unpack
from nightly.runner import MAX_DOWNLOAD, MAX_STATE, source_path, validate_bundle
from nightly.stages import READS, WRITES, commands
from nightly.storage import Conflict, digest
from scraper.source_access import (
    SourceAccess,
    SourceAccessError,
    policy_digest,
    require_approval,
    validate_report,
)

# Commands sharing output directories remain ordered. Database mutation stages
# retain their existing transactional stage boundary.
INDEPENDENT = {
    "importer.historical_local": (("local",), ()),
    "scraper.fetch_local_profiles": (("local",), (
        "city.milwaukee.gov", "www.westalliswi.gov", "appletonwi.gov", "www.waukesha-wi.gov")),
    "scraper.fetch_local_votes": (("local",), (
        "webapi.legistar.com", "greenbaywi.api.civicclerk.com", "www.greenbaywi.gov")),
    "scraper.fetch_subjects": (("subjects",), ("docs.legis.wisconsin.gov",)),
    "scraper.fetch_executive_orders": (("subjects",), ("docs.legis.wisconsin.gov",)),
    "scraper.fetch_contacts": (("contacts",), ("docs.legis.wisconsin.gov",)),
}


class Progress:
    def __init__(self, runner, stage, cycle):
        self.runner, self.stage = runner, stage
        self.enabled = stage in ("legislature", "community", "federal")
        self.context = json.loads(runner.context.read_text(encoding="utf-8"))
        runner.same_run(self.context)
        self.commands = commands(stage, runner.root, cycle, self.context) if self.enabled else []
        self.policies = SourceAccess(use_report=False).policies
        self.expected = {"version": 1, "run_id": runner.run_id, "revision": runner.revision,
                         "base_generation": self.context["base_generation"], "stage": stage,
                         "cycle": cycle, "inputs": {key: value for key, value in
                             self.context["bundles"].items() if key in READS.get(stage, ())},
                         "policy_sha256": policy_digest(self.policies)}
        self.directory = runner.scratch / "units" / runner.log_name(stage)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.prefix = runner.run_prefix + f"units/{runner.log_name(stage)}/"
        self.done = {}
        self.failed = set()
        if self.enabled:
            for index in range(len(self.commands)):
                path = self.directory / f"{index}.json"
                if path.exists():
                    doc = json.loads(path.read_text(encoding="utf-8"))
                    self.validate(index, doc)
                    self.done[index] = doc
                failed = self.directory / f"{index}.failed.json"
                if failed.exists():
                    doc = json.loads(failed.read_text(encoding="utf-8"))
                    if doc != {**self.expected, "command": self.commands[index],
                               "execution": runner.execution}:
                        raise ValueError("Incompatible collector failure receipt")
                    self.failed.add(index)

    def fail(self, index):
        if self.enabled:
            doc = {**self.expected, "command": self.commands[index],
                   "execution": self.runner.execution}
            (self.directory / f"{index}.failed.json").write_text(json.dumps(doc), encoding="utf-8")
            self.failed.add(index)

    def outputs(self, index):
        return INDEPENDENT.get(self.commands[index][0], (WRITES[self.stage], ()))[0]

    def dependencies(self, index):
        return [i for i in range(index) if set(self.outputs(i)) & set(self.outputs(index))]

    def hosts(self, index):
        command = self.commands[index]
        if command[0] == "scraper.scrape":
            return (("docs.legis.wisconsin.gov",) if command[1] == "bills" else
                    ("committeeschedule.legis.wisconsin.gov",))
        if command[0] in ("scraper.fetch_people", "scraper.fetch_committees"):
            return ("api.github.com", "raw.githubusercontent.com")
        if command == ["scraper.fetch_local_votes", "--tenant", "greenbaywi"]:
            return ("greenbaywi.api.civicclerk.com", "www.greenbaywi.gov")
        return INDEPENDENT.get(command[0], ((), ()))[1]

    def validate(self, index, doc):
        if (any(doc.get(key) != value for key, value in self.expected.items())
                or doc.get("command") != self.commands[index]
                or set(doc.get("outputs", {})) != set(self.outputs(index))
                or any(i not in self.done for i in self.dependencies(index))):
            raise ValueError("Collector checkpoint is incompatible or missing dependencies")

    def check_policy(self, index, report):
        if not self.enabled or report is None or not self.hosts(index):
            return  # Every actual HTTP request still enforces SourceAccess.
        value = json.loads(report.read_text(encoding="utf-8"))
        now = time.time()
        scope = self.policies
        manifest = self.runner.root / "scraper/source_policies.json"
        if manifest.exists():
            scope = json.loads(manifest.read_text(encoding="utf-8"))["sources"]
            if not scope or any(policy != self.policies.get(host)
                                for host, policy in scope.items()):
                raise SourceAccessError("Collector policy scope differs from reviewed policies")
        # Finance-only children use a strict subset of this same reviewed manifest.
        # Receipts bind the full manifest, so changes anywhere invalidate resume.
        validate_report(value, scope, now)
        for host in self.hosts(index):
            require_approval(value, host, now)

    def record(self, index):
        if not self.enabled:
            return
        outputs = {}
        for name in self.outputs(index):
            archive = self.directory / f"{index}-{name}.tar.gz"
            expanded = pack(source_path(self.runner.root, name), name, archive)
            if archive.stat().st_size > MAX_STATE:
                raise ValueError("Collector checkpoint exceeds storage budget")
            outputs[name] = {"sha256": digest(archive), "bytes": archive.stat().st_size,
                             "expanded_bytes": expanded}
        doc = {**self.expected, "command": self.commands[index], "outputs": outputs,
               "checked_at": time.time()}
        path = self.directory / f"{index}.json"
        pending = path.with_suffix(".pending")
        pending.write_text(json.dumps(doc), encoding="utf-8")
        pending.replace(path)
        self.done[index] = doc


def save_progress(runner, stage, cycle):
    progress = Progress(runner, stage, cycle)
    runner.check_lock()
    runner.current_base(progress.context)
    for index in progress.failed:
        name = progress.prefix + f"{index}-failed-{runner.execution}.json"
        doc = json.loads((progress.directory / f"{index}.failed.json").read_text())
        try:
            runner.store.put_json(name, doc, runner.scratch)
        except Conflict:
            if runner.store.read_json(name)[0] != doc:
                raise
    for index, doc in progress.done.items():
        receipt = progress.prefix + f"{index}.json"
        try:
            saved, _ = runner.store.read_json(receipt)
        except FileNotFoundError:
            pass
        else:
            progress.validate(index, saved)
            for name, ref in saved["outputs"].items():
                if any(ref[key] != doc["outputs"][name][key]
                       for key in ("sha256", "bytes", "expanded_bytes")):
                    raise Conflict("Existing collector checkpoint differs")
            continue
        uploaded = {}
        for name, ref in doc["outputs"].items():
            path = progress.directory / f"{index}-{name}.tar.gz"
            if digest(path) != ref["sha256"] or path.stat().st_size != ref["bytes"]:
                raise ValueError("Completed collector output changed before checkpointing")
            runner.check_lock()
            uploaded[name] = {**runner.store.upload(
                progress.prefix + f"{index}-{runner.execution}-{name}.tar.gz", path),
                "expanded_bytes": ref["expanded_bytes"]}
        runner.store.put_json(receipt, {**doc, "outputs": uploaded}, runner.scratch)


def load_progress(runner, stage, cycle):
    progress = Progress(runner, stage, cycle)
    if not progress.enabled:
        return progress, {}
    runner.check_lock()
    runner.current_base(progress.context)
    outputs = {}
    for index in range(len(progress.commands)):
        failure_name = progress.prefix + f"{index}-failed-{runner.execution}.json"
        try:
            failure, _ = runner.store.read_json(failure_name)
        except FileNotFoundError:
            pass
        else:
            expected = {**progress.expected, "command": progress.commands[index],
                        "execution": runner.execution}
            if failure != expected:
                raise ValueError("Incompatible collector failure receipt")
            progress.failed.add(index)
        try:
            doc, _ = runner.store.read_json(progress.prefix + f"{index}.json")
        except FileNotFoundError:
            continue
        progress.validate(index, doc)
        for name, ref in doc["outputs"].items():
            validate_bundle(name, ref)
            if not ref["object"].startswith(progress.prefix + f"{index}-"):
                raise ValueError("Collector output belongs to a different unit")
            outputs[name] = ref
        progress.done[index] = doc
    return progress, outputs


def cache_progress(progress):
    for index, doc in progress.done.items():
        (progress.directory / f"{index}.json").write_text(json.dumps(doc), encoding="utf-8")
    for index in progress.failed:
        progress.fail(index)


def restore_progress(runner, stage, cycle):
    context = json.loads(runner.context.read_text(encoding="utf-8"))
    if context.get("progress_restored") == stage:
        return  # Runner.restore already downloaded these exact outputs as its stage inputs.
    progress, outputs = load_progress(runner, stage, cycle)
    downloaded = progress.context.get("downloaded_bytes", 0)
    for name, ref in outputs.items():
        downloaded = runner.reserve_download(ref["bytes"])
        if downloaded > MAX_DOWNLOAD:
            raise ValueError("Collector restore exceeds nightly transfer budget")
        archive = progress.directory / f"restore-{name}.tar.gz"
        runner.store.download(ref, archive)
        with TemporaryDirectory(dir=runner.scratch) as temporary:
            unpack(archive, name, Path(temporary), ref["expanded_bytes"])
            target = source_path(runner.root, name)
            # Only disposable stage inputs are replaced, never checkpoint storage.
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(Path(temporary) / name), target)
    cache_progress(progress)
    progress.context["downloaded_bytes"] = downloaded
    progress.context["progress_restored"] = stage
    runner.context.write_text(json.dumps(progress.context), encoding="utf-8")
