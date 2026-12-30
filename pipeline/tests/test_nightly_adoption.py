"""Local input adoption preserves rollback and commits only a verified manifest."""
import copy
import gzip
import json
import shutil

import pytest
from test_build_local import history  # noqa: F401
from test_nightly import REV, seeded  # noqa: F401

from nightly.archive import pack
from nightly.finance import months_for
from nightly.local_store import LocalStore, import_seed
from nightly.runner import LATEST, LOCK
from nightly.storage import Conflict, StorageError, digest


def fingerprint(store):
    return {p.relative_to(store.root).as_posix(): digest(p)
            for p in store.root.rglob("*") if p.is_file()}


@pytest.fixture
def prepared(tmp_path, seeded):  # noqa: F811
    store = LocalStore(tmp_path / "state")
    import_seed(store, tmp_path / "scratch/upload.json")
    store.upload("parser-state/checkpoints/runs/777/keep.json", b'{"old":"checkpoint"}')
    before, generation = store.read_json(LATEST)
    package = tmp_path / "prepared"
    shutil.copytree(tmp_path / "scratch", package)
    doc = copy.deepcopy(before)
    cfis = tmp_path / "new-cfis"
    cfis.mkdir()
    (cfis / "restored.txt").write_text("approved restored input")
    target = package / "cfis.tar.gz"
    expanded = pack(cfis, "cfis", target)
    sha = digest(target)
    doc["bundles"]["cfis"] = {
        "object": "parser-state/seed/adopted-test/cfis.tar.gz", "sha256": sha,
        "generation": str(int(sha, 16)), "bytes": target.stat().st_size,
        "expanded_bytes": expanded,
    }
    finance = {"finance_as_of": "2025-03-31"}
    finance["finance_completed_months"] = months_for(finance)
    doc["offline_finance"] = finance
    doc["source_checks"] = {"cfis": "2025-03-31T01:00:00+00:00"}
    doc["adoption_source"] = {"manifest_sha256": "b" * 64, "finance_receipt_sha256": "c" * 64}
    path = package / "manifest.json"
    path.write_text(json.dumps(doc))
    return store, package, digest(path), generation


def test_local_adoption_keeps_old_objects_and_exact_rollback_manifest(tmp_path, prepared):
    from nightly.adoption import adopt

    store, package, sha, generation = prepared
    before = fingerprint(store)
    previous = store.path(LATEST).read_bytes()
    adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")
    current, _ = store.read_json(LATEST)
    assert current["input_adoption"]["manifest_sha256"] == sha
    assert current["input_adoption"]["previous_generation"] == generation
    saved = current["input_adoption"]["previous_manifest"]
    assert store.source(saved).read_bytes() == previous
    assert "run_id" not in current
    assert store.verify_manifest(current)
    assert all(digest(store.path(name)) == value
               for name, value in before.items() if name != LATEST)
    after = fingerprint(store)
    adopt(store, package, sha, generation, REV, "902", "Verified offline rebuild")
    assert fingerprint(store) == after
    assert not store.path(LOCK).exists()


@pytest.mark.parametrize("problem", ["generation", "digest", "archive", "finance", "baseline",
                                     "finance-field"])
def test_rejected_adoption_keeps_active_manifest_and_checkpoints(prepared, problem):
    from nightly.adoption import adopt

    store, package, sha, generation = prepared
    before = fingerprint(store)
    if problem == "generation":
        generation = "123"
    elif problem == "digest":
        sha = "f" * 64
    elif problem == "archive":
        (package / "cfis.tar.gz").write_bytes(b"wrong")
    else:
        path = package / "manifest.json"
        doc = json.loads(path.read_text())
        if problem == "finance":
            doc["offline_finance"]["finance_completed_months"] = []
        elif problem == "finance-field":
            doc["offline_finance"]["bundles"] = {}
        else:
            doc["bill_counts"]["2025"] = 99
        path.write_text(json.dumps(doc))
        sha = digest(path)
    with pytest.raises((Conflict, StorageError, ValueError)):
        adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")
    assert fingerprint(store) == before


def test_interrupted_adoption_reuses_only_identical_immutable_objects(prepared, monkeypatch):
    from nightly.adoption import adopt

    store, package, sha, generation = prepared
    original = store.put_json
    before = store.path(LATEST).read_bytes()

    def fail_pointer(name, *args, **kwargs):
        if name == LATEST:
            raise StorageError("interrupted before manifest commit")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(store, "put_json", fail_pointer)
    with pytest.raises(StorageError, match="interrupted"):
        adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")
    assert store.path(LATEST).read_bytes() == before
    assert not store.path(LOCK).exists()
    monkeypatch.setattr(store, "put_json", original)
    adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")
    assert store.read_json(LATEST)[0]["input_adoption"]["manifest_sha256"] == sha


def test_existing_object_collision_is_not_treated_as_completed_adoption(prepared):
    from nightly.adoption import adopt

    store, package, sha, generation = prepared
    doc = json.loads((package / "manifest.json").read_text())
    store.upload(doc["bundles"]["cfis"]["object"], b"conflicting bytes")
    before = store.path(LATEST).read_bytes()
    with pytest.raises(StorageError, match="digest|Size"):
        adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")
    assert store.path(LATEST).read_bytes() == before


def test_adoption_refuses_a_cloud_store(prepared):
    from nightly.adoption import adopt

    _, package, sha, generation = prepared
    with pytest.raises(ValueError, match="local|Local"):
        adopt(object(), package, sha, generation, REV, "901", "Verified offline rebuild")


@pytest.mark.parametrize("published", [False, True])
def test_changed_active_inputs_cannot_reuse_an_old_adoption_receipt(tmp_path, prepared, published):
    from test_nightly import runner

    from nightly.adoption import adopt

    store, package, sha, generation = prepared
    adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")
    doc, current_generation = store.read_json(LATEST)
    previous = store.read_json(doc["input_adoption"]["previous_manifest"]["object"])[0]
    doc["bundles"]["cfis"] = previous["bundles"]["cfis"]
    if published:
        doc["run_id"] = "904"
        doc["completed_at"] = "2025-04-01T01:00:00+00:00"
        doc["snapshot"] = store.upload("snapshots/wi-later.sqlite.gz", gzip.compress(
            (tmp_path / "seed/data/wi.sqlite").read_bytes()))
    store.put_json(LATEST, doc, tmp_path, current_generation)
    before = store.path(LATEST).read_bytes()
    with pytest.raises((Conflict, ValueError), match="adopt|changed|published|differ"):
        adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")
    replay = runner(tmp_path, store, "import", run_id="905", execution="905-1")
    replay.acquire()
    with pytest.raises((Conflict, ValueError), match="adopt|changed|published|differ"):
        replay.restore("import", build_only=True)
    assert store.path(LATEST).read_bytes() == before
    replay.release()


def test_idempotent_adoption_checks_the_saved_rollback_generation(tmp_path, prepared):
    from nightly.adoption import adopt

    store, package, sha, generation = prepared
    adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")
    doc, current_generation = store.read_json(LATEST)
    doc["input_adoption"]["previous_manifest"] = store.upload(
        "parser-state/adoptions/901/different-previous.json", b'{"different": true}')
    store.put_json(LATEST, doc, tmp_path, current_generation)
    with pytest.raises((Conflict, ValueError), match="rollback|generation|adopt"):
        adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")


@pytest.mark.parametrize("changed_finance", [False, True])
def test_prepare_binds_original_finance_and_preserves_verified_bundles(
    tmp_path, seeded, history, monkeypatch, changed_finance,  # noqa: F811
):
    import build_local
    import reconcile_inputs
    from importer import historical_local
    from nightly.adoption import prepare, verify_package
    from nightly.archive import unpack

    package = tmp_path / "scratch"
    doc = json.loads((package / "upload.json").read_text())
    shutil.copyfile(history, package / "historical.sqlite")
    source_sha = digest(history)
    monkeypatch.setattr(build_local, "HISTORY_SHA256", source_sha)
    monkeypatch.setattr(historical_local, "SOURCE_SHA256", source_sha)
    finance = {"version": 1, "stage": "finance-committees", "run_id": "123", "revision": REV,
               "finance_as_of": "2026-12-22", "bill_counts": doc["bill_counts"],
               "bundles": doc["bundles"]}
    finance["finance_completed_months"] = months_for(finance)
    receipt = tmp_path / "finance.json"
    receipt.write_text(json.dumps(finance))
    doc["historical_database"] = {"bytes": history.stat().st_size, "sha256": source_sha}
    doc["reconciliation"] = {
        "finance_as_of": "2026-12-22", "source_sha256": source_sha,
        "reference_sha256": reconcile_inputs.REFERENCE_SHA256,
        "finance_run_id": "123", "finance_revision": REV,
        "finance_generation": str(int(digest(receipt), 16)),
        "input_refs": {"cfis": finance["bundles"]["cfis"]},
    }
    manifest = package / "manifest.json"
    manifest.write_text(json.dumps(doc))
    sha = digest(manifest)
    before = {p.name: digest(p) for p in package.iterdir() if p.is_file()}
    if changed_finance:
        receipt.write_text("{}")
    output = tmp_path / "normal-inputs"
    if changed_finance:
        with pytest.raises(ValueError, match="finance|Finance|receipt"):
            prepare(package, sha, output, receipt)
        assert not output.exists()
    else:
        prepare(package, sha, output, receipt)
        adopted = verify_package(output, digest(output / "manifest.json"))
        assert adopted["offline_finance"]["finance_as_of"] == "2026-12-22"
        for name in doc["bundles"]:
            if name != "local":
                assert digest(output / f"{name}.tar.gz") == doc["bundles"][name]["sha256"]
        assert adopted["history"] == doc["history"]
        restored = tmp_path / "restored"
        unpack(output / "local.tar.gz", "local", restored,
               adopted["bundles"]["local"]["expanded_bytes"])
        assert digest(restored / "local/historical.sqlite") == source_sha
        historical_local.verify(restored / "local")
    assert {p.name: digest(p) for p in package.iterdir() if p.is_file()} == before
