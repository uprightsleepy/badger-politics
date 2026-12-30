"""Immutable dev candidates and explicit production promotion using the pinned CLI."""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from nightly.runner import LATEST, validate_snapshot
from nightly.storage import GCS, digest

TARGETS = {"badgerpolitics-dev", "badgerpolitics-prod"}
CHECKS = {"smoke", "csp", "metadata", "artifact-manifest"}
BULK = {"badger-politics-csv.zip", "wi-filtered.sqlite.gz", "README.txt", "SHA256SUMS"}


def fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".pending")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    temporary.replace(path)


def select_snapshot(store, revision, execution=""):
    if execution and not re.fullmatch(r"\d+-\d+", execution):
        raise ValueError("Invalid parser execution")
    name = f"snapshots/parser-{execution}.json" if execution else LATEST
    doc, _ = store.read_json(name)
    if execution and (doc.get("execution") != execution or doc.get("revision") != revision):
        raise ValueError("Trigger revision/execution does not match the published snapshot")
    ref = doc["snapshot"]
    validate_snapshot(ref)
    return {"version": 1, "revision": revision, "parser_revision": doc["revision"],
            "parser_run": doc["run_id"], "snapshot": ref}


def artifact_digest(directory):
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError("Missing public artifact directory or private link")
    files = {}
    total = 0
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory).as_posix()
        if path.is_symlink() or any(p.startswith(".") for p in path.relative_to(directory).parts):
            raise ValueError("Links or private files in public artifacts")
        if not path.is_file():
            continue
        if re.search(r"\.(sqlite|db|pem|key|env)(\.|$)", relative, re.I):
            raise ValueError("A private file is present in public artifacts")
        total += path.stat().st_size
        if total > 15 * 1024**3 or len(files) >= 250000:
            raise ValueError("Public artifact budget exceeded")
        files["/" + relative] = digest(path)
    if "/index.html" not in files:
        raise ValueError("Missing public index")
    return fingerprint(files)


def validate_candidate(doc, revision):
    if (doc.get("version") != 1 or doc.get("revision") != revision
            or doc.get("dev_verified") is not True or set(doc.get("checks", [])) != CHECKS
            or not re.fullmatch(r"sites/badgerpolitics-dev/versions/[\w-]+",
                                doc.get("dev_version", ""))
            or any(not re.fullmatch(r"[0-9a-f]{64}", doc.get(key, ""))
                   for key in ("hosting_digest", "artifact_digest", "config_digest"))
            or not doc.get("metadata", {}).get("imported_at")):
        raise ValueError("Candidate lacks exact revision and complete dev verification")


class Hosting:
    def __init__(self, store, root):
        self.store, self.root = store, root

    def get(self, path, **params):
        return self.store.request("GET", "https://firebasehosting.googleapis.com/v1beta1/" + path,
                                  params=params).json()

    def current(self, target):
        if target not in TARGETS:
            raise ValueError("Unexpected Hosting target")
        channel = self.get(f"projects/-/sites/{target}/channels/live")
        return channel["release"]

    def manifest(self, version):
        if not re.fullmatch(r"sites/badgerpolitics-(dev|prod)/versions/[\w-]+", version):
            raise ValueError("Unexpected Hosting version")
        files, token = {}, ""
        for _ in range(300):
            doc = self.get(version + "/files", pageSize=1000, status="ACTIVE", pageToken=token)
            for entry in doc.get("files", []):
                name = entry["path"]
                if name in ("/__/firebase/init.js", "/__/firebase/init.json"):
                    continue  # Firebase injects these project-specific reserved paths.
                if (name in files or entry.get("status") != "ACTIVE"
                        or not re.fullmatch(r"[a-f0-9]{64}", entry.get("hash", ""))):
                    raise ValueError("Invalid or duplicate hosted file")
                files[name] = entry["hash"]
            token = doc.get("nextPageToken")
            if not token:
                if "/index.html" not in files:
                    raise ValueError("Empty hosted application")
                return files
        raise ValueError("Hosting file listing exceeds budget")

    def cli(self, arguments):
        package = self.root / "site/node_modules/firebase-tools/package.json"
        if json.loads(package.read_text())["version"] != "16.0.1":
            raise ValueError("Review release tooling before changing the pinned Firebase version")
        log = self.root / ".private/release/firebase.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as output:
            subprocess.run(["node", str(package.parent / "lib/bin/firebase.js"), *arguments,
                            "--non-interactive"], cwd=self.root, stdout=output,
                           stderr=subprocess.STDOUT, check=True, timeout=1800)

    def clone(self, source, target):
        if target not in TARGETS or not re.fullmatch(
            r"sites/badgerpolitics-(dev|prod)/versions/[\w-]+", source
        ):
            raise ValueError("Invalid immutable clone source/target")
        _, site, _, version = source.split("/")
        self.cli(["hosting:clone", f"{site}@{version}", f"{target}:live", "--project", target])


def rollback(host, state_path):
    state = json.loads(state_path.read_text(encoding="utf-8"))
    target, previous = state["target"], state["previous"]
    if host.current(target)["version"]["name"] != state["released"]:
        raise ValueError("A newer release is live; refusing rollback")
    expected = fingerprint(host.manifest(previous))
    host.clone(previous, target)
    restored = host.current(target)["version"]["name"]
    if fingerprint(host.manifest(restored)) != expected:
        raise ValueError("Rollback artifact verification failed")
    state["rollback"] = restored
    save(state_path, state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("resolve", "prepare", "deploy", "seal", "promote",
                                           "verify", "rollback"))
    parser.add_argument("--execution", default="")
    parser.add_argument("--candidate", default="")
    parser.add_argument("--target", choices=sorted(TARGETS), default="badgerpolitics-dev")
    parser.add_argument("--bucket", default="badgerpolitics-prod-snapshots")
    parser.add_argument("--state", type=Path, help="Private receipt for guarded rollback")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    private = root / ".private/release"
    private.mkdir(parents=True, exist_ok=True)
    receipt, state = private / "candidate.json", private / "deployment.json"
    store = GCS(args.bucket)
    host = Hosting(store, root)
    if args.action == "rollback":
        rollback(host, args.state or state)
        return
    revision = os.environ.get("RELEASE_REVISION") or os.environ["GITHUB_SHA"]
    execution = f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    candidate_id = args.candidate or execution
    if not re.fullmatch(r"\d+-\d+", candidate_id):
        parser.error("Candidate must be an immutable dev run-attempt ID")
    name = f"release-candidates/{candidate_id}/verified.json"
    if args.action == "resolve":
        doc = select_snapshot(store, revision, args.execution)
        save(receipt, doc)
        (root / "data").mkdir(exist_ok=True)
        store.download(doc["snapshot"], root / "data/wi.sqlite.gz")
    elif args.action == "prepare":
        doc = json.loads(receipt.read_text())
        doc["artifact_digest"] = artifact_digest(root / "site/dist")
        doc["metadata"] = json.loads((root / "site/dist/api/v1/meta.json").read_text())
        save(receipt, doc)
    elif args.action in ("deploy", "promote"):
        if args.action == "promote":
            if not args.candidate or args.target != "badgerpolitics-prod":
                raise ValueError("Production requires an explicit verified dev candidate")
            doc, _ = store.read_json(name)
            validate_candidate(doc, revision)
            if fingerprint(host.manifest(doc["dev_version"])) != doc["hosting_digest"]:
                raise ValueError("Dev candidate content changed or was removed")
            if fingerprint(host.get(doc["dev_version"])["config"]) != doc["config_digest"]:
                raise ValueError("Dev candidate Hosting configuration differs")
            save(receipt, doc)
            save(root / "site/public/api/v1/meta.json", doc["metadata"])
        else:
            if args.target != "badgerpolitics-dev":
                raise ValueError("Only verified candidate promotion can release production")
            doc = json.loads(receipt.read_text())
            if artifact_digest(root / "site/dist") != doc["artifact_digest"]:
                raise ValueError("Public artifacts changed after validation")
        before = host.current(args.target)["version"]["name"]
        deployment = {"target": args.target, "previous": before}
        save(state, deployment)
        audit = f"release-candidates/{execution}/{args.target}"
        store.put_json(audit + "-before.json", deployment, private)
        if args.action == "promote":
            host.clone(doc["dev_version"], args.target)
        else:
            host.cli(["deploy", "--only", "hosting", "--project", args.target,
                      "--message", f"{revision[:8]} candidate {candidate_id}"])
        released = host.current(args.target)["version"]["name"]
        save(state, {"target": args.target, "previous": before, "released": released})
        store.put_json(audit + "-after.json", json.loads(state.read_text()), private)
    elif args.action == "seal":
        doc = json.loads(receipt.read_text())
        deployed = json.loads(state.read_text())
        if deployed["target"] != "badgerpolitics-dev":
            raise ValueError("Only dev can seal a candidate")
        version = host.current("badgerpolitics-dev")["version"]["name"]
        if version != deployed["released"]:
            raise ValueError("Dev changed during verification")
        if artifact_digest(root / "site/dist") != doc["artifact_digest"]:
            raise ValueError("Public artifacts changed after validation")
        cache_name = base64.b64encode(b"site/dist").decode().replace("=", "")
        cache = root / f".firebase/hosting.{cache_name}.cache"
        expected = {}
        for line in cache.read_text().splitlines():
            path, _, sha = line.split(",")
            expected["/" + path] = sha
        paths = {"/" + p.relative_to(root / "site/dist").as_posix()
                 for p in (root / "site/dist").rglob("*") if p.is_file()}
        if set(expected) != paths or host.manifest(version) != expected:
            raise ValueError("Hosted artifacts differ from the verified public build")
        doc.update(dev_version=version, hosting_digest=fingerprint(expected),
                   config_digest=fingerprint(host.get(version)["config"]),
                   dev_verified=True, checks=sorted(CHECKS))
        # Only the already-filtered bulk assets are retained for identical promotion.
        bulk = Path(os.environ["RUNNER_TEMP"]) / "bulk"
        if {p.name for p in bulk.iterdir()} != BULK:
            raise ValueError("Unexpected bulk artifact inventory")
        doc["bulk"] = {p.name: store.upload(f"release-candidates/{candidate_id}/{p.name}", p)
                       for p in sorted(bulk.iterdir())}
        validate_candidate(doc, revision)
        store.put_json(name, doc, private)
        save(receipt, doc)
    elif args.action == "verify":
        doc = json.loads(receipt.read_text())
        validate_candidate(doc, revision)
        version = host.current(args.target)["version"]["name"]
        if version != json.loads(state.read_text())["released"]:
            raise ValueError("Target changed during live verification")
        if fingerprint(host.manifest(version)) != doc["hosting_digest"]:
            raise ValueError("Promoted artifacts differ from the verified dev candidate")
        if fingerprint(host.get(version)["config"]) != doc["config_digest"]:
            raise ValueError("Promoted Hosting configuration differs from dev")
        bulk = Path(os.environ["RUNNER_TEMP"]) / "bulk"
        bulk.mkdir(exist_ok=True)
        if set(doc.get("bulk", {})) != BULK:
            raise ValueError("Candidate bulk artifacts incomplete")
        for filename, ref in doc["bulk"].items():
            if ref["object"] != f"release-candidates/{candidate_id}/{filename}":
                raise ValueError("Bulk artifact belongs to a different candidate")
            store.download(ref, bulk / filename)
    else:
        rollback(host, state)


if __name__ == "__main__":
    main()
