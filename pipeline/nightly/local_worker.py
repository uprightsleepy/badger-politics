"""Local Docker ownership and conditional recovery; stdlib-only for bootstrap helpers."""
import argparse
import hashlib
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

LOCK = "parser-state/lock.json"
REGISTRY = "local-workers/registrations/"


def object_path(root, name):
    root = root.resolve()
    path = root / name
    if (not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", name)
            or any(part in (".", "..") for part in name.split("/"))
            or path.resolve() != path):
        raise ValueError("Invalid local worker object path")
    return path


def read(root, name):
    path = object_path(root, name)
    if path.stat().st_size > 1024**2:
        raise ValueError("Local worker record exceeds 1 MiB")
    data = path.read_bytes()
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError("Invalid local worker record")
    return doc, str(int(hashlib.sha256(data).hexdigest(), 16))


def sync_directory(path):
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def write_once(root, name, doc):
    target = object_path(root, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(doc, sort_keys=True).encode()
    with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        try:
            if os.name == "nt":
                temporary.rename(target)
            else:
                os.link(temporary, target)
        except FileExistsError:
            if target.read_bytes() != data:
                raise ValueError("Local worker registration or journal changed") from None
        sync_directory(target.parent)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def guard(root):
    # Lock the state directory itself on Linux; rejected work must leave no new objects.
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        identity = hashlib.sha256(str(root.resolve()).casefold().encode()).hexdigest()
        handle = kernel.CreateMutexW(None, False, "Global\\BadgerPolitics-" + identity)
        if not handle:
            raise OSError("Cannot create local state mutex")
        try:
            # WAIT_ABANDONED also grants ownership after a crashed process.
            if kernel.WaitForSingleObject(handle, 0) not in (0, 0x80):
                raise RuntimeError("Local lock guard busy; retry without changing state")
            try:
                yield
            finally:
                kernel.ReleaseMutex(handle)
        finally:
            kernel.CloseHandle(handle)
        return
    import fcntl
    descriptor = os.open(root.resolve(), os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("Local lock guard busy; retry without changing state") from None
        yield
    finally:
        os.close(descriptor)


def register(root, token, container, engine, volume, state_target):
    if (not re.fullmatch(r"[a-f0-9]{32}", token)
            or not re.fullmatch(r"[a-f0-9]{64}", container)
            or not re.fullmatch(r"[\w:.-]{1,128}", engine)
            or not re.fullmatch(r"[a-zA-Z0-9][\w.-]{0,127}", volume)
            or state_target not in ("/state", "/home/node/.local/state/badger-politics")):
        raise ValueError("Invalid Docker worker identity")
    doc = {"version": 1, "token": token, "container": container, "engine": engine,
           "volume": volume, "state_target": state_target, "name": "badger-nightly-" + token}
    write_once(root, REGISTRY + token + ".json", doc)
    return doc


def lock_fields(root):
    token = os.environ.get("BADGER_LOCAL_WORKER")
    if token is None:
        return {}
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("Invalid local worker registration token")
    doc, generation = read(root, REGISTRY + token + ".json")
    if doc.get("version") != 1 or doc.get("token") != token:
        raise ValueError("Invalid local worker registration")
    return {"local_worker": {"token": token, "registration": generation}}


def candidate(root):
    try:
        owner, generation = read(root, LOCK)
    except FileNotFoundError:
        return None
    identity = owner.get("local_worker")
    if (not isinstance(identity, dict)
            or not re.fullmatch(r"[a-f0-9]{32}", str(identity.get("token", "")))):
        raise ValueError("Legacy or unknown lock requires explicit operator recovery")
    worker, registered = read(root, REGISTRY + identity["token"] + ".json")
    if (identity.get("registration") != registered or worker.get("version") != 1
            or worker.get("token") != identity["token"]
            or not re.fullmatch(r"\d+-\d+", str(owner.get("execution", "")))
            or not re.fullmatch(r"\d+", str(owner.get("run_id", "")))
            or not re.fullmatch(r"[a-f0-9]{40}", str(owner.get("revision", "")))):
        raise ValueError("Local worker registration or lock identity changed")
    return {"owner": owner, "generation": generation, "worker": worker}


def delete_lock(root, generation):
    with guard(root):
        if read(root, LOCK)[1] != generation:
            raise ValueError("Local lock changed")
        object_path(root, LOCK).unlink()
        sync_directory(object_path(root, LOCK).parent)


def recover(root, proof, engine, volume, absent_container):
    """Host caller must first prove this immutable ID absent on the recorded engine."""
    with guard(root):
        current = candidate(root)
        if current != proof or current is None:
            raise ValueError("Local lock or registration changed; lock preserved")
        worker = current["worker"]
        if (worker.get("engine"), worker.get("volume"), worker.get("container")) != (
                engine, volume, absent_container):
            raise ValueError("Docker identity mismatch; lock preserved")
        write_once(root, "local-workers/recoveries/" + current["generation"] + ".json",
                   {**current, "container_absent": absent_container})
        object_path(root, LOCK).unlink()
        sync_directory(object_path(root, LOCK).parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("register", "candidate", "recover", "owns"))
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--token")
    parser.add_argument("--container")
    parser.add_argument("--engine")
    parser.add_argument("--volume")
    parser.add_argument("--state-target")
    parser.add_argument("--proof", type=Path)
    args = parser.parse_args()
    if args.action == "register":
        result = register(args.store, args.token, args.container, args.engine, args.volume,
                          args.state_target)
    elif args.action == "candidate":
        result = candidate(args.store)
    elif args.action == "owns":
        try:
            result = read(args.store, LOCK)[0].get("local_worker", {}).get("token") == args.token
        except FileNotFoundError:
            result = False
    else:
        proof = json.loads(args.proof.read_text(encoding="utf-8-sig"))
        recover(args.store, proof, args.engine, args.volume, args.container)
        result = {"recovered": True, "previous_execution": proof["owner"]["execution"]}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
