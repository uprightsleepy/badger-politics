"""Release selection and promotion fail closed on mismatched evidence."""
import json
from pathlib import Path

import pytest
from test_nightly import REV, Store


@pytest.mark.parametrize("installed", [None, "14.27.0", "99.0.0"])
def test_hosting_executes_only_the_reviewed_cli_and_preserves_clone_contract(
    tmp_path, monkeypatch, installed,
):
    from nightly.release import Hosting

    manifest = Path(__file__).resolve().parents[2] / "site/package.json"
    reviewed = json.loads(manifest.read_text())["devDependencies"]["firebase-tools"]
    package = tmp_path / "site/node_modules/firebase-tools/package.json"
    package.parent.mkdir(parents=True)
    package.write_text(json.dumps({"version": installed or reviewed}))
    calls = []

    def execute(command, **options):
        calls.append(command)
        assert options["cwd"] == tmp_path
        assert options["check"] is True and options["timeout"] == 1800
        options["stdout"].write(b"private diagnostic")

    monkeypatch.setattr("nightly.release.subprocess.run", execute)
    host = Hosting(None, tmp_path)
    if installed:
        with pytest.raises(ValueError, match="pinned Firebase"):
            host.clone("sites/badgerpolitics-dev/versions/verified", "badgerpolitics-prod")
        assert calls == []
    else:
        host.clone("sites/badgerpolitics-dev/versions/verified", "badgerpolitics-prod")
        assert calls == [["node", str(package.parent / "lib/bin/firebase.js"), "hosting:clone",
                          "badgerpolitics-dev@verified", "badgerpolitics-prod:live",
                          "--project", "badgerpolitics-prod", "--non-interactive"]]
        assert (tmp_path / ".private/release/firebase.log").read_bytes() == b"private diagnostic"


def test_triggering_execution_selects_its_snapshot_not_the_latest(tmp_path):
    from nightly.release import select_snapshot
    store = Store()
    ref = {"object": "snapshots/wi-old-123.sqlite.gz", "generation": "9",
           "sha256": "a" * 64, "bytes": 20}
    store.put_json("snapshots/parser-123-1.json", {
        "version": 1, "revision": REV, "run_id": "123", "execution": "123-1", "snapshot": ref,
    }, tmp_path)
    assert select_snapshot(store, REV, "123-1")["snapshot"] == ref
    with pytest.raises(ValueError):
        select_snapshot(store, "b" * 40, "123-1")


def test_public_artifact_manifest_rejects_database_and_detects_edits(tmp_path):
    from nightly.release import artifact_digest
    (tmp_path / "index.html").write_text("site")
    before = artifact_digest(tmp_path)
    (tmp_path / "index.html").write_text("edited")
    assert artifact_digest(tmp_path) != before
    (tmp_path / "raw.sqlite").write_bytes(b"SQLite format 3\0")
    with pytest.raises(ValueError, match="private"):
        artifact_digest(tmp_path)


def test_candidate_requires_dev_checks_and_exact_revision():
    from nightly.release import validate_candidate
    good = {"version": 1, "revision": REV, "dev_version": "sites/badgerpolitics-dev/versions/abc",
            "dev_verified": True, "checks": ["smoke", "csp", "metadata", "artifact-manifest"],
            "hosting_digest": "a" * 64, "artifact_digest": "b" * 64,
            "config_digest": "c" * 64,
            "metadata": {"imported_at": "2026-12-23T01:00:00Z"}}
    validate_candidate(good, REV)
    for field, value in (("dev_verified", False), ("revision", "c" * 40),
                         ("checks", ["smoke"]), ("dev_version", "sites/foreign/versions/abc")):
        with pytest.raises(ValueError):
            validate_candidate({**good, field: value}, REV)


def test_rollback_never_replaces_a_newer_release(tmp_path):
    from nightly.release import rollback
    class Host:
        def current(self, target):
            return {"version": {"name": "sites/badgerpolitics-dev/versions/newer"}}
        def clone(self, *args):
            pytest.fail("A newer deployment must not be rolled back")
    state = {"target": "badgerpolitics-dev", "previous": "sites/badgerpolitics-dev/versions/old",
             "released": "sites/badgerpolitics-dev/versions/failed"}
    path = tmp_path / "release.json"
    path.write_text(json.dumps(state))
    with pytest.raises(ValueError, match="newer"):
        rollback(Host(), path)


def test_workflow_production_promotes_and_builds_only_dev():
    from test_workflows import deploy_workflow
    steps = deploy_workflow()["jobs"]["deploy"]["steps"]
    for name in ("Build every session", "Generate the data products", "Verify the built site"):
        step = next(step for step in steps if step.get("name") == name)
        assert step["if"] == "env.TARGET == 'badgerpolitics-dev'"
    release = next(s for s in steps if s.get("name") == "Release")
    assert "nightly.release promote" in release["run"]
    assert "--candidate" in release["run"]
    assert not any("sort | tail -1" in step.get("run", "") for step in steps)


@pytest.mark.parametrize("mutation", ["rebuild-prod", "missing-seal", "mutable-snapshot"])
def test_workflow_checker_rejects_release_contract_regressions(mutation):
    from test_workflows import deploy_workflow

    from check_workflows import validate
    workflow = deploy_workflow()
    steps = workflow["jobs"]["deploy"]["steps"]
    if mutation == "rebuild-prod":
        next(s for s in steps if s.get("name") == "Build every session").pop("if")
    elif mutation == "missing-seal":
        steps.remove(next(s for s in steps if s.get("name") == (
            "Seal verified dev candidate or verify exact promotion")))
    else:
        step = next(s for s in steps if s.get("id") == "snap")
        step["run"] = "gcloud storage ls | sort | tail -1"
    assert validate(workflow, "deploy.yml")
