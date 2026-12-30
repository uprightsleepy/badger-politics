"""Leaving office must not remove an accepted committee's historical receipts."""
import json
from contextlib import closing

import pytest
from test_cfis_paging import FIRST, LAST, RAW, FakeHttp

from scraper import fetch_cfis


@pytest.fixture
def mapping(tmp_path, make_db, monkeypatch):
    database = tmp_path / "wi.sqlite"
    with closing(make_db(database)) as db, db:
        db.executemany("INSERT INTO people(id,name,current_role,chamber) VALUES (?,?,?,?)", [
            ("old", "Old Member", "Former Representative", "lower"),
            ("new", "New Member", "Representative", "lower"),
        ])
        db.execute("INSERT INTO person_terms(person_id,chamber,district,start,end)"
                   " VALUES ('old','lower',1,'2025-01-06','2027-01-04')")
    prior = [{"person_id": "old", "person": "Old Member", "entity_id": 20,
              "committee": "Old Member for Assembly", "matched": "curated"}]
    path = tmp_path / "committee_map.json"
    path.write_text(json.dumps(prior))
    curated = tmp_path / "curated.json"
    curated.write_text(json.dumps({"new": {"entity_id": 30,
                                           "committee": "New Member for Assembly"}}))
    monkeypatch.setattr(fetch_cfis, "DATA_DIR", tmp_path)
    monkeypatch.setattr(fetch_cfis, "MAP_PATH", path)
    monkeypatch.setattr(fetch_cfis, "CURATED_PATH", curated)
    monkeypatch.setattr(fetch_cfis, "RETAINED_PATH", tmp_path / "no-retained.json")
    monkeypatch.setattr(fetch_cfis, "load_person_details", lambda: {})
    monkeypatch.setattr(fetch_cfis, "session", lambda: object())
    return database, path, curated, prior


def test_retired_mapping_survives_and_refreshed_receipt_keeps_its_owner(mapping):
    database, path, curated, prior = mapping
    fetch_cfis.build_map(database)
    mapped = json.loads(path.read_text())
    assert prior[0] in mapped
    http = FakeHttp([{"results": [RAW]}], counts=(1,))
    rows = fetch_cfis.fetch_window(http, fetch_cfis.load_committee_ids(), FIRST, LAST)[0]
    assert len(rows) == 1
    assert rows[0]["person_id"] == "old"
    assert rows[0]["committee_entity_id"] == 20


@pytest.mark.parametrize("damage", ["new-owner", "missing-person", "no-term", "curated-skip"])
def test_retained_mapping_conflicts_fail_before_replacing_accepted_map(mapping, damage):
    database, path, curated, prior = mapping
    if damage == "new-owner":
        curated.write_text(json.dumps({"new": {"entity_id": 20, "committee": "New Member"}}))
    elif damage == "curated-skip":
        doc = json.loads(curated.read_text())
        doc["old"] = {"skip": True, "reason": "Requires review"}
        curated.write_text(json.dumps(doc))
    else:
        import sqlite3

        with closing(sqlite3.connect(database)) as db, db:
            db.execute("DELETE FROM person_terms WHERE person_id='old'")
            if damage == "missing-person":
                db.execute("DELETE FROM people WHERE id='old'")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="CFIS|retained"):
        fetch_cfis.build_map(database)
    assert path.read_bytes() == before
