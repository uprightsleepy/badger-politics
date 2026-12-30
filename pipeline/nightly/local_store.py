"""Private disk-backed checkpoints for the single local parser."""

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile

from nightly.runner import LATEST, LOCK, PREFIX, validate_manifest
from nightly.stages import SOURCES
from nightly.storage import Conflict, StorageError, digest


def verify(path: Path, ref: dict):
    if path.stat().st_size != ref["bytes"] or digest(path) != ref["sha256"]:
        raise StorageError(f"Size or digest mismatch for {path.name}")


def verify_seed(manifest: Path) -> dict:
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    validate_manifest(doc)
    if set(doc["bundles"]) != set(SOURCES) or "run_id" in doc:
        raise ValueError("Use an original seed manifest")
    for name, ref in doc["bundles"].items():
        if not re.fullmatch(r"parser-state/seed/[\w-]+/" + name + r"\.tar\.gz", ref["object"]):
            raise ValueError(f"Unexpected seed object for {name}")
        verify(manifest.parent / f"{name}.tar.gz", ref)
    if "history" in doc:
        if not re.fullmatch(r"parser-state/seed/[\w-]+/history\.json\.gz",
                            doc["history"]["object"]):
            raise ValueError("Unexpected seed history object")
        verify(manifest.parent / "history.json.gz", doc["history"])
    return doc


def import_seed(store, manifest: Path):
    if store.path(LATEST).exists():
        raise Conflict("Local state already exists")
    doc = verify_seed(manifest)
    for name, ref in doc["bundles"].items():
        try:
            store.upload(ref["object"], manifest.parent / f"{name}.tar.gz")
        except Conflict:
            pass  # Interrupted seed import. Reuse only verified, identical files.
        ref["generation"] = str(int(ref["sha256"], 16))
    if "history" in doc:
        ref = doc["history"]
        try:
            store.upload(ref["object"], manifest.parent / "history.json.gz")
        except Conflict:
            verify(store.path(ref["object"]), ref)
        ref["generation"] = str(int(ref["sha256"], 16))
    store.put_json(LATEST, doc, manifest.parent)


class LocalStore:
    """Objects are immutable. Only the lock holder can advance latest.json."""

    def __init__(self, root: Path):
        self.root = root.resolve()

    def path(self, name: str) -> Path:
        if not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*/?", name) or any(
            part in (".", "..") for part in name.split("/")
        ):
            raise ValueError("Invalid local object name")
        path = self.root / name
        if path.resolve() != path:
            raise ValueError("Unexpected link in local storage")
        return path

    def list_names(self, prefix):
        return [path.relative_to(self.root).as_posix() for path in self.path(prefix).rglob("*")
                if path.is_file()]

    def read_json(self, name):
        path = self.path(name)
        if path.stat().st_size > 1024**2:
            raise StorageError("Manifest exceeds 1 MiB")
        content = path.read_bytes()
        return json.loads(content), str(int(hashlib.sha256(content).hexdigest(), 16))

    def metadata(self, name):
        path = self.path(name)
        sha = digest(path)
        return {"object": name, "sha256": sha, "generation": str(int(sha, 16)),
                "bytes": path.stat().st_size}

    def upload(self, name, path: Path | bytes, generation="0"):
        dest = self.path(name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Incomplete policy uploads must never appear in a report listing.
        with NamedTemporaryFile(dir=self.root, delete=False) as stream:
            temp = Path(stream.name)
        try:
            if isinstance(path, bytes):
                temp.write_bytes(path)
            else:
                shutil.copyfile(path, temp)
            sha = digest(temp)
            size = temp.stat().st_size
            if generation == "0":
                try:
                    if os.name == "nt":
                        temp.rename(dest)  # Windows rename fails if the target exists.
                    else:
                        os.link(temp, dest)
                except FileExistsError:
                    raise Conflict("Local object already exists") from None
            elif name == LATEST and self.read_json(name)[1] == generation:
                temp.replace(dest)
            else:
                raise Conflict("Local state changed")
            return {"object": name, "generation": str(int(sha, 16)), "sha256": sha, "bytes": size}
        finally:
            temp.unlink(missing_ok=True)

    def put_json(self, name, document, scratch, generation="0"):
        if name == LATEST:
            self.verify_manifest(document)
        if name == LOCK:
            from nightly.local_worker import lock_fields
            document = {**document, **lock_fields(self.root)}
        return self.upload(name, json.dumps(document, sort_keys=True).encode(), generation)

    def source(self, ref):
        if str(int(ref["sha256"], 16)) != ref["generation"]:
            raise Conflict("Wrong local object generation")
        return self.path(ref["object"])

    def verify_manifest(self, document):
        validate_manifest(document)
        refs = list(document["bundles"].values())
        if "run_id" in document:
            refs.append(document["snapshot"])
        if "history" in document:
            refs.append(document["history"])
        refs.extend(document.get("retained_previous", []))
        for ref in refs:
            verify(self.source(ref), ref)
        return {ref["object"] for ref in refs}

    def download(self, ref, target):
        shutil.copyfile(self.source(ref), target)
        verify(target, ref)

    def copy(self, ref, name):
        source = self.source(ref)
        verify(source, ref)
        try:
            return self.upload(name, source)
        except Conflict:
            verify(self.path(name), ref)
            return {**ref, "object": name}

    def hold(self, ref, held):
        # Local pruning derives protection from current and previous manifest refs.
        if held:
            verify(self.source(ref), ref)

    def delete(self, name, generation):
        if name != LOCK:
            raise Conflict("Local lock changed")
        from nightly.local_worker import delete_lock
        try:
            delete_lock(self.root, generation)
        except ValueError as error:
            raise Conflict(str(error)) from None

    def prune(self):
        """Only after publication. Keep every current bundle regardless of age."""
        current, _ = self.read_json(LATEST)
        if "snapshot" not in current:
            raise Conflict("Cannot prune an unpublished run")
        keep = self.verify_manifest(current)
        for prefix in (PREFIX + "checkpoints/runs/", "snapshots/"):
            for name in self.list_names(prefix):
                if name not in keep and re.fullmatch(
                    r"parser-state/checkpoints/runs/\d+/(?:months/|downloads/|units/[a-z-]+/)?[\w-]+"
                    r"\.(?:tar\.gz|json(?:\.gz)?|sqlite\.gz)"
                    r"|snapshots/wi-[\dT-]+\.sqlite\.gz", name
                ):
                    self.path(name).unlink()
