"""Storage failures are tested at the HTTP boundary, without cloud access."""
import hashlib
from types import SimpleNamespace

import pytest
import requests

from nightly.storage import GCS, Conflict, StorageError


def response(status=200, body=None, headers=None):
    result = requests.Response()
    result.status_code = status
    result.headers.update(headers or {})
    result._content = b"{}"
    result._content_consumed = True
    result.json = lambda: body or {}
    return result


def client(monkeypatch, replies):
    calls, sleeps = [], []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    store = GCS.__new__(GCS)
    store.bucket, store.base = "test", "https://storage.googleapis.com/storage/v1/b/test/o"
    store.http = SimpleNamespace(request=request)
    monkeypatch.setattr("time.sleep", sleeps.append)
    return store, calls, sleeps


def test_transient_storage_reads_retry_without_exposing_transport_details(monkeypatch):
    store, calls, sleeps = client(monkeypatch, [requests.ConnectionError("secret"),
                                               response(503), response(body={"generation": "7"})])
    assert store.metadata("private.json") == {"generation": "7"}
    assert len(calls) == 3 and len(sleeps) == 2


def test_read_retry_budget_is_bounded(monkeypatch):
    store, calls, _ = client(monkeypatch, [response(503) for _ in range(4)])
    with pytest.raises(StorageError, match="503"):
        store.metadata("private.json")
    assert len(calls) == 4


@pytest.mark.parametrize("status", [401, 403, 404, 412])
def test_permanent_failures_are_not_retried(monkeypatch, status):
    store, calls, sleeps = client(monkeypatch, [response(status)])
    with pytest.raises((StorageError, FileNotFoundError)):
        store.metadata("private.json")
    assert len(calls) == 1 and not sleeps


def test_retry_after_is_honored_and_long_wait_stops(monkeypatch):
    store, calls, sleeps = client(monkeypatch, [response(429, headers={"Retry-After": "12"}),
                                               response()])
    store.metadata("private.json")
    assert len(calls) == 2 and sleeps[0] >= 12
    store, calls, sleeps = client(monkeypatch, [response(429, headers={"Retry-After": "3600"})])
    with pytest.raises(StorageError):
        store.metadata("private.json")
    assert len(calls) == 1 and not sleeps


def test_uncertain_mutation_is_not_blindly_replayed(monkeypatch):
    store, calls, _ = client(monkeypatch, [requests.Timeout("private upload URL")])
    with pytest.raises(StorageError, match="transport interrupted"):
        store.request("POST", store.base, json={})
    assert len(calls) == 1


def test_completed_upload_with_lost_response_reconciles_exact_content(monkeypatch, tmp_path):
    path = tmp_path / "object"
    path.write_bytes(b"verified")
    sha = hashlib.sha256(b"verified").hexdigest()
    store, calls, _ = client(monkeypatch, [
        response(headers={"Location": "https://storage.googleapis.com/upload/session"}),
        requests.Timeout("response lost"),
        response(body={"generation": "9", "size": "8", "metadata": {"sha256": sha}}),
    ])
    assert store.upload("parser-state/checkpoints/object", path) == {
        "object": "parser-state/checkpoints/object", "generation": "9", "bytes": 8, "sha256": sha}
    assert [m for m, _, _ in calls] == ["POST", "PUT", "GET"]


def test_uncertain_upload_does_not_accept_different_content(monkeypatch, tmp_path):
    path = tmp_path / "object"
    path.write_bytes(b"verified")
    store, _, _ = client(monkeypatch, [
        response(headers={"Location": "https://storage.googleapis.com/upload/session"}),
        requests.Timeout("lost"),
        response(body={"generation": "9", "size": "8", "metadata": {"sha256": "0" * 64}}),
    ])
    with pytest.raises(Conflict):
        store.upload("parser-state/checkpoints/object", path)


def test_retention_hold_is_bound_to_verified_object_generation(monkeypatch):
    ref = {"object": "parser-state/checkpoints/runs/1/wi.tar.gz", "generation": "9",
           "bytes": 8, "sha256": "a" * 64}
    meta = {"generation": "9", "metageneration": "2", "size": "8",
            "metadata": {"sha256": "a" * 64}}
    store, calls, _ = client(monkeypatch, [response(body=meta), response()])
    store.hold(ref, True)
    patch = calls[-1]
    assert patch[0] == "PATCH"
    assert patch[2]["params"] == {"ifGenerationMatch": "9", "ifMetagenerationMatch": "2"}
    assert patch[2]["json"]["temporaryHold"] is True


def test_retention_does_not_release_an_operator_hold(monkeypatch):
    ref = {"object": "snapshots/wi-1.sqlite.gz", "generation": "9", "bytes": 8,
           "sha256": "a" * 64}
    meta = {"generation": "9", "metageneration": "2", "size": "8",
            "temporaryHold": True, "metadata": {"sha256": "a" * 64}}
    store, calls, _ = client(monkeypatch, [response(body=meta)])
    store.hold(ref, False)
    assert len(calls) == 1


def test_interrupted_download_restarts_verified_generation_atomically(monkeypatch, tmp_path):
    first, second = response(), response()
    def interrupted(*args):
        yield b"par"
        raise requests.ConnectionError("secret")
    first.iter_content = interrupted
    second.iter_content = lambda *a: iter([b"complete"])
    store, calls, _ = client(monkeypatch, [first, second])
    target = tmp_path / "bundle"
    target.write_bytes(b"original")
    ref = {"object": "bundle", "generation": "7", "bytes": 8,
           "sha256": hashlib.sha256(b"complete").hexdigest()}
    store.download(ref, target)
    assert target.read_bytes() == b"complete" and len(calls) == 2
    assert all(call[2]["params"]["generation"] == "7" for call in calls)


def test_corrupt_download_preserves_existing_destination(monkeypatch, tmp_path):
    result = response()
    result.iter_content = lambda *a: iter([b"corrupt"])
    store, _, _ = client(monkeypatch, [result])
    path = tmp_path / "good"
    path.write_bytes(b"original")
    with pytest.raises(StorageError):
        store.download({"object": "x", "generation": "1", "bytes": 7,
                        "sha256": "a" * 64}, path)
    assert path.read_bytes() == b"original"
