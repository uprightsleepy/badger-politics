"""Successful source work survives later failures without satisfying a stage gate."""
import json
import subprocess

import pytest
from test_nightly import REV, Store
from test_nightly import seeded as seeded

from nightly.__main__ import run_stage
from nightly.runner import LATEST, Runner


def setup_runner(tmp_path, store=None, attempt="1"):
    store = store or Store()
    root = tmp_path / attempt / "pipeline"
    root.mkdir(parents=True)
    r = Runner(store, root, "123", REV, f"123-{attempt}")
    r.acquire()
    if LATEST not in store.objects:
        store.put_json(LATEST, {"run_id": "100"}, r.scratch)
    _, gen = store.read_json(LATEST)
    r.context.write_text(json.dumps({"run_id": "123", "revision": REV,
                                    "base_generation": gen, "stage": "community",
                                    "bundles": {}, "finance_as_of": "2026-12-23"}))
    for name in ("local", "subjects", "contacts"):
        (root / "_data" / name).mkdir(parents=True)
        (root / "_data" / name / "base").write_text("preserved")
    return r


def test_late_failure_saves_independent_units_and_resume_skips_completed(tmp_path, monkeypatch):
    from nightly.progress import restore_progress, save_progress
    r = setup_runner(tmp_path)
    called = []

    def execute(command, **kwargs):
        module = command[3]
        called.append(module)
        if module == "scraper.fetch_local_votes":
            raise subprocess.CalledProcessError(1, command)
        if module == "scraper.fetch_subjects":
            (r.root / "_data/subjects/new").write_text("complete")

    monkeypatch.setattr("nightly.__main__.subprocess.run", execute)
    with pytest.raises(subprocess.CalledProcessError):
        run_stage(r, "community", "2026")
    assert "scraper.fetch_contacts" in called
    assert not (r.scratch / "success.json").exists()
    save_progress(r, "community", "2026")
    r.release()
    resumed = setup_runner(tmp_path, r.store, "2")
    restore_progress(resumed, "community", "2026")
    assert (resumed.root / "_data/subjects/new").read_text() == "complete"
    called.clear()
    monkeypatch.setattr("nightly.__main__.subprocess.run",
                        lambda command, **kw: called.append(command[3]))
    run_stage(resumed, "community", "2026")
    assert called == ["scraper.fetch_local_votes"]
    assert (resumed.scratch / "success.json").exists()


def test_progress_requires_exact_revision_and_verified_output(tmp_path, monkeypatch):
    from nightly.progress import restore_progress, save_progress
    from nightly.storage import StorageError
    r = setup_runner(tmp_path)
    monkeypatch.setattr("nightly.__main__.subprocess.run", lambda *a, **kw: None)
    run_stage(r, "community", "2026")
    save_progress(r, "community", "2026")
    r.release()
    resumed = setup_runner(tmp_path, r.store, "2")
    resumed.revision = "b" * 40
    with pytest.raises(ValueError):
        restore_progress(resumed, "community", "2026")
    resumed.revision = REV
    name = max(n for n in r.store.objects if "/units/" in n and n.endswith(".tar.gz"))
    data, ref = r.store.objects[name]
    r.store.objects[name] = (data, {**ref, "sha256": "0" * 64})
    with pytest.raises(StorageError):
        restore_progress(resumed, "community", "2026")


def test_same_execution_does_not_retry_a_failed_source_in_another_job(tmp_path, monkeypatch):
    from nightly.progress import restore_progress, save_progress
    r = setup_runner(tmp_path)
    def deny(command, **kwargs):
        raise subprocess.CalledProcessError(1, command)
    monkeypatch.setattr("nightly.__main__.subprocess.run", deny)
    with pytest.raises(subprocess.CalledProcessError):
        run_stage(r, "community", "2026", unit=2)
    save_progress(r, "community", "2026")
    next_job = setup_runner(tmp_path / "next-job", r.store)
    restore_progress(next_job, "community", "2026")
    monkeypatch.setattr("nightly.__main__.subprocess.run",
                        lambda *a, **kw: pytest.fail("Failed host was contacted again"))
    with pytest.raises(ValueError, match="incomplete"):
        run_stage(next_job, "community", "2026", unit=4)


def test_independent_receipts_cannot_bypass_incomplete_pipeline(tmp_path, seeded):
    from test_nightly import complete, runner, simulate_stage
    r = runner(tmp_path, seeded)
    r.acquire()
    r.restore("legislature")
    complete(r, "legislature")
    independent = runner(tmp_path, seeded, "federal")
    assert independent.restore("federal", collection_only=True)
    simulate_stage(independent, "federal")
    with pytest.raises(ValueError, match="cannot complete"):
        independent.checkpoint("federal")
    assert independent.run_prefix + "federal.json" not in seeded.objects


def test_repeated_restore_counts_toward_one_run_transfer_budget(tmp_path, seeded, monkeypatch):
    from test_nightly import runner

    from nightly.stages import READS
    first = runner(tmp_path, seeded)
    first.acquire()
    doc, _ = seeded.read_json(LATEST)
    amount = sum(doc["bundles"][name]["bytes"] for name in READS["legislature"])
    monkeypatch.setattr("nightly.runner.MAX_DOWNLOAD", amount * 2 - 1)
    assert first.restore("legislature")
    retried = runner(tmp_path / "retry", seeded)
    with pytest.raises(ValueError, match="transfer budget"):
        retried.restore("legislature")


def test_resume_downloads_only_the_latest_complete_output_for_each_bundle(tmp_path, monkeypatch):
    from nightly.progress import restore_progress, save_progress
    r = setup_runner(tmp_path)
    monkeypatch.setattr("nightly.__main__.subprocess.run", lambda *a, **kw: None)
    run_stage(r, "community", "2026")
    save_progress(r, "community", "2026")
    r.release()
    resumed = setup_runner(tmp_path, r.store, "2")
    calls = []
    download = r.store.download
    def recorded(ref, target):
        calls.append(ref["object"])
        download(ref, target)
    monkeypatch.setattr(r.store, "download", recorded)
    restore_progress(resumed, "community", "2026")
    assert len(calls) == 3


@pytest.mark.parametrize("stage", [
    "finance", "finance-receipts", "finance-audit", "finance-committees",
    "finance-month", "import", "enrich",
])
def test_noncheckpointed_stage_runs_with_local_policy_report(tmp_path, monkeypatch, stage):
    from test_nightly_retention import policy_report

    from scraper.source_access import SourceAccess

    r = setup_runner(tmp_path)
    context = json.loads(r.context.read_text())
    context.update(stage=stage, month="2026-12")
    r.context.write_text(json.dumps(context))
    (r.root / "_data/sessions/2025").mkdir(parents=True)
    report = r.scratch / "policies.json"
    report.write_text(json.dumps(policy_report(SourceAccess(use_report=False), set())))
    environments = []
    monkeypatch.setenv("UNRELATED_TOKEN", "private")
    monkeypatch.setattr("nightly.__main__.run_local_command",
                        lambda args, timeout, **kwargs: environments.append(kwargs["env"]))

    run_stage(r, stage, "2026", report=report)

    assert json.loads((r.scratch / "success.json").read_text()) == {
        "stage": stage, "revision": REV, "execution": "123-1",
    }
    assert environments
    assert all(env["SOURCE_POLICY_REPORT"] == str(report) and "UNRELATED_TOKEN" not in env
               for env in environments)


def test_noncheckpointed_finance_still_refuses_denied_source(tmp_path, monkeypatch):
    from test_nightly_retention import policy_report

    from scraper.source_access import REPORT_ENV, SourceAccess, SourceAccessError

    r = setup_runner(tmp_path)
    context = json.loads(r.context.read_text())
    context["stage"] = "finance"
    r.context.write_text(json.dumps(context))
    (r.root / "_data/sessions/2025").mkdir(parents=True)
    report = r.scratch / "policies.json"
    report.write_text(json.dumps(policy_report(SourceAccess(use_report=False),
                                               {"campaignfinance.wi.gov"})))
    monkeypatch.setattr("scraper.source_access.requests.Session.get",
                        lambda *args, **kwargs: pytest.fail("Denied source reached transport"))

    def collector(args, timeout, **kwargs):
        if args[3] == "scraper.fetch_cfis":
            with monkeypatch.context() as child:
                child.setenv(REPORT_ENV, kwargs["env"][REPORT_ENV])
                SourceAccess().before_request(
                    "https://campaignfinance.wi.gov/api/trpc/entity.searchEntities", "GET")
            pytest.fail("Denied finance source was accepted")

    monkeypatch.setattr("nightly.__main__.run_local_command", collector)
    with pytest.raises(SourceAccessError, match="campaignfinance.wi.gov"):
        run_stage(r, "finance", "2026", report=report)
    assert not (r.scratch / "success.json").exists()
