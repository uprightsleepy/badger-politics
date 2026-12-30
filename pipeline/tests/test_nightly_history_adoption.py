"""Reviewed corrections advance local history without losing rollback or weakening replay."""
import json
import shutil
import sqlite3
from contextlib import closing

import pytest
from test_nightly import REV, runner, simulate_stage
from test_nightly import seeded as seeded  # noqa: F401
from test_nightly_adoption import fingerprint
from test_nightly_adoption import prepared as prepared  # noqa: F401

from importer.history import fingerprint as history_fingerprint
from importer.history import inventory, verify_history, write_inventory
from nightly.adoption import adopt, validate_adopted
from nightly.runner import LATEST, LOCK
from nightly.storage import Conflict, StorageError, digest


@pytest.fixture
def correction(tmp_path, prepared):
    store, package, _, _ = prepared
    database = tmp_path / "seed/data/wi.sqlite"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("INSERT INTO people (id,name) VALUES ('p1','Example')")
        db.execute("INSERT INTO contributions (id,person_id,committee_entity_id,date,amount)"
                   " VALUES (1,'p1',10,'2025-03-01',12.34)")
    before = inventory(database)
    baseline = tmp_path / "before.json.gz"
    expanded = write_inventory(before, baseline)
    current, generation = store.read_json(LATEST)
    current["history"] = {
        **store.upload("parser-state/seed/before-review/history.json.gz", baseline),
        "expanded_bytes": expanded,
    }
    store.put_json(LATEST, current, tmp_path, generation)
    generation = store.read_json(LATEST)[1]
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE contributions SET amount=25 WHERE id=1")
    after = inventory(database)
    target = package / "history.json.gz"
    expanded = write_inventory(after, target)
    manifest = package / "manifest.json"
    document = json.loads(manifest.read_text())
    sha = digest(target)
    document["history"] = {
        "object": "parser-state/seed/reviewed-test/history.json.gz", "sha256": sha,
        "generation": str(int(sha, 16)), "bytes": target.stat().st_size,
        "expanded_bytes": expanded,
    }
    manifest.write_text(json.dumps(document))
    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({
        "version": 1, "before": history_fingerprint(before), "after": history_fingerprint(after),
        "reason": "Reviewed the amended filing", "source": "https://example.gov/filing.pdf",
    }))
    return store, package, digest(manifest), generation, approval, database


def test_reviewed_history_is_the_next_build_baseline_without_an_override(tmp_path, correction):
    store, package, sha, generation, approval, database = correction
    before = fingerprint(store)
    original = store.path(LATEST).read_bytes()
    adopt(store, package, sha, generation, REV, "901", "Reviewed finance",
          history_approval=approval)
    current, _ = store.read_json(LATEST)
    validate_adopted(store, current)
    assert store.source(current["input_adoption"]["previous_manifest"]).read_bytes() == original
    assert all(digest(store.path(name)) == value
               for name, value in before.items() if name != LATEST)
    proof = current["input_adoption"]["history_review"]
    assert store.source(proof).exists()
    replay = runner(tmp_path, store, "import", run_id="903", execution="903-1")
    replay.acquire()
    try:
        assert replay.restore("import", build_only=True)
        simulate_stage(replay, "import")
        shutil.copyfile(database, replay.root.parent / "data/wi.sqlite")
        replay.checkpoint("import")
        enriched = runner(tmp_path, store, "enrich", run_id="903", execution="903-1")
        assert enriched.restore("enrich")
        baseline = enriched.scratch / "history-baseline.json.gz"
        report = tmp_path / "history-report.json"
        verify_history(database, baseline, report)
        assert json.loads(report.read_text())["changes"] == {}
        assert not (replay.root / "importer/history-correction.json").exists()
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE contributions SET amount=12.34 WHERE id=1")
        with pytest.raises(ValueError, match="Historical records"):
            verify_history(database, baseline, report)
    finally:
        replay.release()
    after = fingerprint(store)
    adopt(store, package, sha, generation, REV, "902", "Reviewed finance",
          history_approval=approval)
    assert fingerprint(store) == after


@pytest.mark.parametrize("problem", ["missing", "before", "after", "reason", "source",
                                     "version", "not-object", "malformed"])
def test_unapproved_history_never_changes_active_state(correction, problem):
    store, package, sha, generation, approval, _ = correction
    before = fingerprint(store)
    doc = json.loads(approval.read_text())
    if problem == "missing":
        approval = None
    elif problem == "malformed":
        approval.write_text("{")
    else:
        if problem == "not-object":
            doc = []
        else:
            doc[problem] = {"before": "0" * 64, "after": "f" * 64, "reason": " ",
                            "source": "http://example.gov/filing", "version": 2}[problem]
        approval.write_text(json.dumps(doc))
    with pytest.raises((ValueError, Conflict), match="history|History|approval|Expecting"):
        adopt(store, package, sha, generation, REV, "901", "Reviewed finance",
              history_approval=approval)
    assert fingerprint(store) == before
    assert not store.path(LOCK).exists()


@pytest.mark.parametrize("problem", ["missing", "bytes", "binding", "fingerprint", "path"])
def test_replay_rejects_missing_or_misbound_history_review(tmp_path, correction, problem):
    store, package, sha, generation, approval, _ = correction
    adopt(store, package, sha, generation, REV, "901", "Reviewed finance",
          history_approval=approval)
    current, active_generation = store.read_json(LATEST)
    ref = current["input_adoption"]["history_review"]
    if problem == "missing":
        del current["input_adoption"]["history_review"]
        store.put_json(LATEST, current, tmp_path, active_generation)
    elif problem == "bytes":
        store.source(ref).write_bytes(b"wrong")
    elif problem == "path":
        current["input_adoption"]["history_review"] = store.upload(
            "parser-state/adoptions/901/other-review.json", store.source(ref))
        store.put_json(LATEST, current, tmp_path, active_generation)
    else:
        record = store.read_json(ref["object"])[0]
        record["input_manifest_sha256" if problem == "binding" else "before"] = "0" * 64
        store.source(ref).write_text(json.dumps(record))
        current["input_adoption"]["history_review"] = store.metadata(ref["object"])
        store.put_json(LATEST, current, tmp_path, active_generation)
    replay = runner(tmp_path, store, "import", run_id="903", execution="903-1")
    replay.acquire()
    try:
        with pytest.raises((ValueError, StorageError), match="history|History|digest|Size"):
            replay.restore("import", build_only=True)
    finally:
        replay.release()


def test_reviewed_adoption_retry_preserves_exact_history_receipt(correction, monkeypatch):
    store, package, sha, generation, approval, _ = correction
    original = store.path(LATEST).read_bytes()
    put = store.put_json

    def interrupt(name, *args, **kwargs):
        if name == LATEST:
            raise StorageError("interrupted before pointer commit")
        return put(name, *args, **kwargs)

    monkeypatch.setattr(store, "put_json", interrupt)
    with pytest.raises(StorageError, match="interrupted"):
        adopt(store, package, sha, generation, REV, "901", "Reviewed finance",
              history_approval=approval)
    assert store.path(LATEST).read_bytes() == original
    review_path = store.path("parser-state/adoptions/901/history-review.json")
    saved = review_path.read_bytes()
    monkeypatch.setattr(store, "put_json", put)
    adopt(store, package, sha, generation, REV, "901", "Reviewed finance",
          history_approval=approval)
    assert review_path.read_bytes() == saved
    validate_adopted(store, store.read_json(LATEST)[0])
