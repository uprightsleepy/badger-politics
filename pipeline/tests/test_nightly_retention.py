"""Approved retained inputs never authorize collection or invent source freshness."""
import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime

import pytest
from test_build_local import green_bay, history  # noqa: F401
from test_nightly import REV
from test_nightly import seeded as seeded
from test_nightly_health import fresh_manifest as fresh_manifest
from test_nightly_progress import setup_runner

from importer import historical_local
from nightly import health, local, policies
from nightly.progress import Progress
from nightly.runner import LATEST, LOCK
from nightly.stages import commands
from nightly.storage import digest
from scraper.source_access import SourceAccess, SourceAccessError, policy_digest

LEGISTAR = ("webapi.legistar.com", "milwaukee.legistar.com", "madison.legistar.com",
            "cityofappleton.legistar.com", "waukesha.legistar.com", "westalliswi.legistar.com")


@pytest.mark.parametrize("retained", [True, False])
def test_import_snapshot_exposes_retained_finance_date_without_refreshing_it(
    tmp_path, seeded, retained,
):
    from test_nightly import runner, simulate_stage

    from dataproducts.queries import meta
    from nightly.archive import unpack

    r = runner(tmp_path, seeded, "import")
    r.acquire()
    doc, generation = seeded.read_json(LATEST)
    doc.update(run_id=r.run_id, revision=r.revision, base_generation=generation, stage="import",
               finance_as_of="2025-03-31",
               source_checks={"cfis": "2025-03-29T01:00:00+00:00"})
    if retained:
        doc["source_retention"] = {"cfis": {"finance_as_of": "2025-03-29",
                                           "reason": "Reviewed fallback"}}
    r.context.write_text(json.dumps(doc))
    simulate_stage(r, "import")
    with closing(sqlite3.connect(r.root.parent / "data/wi.sqlite")) as db, db:
        db.execute("INSERT INTO meta VALUES ('finance_retained_as_of','2025-01-01')")
    r.checkpoint("import")
    saved = seeded.read_json(r.run_prefix + "import.json")[0]
    assert saved["source_checks"]["cfis"] == "2025-03-29T01:00:00+00:00"
    ref = saved["bundles"]["database"]
    archive = tmp_path / "database.tar.gz"
    seeded.download(ref, archive)
    unpack(archive, "database", tmp_path / "restored", ref["expanded_bytes"])
    with closing(sqlite3.connect(tmp_path / "restored/database/wi.sqlite")) as db:
        assert meta(db).get("finance_retained_as_of") == ("2025-03-29" if retained else None)


def historical_context():
    return {"finance_as_of": "2026-12-23", "historical_database": {
        "sha256": historical_local.SOURCE_SHA256, "bytes": 583122944}}


def test_completed_fresh_finance_clears_retention_notice(tmp_path, seeded):
    from test_nightly import complete_all

    doc, generation = seeded.read_json(LATEST)
    doc["source_retention"] = {"cfis": {"finance_as_of": "2025-01-01",
                                       "reason": "Reviewed fallback"}}
    seeded.put_json(LATEST, doc, tmp_path, generation)
    r = complete_all(tmp_path, seeded)
    completed = seeded.read_json(r.run_prefix + "enrich.json")[0]
    assert "cfis" not in completed["source_retention"]
    with closing(sqlite3.connect(r.root.parent / "data/wi.sqlite")) as db:
        row = db.execute("SELECT value FROM meta WHERE key='finance_retained_as_of'").fetchone()
        assert row is None


@pytest.mark.parametrize("host", LEGISTAR)
def test_operator_hold_rejects_legistar_before_any_transport(host):
    path = "/v1/milwaukee/Events" if host == "webapi.legistar.com" else "/Departments.aspx"
    with pytest.raises(SourceAccessError, match="paused"):
        SourceAccess(use_report=False).source("https://" + host + path)


def test_operator_hold_invalidates_the_previous_legistar_review():
    from resume_legistar import LocalReview

    with pytest.raises(SourceAccessError, match="review no longer matches"):
        LocalReview()


def test_policy_refresh_never_probes_held_legistar_hosts(tmp_path, monkeypatch):
    r = setup_runner(tmp_path)
    access = SourceAccess(use_report=False)

    def verify(host, policy):
        assert host not in LEGISTAR, "An explicit operator hold includes policy probes"

    monkeypatch.setattr(access, "verify_robots", verify)
    assert policies.refresh(r, access)
    report = r.store.read_json(max(r.store.list_names(policies.PREFIX)))[0]
    assert all(report["sources"][host]["state"] == "paused" for host in LEGISTAR)


def test_retained_community_plan_does_not_depend_on_unpacked_files(tmp_path):
    context = historical_context()
    selected = commands("community", tmp_path, "2026", context)
    assert selected[:2] == [["importer.historical_local", "_data/local"],
                           ["scraper.fetch_local_votes", "--tenant", "greenbaywi"]]
    (tmp_path / "_data/local").mkdir(parents=True)
    (tmp_path / "_data/local/historical-councils.json").write_text("{}")
    assert commands("community", tmp_path, "2026", context) == selected


def test_unreviewed_historical_descriptor_cannot_select_a_retention_path(tmp_path):
    context = historical_context()
    context["historical_database"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="historical|Historical"):
        commands("community", tmp_path, "2026", context)


def policy_report(access, blocked):
    now = time.time()
    return {"version": 1, "policy_sha256": policy_digest(access.policies),
            "started_at": now - 1, "sources": {
                host: ({"state": "blocked", "reason": "fixture denial"} if host in blocked else
                       {"state": "paused"} if policy.get("paused") else
                       {"state": "approved", "checked_at": now})
                for host, policy in access.policies.items()}}


def test_green_bay_requires_its_own_approval_without_requiring_held_councils(tmp_path):
    r = setup_runner(tmp_path)
    context = json.loads(r.context.read_text()) | historical_context()
    r.context.write_text(json.dumps(context))
    progress = Progress(r, "community", "2026")
    report = r.scratch / "policies.json"
    access = SourceAccess(use_report=False)
    doc = policy_report(access, set(LEGISTAR))
    report.write_text(json.dumps(doc))
    progress.check_policy(0, report)
    progress.check_policy(1, report)
    doc["sources"]["greenbaywi.api.civicclerk.com"] = {"state": "blocked"}
    report.write_text(json.dumps(doc))
    with pytest.raises(SourceAccessError, match="greenbaywi"):
        progress.check_policy(1, report)


def test_legislature_checks_its_own_host_before_starting_a_collector(tmp_path):
    r = setup_runner(tmp_path)
    progress = Progress(r, "legislature", "2026")
    report = r.scratch / "policies.json"
    report.write_text(json.dumps(policy_report(SourceAccess(use_report=False),
                                               {"docs.legis.wisconsin.gov"})))
    with pytest.raises(SourceAccessError, match="docs.legis"):
        progress.check_policy(0, report)
    progress.check_policy(1, report)


def test_unrelated_policy_denial_reaches_scoped_stage_without_publishing(
    tmp_path, seeded, monkeypatch,
):
    from nightly.local_store import LocalStore, import_seed

    store = LocalStore(tmp_path / "store")
    manifest = tmp_path / "scratch/upload.json"
    import_seed(store, manifest)
    before = store.read_json(LATEST)

    def refresh(runner, access, **kwargs):
        runner.store.put_json(policies.PREFIX + "20261223T000000.000000Z-123-1/1.json",
                              policy_report(access, {"www.westalliswi.gov"}), runner.scratch)
        return False

    def stage(runner, stage, cycle, *, report):
        sources = json.loads(report.read_text())["sources"]
        assert sources["www.westalliswi.gov"]["state"] == "blocked"
        raise RuntimeError("Reached scoped execution")

    monkeypatch.setattr(local.policies, "refresh", refresh)
    monkeypatch.setattr(local, "prepare_stage", lambda *args: None)
    monkeypatch.setattr(local, "run_stage", stage)
    with pytest.raises(RuntimeError, match="Reached scoped execution"):
        local.execute(store, manifest, "123", REV)
    assert store.read_json(LATEST) == before


def test_finance_scope_reaches_real_stage_execution(tmp_path, seeded, monkeypatch):
    from nightly.local_store import LocalStore

    store = LocalStore(tmp_path / "store")
    called = []
    actual = local.run_stage

    def execute(runner, stage, cycle, **kwargs):
        if stage != "legislature":
            raise RuntimeError("Legislature passed")
        return actual(runner, stage, cycle, **kwargs)

    monkeypatch.setattr(local.SourceAccess, "verify_robots", lambda *args: None)
    monkeypatch.setattr(local, "prepare_stage", lambda root, stage: (root / "scraper").mkdir())
    monkeypatch.setattr(local, "run_stage", execute)
    monkeypatch.setattr("nightly.__main__.run_local_command",
                        lambda args, *a, **kw: called.append(args[3]))
    with pytest.raises(RuntimeError, match="Legislature passed"):
        local.execute(store, tmp_path / "scratch/upload.json", "123", REV, finance_only=True)
    assert len(called) == 4


def test_corrupt_historical_inputs_stop_before_any_policy_probes(tmp_path, seeded, monkeypatch):
    from nightly.local_store import LocalStore, import_seed

    store = LocalStore(tmp_path / "store")
    manifest = tmp_path / "scratch/upload.json"
    import_seed(store, manifest)
    doc, generation = store.read_json(LATEST)
    doc.update(historical_context())
    store.put_json(LATEST, doc, tmp_path, generation)
    monkeypatch.setattr(local.policies, "refresh",
                        lambda *a, **kw: pytest.fail("Historical verification must precede probes"))
    with pytest.raises((ValueError, FileNotFoundError), match="historical|Historical"):
        local.execute(store, manifest, "123", REV)
    assert not store.path(LOCK).exists()


@pytest.mark.parametrize("tamper", [False, True])
def test_checkpoint_preserves_historical_dates_and_verifies_retained_inputs(
    tmp_path, seeded, history, monkeypatch, tamper,  # noqa: F811
):
    monkeypatch.setattr(historical_local, "SOURCE_SHA256", digest(history))
    r = setup_runner(tmp_path, seeded)
    folder = r.root / "_data/local"
    green_bay(folder / "greenbaywi")
    historical_local.seal(folder, history)
    doc, generation = seeded.read_json(LATEST)
    old = "2026-09-15T07:20:27+00:00"
    doc.update(historical_context(), run_id=r.run_id, revision=r.revision,
               base_generation=generation, stage="community", source_checks={"local": old})
    r.context.write_text(json.dumps(doc))
    progress = Progress(r, "community", "2026")
    progress.record(0)
    progress.record(1)
    (r.scratch / "success.json").write_text(json.dumps(r.receipt("community")))
    if tamper:
        (folder / "historical.sqlite").write_bytes(b"corrupt")
        before = set(seeded.objects)
        with pytest.raises(ValueError, match="Historical|historical"):
            r.checkpoint("community")
        assert set(seeded.objects) == before
    else:
        r.checkpoint("community")
        completed = seeded.read_json(r.run_prefix + "community.json")[0]
        assert completed["source_checks"]["local"] == old
        assert completed["source_checks"]["local:greenbaywi"] != old
        assert completed["source_retention"]["local"]["source_date"] == "2026-09-15"


def test_retained_source_is_never_reported_healthy_with_fresh_global_timestamps(fresh_manifest):
    fresh_manifest["source_retention"] = {"local": {"source_date": "2026-09-15",
        "tenants": list(historical_local.HISTORICAL), "reason": "operator-approved history"}}
    report = health.assess(fresh_manifest, now=datetime(2026, 12, 23, tzinfo=UTC))
    assert not report["healthy"]
    assert any("local" in issue and "retained" in issue for issue in report["issues"])


def test_historical_verifier_cli_rejects_tampering(tmp_path, history, monkeypatch):  # noqa: F811
    monkeypatch.setattr(historical_local, "SOURCE_SHA256", digest(history))
    folder = tmp_path / "local"
    folder.mkdir()
    historical_local.seal(folder, history)
    assert historical_local.main([str(folder)]) == 0
    (folder / "madison").mkdir()
    (folder / "madison/new.json").write_text("{}")
    with pytest.raises(ValueError, match="changed"):
        historical_local.main([str(folder)])


@pytest.mark.parametrize("receipt", ["month", "unit", "retention"])
def test_retained_preflight_accepts_specialized_resume_receipts(
    tmp_path, seeded, history, monkeypatch, receipt,  # noqa: F811
):
    from nightly.archive import pack

    monkeypatch.setattr(historical_local, "SOURCE_SHA256", digest(history))
    r = setup_runner(tmp_path, seeded)
    folder = r.root / "_data/local"
    historical_local.seal(folder, history)
    archive = tmp_path / "local.tar.gz"
    expanded = pack(folder, "local", archive)
    ref = {**seeded.upload(r.run_prefix + "local.tar.gz", archive),
           "expanded_bytes": expanded}
    current, generation = seeded.read_json(LATEST)
    current.update(historical_context())
    current["bundles"]["local"] = ref
    plan = {**current, "run_id": r.run_id, "revision": r.revision,
            "base_generation": generation, "stage": "legislature"}
    seeded.put_json(r.run_prefix + "plan.json", plan, r.scratch)
    if receipt == "month":
        doc = {key: plan[key] for key in (
            "version", "run_id", "revision", "base_generation", "finance_as_of")}
        doc.update(stage="finance-month", month="2025-01", bundle=current["bundles"]["cfis"])
        name = "months/2025-01.json"
    elif receipt == "unit":
        r.context.write_text(json.dumps({**plan, "stage": "community"}))
        progress = Progress(r, "community", "2026")
        progress.record(0)
        doc = {**progress.done[0], "outputs": {"local": ref}}
        name = "units/community/0.json"
    else:
        doc = {"run_id": r.run_id, "refs": [ref]}
        name = "retention-123-1.json"
    seeded.put_json(r.run_prefix + name, doc, r.scratch)
    before = dict(seeded.objects)
    local.verify_retained_inputs(r, current)
    assert seeded.objects == before

    if receipt == "unit":
        # A well-formed archive reference must not hide damaged historical content.
        (folder / "historical.sqlite").write_bytes(b"corrupt")
        expanded = pack(folder, "local", archive)
        bad = {**seeded.upload(r.run_prefix + "corrupt-local.tar.gz", archive),
               "expanded_bytes": expanded}
        for mapping in ("outputs", "inputs"):
            altered = {**doc, mapping: {"local": bad}}
            seeded.put_json(r.run_prefix + name, altered, r.scratch,
                            seeded.metadata(r.run_prefix + name)["generation"])
            with pytest.raises(ValueError, match="Historical|historical"):
                local.verify_retained_inputs(r, current)

    seeded.put_json(r.run_prefix + "plan.json", {"run_id": r.run_id}, r.scratch,
                    seeded.metadata(r.run_prefix + "plan.json")["generation"])
    with pytest.raises((KeyError, ValueError)):
        local.verify_retained_inputs(r, current)
