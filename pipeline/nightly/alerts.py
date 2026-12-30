"""Private, durable incident outbox. Never use the pipeline's data/state database here."""
import http.client
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import threading
import uuid
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

APPLICATION_ID = 0x42504151
CONDITIONS = frozenset({"missed_run", "source_stale", "coverage_retained", "pipeline_unhealthy",
                        "checker_unavailable", "watchdog_unavailable", "delivery_stalled"})
LEASE_SECONDS = 30


def timestamp(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An aware observation timestamp is required")
    return value.timestamp()


def monitor_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value):
        raise ValueError("Use a short non-personal monitor identifier")
    return value


def _connect(path, *, readonly=False, initialize=False):
    if not initialize:
        # Inspect identity before SQLite can recover (and alter) a foreign hot journal.
        with Path(path).open("rb") as stream:
            header = stream.read(100)
        if (len(header) != 100 or header[:16] != b"SQLite format 3\x00"
                or int.from_bytes(header[60:64], "big") != 1
                or int.from_bytes(header[68:72], "big") != APPLICATION_ID):
            raise ValueError("Not a supported alert queue; preserve it for inspection")
    db = sqlite3.connect(Path(path).resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw"),
                         uri=True, timeout=10, isolation_level=None)
    try:
        if not initialize and (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                               or db.execute("PRAGMA user_version").fetchone()[0] != 1):
            raise ValueError("Not a supported alert queue; preserve it for inspection")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db
    except BaseException:
        db.close()
        raise


class Queue:
    def __init__(self, path, *, create=True):
        path = Path(path)
        if path.is_symlink():
            raise ValueError("The queue must be a separate regular file")
        self.path = path.resolve()
        if not create:
            with closing(_connect(self.path)):
                pass
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            with closing(_connect(self.path)):
                pass
        else:
            os.close(fd)
            # An interrupted initialization is left intact and fails closed on the next invocation.
            with closing(_connect(self.path, initialize=True)) as db:
                db.executescript(f"""
                    BEGIN IMMEDIATE;
                    CREATE TABLE monitors (name TEXT PRIMARY KEY, observed REAL NOT NULL);
                    CREATE TABLE outbox (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_id TEXT NOT NULL UNIQUE,
                        monitor TEXT NOT NULL REFERENCES monitors(name),
                        condition TEXT NOT NULL, transition TEXT NOT NULL,
                        observed REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                        due REAL NOT NULL, lease TEXT, lease_until REAL,
                        delivered REAL, failure TEXT
                    );
                    CREATE TABLE incidents (
                        monitor TEXT NOT NULL REFERENCES monitors(name), condition TEXT NOT NULL,
                        event_id TEXT NOT NULL REFERENCES outbox(event_id),
                        PRIMARY KEY (monitor, condition)
                    );
                    CREATE INDEX pending_events ON outbox(monitor, condition, seq)
                        WHERE delivered IS NULL;
                    PRAGMA application_id={APPLICATION_ID};
                    PRAGMA user_version=1;
                    COMMIT;
                """)

    def observe(self, monitor, conditions, at, *, complete=True, unavailable="checker_unavailable"):
        monitor_name(monitor)
        stamp = timestamp(at)
        if conditions is not None and (not isinstance(conditions, (set, frozenset))
                                       or not conditions <= CONDITIONS):
            raise ValueError("Unsupported alert conditions")
        if unavailable not in {"checker_unavailable", "watchdog_unavailable"}:
            raise ValueError("Unsupported unavailable condition")
        if type(complete) is not bool:
            raise ValueError("Evidence completeness must be explicit")
        with closing(_connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT observed FROM monitors WHERE name=?",
                                  (monitor,)).fetchone()
            if previous and previous[0] >= stamp:
                return False
            active = {row[0] for row in db.execute(
                "SELECT condition FROM incidents WHERE monitor=?", (monitor,))}
            current = (active | (conditions or set()) | {unavailable}
                       if conditions is None or not complete else conditions)
            db.execute("INSERT INTO monitors VALUES (?,?) ON CONFLICT(name) DO UPDATE "
                       "SET observed=excluded.observed", (monitor, stamp))
            for condition in sorted(active ^ current):
                opened = condition in current
                event_id = uuid.uuid4().hex
                db.execute("INSERT INTO outbox(event_id,monitor,condition,transition,observed,due) "
                           "VALUES (?,?,?,?,?,?)", (event_id, monitor, condition,
                                                  "opened" if opened else "resolved", stamp, stamp))
                if opened:
                    db.execute("INSERT INTO incidents VALUES (?,?,?)",
                               (monitor, condition, event_id))
                else:
                    db.execute("DELETE FROM incidents WHERE monitor=? AND condition=?",
                               (monitor, condition))
        return True

    def claim(self, now):
        stamp = timestamp(now)
        with closing(_connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM outbox AS candidate
                WHERE delivered IS NULL AND due<=? AND (lease IS NULL OR lease_until<=?)
                  AND NOT EXISTS (SELECT 1 FROM outbox AS earlier
                      WHERE earlier.monitor=candidate.monitor
                      AND earlier.condition=candidate.condition AND earlier.seq<candidate.seq
                      AND earlier.delivered IS NULL)
                ORDER BY seq LIMIT 1
            """, (stamp, stamp)).fetchone()
            if row is None:
                return None
            token = uuid.uuid4().hex
            db.execute("UPDATE outbox SET attempts=attempts+1,lease=?,lease_until=?,due=? "
                       "WHERE seq=?",
                       (token, stamp + LEASE_SECONDS, stamp + LEASE_SECONDS, row["seq"]))
            return {"payload": {"event_id": row["event_id"], "monitor": row["monitor"],
                                "condition": row["condition"], "transition": row["transition"],
                                "observed_at": datetime.fromtimestamp(
                                    row["observed"], UTC).isoformat()},
                    "lease": token, "attempts": row["attempts"] + 1}

    def ack(self, event, now):
        with closing(_connect(self.path)) as db:
            return db.execute("UPDATE outbox SET delivered=?,lease=NULL,lease_until=NULL,"
                              "failure=NULL WHERE event_id=? AND lease=? "
                              "AND delivered IS NULL AND lease_until>?",
                              (timestamp(now), event["payload"]["event_id"], event["lease"],
                               timestamp(now))).rowcount == 1

    def fail(self, event, now, reason):
        if reason not in {"transport", "http_status", "acknowledgement"}:
            raise ValueError("Unsupported delivery failure")
        delay = min(3600, 60 * 2 ** min(event["attempts"] - 1, 6))
        with closing(_connect(self.path)) as db:
            return db.execute("UPDATE outbox SET due=?,lease=NULL,lease_until=NULL,failure=? "
                              "WHERE event_id=? AND lease=? "
                              "AND delivered IS NULL AND lease_until>?",
                              (timestamp(now) + delay, reason, event["payload"]["event_id"],
                               event["lease"], timestamp(now))).rowcount == 1

    def status(self):
        with closing(_connect(self.path)) as db, db:
            db.execute("BEGIN")
            active = {}
            for row in db.execute("SELECT monitor,condition FROM incidents "
                                  "ORDER BY monitor,condition"):
                active.setdefault(row[0], []).append(row[1])
            return {"pending": db.execute(
                        "SELECT count(*) FROM outbox WHERE delivered IS NULL").fetchone()[0],
                    "active": active,
                    "observed_at": {row[0]: datetime.fromtimestamp(row[1], UTC).isoformat()
                                    for row in db.execute("SELECT name,observed FROM monitors")}}


def heartbeat(path, monitor):
    monitor_name(monitor)
    with closing(_connect(path, readonly=True)) as db, db:
        db.execute("BEGIN")
        row = db.execute("SELECT observed FROM monitors WHERE name=?", (monitor,)).fetchone()
        pending = db.execute("SELECT min(observed) FROM outbox "
                             "WHERE monitor=? AND delivered IS NULL",
                             (monitor,)).fetchone()[0]
        for value in (row[0] if row else None, pending):
            if value is not None and (type(value) not in {int, float} or not math.isfinite(value)):
                raise ValueError("Invalid queue heartbeat evidence")
        return {"observed_at": datetime.fromtimestamp(row[0], UTC) if row else None,
                "pending_since": (datetime.fromtimestamp(pending, UTC)
                                  if pending is not None else None)}


def endpoint_url(endpoint):
    try:
        if not isinstance(endpoint, str) or any(ord(c) < 33 or ord(c) == 127 for c in endpoint):
            raise ValueError
        url = urlsplit(endpoint)
        if (not url.hostname or url.username is not None or url.password is not None
                or url.fragment or url.port == 0
                or not (url.scheme == "https" or
                        (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"}))):
            raise ValueError
        return url
    except ValueError:
        raise ValueError("Use HTTPS or loopback HTTP without userinfo or fragments") from None


def _validate_message(payload, token):
    if (not isinstance(payload, dict) or set(payload) != {
            "event_id", "monitor", "condition", "transition", "observed_at"}
            or not isinstance(payload["event_id"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", payload["event_id"])
            or payload["condition"] not in CONDITIONS
            or payload["transition"] not in {"opened", "resolved"}):
        raise ValueError("Unsupported alert payload")
    monitor_name(payload["monitor"])
    timestamp(datetime.fromisoformat(payload["observed_at"]))
    if (not isinstance(token, str) or len(token) > 4096
            or any(not 33 <= ord(c) <= 126 for c in token)):
        raise ValueError("Invalid receiver token")


def _post(payload, endpoint, token):
    url = endpoint_url(endpoint)
    _validate_message(payload, token)
    cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    connection = cls(url.hostname, port=url.port, timeout=5)
    try:
        headers = {"Content-Type": "application/json", "Idempotency-Key": payload["event_id"]}
        if token:
            headers["Authorization"] = "Bearer " + token
        connection.request("POST", (url.path or "/") + ("?" + url.query if url.query else ""),
                           json.dumps(payload).encode(), headers)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            return "http_status"
        data = response.read(4097)
        if len(data) > 4096:
            return "acknowledgement"
        try:
            ack = json.loads(data)
        except (ValueError, UnicodeError):
            return "acknowledgement"
        return (None if isinstance(ack, dict) and ack.get("event_id") == payload["event_id"]
                else "acknowledgement")
    except (OSError, http.client.HTTPException):
        return "transport"
    finally:
        connection.close()


def send(payload, endpoint, *, token=""):
    endpoint_url(endpoint)
    _validate_message(payload, token)
    # A process deadline also bounds DNS, TLS and a receiver that trickles response bytes.
    try:
        result = subprocess.run(
            [sys.executable, "-m", "nightly.alerts"],
            input=json.dumps({"payload": payload, "endpoint": endpoint, "token": token}).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "transport"
    outcome = result.stdout.strip()
    if result.returncode == 0 and outcome in {
            b"ok", b"http_status", b"acknowledgement", b"transport"}:
        return None if outcome == b"ok" else outcome.decode("ascii")
    return "transport"


def deliver(queue, endpoint, *, token="", limit=20):
    endpoint_url(endpoint)
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("Delivery batch must contain 1 to 20 events")
    attempted = acknowledged = 0
    for _ in range(limit):
        event = queue.claim(datetime.now(UTC))
        if event is None:
            break
        attempted += 1
        reason = send(event["payload"], endpoint, token=token)
        if reason is None:
            acknowledged += queue.ack(event, datetime.now(UTC))
        else:
            queue.fail(event, datetime.now(UTC), reason)
    return {"attempted": attempted, "acknowledged": acknowledged,
            "pending": queue.status()["pending"]}


if __name__ == "__main__":
    # Internal bounded transport worker; configuration travels on stdin, never process arguments.
    deadline = threading.Timer(10, lambda: os._exit(1))
    deadline.daemon = True
    deadline.start()  # Remain bounded even if the caller dies without terminating its child.
    try:
        message = json.loads(sys.stdin.buffer.read(16385))
        print(_post(message["payload"], message["endpoint"], message["token"]) or "ok")
    except (ValueError, TypeError, KeyError, OSError):
        print("transport")
        raise SystemExit(1) from None
