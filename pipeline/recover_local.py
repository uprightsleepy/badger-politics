"""Reconcile only the reviewed omissions in the offline December build."""

import hashlib
import json
import sqlite3
from contextlib import closing

# SHA-256 of the sorted, comma-separated CFIS IDs absent from the November seed.
# A changed set needs review. Never undo deletions from a newer monthly scan.
RECEIPTS_SHA256 = "f0ca6eae332c01d4aa17ec6d81fc56c1acc87891edca3cf4fc8262eede9ea0fc"
RECEIPT_WINDOWS = "(date >= '2015-11' AND date < '2016-11') OR date LIKE '2026-08-%'"


def restore_receipts(db, as_of):
    missing = [str(row[0]) for row in db.execute(
        "SELECT id FROM old.contributions EXCEPT SELECT id FROM main.contributions ORDER BY 1"
    )]
    if not missing:
        return 0
    signature = hashlib.sha256(",".join(missing).encode()).hexdigest()
    if as_of != "2026-12-22" or signature != RECEIPTS_SHA256:
        raise ValueError("Unreviewed receipt gap or finance date")
    # In these unrefreshed windows the seed must be a strict subset. A new
    # or edited row could indicate a correction and requires another review.
    if db.execute(f"SELECT * FROM main.contributions WHERE {RECEIPT_WINDOWS}"
                  " EXCEPT SELECT * FROM old.contributions LIMIT 1").fetchone():
        raise ValueError("Changed contribution in a historical window")
    if db.execute("SELECT * FROM old.cfis_committees EXCEPT"
                  " SELECT * FROM main.cfis_committees LIMIT 1").fetchone():
        raise ValueError("Changed committee mapping")
    count = db.execute(
        "INSERT INTO main.contributions SELECT * FROM old.contributions AS o"
        f" WHERE ({RECEIPT_WINDOWS}) AND NOT EXISTS"
        " (SELECT 1 FROM main.contributions c WHERE c.id=o.id)"
    ).rowcount
    if count != len(missing) or db.execute(
        "SELECT * FROM old.contributions EXCEPT SELECT * FROM main.contributions LIMIT 1"
    ).fetchone():
        raise ValueError("Historical contributions did not reconcile")
    return count


def restore_green_bay(db):
    events = [row[0] for row in db.execute(
        "SELECT event_id FROM old.local_events WHERE tenant='greenbaywi' EXCEPT"
        " SELECT event_id FROM main.local_events WHERE tenant='greenbaywi' ORDER BY 1"
    )]
    if events != [9710, 9722]:
        raise ValueError("Unexpected Green Bay meeting gap")
    if db.execute(
        "SELECT person_id, name, slug, seat FROM old.local_members WHERE tenant='greenbaywi'"
        " EXCEPT SELECT person_id, name, slug, seat FROM main.local_members"
        " WHERE tenant='greenbaywi' LIMIT 1"
    ).fetchone():
        raise ValueError("Green Bay member identity changed")
    # Bring back whole meetings. No old calendar, roster, profile or coverage updates.
    counts = {"events": events}
    for table in ("local_events", "local_actions", "local_rollcalls", "local_votes"):
        join = (" JOIN old.local_actions a USING (tenant, event_item_id)"
                if table == "local_votes" else "")
        inserted = db.execute(
            f"INSERT INTO main.{table} SELECT t.* FROM old.{table} t{join}"
            " WHERE t.tenant='greenbaywi' AND event_id IN (?, ?)", events
        ).rowcount
        if table != "local_events":
            counts[table.removeprefix("local_")] = inserted
        if db.execute(f"SELECT * FROM old.{table} WHERE tenant='greenbaywi' EXCEPT"
                      f" SELECT * FROM main.{table} WHERE tenant='greenbaywi' LIMIT 1").fetchone():
            raise ValueError(f"Green Bay records changed in {table}")
    return counts


def reconcile(candidate, history, history_sha256):
    """Both inputs are private staging copies. The caller verifies the archive digest."""
    with closing(sqlite3.connect(candidate, uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("ATTACH DATABASE ? AS old", (history.as_uri() + "?mode=ro&immutable=1",))
        db.execute("BEGIN")
        row = db.execute("SELECT value FROM main.meta WHERE key='local_build'").fetchone()
        provenance = json.loads(row[0]) if row else {}
        if provenance.get("local_only") is not True or "recovery" in provenance:
            raise ValueError("Expected an unrecovered local build")
        provenance["recovery"] = {
            "source_date": "2026-09-15",
            "source_sha256": history_sha256,
            "contributions": restore_receipts(db, provenance["finance_as_of"]),
            "greenbaywi": restore_green_bay(db),
        }
        db.execute("UPDATE main.meta SET value=? WHERE key='local_build'",
                   (json.dumps(provenance),))
        return provenance
