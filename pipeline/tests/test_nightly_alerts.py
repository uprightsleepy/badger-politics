"""Outbox transitions survive restarts without falsely clearing pipeline incidents."""
import json
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from nightly import alerts

NOW = datetime(2026, 12, 27, tzinfo=UTC)


def test_episode_deduplication_recovery_and_reopening(tmp_path):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"missed_run"}, NOW)
    queue.observe("nightly", {"missed_run"}, NOW + timedelta(seconds=1))
    assert queue.status()["pending"] == 1
    event = queue.claim(NOW + timedelta(seconds=2))
    assert event["payload"]["transition"] == "opened"
    assert queue.ack(event, NOW + timedelta(seconds=3))
    queue.observe("nightly", set(), NOW + timedelta(seconds=4))
    queue.observe("nightly", {"missed_run"}, NOW + timedelta(seconds=5))
    recovered = queue.claim(NOW + timedelta(seconds=6))
    assert recovered["payload"]["transition"] == "resolved"
    assert queue.claim(NOW + timedelta(seconds=6)) is None
    queue.ack(recovered, NOW + timedelta(seconds=7))
    reopened = queue.claim(NOW + timedelta(seconds=8))
    assert reopened["payload"]["event_id"] != event["payload"]["event_id"]
    assert reopened["payload"]["transition"] == "opened"


def test_unknown_checker_retains_incidents_and_new_condition_is_not_suppressed(tmp_path):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"coverage_retained"}, NOW)
    queue.observe("nightly", {"coverage_retained", "missed_run"}, NOW + timedelta(seconds=1))
    queue.observe("nightly", None, NOW + timedelta(seconds=2))
    assert queue.status()["active"]["nightly"] == [
        "checker_unavailable", "coverage_retained", "missed_run"]
    assert queue.status()["pending"] == 3
    queue.observe("nightly", {"coverage_retained"}, NOW + timedelta(seconds=3))
    assert queue.status()["active"]["nightly"] == ["coverage_retained"]
    assert queue.status()["pending"] == 5


def test_older_or_duplicate_observation_cannot_clear_newer_failure(tmp_path):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"missed_run"}, NOW)
    assert not queue.observe("nightly", set(), NOW - timedelta(seconds=1))
    assert not queue.observe("nightly", set(), NOW)
    assert queue.status()["active"]["nightly"] == ["missed_run"]


def test_claim_survives_worker_death_and_stale_worker_cannot_ack(tmp_path):
    path = tmp_path / "alerts.sqlite"
    queue = alerts.Queue(path)
    queue.observe("nightly", {"missed_run"}, NOW)
    original = queue.claim(NOW)
    restarted = alerts.Queue(path)
    assert restarted.claim(NOW + timedelta(seconds=29)) is None
    retry = restarted.claim(NOW + timedelta(seconds=31))
    assert retry["payload"] == original["payload"]
    assert retry["attempts"] == 2
    assert not queue.ack(original, NOW + timedelta(seconds=32))
    assert not queue.fail(original, NOW + timedelta(seconds=32), "transport")
    assert restarted.ack(retry, NOW + timedelta(seconds=33))
    assert restarted.status()["pending"] == 0


def test_failed_delivery_backoff_and_order_survive_reopening(tmp_path):
    path = tmp_path / "alerts.sqlite"
    queue = alerts.Queue(path)
    queue.observe("nightly", {"missed_run"}, NOW)
    event = queue.claim(NOW)
    queue.fail(event, NOW, "acknowledgement")
    queue.observe("nightly", set(), NOW + timedelta(seconds=1))
    queue = alerts.Queue(path)
    assert queue.claim(NOW + timedelta(seconds=59)) is None
    retry = queue.claim(NOW + timedelta(seconds=60))
    assert retry["payload"] == event["payload"]
    queue.fail(retry, NOW + timedelta(seconds=60), "transport")
    assert queue.claim(NOW + timedelta(seconds=179)) is None
    assert queue.claim(NOW + timedelta(seconds=180))["attempts"] == 3


def test_concurrent_observers_and_claims_do_not_duplicate_events(tmp_path):
    path = tmp_path / "alerts.sqlite"
    queue = alerts.Queue(path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: alerts.Queue(path).observe("nightly", {"missed_run"}, NOW),
                      range(20)))
        claimed = list(pool.map(lambda _: alerts.Queue(path).claim(NOW), range(20)))
    assert sum(event is not None for event in claimed) == 1
    assert queue.status()["pending"] == 1
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("content", [b"not sqlite", b"", None])
def test_foreign_or_corrupt_database_is_never_adopted(tmp_path, content):
    path = tmp_path / "protected.sqlite"
    if content is None:
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE precious(value)")
            db.execute("INSERT INTO precious VALUES ('retain')")
    else:
        path.write_bytes(content)
    before = path.read_bytes()
    with pytest.raises((ValueError, sqlite3.Error)):
        alerts.Queue(path)
    assert path.read_bytes() == before


def test_payload_has_only_allowlisted_fields_and_input_is_validated(tmp_path):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    with pytest.raises(ValueError):
        queue.observe("private@example.org", {"missed_run"}, NOW)
    with pytest.raises(ValueError):
        queue.observe("nightly", {"donor secret"}, NOW)
    with pytest.raises(ValueError):
        queue.observe("nightly", set(), NOW.replace(tzinfo=None))
    queue.observe("nightly", {"missed_run"}, NOW)
    payload = queue.claim(NOW)["payload"]
    assert set(payload) == {"event_id", "monitor", "condition", "transition", "observed_at"}
    assert "secret" not in json.dumps(payload)


def test_heartbeat_read_does_not_create_missing_source(tmp_path):
    path = tmp_path / "missing.sqlite"
    with pytest.raises((OSError, sqlite3.Error, ValueError)):
        alerts.heartbeat(path, "nightly")
    assert not path.exists()


@contextmanager
def receiver(mode="ack"):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((body, self.headers["Idempotency-Key"]))
            self.send_response(302 if mode == "redirect" else 503 if mode == "unavailable" else 200)
            self.send_header("Location", "https://must-not-follow.invalid/private")
            self.end_headers()
            if mode == "trickle":
                try:
                    for _ in range(70):
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        time.sleep(.2)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return
            response = {"event_id": body["event_id"] if mode == "ack" else "wrong"}
            data = (b"x" * 5000 if mode == "oversized" else b"broken" if mode == "malformed"
                    else json.dumps(response).encode())
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/alerts", received
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("mode,reason", [("ack", None), ("wrong", "acknowledgement"),
                                       ("malformed", "acknowledgement"),
                                       ("oversized", "acknowledgement"),
                                       ("redirect", "http_status"), ("unavailable", "http_status")])
def test_real_receiver_requires_matching_acknowledgement(tmp_path, mode, reason):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"missed_run"}, NOW)
    event = queue.claim(NOW)
    with receiver(mode) as (endpoint, received):
        assert alerts.send(event["payload"], endpoint) == reason
    assert received == [(event["payload"], event["payload"]["event_id"])]


@pytest.mark.parametrize("endpoint", ["http://example.org", "http://localhost/", "ftp://127.0.0.1",
                                      "https://user:secret@example.org/", "https://example.org/#secret",
                                      "https://example.org:invalid/"])
def test_unsafe_endpoint_refused_before_delivery(tmp_path, endpoint):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"missed_run"}, NOW)
    with pytest.raises(ValueError):
        alerts.deliver(queue, endpoint)
    event = queue.claim(NOW)
    assert event["attempts"] == 1


def test_delivery_subprocess_has_total_deadline_and_sanitized_failure(tmp_path, monkeypatch):
    import subprocess

    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"missed_run"}, NOW)
    event = queue.claim(NOW)

    def timeout(*args, **kwargs):
        assert kwargs["timeout"] == 10
        assert "secret" not in str(args)
        raise subprocess.TimeoutExpired(args[0], 10, output="private token")

    monkeypatch.setattr(alerts.subprocess, "run", timeout)
    assert alerts.send(event["payload"], "https://example.invalid", token="secret") == "transport"


def test_deliver_retains_failures_and_redacts_report_content(tmp_path):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    now = datetime.now(UTC)
    queue.observe("nightly", {"missed_run"}, now)
    with receiver("wrong") as (endpoint, received):
        result = alerts.deliver(queue, endpoint)
    assert result == {"attempted": 1, "acknowledged": 0, "pending": 1}
    assert set(received[0][0]) == {
        "event_id", "monitor", "condition", "transition", "observed_at"}
    with sqlite3.connect(queue.path) as db:
        assert db.execute("SELECT failure FROM outbox").fetchone()[0] == "acknowledgement"


def test_tampered_payload_is_not_sent(tmp_path):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"missed_run"}, NOW)
    payload = queue.claim(NOW)["payload"]
    payload["raw_data"] = "private donor details"
    with receiver() as (endpoint, received):
        with pytest.raises(ValueError):
            alerts.send(payload, endpoint)
    assert received == []


def test_transport_worker_enforces_deadline_without_parent_supervision(tmp_path):
    queue = alerts.Queue(tmp_path / "alerts.sqlite")
    queue.observe("nightly", {"missed_run"}, NOW)
    payload = queue.claim(NOW)["payload"]
    with receiver("trickle") as (endpoint, _received):
        message = json.dumps({"payload": payload, "endpoint": endpoint, "token": ""}).encode()
        with subprocess.Popen([sys.executable, "-m", "nightly.alerts"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as worker:
            try:
                worker.communicate(message, timeout=12)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.communicate()
                pytest.fail("Transport worker survived its own total deadline")
            assert worker.returncode != 0


def test_hot_foreign_database_and_journal_are_preserved_before_refusal(tmp_path):
    path = tmp_path / "foreign.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE precious(value)")
        db.executemany("INSERT INTO precious VALUES (zeroblob(1024))", [()] * 1000)
    script = """
import sqlite3, sys, time
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA cache_size=5')
db.execute('BEGIN IMMEDIATE')
db.execute("UPDATE precious SET value=zeroblob(2048)")
print('dirty pages spilled', flush=True)
time.sleep(60)
"""
    with subprocess.Popen([sys.executable, "-c", script, str(path)],
                          stdout=subprocess.PIPE) as writer:
        assert writer.stdout.readline().strip() == b"dirty pages spilled"
        writer.kill()
        writer.wait(5)
    journal = path.with_name(path.name + "-journal")
    before = path.read_bytes(), journal.read_bytes()
    with pytest.raises(ValueError):
        alerts.Queue(path, create=False)
    assert journal.exists(), "Refusing a foreign database must not remove its recovery journal"
    assert (path.read_bytes(), journal.read_bytes()) == before


def test_owned_queue_can_recover_its_hot_journal_after_identity_check(tmp_path):
    path = tmp_path / "owned.sqlite"
    queue = alerts.Queue(path)
    queue.observe("nightly", {"missed_run"}, NOW)
    with sqlite3.connect(path) as db:
        db.executemany("INSERT INTO outbox(event_id,monitor,condition,transition,observed,due) "
                       "VALUES (?,'nightly','missed_run','opened',0,0)",
                       [(f"{number:032x}",) for number in range(1000)])
    script = """
import sqlite3, sys, time
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA cache_size=1')
db.execute('BEGIN IMMEDIATE')
db.execute("UPDATE outbox SET failure='transport'")
print('dirty pages spilled', flush=True)
time.sleep(60)
"""
    with subprocess.Popen([sys.executable, "-c", script, str(path)],
                          stdout=subprocess.PIPE) as writer:
        assert writer.stdout.readline().strip() == b"dirty pages spilled"
        writer.kill()
        writer.wait(5)
    journal = path.with_name(path.name + "-journal")
    assert journal.exists()
    assert alerts.Queue(path).status()["pending"] == 1001
    with sqlite3.connect(path) as db:
        failures = db.execute("SELECT count(*) FROM outbox WHERE failure IS NOT NULL").fetchone()[0]
        assert failures == 0
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
