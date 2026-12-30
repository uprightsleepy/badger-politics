"""Private record inventories: unexplained historical loss blocks publication."""
import argparse
import gzip
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

# Identity, protected facts, reporting partition, optional monetary amount.
TABLES = {
    "bills": (("id",), ("session_id",), "session_id", None),
    "vote_events": (("id",), ("bill_id", "date"), "substr(date,1,4)", None),
    "vote_records": (("vote_event_id", "person_id"), ("option",), "vote_event_id", None),
    "contributions": (("id",), ("person_id", "committee_entity_id", "date", "amount",
                                "from_entity_id"), "substr(date,1,7)", "amount"),
    "cf_transactions": (("id",), ("filer_entity_id", "date", "amount", "direction",
                                  "other_entity_id", "final_recipient_id"),
                        "substr(date,1,7)", "amount"),
    "state_campaign_transactions": (("id",), ("filer_entity_id", "date", "amount", "direction",
                                             "other_entity_id", "final_recipient_id"),
                                    "substr(date,1,7)", "amount"),
    "local_events": (("tenant", "event_id"), ("date",), "tenant", None),
    "local_actions": (("tenant", "event_item_id"), ("event_id",), "tenant", None),
    "local_votes": (("tenant", "event_item_id", "person_id"), ("value",), "tenant", None),
    "local_rollcalls": (("tenant", "event_item_id", "person_id"), ("event_id", "value"),
                        "tenant", None),
    "federal_votes": (("id",), ("date", "chamber", "congress", "session"),
                      "CAST(congress AS TEXT)", None),
    "federal_vote_records": (("vote_id", "member_id"), ("vote_cast", "state"), "vote_id", None),
}
MAX_INVENTORY = 512 * 1024**2


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def inventory(path: Path) -> dict:
    result = {"version": 1, "tables": {}, "groups": {}}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Historical inventory requires an intact database")
        for table, (keys, facts, partition, amount) in TABLES.items():
            rows, groups = {}, {}
            fields = [*keys, *facts, partition, amount or "NULL"]
            for row in db.execute(f"SELECT {','.join(fields)} FROM {table}"):
                key = encoded(row[:len(keys)])
                if key in rows:
                    raise ValueError(f"Duplicate historical identity in {table}")
                rows[key] = fingerprint(row[len(keys):-2])
                group = groups.setdefault(str(row[-2]), {"rows": 0, "cents": 0})
                group["rows"] += 1
                if amount:
                    group["cents"] += int((Decimal(str(row[-1])) * 100).quantize(Decimal("1")))
            result["tables"][table], result["groups"][table] = rows, groups
    if not result["tables"]["bills"]:
        raise ValueError("Historical inventory requires nonempty bills")
    return result


def write_inventory(value: dict, path: Path):
    pending = path.with_suffix(".pending")
    size = 0
    with pending.open("wb") as output, gzip.GzipFile(fileobj=output, mode="wb", mtime=0) as stream:
        for chunk in json.JSONEncoder(sort_keys=True, separators=(",", ":")).iterencode(value):
            content = chunk.encode()
            size += len(content)
            if size > MAX_INVENTORY:
                raise ValueError("Historical inventory exceeds its size budget")
            stream.write(content)
    pending.replace(path)
    return size


def read_inventory(path: Path) -> dict:
    with gzip.open(path, "rb") as stream:
        content = stream.read(MAX_INVENTORY + 1)
    if len(content) > MAX_INVENTORY:
        raise ValueError("Historical inventory exceeds its size budget")
    doc = json.loads(content)
    if (not isinstance(doc, dict) or doc.get("version") != 1
            or set(doc.get("tables", {})) != set(TABLES)
            or set(doc.get("groups", {})) != set(TABLES) or not doc["tables"]["bills"]):
        raise ValueError("Invalid historical inventory; explicit migration required")
    for table in TABLES:
        rows, groups = doc["tables"][table], doc["groups"][table]
        if (not isinstance(rows, dict) or not isinstance(groups, dict)
                or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                       for value in rows.values())
                or any(not isinstance(group, dict) or set(group) != {"rows", "cents"}
                       or type(group["rows"]) is not int or group["rows"] < 0
                       or type(group["cents"]) is not int for group in groups.values())
                or sum(group["rows"] for group in groups.values()) != len(rows)):
            raise ValueError("Invalid historical inventory rows or totals")
    return doc


def compare(before: dict, after: dict) -> dict:
    changes = {}
    for table in TABLES:
        old, new = before["tables"][table], after["tables"][table]
        missing = [key for key in old if key not in new]
        changed = [key for key in old if key in new and old[key] != new[key]]
        if missing or changed:
            changes[table] = {"missing": len(missing), "changed": len(changed),
                              "missing_ids": missing, "changed_ids": changed,
                              "before_groups": before["groups"][table],
                              "after_groups": after["groups"][table]}
    return changes


def approval_matches(reviewed, before, after):
    return (isinstance(reviewed, dict) and reviewed.get("version") == 1
            and reviewed.get("before") == before and reviewed.get("after") == after
            and isinstance(reviewed.get("reason"), str) and bool(reviewed["reason"].strip())
            and isinstance(reviewed.get("source"), str)
            and reviewed["source"].startswith("https://"))


def verify_history(candidate: Path, baseline: Path, report: Path, *, approval: Path | None = None):
    before, after = read_inventory(baseline), inventory(candidate)
    changes = compare(before, after)
    result = {"version": 1, "before": fingerprint(before), "after": fingerprint(after),
              "changes": changes, "approved_correction": False}
    if changes and approval is not None:
        reviewed = json.loads(approval.read_text(encoding="utf-8"))
        result["approved_correction"] = approval_matches(
            reviewed, result["before"], result["after"])
    report.write_text(json.dumps(result, indent=2), encoding="utf-8")
    if changes and not result["approved_correction"]:
        raise ValueError("Historical records disappeared or changed; review the private report")
    return after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--approval", type=Path)
    args = parser.parse_args()
    verify_history(args.database, args.baseline, args.report, approval=args.approval)
    print("Historical records reconciled")


if __name__ == "__main__":
    main()
