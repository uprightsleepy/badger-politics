"""The local partial collector must never authorize a complete nightly."""

import json
import subprocess
from pathlib import Path

import pytest
from test_nightly import Store, seeded, simulate_month, simulate_stage  # noqa: F401

import resume_legistar
from nightly import local
from nightly.local_store import LocalStore
from nightly.runner import LATEST, LOCK, seed
from nightly.storage import StorageError
from scraper.source_access import SourceAccess, SourceAccessError, validate_report

ORIGINAL, CURRENT = resume_legistar.COMMUNITY_FIX
PREFIX = "parser-state/checkpoints/available/12301/"


@pytest.fixture
def saved_run(tmp_path, seeded, monkeypatch):  # noqa: F811
    store = LocalStore(tmp_path / "store")
    root = tmp_path / "seed/pipeline"
    (root / "_data/sessions/year").mkdir()
    (root / "_data/sessions/year/sample.txt").write_text("history")
    seed(Store(), root, tmp_path / "scratch", ORIGINAL)

    def collect(r, stage, cycle, *, report):
        if stage == "finance-month":
            simulate_month(r)
            return
        simulate_stage(r, stage)

    def prepare(root, stage):
        (root / "scraper").mkdir(parents=True)

    monkeypatch.setattr(SourceAccess, "verify_robots", lambda *_: None)
    monkeypatch.setattr(local, "prepare_stage", prepare)
    monkeypatch.setattr(local, "run_stage", collect)
    local.execute(store, tmp_path / "scratch/upload.json", "123", ORIGINAL, finance_only=True)
    return store


def test_collect_available_skips_legistar_and_resumes_each_step(saved_run, monkeypatch):
    import collect_available

    store = saved_run
    latest = store.read_json(LATEST)
    runs = "parser-state/checkpoints/runs/"
    before = sorted(store.list_names(runs))
    calls, hosts = [], []
    blocked = True

    def check(self, host, policy):
        assert not host.endswith(".legistar.com")
        hosts.append(host)

    def run(args, timeout, *, cwd, env, stdout, stderr, **kwargs):
        module = args[3]
        calls.append(module)
        assert 0 < timeout <= 5 * 3600
        assert not {"GITHUB_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS", "SECRET"} & env.keys()
        manifest = json.loads((cwd / "scraper/source_policies.json").read_text())["sources"]
        assert not any(h.endswith(".legistar.com") for h in manifest)
        report = json.loads(Path(env["SOURCE_POLICY_REPORT"]).read_text())
        validate_report(report, manifest, local.time.time())
        with pytest.raises(SourceAccessError):
            SourceAccess(manifest).source("https://webapi.legistar.com/v1/milwaukee/VoteTypes")
        assert module not in {"importer.checks", "importer.import_local", "scraper.fetch_cfis"}
        if module == "scraper.fetch_local_votes":
            assert args[4:] == ["--tenant", "greenbaywi"]
            (cwd / "_data/local/greenbaywi").mkdir()
            (cwd / "_data/local/greenbaywi/coverage.json").write_text("{}")
        if module == "scraper.fetch_federal_finance":
            assert args[4:] == ["--as-of", "2025-03-31"]
        if module == "scraper.fetch_subjects":
            (cwd / "_data/subjects/saved").write_text("verified")
        if module == "scraper.fetch_executive_orders":
            assert (cwd / "_data/subjects/saved").read_text() == "verified"
            if blocked:
                stdout.write(b"private source details")
                raise subprocess.CalledProcessError(1, args)
        if module == "importer.import_openstates":
            assert str(Path("_data/sessions/year")) in args
            (cwd.parent / "data/wi.sqlite").write_text("scratch")

    monkeypatch.setenv("SECRET", "private")
    monkeypatch.setattr(SourceAccess, "verify_robots", check)
    monkeypatch.setattr(collect_available, "run_local_command", run)
    monkeypatch.setattr(resume_legistar, "LocalReview", lambda: pytest.fail("Legistar review"))
    monkeypatch.setattr(local.Runner, "publish", lambda *_: pytest.fail("publish"))
    with pytest.raises(ValueError, match="exact source revision"):
        resume_legistar.resume(store, "123", "b" * 40, available_only=True)
    assert not calls and not hosts
    with pytest.raises(SourceAccessError, match="incomplete"):
        resume_legistar.resume(store, "123", CURRENT, available_only=True)
    assert "scraper.fetch_subjects" in calls and "scraper.fetch_contacts" not in calls
    assert not store.path(LOCK).exists() and store.read_json(LATEST) == latest
    assert not store.list_names("snapshots/")
    blocked = False
    assert resume_legistar.resume(store, "123", CURRENT, available_only=True) is None
    assert calls.count("scraper.fetch_executive_orders") == 2
    for module in (
        "scraper.fetch_local_profiles", "scraper.fetch_local_votes", "scraper.fetch_subjects",
        "scraper.fetch_contacts", "scraper.fetch_federal_votes", "scraper.fetch_federal_finance",
        "scraper.fetch_court_dockets", "scraper.fetch_wec", "scraper.fetch_wec_results",
        "importer.enrich_lrb", "importer.enrich_companions", "importer.import_amendments",
    ):
        assert calls.count(module) == 1
    assert "greenbaywi.api.civicclerk.com" in hosts and "docs.legis.wisconsin.gov" in hosts
    assert "campaignfinance.wi.gov" not in hosts
    assert sorted(store.list_names(runs)) == before and store.read_json(LATEST) == latest
    assert not store.list_names("snapshots/") and not store.path(LOCK).exists()
    names = store.list_names(PREFIX)
    assert len([n for n in names if n.endswith(".json")]) == 13
    assert not list(store.root.rglob("*.sqlite"))
    calls.clear()
    hosts.clear()
    resume_legistar.resume(store, "123", CURRENT, available_only=True)
    assert not calls and not hosts
    store.path(next(n for n in names if n.endswith(".tar.gz"))).write_bytes(b"truncated")
    with pytest.raises(StorageError):
        resume_legistar.resume(store, "123", CURRENT, available_only=True)
    assert not calls and not hosts and not store.path(LOCK).exists()


def test_blocked_group_does_not_authorize_requests_or_freeze_other_sources(saved_run, monkeypatch):
    import collect_available

    store = saved_run
    latest = store.read_json(LATEST)
    ran = []
    checked = []

    def check(self, host, policy):
        checked.append(host)
        if host == "greenbaywi.api.civicclerk.com":
            raise SourceAccessError("HTTP 403")

    def run(args, timeout, *, cwd, **kwargs):
        ran.append(args[3])
        if args[3] == "importer.import_openstates":
            (cwd.parent / "data/wi.sqlite").write_text("temporary")

    monkeypatch.setattr(SourceAccess, "verify_robots", check)
    monkeypatch.setattr(collect_available, "run_local_command", run)
    with pytest.raises(SourceAccessError, match="scraper.fetch_local_votes policy"):
        resume_legistar.resume(store, "123", CURRENT, available_only=True)
    assert len(checked) == len(set(checked))
    assert "scraper.fetch_local_votes" not in ran
    assert "scraper.fetch_local_profiles" in ran and "scraper.fetch_federal_votes" in ran
    assert "scraper.fetch_contacts" in ran and "importer.import_amendments" in ran
    assert not store.path(PREFIX + "scraper.fetch_local_votes.json").exists()
    assert store.read_json(LATEST) == latest and not store.path(LOCK).exists()
    assert not store.list_names("snapshots/")
