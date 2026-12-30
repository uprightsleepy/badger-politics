"""Offline replay uses real restore/checkpoint gates without inventing collection."""
import json
import sqlite3
from contextlib import closing

import pytest
from test_nightly import REV, runner, simulate_stage
from test_nightly import seeded as seeded  # noqa: F401
from test_nightly_adoption import fingerprint
from test_nightly_adoption import prepared as prepared

from nightly.finance import months_for
from nightly.runner import LATEST
from nightly.stages import commands
from nightly.storage import Conflict


def adopt_for_replay(prepared):
    from nightly.adoption import adopt

    store, package, sha, generation = prepared
    adopt(store, package, sha, generation, REV, "901", "Verified offline rebuild")
    return store


def test_replay_restores_import_directly_and_preserves_finance_and_source_dates(tmp_path, prepared):
    store = adopt_for_replay(prepared)
    first = runner(tmp_path, store, "import", run_id="903", execution="903-1")
    before = store.path(LATEST).read_bytes()
    first.acquire()
    assert first.restore("import", build_only=True)
    context = json.loads(first.context.read_text())
    assert context["finance_as_of"] == "2025-03-31"
    assert context["offline_build"]
    assert (first.root / "_data/cfis/restored.txt").read_text() == "approved restored input"
    assert not store.path(first.run_prefix + "federal.json").exists()
    simulate_stage(first, "import")
    first.checkpoint("import")
    final = runner(tmp_path, store, "enrich", run_id="903", execution="903-1")
    assert final.restore("enrich")
    simulate_stage(final, "enrich")
    final.checkpoint("enrich")
    completed = final.load(final.run_prefix + "enrich.json")
    assert completed["source_checks"] == {"cfis": "2025-03-31T01:00:00+00:00"}
    assert store.path(LATEST).read_bytes() == before
    with pytest.raises(ValueError, match="offline|Offline|replay"):
        final.publish()
    assert not store.path("snapshots").exists()
    final.release()


def test_offline_replay_cannot_use_unadopted_state(tmp_path, prepared):
    store, *_ = prepared
    first = runner(tmp_path, store, "import")
    first.acquire()
    before = fingerprint(store)
    with pytest.raises(ValueError, match="adopt"):
        first.restore("import", build_only=True)
    assert fingerprint(store) == before


def test_replay_plan_cannot_be_resumed_as_collection(tmp_path, prepared):
    store = adopt_for_replay(prepared)
    first = runner(tmp_path, store, "import", run_id="903", execution="903-1")
    first.acquire()
    first.restore("import", build_only=True)
    later = runner(tmp_path, store, "legislature", run_id="903", execution="903-1")
    with pytest.raises(ValueError, match="offline|Offline|replay"):
        later.restore("legislature")


def test_replay_retry_uses_original_plan_and_rejects_new_active_generation(tmp_path, prepared):
    store = adopt_for_replay(prepared)
    first = runner(tmp_path, store, "import", run_id="903", execution="903-1")
    first.acquire()
    first.restore("import", build_only=True)
    original = first.load(first.run_prefix + "plan.json")
    later = runner(tmp_path, store, "retry", run_id="903", execution="903-1")
    later.restore("import", build_only=True)
    assert later.load(later.run_prefix + "plan.json") == original
    current, generation = store.read_json(LATEST)
    current["operator_note"] = "changed after plan"
    store.put_json(LATEST, current, tmp_path, generation)
    final = runner(tmp_path, store, "changed", run_id="903", execution="903-1")
    with pytest.raises(Conflict, match="newer|stale|changed"):
        final.restore("import", build_only=True)


def test_new_collection_retires_active_adoption_evidence(tmp_path, prepared):
    store = adopt_for_replay(prepared)
    fresh = runner(tmp_path, store, "legislature", run_id="904", execution="904-1")
    fresh.acquire()
    assert fresh.restore("legislature")
    plan = fresh.load(fresh.run_prefix + "plan.json")
    assert "input_adoption" not in plan and "offline_finance" not in plan


@pytest.mark.parametrize("checkpoint", ["plan", "import"])
@pytest.mark.parametrize("change", ["bundle", "finance", "source-check"])
def test_replay_rejects_changed_cached_inputs_and_frozen_evidence(
    tmp_path, prepared, checkpoint, change,
):
    store = adopt_for_replay(prepared)
    first = runner(tmp_path, store, "import", run_id="903", execution="903-1")
    first.acquire()
    first.restore("import", build_only=True)
    if checkpoint == "import":
        simulate_stage(first, "import")
        first.checkpoint("import")
    name = first.run_prefix + checkpoint + ".json"
    doc = first.load(name)
    if change == "bundle":
        active = store.read_json(LATEST)[0]
        previous = store.read_json(active["input_adoption"]["previous_manifest"]["object"])[0]
        doc["bundles"]["cfis"] = previous["bundles"]["cfis"]
    elif change == "finance":
        doc["finance_as_of"] = "2025-04-01"
        doc["finance_completed_months"] = months_for(doc)
    else:
        doc["source_checks"]["cfis"] = "2025-04-01T01:00:00+00:00"
    store.path(name).write_text(json.dumps(doc))
    retry = runner(tmp_path, store, "retry", run_id="903", execution="903-1")
    with pytest.raises(ValueError, match="replay|Replay|adopt|finance|source"):
        retry.restore("import", build_only=True)


@pytest.mark.parametrize("change", ["missing-finance", "bundle"])
def test_completed_replay_still_requires_bound_finance_and_sources(
    tmp_path, prepared, monkeypatch, change,
):
    from nightly import rebuild

    store = adopt_for_replay(prepared)
    for stage in ("import", "enrich"):
        current = runner(tmp_path, store, stage, run_id="903", execution="903-1")
        current.acquire()
        current.restore(stage, build_only=stage == "import")
        simulate_stage(current, stage)
        current.checkpoint(stage)
    name = current.run_prefix + "enrich.json"
    doc = current.load(name)
    if change == "missing-finance":
        doc.pop("finance_completed_months")
    else:
        active = store.read_json(LATEST)[0]
        previous = store.read_json(active["input_adoption"]["previous_manifest"]["object"])[0]
        doc["bundles"]["cfis"] = previous["bundles"]["cfis"]
    store.path(name).write_text(json.dumps(doc))
    current.release()
    monkeypatch.setattr(rebuild, "run_stage", lambda *args: pytest.fail("completed stage reran"))
    output = tmp_path / "rejected"
    with pytest.raises(ValueError, match="replay|Replay|finance|Finance|source"):
        rebuild.execute(store, "903", REV, output)
    assert not (output / "wi-local.sqlite").exists()


def test_offline_commands_use_cached_wec_inputs_and_forbid_collection(tmp_path):
    (tmp_path / "_data/sessions/2025").mkdir(parents=True)
    context = {"offline_build": True, "finance_as_of": "2026-12-22"}
    selected = commands("import", tmp_path, "2026", context)
    assert selected
    assert all(command[0].startswith("importer.") for command in selected)
    assert [command for command in commands("import", tmp_path, "2026",
                                            {"finance_as_of": "2026-12-22"})
            if command[0].startswith("importer.")] == selected
    with pytest.raises(ValueError, match="offline|Offline"):
        commands("legislature", tmp_path, "2026", context)


@pytest.mark.parametrize("lose_history", [False, True])
def test_rebuild_exports_only_after_normal_checkpoint_gates(
    tmp_path, prepared, monkeypatch, lose_history,
):
    from nightly import rebuild

    store = adopt_for_replay(prepared)
    before = fingerprint(store)

    def simulated_importers(r, stage, cycle):
        simulate_stage(r, stage)
        if stage == "enrich" and lose_history:
            with closing(sqlite3.connect(r.root.parent / "data/wi.sqlite")) as db, db:
                db.execute("DELETE FROM bills WHERE id='b1'")

    monkeypatch.setattr(rebuild, "run_stage", simulated_importers)
    output = tmp_path / "output"
    if lose_history:
        with pytest.raises(ValueError, match="histor|Historical"):
            rebuild.execute(store, "903", REV, output)
        assert not (output / "wi-local.sqlite").exists()
    else:
        rebuild.execute(store, "903", REV, output)
        report = json.loads((output / "validation.json").read_text())
        assert report["post_import_repair"] is False
        assert report["bill_counts"] == {"2025": 100}
        with closing(sqlite3.connect(output / "wi-local.sqlite")) as db:
            assert db.execute("SELECT count(*) FROM bills").fetchone() == (100,)
        monkeypatch.setattr(rebuild, "run_stage",
                            lambda *args: pytest.fail("completed stage reran"))
        rebuild.execute(store, "903", REV, tmp_path / "retry-output")
        assert (output / "wi-local.sqlite").read_bytes() == (
            tmp_path / "retry-output/wi-local.sqlite").read_bytes()
    assert all(fingerprint(store)[name] == value for name, value in before.items())
    assert not store.path("parser-state/lock.json").exists()
