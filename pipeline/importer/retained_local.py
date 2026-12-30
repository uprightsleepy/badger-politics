"""Explicit normalized historical inputs, never represented as fresh provider responses."""
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime

from importer.civicclerk import event_record
from nightly.storage import digest

TABLES = ("local_events", "local_actions", "local_votes", "local_rollcalls")


def export_meetings(database, tenant, event_ids, source_sha256):
    if (digest(database) != source_sha256 or any(
        database.with_name(database.name + suffix).exists()
        and database.with_name(database.name + suffix).stat().st_size
        for suffix in ("-wal", "-journal")
    )):
        raise ValueError("Historical export requires a closed database with the reviewed digest")
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        coverage = json.loads(db.execute("SELECT value FROM meta WHERE key=?",
                                        (f"local_coverage_{tenant}",)).fetchone()[0])
        tables = {table: {
            "columns": [row[1] for row in db.execute(f"PRAGMA table_info({table})")],
            "rows": [row for event in event_ids for row in meeting_rows(db, table, tenant, event)],
        } for table in TABLES}
        if {row[1] for row in tables["local_events"]["rows"]} != set(event_ids):
            raise ValueError("Historical export is missing reviewed meetings")
        members = db.execute("SELECT person_id,name,slug,seat FROM local_members"
                             " WHERE tenant=? ORDER BY person_id", (tenant,)).fetchall()
    return {"version": 1, "tenant": tenant, "event_ids": event_ids,
            "source_sha256": source_sha256, "source_checked_at": coverage["checked_at"],
            "members": members, "tables": tables}


def meeting_rows(db, table, tenant, event):
    join = (" JOIN local_actions a USING (tenant,event_item_id)"
            if table == "local_votes" else "")
    return db.execute(f"SELECT t.* FROM {table} t{join} WHERE t.tenant=? AND event_id=?",
                      (tenant, event)).fetchall()


def import_meetings(db, spec, folder):
    counts = dict.fromkeys(TABLES, 0)
    path = folder / "retained-meetings.json"
    if not path.exists():
        return counts
    if path.is_symlink() or path.stat().st_size > 8 * 1024**2:
        raise ValueError("Invalid retained meeting input")
    doc = json.loads(path.read_text(encoding="utf-8"))
    tenant = spec["tenant"]
    if (not isinstance(doc, dict) or doc.get("version") != 1
            or spec.get("provider") != "civicclerk" or doc.get("tenant") != tenant
            or not isinstance(doc.get("source_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", doc["source_sha256"])):
        raise ValueError("Invalid retained meeting provenance")
    try:
        checked = datetime.fromisoformat(doc["source_checked_at"])
        if checked.tzinfo is None:
            raise ValueError("Missing historical timezone")
        events = doc["event_ids"]
        if (not isinstance(events, list) or not events
                or any(type(event) is not int or event <= 0 for event in events)
                or len(set(events)) != len(events) or set(doc["tables"]) != set(TABLES)):
            raise ValueError("Invalid retained meeting identities")
        rows = {}
        for table in TABLES:
            data = doc["tables"][table]
            columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            if data["columns"] != columns or not isinstance(data["rows"], list):
                raise ValueError("Retained meeting schema mismatch")
            rows[table] = []
            for row in data["rows"]:
                if not isinstance(row, list) or len(row) != len(columns) or row[0] != tenant:
                    raise ValueError("Invalid retained meeting row")
                rows[table].append(dict(zip(columns, row, strict=True)))
        if {row["event_id"] for row in rows["local_events"]} != set(events):
            raise ValueError("Retained meeting inventory mismatch")
        if any(row["date"] > checked.date().isoformat() for row in rows["local_events"]):
            raise ValueError("Retained meeting postdates its source")
        listing = json.loads((folder / "events.json").read_text(encoding="utf-8"))
        for retained in rows["local_events"]:
            matches = [event for event in listing if event["id"] == retained["event_id"]]
            if (len(matches) != 1
                    or event_record(matches[0], spec)["EventDate"] != retained["date"]):
                raise ValueError("Current listing changed a retained meeting; review before import")
        actions = {row["event_item_id"]: row["event_id"] for row in rows["local_actions"]}
        if any(event not in events for event in actions.values()):
            raise ValueError("Invalid retained action relationship")
        for table in ("local_votes", "local_rollcalls"):
            for row in rows[table]:
                event = actions.get(row["event_item_id"])
                if event not in events or (table == "local_rollcalls" and row["event_id"] != event):
                    raise ValueError("Invalid retained vote relationship")
        members = doc["members"]
        if (not isinstance(members, list) or any(len(member) != 4 for member in members)
                or len({member[0] for member in members}) != len(members)):
            raise ValueError("Invalid retained member identities")
        for member in members:
            actual = db.execute("SELECT person_id,name,slug,seat FROM local_members"
                                " WHERE tenant=? AND person_id=?", (tenant, member[0])).fetchone()
            if actual != tuple(member):
                raise ValueError("Retained member identity changed")
        if any(row["person_id"] not in {member[0] for member in members}
               for table in ("local_votes", "local_rollcalls") for row in rows[table]):
            raise ValueError("Missing retained member identity")
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Malformed retained meeting input") from error

    for event in events:
        observed = (folder / f"event_{event}.json").exists() or db.execute(
            "SELECT 1 FROM local_events WHERE tenant=? AND event_id=?", (tenant, event)).fetchone()
        for table in TABLES:
            selected = [tuple(row.values()) for row in rows[table]
                        if (actions.get(row["event_item_id"]) if table == "local_votes"
                            else row["event_id"]) == event]
            if observed:
                actual = meeting_rows(db, table, tenant, event)
                if any(row not in actual for row in selected):
                    raise ValueError("Fresh meeting changed retained records; review before import")
            elif selected:
                values = ",".join("?" for _ in selected[0])
                db.executemany(f"INSERT INTO {table} VALUES ({values})", selected)
                counts[table] += len(selected)
    provenance = {key: doc[key] for key in ("source_sha256", "source_checked_at", "event_ids")}
    db.execute("INSERT INTO meta VALUES (?, ?)",
               (f"local_retained_{tenant}", json.dumps(provenance)))
    return counts
