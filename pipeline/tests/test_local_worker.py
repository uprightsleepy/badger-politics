"""Local recovery needs exact worker evidence, never an expired timestamp."""
import copy
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from nightly.local_store import LocalStore
from nightly.runner import LOCK, Runner
from nightly.storage import Conflict

TOKEN = "a" * 32
CONTAINER = "b" * 64
ENGINE = "engine-1"
VOLUME = "test-nightly"
REVISION = "c" * 40


def registered(tmp_path, monkeypatch):
    from nightly import local_worker
    store = LocalStore(tmp_path / "state")
    store.root.mkdir()
    local_worker.register(store.root, TOKEN, CONTAINER, ENGINE, VOLUME, "/state")
    monkeypatch.setenv("BADGER_LOCAL_WORKER", TOKEN)
    runner = Runner(store, tmp_path / "work/pipeline", "123", REVISION, "123-1")
    runner.acquire()
    return store, local_worker.candidate(store.root)


def test_registered_owner_is_bound_to_exact_container_and_journaled(tmp_path, monkeypatch):
    from nightly import local_worker
    store, proof = registered(tmp_path, monkeypatch)
    assert proof["worker"]["container"] == CONTAINER
    store.upload("parser-state/checkpoints/retained.json", b'{"keep": true}')
    before = store.path("parser-state/checkpoints/retained.json").read_bytes()
    local_worker.recover(store.root, proof, ENGINE, VOLUME, CONTAINER)
    assert not store.path(LOCK).exists()
    journal = list((store.root / "local-workers/recoveries").glob("*.json"))
    assert len(journal) == 1
    saved = json.loads(journal[0].read_text())
    assert saved["owner"] == proof["owner"] and saved["generation"] == proof["generation"]
    assert saved["container_absent"] == CONTAINER
    assert store.path("parser-state/checkpoints/retained.json").read_bytes() == before


@pytest.mark.parametrize("field,value", [("engine", "other"), ("volume", "other"),
                                        ("container", "d" * 64)])
def test_foreign_provider_proof_preserves_lock(tmp_path, monkeypatch, field, value):
    from nightly import local_worker
    store, proof = registered(tmp_path, monkeypatch)
    values = {"engine": ENGINE, "volume": VOLUME, "container": CONTAINER}
    values[field] = value
    with pytest.raises(ValueError, match="identity"):
        local_worker.recover(store.root, proof, values["engine"], values["volume"],
                             values["container"])
    assert store.read_json(LOCK)[1] == proof["generation"]


def test_legacy_lock_is_never_recovered_by_age(tmp_path, monkeypatch):
    from nightly import local_worker
    monkeypatch.delenv("BADGER_LOCAL_WORKER", raising=False)
    store = LocalStore(tmp_path / "state")
    store.root.mkdir()
    store.put_json(LOCK, {"execution": "123-1", "run_id": "123", "revision": REVISION,
                          "acquired_at": "2000-01-01T00:00:00+00:00"}, tmp_path)
    with pytest.raises(ValueError, match="Legacy"):
        local_worker.candidate(store.root)
    assert store.path(LOCK).exists()


def test_missing_worker_registration_stops_before_lock_creation(tmp_path, monkeypatch):
    monkeypatch.setenv("BADGER_LOCAL_WORKER", TOKEN)
    store = LocalStore(tmp_path / "state")
    store.root.mkdir()
    runner = Runner(store, tmp_path / "work/pipeline", "123", REVISION, "123-1")
    with pytest.raises((FileNotFoundError, ValueError)):
        runner.acquire()
    assert not store.path(LOCK).exists()


def test_registration_cannot_be_reassigned(tmp_path, monkeypatch):
    from nightly import local_worker
    store, _ = registered(tmp_path, monkeypatch)
    assert local_worker.register(store.root, TOKEN, CONTAINER, ENGINE, VOLUME, "/state")
    with pytest.raises(ValueError, match="registration"):
        local_worker.register(store.root, TOKEN, "d"*64, ENGINE, VOLUME, "/state")


def test_recovery_cannot_delete_replacement_lock(tmp_path, monkeypatch):
    from nightly import local_worker
    store, proof = registered(tmp_path, monkeypatch)
    store.delete(LOCK, proof["generation"])
    replacement = Runner(store, tmp_path / "second/pipeline", "123", REVISION, "123-2")
    replacement.acquire()
    before = store.read_json(LOCK)
    with pytest.raises((ValueError, Conflict), match="changed"):
        local_worker.recover(store.root, proof, ENGINE, VOLUME, CONTAINER)
    assert store.read_json(LOCK) == before


def test_recovery_journal_failure_preserves_lock(tmp_path, monkeypatch):
    from nightly import local_worker
    store, proof = registered(tmp_path, monkeypatch)
    def unavailable(*args):
        raise OSError("disk full")
    monkeypatch.setattr(local_worker, "write_once", unavailable)
    with pytest.raises(OSError, match="disk full"):
        local_worker.recover(store.root, proof, ENGINE, VOLUME, CONTAINER)
    assert store.read_json(LOCK)[1] == proof["generation"]


def test_guard_serializes_recovery_and_normal_release(tmp_path, monkeypatch):
    from nightly import local_worker
    store, proof = registered(tmp_path, monkeypatch)
    with local_worker.guard(store.root):
        with ThreadPoolExecutor() as executor:
            result = executor.submit(store.delete, LOCK, proof["generation"])
            with pytest.raises((RuntimeError, Conflict), match="busy"):
                result.result(timeout=5)
    assert store.path(LOCK).exists()


def test_modified_registration_or_candidate_cannot_release_lock(tmp_path, monkeypatch):
    from nightly import local_worker
    store, proof = registered(tmp_path, monkeypatch)
    changed = copy.deepcopy(proof)
    changed["worker"]["container"] = "d" * 64
    with pytest.raises(ValueError):
        local_worker.recover(store.root, changed, ENGINE, VOLUME, "d" * 64)
    assert store.path(LOCK).exists()


def test_recovery_resumes_after_journal_written_before_unlink(tmp_path, monkeypatch):
    from pathlib import Path

    from nightly import local_worker
    store, proof = registered(tmp_path, monkeypatch)
    unlink = Path.unlink
    def interrupted(path, *args, **kwargs):
        if path == store.path(LOCK):
            raise OSError("interrupted after journal")
        return unlink(path, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupted)
        with pytest.raises(OSError, match="after journal"):
            local_worker.recover(store.root, proof, ENGINE, VOLUME, CONTAINER)
    assert store.path(LOCK).exists()
    assert len(list((store.root / "local-workers/recoveries").glob("*.json"))) == 1
    local_worker.recover(store.root, proof, ENGINE, VOLUME, CONTAINER)
    assert not store.path(LOCK).exists()
    assert len(list((store.root / "local-workers/recoveries").glob("*.json"))) == 1
