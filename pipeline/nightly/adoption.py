"""Generation-bound adoption of reviewed inputs into local state only."""
import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from importer.history import approval_matches, fingerprint, read_inventory
from nightly.finance import require_complete
from nightly.local_store import LocalStore, verify, verify_seed
from nightly.runner import LATEST, Runner
from nightly.storage import Conflict, digest

FINANCE_FIELDS = {"finance_as_of", "finance_completed_months", "finance_backfill"}


def local_manifest(document, revision):
    doc = copy.deepcopy(document)
    doc["revision"] = revision
    for ref in [*doc["bundles"].values(), doc["history"]]:
        ref["generation"] = str(int(ref["sha256"], 16))
    return doc


def validate_adopted(store, document):
    """Bind active inputs to the immutable manifest and exact rollback bytes."""
    if not isinstance(store, LocalStore) or any(
        key in document for key in ("run_id", "snapshot", "completed_at")
    ):
        raise ValueError("Published state is not an active local input adoption")
    adoption = document.get("input_adoption", {})
    source = adoption.get("input_manifest", {})
    previous = adoption.get("previous_manifest", {})
    if (not re.fullmatch(r"\d+", str(adoption.get("run_id", "")))
            or source.get("sha256") != adoption.get("manifest_sha256")
            or not source.get("sha256") or not previous.get("sha256")):
        raise ValueError("Missing immutable adoption binding")
    prefix = f"parser-state/adoptions/{adoption['run_id']}/"
    if (source.get("object") != prefix + "inputs.json"
            or previous.get("object") != prefix + "previous.json"
            or str(int(previous["sha256"], 16)) != adoption.get("previous_generation")):
        raise ValueError("Adoption rollback generation differs from the approved manifest")
    for ref in (source, previous):
        verify(store.source(ref), ref)
    prepared, _ = store.read_json(source["object"])
    expected = local_manifest(prepared, adoption["revision"])
    actual = {key: value for key, value in document.items() if key != "input_adoption"}
    if actual != expected:
        raise ValueError("Active inputs changed from the verified adoption manifest")
    prior, _ = store.read_json(previous["object"])
    old_history = prior.get("history", {}).get("sha256")
    new_history = document["history"]["sha256"]
    review = adoption.get("history_review")
    if old_history and old_history != new_history:
        if not isinstance(review, dict) or review.get("object") != prefix + "history-review.json":
            raise ValueError("Missing immutable history review")
        verify(store.source(review), review)
        receipt, _ = store.read_json(review["object"])
        if (not isinstance(receipt, dict) or receipt.get("version") != 1
                or receipt.get("input_manifest_sha256") != source["sha256"]
                or receipt.get("previous_history_sha256") != old_history
                or receipt.get("history_sha256") != new_history
                or fingerprint(receipt.get("approval")) != adoption.get("history_approval_sha256")
                or not all(isinstance(receipt.get(key), str)
                           and re.fullmatch(r"[a-f0-9]{64}", receipt[key])
                           for key in ("before", "after"))
                or not approval_matches(receipt.get("approval"),
                                        receipt["before"], receipt["after"])):
            raise ValueError("Immutable history review differs from the approved correction")
    elif review is not None or "history_approval_sha256" in adoption:
        raise ValueError("Unexpected history review without a baseline change")


def verify_package(package, expected_digest):
    if digest(package / "manifest.json") != expected_digest:
        raise ValueError("Adoption manifest digest mismatch")
    doc = verify_seed(package / "manifest.json")
    if "history" not in doc or not isinstance(doc.get("offline_finance"), dict):
        raise ValueError("Adoption requires historical and completed finance baselines")
    if set(doc["offline_finance"]) - FINANCE_FIELDS:
        raise ValueError("Unexpected field in adopted finance evidence")
    require_complete(doc["offline_finance"])
    origin = doc.get("adoption_source", {})
    if any(not isinstance(origin.get(key), str)
           or not re.fullmatch(r"[a-f0-9]{64}", origin[key])
           for key in ("manifest_sha256", "finance_receipt_sha256")):
        raise ValueError("Missing verified adoption source binding")
    return doc


def prepare(package, expected_digest, output, finance_receipt):
    from importer.historical_local import seal
    from nightly.archive import pack, unpack
    from reconcile_inputs import verify_inputs

    if output.exists():
        raise FileExistsError(output)
    doc = verify_inputs(package, expected_digest)
    original = doc["reconciliation"]
    finance_sha = digest(finance_receipt)
    if str(int(finance_sha, 16)) != original["finance_generation"]:
        raise ValueError("Original finance receipt changed")
    finance = json.loads(finance_receipt.read_text(encoding="utf-8"))
    if (finance.get("run_id") != original["finance_run_id"]
            or finance.get("revision") != original["finance_revision"]
            or finance.get("stage") != "finance-committees"
            or finance.get("finance_as_of") != original["finance_as_of"]
            or finance.get("bill_counts") != doc["bill_counts"]
            or finance.get("bundles", {}).get("cfis") != original["input_refs"]["cfis"]):
        raise ValueError("Original finance evidence does not match the reconciled inputs")
    require_complete(finance)
    with TemporaryDirectory() as temporary, TemporaryDirectory(dir=output.parent) as staging:
        root = Path(temporary)
        unpack(package / "local.tar.gz", "local", root, doc["bundles"]["local"]["expanded_bytes"])
        seal(root / "local", package / "historical.sqlite")
        stage = Path(staging) / "package"
        shutil.copytree(package, stage)
        target = stage / "local.tar.gz"
        expanded = pack(root / "local", "local", target)
        sha = digest(target)
        doc["bundles"]["local"] = {
            "object": f"parser-state/seed/adopted-{sha}/local.tar.gz", "sha256": sha,
            "generation": str(int(sha, 16)), "bytes": target.stat().st_size,
            "expanded_bytes": expanded,
        }
        doc["offline_finance"] = {key: finance[key] for key in FINANCE_FIELDS if key in finance}
        doc["source_checks"] = finance.get("source_checks", {})
        doc["adoption_source"] = {"manifest_sha256": expected_digest,
                                   "finance_receipt_sha256": finance_sha}
        manifest = stage / "manifest.json"
        manifest.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        expected = digest(manifest)
        verify_package(stage, expected)
        verify_inputs(package, expected_digest)
        if digest(finance_receipt) != finance_sha:
            raise ValueError("Original finance receipt changed while preparing inputs")
        (stage / "manifest.sha256").write_text(expected + "\n", encoding="utf-8")
        stage.rename(output)


def adopt(store, package, expected_digest, expected_generation, revision, run_id, reason,
          *, history_approval: Path | None = None):
    if not isinstance(store, LocalStore):
        raise ValueError("Input adoption is local only")
    if not reason.strip() or not re.fullmatch(r"\d+", expected_generation):
        raise ValueError("Adoption requires the reviewed generation and a reason")
    doc = verify_package(package, expected_digest)
    identity = {"manifest_sha256": expected_digest, "previous_generation": expected_generation,
                "revision": revision, "reason": reason}
    approval = None
    if history_approval is not None:
        if history_approval.stat().st_size > 1024**2:
            raise ValueError("History approval exceeds 1 MiB")
        approval = json.loads(history_approval.read_text(encoding="utf-8"))
        identity["history_approval_sha256"] = fingerprint(approval)
    with TemporaryDirectory() as directory:
        runner = Runner(store, Path(directory) / "pipeline", run_id, revision,
                        f"{run_id}-{time.time_ns()}")
        runner.acquire()
        try:
            current, generation = store.read_json(LATEST)
            previous_adoption = current.get("input_adoption", {})
            if all(previous_adoption.get(key) == value for key, value in identity.items()):
                validate_adopted(store, current)
                store.verify_manifest(current)
                return current
            if generation != expected_generation:
                raise Conflict("Active local manifest changed before adoption")
            store.verify_manifest(current)
            if previous_adoption:
                validate_adopted(store, current)
            if any(doc["bill_counts"].get(session, 0) < count
                   for session, count in current["bill_counts"].items()):
                raise ValueError("Adoption lowers the historical bill-count baseline")
            history_review = None
            if current.get("history") and current["history"]["sha256"] != doc["history"]["sha256"]:
                if approval is None:
                    raise ValueError("Existing history differs; use a reviewed history correction")
                before = fingerprint(read_inventory(store.source(current["history"])))
                after = fingerprint(read_inventory(package / "history.json.gz"))
                if not approval_matches(approval, before, after):
                    raise ValueError("History approval does not match the exact baseline change")
                history_review = {
                    "version": 1, "input_manifest_sha256": expected_digest,
                    "previous_history_sha256": current["history"]["sha256"],
                    "history_sha256": doc["history"]["sha256"],
                    "before": before, "after": after, "approval": approval,
                }
            elif history_approval is not None:
                raise ValueError("History approval supplied without a baseline change")
            previous = store.path(LATEST).read_bytes()
            if str(int(hashlib.sha256(previous).hexdigest(), 16)) != generation:
                raise Conflict("Active local manifest changed while copying rollback")
            previous_name = f"parser-state/adoptions/{run_id}/previous.json"
            try:
                previous_ref = store.upload(previous_name, previous)
            except Conflict:
                previous_ref = store.metadata(previous_name)
                verify(store.path(previous_name), {"bytes": len(previous),
                                                   "sha256": hashlib.sha256(previous).hexdigest()})
            input_name = f"parser-state/adoptions/{run_id}/inputs.json"
            try:
                input_ref = store.upload(input_name, package / "manifest.json")
            except Conflict:
                input_ref = store.metadata(input_name)
                verify(store.path(input_name), {"sha256": expected_digest,
                                               "bytes": (package / "manifest.json").stat().st_size})
            for name, ref in [*doc["bundles"].items(), ("history", doc["history"])]:
                runner.check_lock()
                source = package / ("history.json.gz" if name == "history" else f"{name}.tar.gz")
                try:
                    store.upload(ref["object"], source)
                except Conflict:
                    pass
                verify(store.path(ref["object"]), ref)
                ref["generation"] = str(int(ref["sha256"], 16))
            doc["revision"] = revision
            doc["input_adoption"] = {**identity, "run_id": run_id,
                                     "input_manifest": input_ref,
                                     "previous_manifest": previous_ref,
                                     "adopted_at": datetime.now(UTC).isoformat()}
            if history_review is not None:
                review_name = f"parser-state/adoptions/{run_id}/history-review.json"
                content = json.dumps(history_review, sort_keys=True).encode()
                try:
                    review_ref = store.upload(review_name, content)
                except Conflict:
                    review_ref = store.metadata(review_name)
                    verify(store.path(review_name), {"bytes": len(content),
                                                     "sha256": hashlib.sha256(content).hexdigest()})
                doc["input_adoption"]["history_review"] = review_ref
            verify_package(package, expected_digest)
            validate_adopted(store, doc)
            runner.check_lock()
            store.put_json(LATEST, doc, runner.scratch, generation)
            return doc
        finally:
            runner.release()


def main():
    from nightly.local import source_revision

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--output", type=Path, required=True)
    prep.add_argument("--finance-receipt", type=Path, required=True)
    adoption = commands.add_parser("adopt")
    adoption.add_argument("--store", type=Path, required=True)
    adoption.add_argument("--expected-generation", required=True)
    adoption.add_argument("--pin", required=True)
    adoption.add_argument("--run-id", required=True)
    adoption.add_argument("--reason", required=True)
    adoption.add_argument("--history-approval", type=Path)
    for command in (prep, adoption):
        command.add_argument("--package", type=Path, required=True)
        command.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "prepare":
        prepare(args.package, args.manifest_sha256, args.output, args.finance_receipt)
        print("Prepared normal local inputs with original finance evidence")
    else:
        doc = adopt(LocalStore(args.store), args.package, args.manifest_sha256,
                    args.expected_generation, source_revision(args.pin), args.run_id, args.reason,
                    history_approval=args.history_approval)
        print("Adopted local inputs: " + doc["input_adoption"]["manifest_sha256"])


if __name__ == "__main__":
    main()
