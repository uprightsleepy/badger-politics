"""Reconciled source inputs must rebuild the reviewed rows without a database repair."""
import json
import shutil
import sqlite3
from contextlib import closing

import pytest
from test_build_local import collected, history  # noqa: F401
from test_checks import db_path as checked_database  # noqa: F401
from test_collect_available import saved_run  # noqa: F401
from test_nightly import seeded  # noqa: F401
from test_recover_local import pair  # noqa: F401

import build_local
from nightly.storage import digest


@pytest.fixture
def finance_inputs(pair):  # noqa: F811
    source, historical_db, reference = pair
    build_local.recover_existing(source, historical_db, reference)
    folder = reference.parent / "cfis"
    folder.mkdir()
    with closing(sqlite3.connect(source / "wi-local.sqlite")) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute("SELECT * FROM contributions"):
            (folder / f"tx-{row['date'][:7]}.json").write_text(json.dumps([dict(row)]))
        mapped = [dict(row) for row in db.execute("SELECT * FROM cfis_committees")]
        (folder / "committee_map.json").write_text(json.dumps(mapped))
    return folder, reference / "wi-local.sqlite", historical_db


def test_recovered_receipts_become_normal_month_inputs(finance_inputs):
    from reconcile_inputs import normalize_receipts

    folder, reference, historical_db = finance_inputs
    before = digest(folder / "tx-2026-11.json")
    result = normalize_receipts(folder, reference, historical_db, "2026-12-22")
    rows = json.loads((folder / "tx-2016-02.json").read_text())
    assert [(row["id"], row["date"], row["amount"]) for row in rows] == [
        (1, "2016-02-19", 19.0), (2, "2016-02-20", 23.0)]
    assert digest(folder / "tx-2026-11.json") == before
    assert result["contributions"] == 1
    assert result["source_sha256"] == digest(historical_db)
    assert result["source_date"] == "2026-09-15"
    assert result["finance_as_of"] == "2026-12-22"


@pytest.mark.parametrize("mutation", ["amount", "date", "missing"])
def test_unreviewed_receipt_changes_leave_inputs_untouched(finance_inputs, mutation):
    from reconcile_inputs import normalize_receipts

    folder, reference, historical_db = finance_inputs
    if mutation == "amount":
        path = folder / "tx-2016-02.json"
        rows = json.loads(path.read_text())
        rows[0]["amount"] = 0
        path.write_text(json.dumps(rows))
    elif mutation == "missing":
        (folder / "tx-2016-02.json").write_text("[]")
    before = {p.name: digest(p) for p in folder.iterdir()}
    with pytest.raises(ValueError):
        normalize_receipts(folder, reference, historical_db,
                           "2026-12-23" if mutation == "date" else "2026-12-22")
    assert {p.name: digest(p) for p in folder.iterdir()} == before


@pytest.mark.parametrize("tamper", ["manifest", "source", "history", "missing-baseline",
                                  "reference-binding", "source-binding"])
def test_sealed_input_validation_rejects_changed_or_incomplete_inputs(
    tmp_path, seeded, monkeypatch, tamper,  # noqa: F811
):
    import reconcile_inputs

    package = tmp_path / "scratch"
    doc = json.loads((package / "upload.json").read_text())
    historical = tmp_path / "seed/data/wi.sqlite"
    shutil.copyfile(historical, package / "historical.sqlite")
    doc["historical_database"] = {"sha256": digest(historical),
                                  "bytes": historical.stat().st_size}
    doc["reconciliation"] = {"finance_as_of": "2026-12-22", "reference_sha256": "a" * 64,
                             "source_sha256": digest(historical)}
    monkeypatch.setattr(reconcile_inputs, "REFERENCE_SHA256", "a" * 64)
    monkeypatch.setattr(build_local, "HISTORY_SHA256", digest(historical))
    manifest = package / "manifest.json"
    manifest.write_text(json.dumps(doc))
    expected = digest(manifest)
    if tamper == "manifest":
        manifest.write_text("{}")
    elif tamper == "source":
        (package / "cfis.tar.gz").write_bytes(b"wrong source")
    elif tamper == "history":
        (package / "historical.sqlite").write_bytes(b"wrong archive")
    elif tamper == "missing-baseline":
        doc.pop("history")
        manifest.write_text(json.dumps(doc))
        expected = digest(manifest)
    else:
        field = "reference_sha256" if tamper == "reference-binding" else "source_sha256"
        doc["reconciliation"][field] = "b" * 64
        manifest.write_text(json.dumps(doc))
        expected = digest(manifest)
    with pytest.raises((ValueError, RuntimeError), match="digest|baseline|histor|Size|binding"):
        reconcile_inputs.verify_inputs(package, expected)


def test_prepare_rejects_conflicting_council_roster_before_publishing(
    tmp_path, collected, history, checked_database, monkeypatch,  # noqa: F811
):
    import reconcile_inputs

    original = build_local.restore

    def altered_restore(store, root, run_id, revision):
        result = original(store, root, run_id, revision)
        path = root / "_data/local/greenbaywi/roster.json"
        roster = json.loads(path.read_text())
        roster["members"][0]["name"] = "Different Person"
        path.write_text(json.dumps(roster))
        return result

    monkeypatch.setattr(build_local, "restore", altered_restore)
    monkeypatch.setattr(reconcile_inputs, "REFERENCE_SHA256", digest(checked_database))
    # Finance normalization has its own real-data tests; isolate the council seal boundary.
    monkeypatch.setattr(reconcile_inputs, "normalize_receipts", lambda *args: {
        "finance_as_of": "2026-12-22", "reference_sha256": digest(checked_database),
        "source_sha256": digest(history)})
    output = tmp_path / "sealed"
    with pytest.raises(ValueError, match="roster|member|identity"):
        reconcile_inputs.prepare(collected, "123", checked_database, history, output, "a" * 40)
    assert not output.exists()
