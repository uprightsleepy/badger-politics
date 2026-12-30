"""Validate release boundaries and immutable action pins in parsed workflow YAML."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

from nightly.stages import STAGES

PIN = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}")
# npx can fetch and run an unlocked package; run binaries from node_modules/.bin.
NPX = re.compile(r"(^|[\s;&|(])npx\s")
DEPLOY_TRIGGER = (
    "github.ref == 'refs/heads/main' && "
    "(github.event_name != 'workflow_run' || "
    "(github.event.workflow_run.conclusion == 'success' && "
    "github.event.workflow_run.head_branch == 'main' && "
    "github.event.workflow_run.head_repository.full_name == github.repository && "
    "github.event.workflow_run.display_title == 'nightly parser' && "
    "(github.event.workflow_run.event == 'schedule' || "
    "github.event.workflow_run.event == 'workflow_dispatch')))"
)
DEPLOY_TARGET = "${{ inputs.target || 'badgerpolitics-dev' }}"
# The one job allowed contents: write: it publishes the bulk downloads the
# credentialed deploy job hands it, after a successful production release,
# and never checks out or runs repository code with that token.
PUBLISH_JOB = "publish-downloads"
PUBLISH_TRIGGER = "inputs.target == 'badgerpolitics-prod'"


# The single run always establishes policy evidence before collection.
PARSER_CRON = "17 1 * * *"

def validate(workflow: dict, name: str) -> list[str]:
    errors = []
    permissions = workflow.get("permissions")
    if not isinstance(permissions, dict) or permissions.get("contents") != "read":
        errors.append("workflow must explicitly grant contents: read")
    if isinstance(permissions, dict) and any(v == "write" for v in permissions.values()):
        errors.append("write permissions must be scoped to an individual job")
    events = workflow.get("on", {})
    events = [events] if isinstance(events, str) else events
    untrusted = any(e in events for e in ("pull_request", "pull_request_target"))
    for job_name, job in workflow.get("jobs", {}).items():
        grants = job.get("permissions", permissions)
        if not isinstance(grants, dict):
            errors.append(f"{job_name}: permissions must be an explicit mapping")
        else:
            for scope, value in grants.items():
                publishes = (name, job_name, scope) == ("deploy.yml", PUBLISH_JOB, "contents")
                if value == "write" and scope != "id-token" and not publishes:
                    errors.append(f"{job_name}: forbidden write permission: {scope}")
            parser_call = (name == "nightly-parser.yml"
                           and job.get("uses") == "./.github/workflows/parser-stage.yml")
            if grants.get("id-token") == "write" and (
                untrusted or not (job.get("environment") or parser_call)
            ):
                errors.append(f"{job_name}: OIDC requires a trusted trigger and environment")
        for step in [job, *job.get("steps", [])]:
            action = step.get("uses", "")
            if action and not action.startswith("./") and not PIN.fullmatch(action):
                errors.append(f"{job_name}: action must use a full commit SHA: {action}")
            if NPX.search(step.get("run", "")):
                errors.append(f"{job_name}: run locked binaries, not npx")
            if action.startswith("actions/cache"):
                settings = str(step.get("with", {}))
                if "snapshot-" in settings or "data/wi.sqlite" in settings:
                    errors.append(f"{job_name}: raw snapshots must not enter Actions caches")
    if name == "deploy.yml":
        if untrusted or not set(events).issubset({"push", "workflow_dispatch", "workflow_run"}):
            errors.append("deploy may only use push, workflow_dispatch, or trusted workflow_run")
        jobs = workflow.get("jobs", {})
        if "workflow_run" in events:
            if events["workflow_run"] != {
                "workflows": ["nightly parser"], "types": ["completed"], "branches": ["main"],
            }:
                errors.append("deploy must follow only completed nightly parsers on main")
            condition = " ".join(jobs.get("validate", {}).get("if", "").split())
            if condition != DEPLOY_TRIGGER:
                errors.append("deploy requires a successful main parser, excluding policy checks")
            if (workflow.get("env", {}).get("TARGET") != DEPLOY_TARGET
                    or jobs.get("deploy", {}).get("environment", {}).get("name") != DEPLOY_TARGET
                    or jobs.get("deploy", {}).get("concurrency", {}).get("group") != (
                        "deploy-${{ inputs.target || 'badgerpolitics-dev' }}")
                    or str(jobs.get("deploy", {}).get("concurrency", {}).get(
                        "cancel-in-progress")) != "false"
                    or "concurrency" in workflow):
                errors.append("automatic deploys must use dev and serialize releases per target")
            steps = jobs.get("deploy", {}).get("steps", [])
            named = {step.get("name"): step for step in steps}
            for title in ("Generate the data products", "Build every session",
                          "Verify the built site"):
                if named.get(title, {}).get("if") != "env.TARGET == 'badgerpolitics-dev'":
                    errors.append("production must promote dev artifacts without rebuilding")
            for title, invocation in (
                ("Resolve the accepted snapshot by execution", "nightly.release resolve"),
                ("Freeze the validated public artifacts", "nightly.release prepare"),
                ("Release", "nightly.release promote"),
                ("Seal verified dev candidate or verify exact promotion", "nightly.release seal"),
            ):
                if invocation not in named.get(title, {}).get("run", ""):
                    errors.append("releases require exact snapshot and verified candidate gates")
            revision = "${{ github.event.workflow_run.head_sha || github.sha }}"
            if (jobs.get("validate", {}).get("with", {}).get("source_ref") != revision
                    or workflow.get("env", {}).get("RELEASE_REVISION") != revision
                    or any(step.get("with", {}).get("ref") != revision for step in steps
                           if step.get("uses", "").startswith("actions/checkout@"))):
                errors.append("CI and deployment must check out the triggering revision")
        needs = workflow.get("jobs", {}).get("deploy", {}).get("needs", [])
        needs = [needs] if isinstance(needs, str) else needs
        if "validate" not in needs:
            errors.append("deploy must depend on validation of its revision")
        publish = jobs.get(PUBLISH_JOB)
        if publish is not None and (
            publish.get("needs") != "deploy"
            or publish.get("if") != PUBLISH_TRIGGER
            or publish.get("permissions") != {"contents": "write"}
            or "environment" in publish
            or any(step.get("uses", "").startswith("actions/checkout")
                   for step in publish.get("steps", []))
        ):
            errors.append(f"{PUBLISH_JOB}: must follow a production deploy with only"
                          " contents: write and no checkout")
    if name == "nightly-parser.yml":
        if set(events) != {"schedule", "workflow_dispatch"}:
            errors.append("nightly parser requires only schedule and workflow_dispatch")
        concurrency = workflow.get("concurrency", {})
        if (concurrency.get("group") != "nightly-parser"
                or str(concurrency.get("cancel-in-progress")).lower() != "false"):
            errors.append("nightly parser requires a fixed, non-cancelling concurrency group")
        schedules = events.get("schedule", []) if isinstance(events, dict) else []
        if schedules != [{"cron": PARSER_CRON}]:
            errors.append("nightly parser requires one policy-first daily schedule")
        policies = workflow.get("jobs", {}).get("policies", {})
        if policies.get("env", {}).get("CYCLE") != "${{ vars.PIPELINE_CYCLE || '' }}":
            errors.append("policies: preflight must use the configured pipeline cycle")
        if (policies.get("needs") != "validate" or policies.get("environment") != "nightly-parser"
                or "if" in policies
                or str(policies.get("timeout-minutes")) != "30"):
            errors.append("policies: require validation, environment, and a policy-only trigger")
        policy_steps = policies.get("steps", [])
        for command, invocation in (
            ("acquire", 'nightly.coordinator --resume-run "$RESUME_RUN"'),
            ("policies refresh", "nightly.policies refresh --scoped"),
            ("release", "nightly release"),
        ):
            matches = [s for s in policy_steps
                       if s.get("run") == f"uv run --locked python -m {invocation}"]
            if len(matches) != 1 or (command == "release" and matches[0].get("if") != "always()"):
                errors.append("policies: require the lock, refresh, and unconditional release")
        legislature = workflow.get("jobs", {}).get("legislature", {})
        if legislature.get("if") != "${{ !inputs.policy_only }}":
            errors.append("legislature: must not collect records during a policy-only run")
        previous = "policies"
        for stage in STAGES:
            if stage == "finance-committees":
                previous = "finance-months"
            job = workflow.get("jobs", {}).get(stage, {})
            expected_needs = "policies" if stage == "legislature" else [previous, "policies"]
            if (job.get("needs") != expected_needs
                    or job.get("uses") != "./.github/workflows/parser-stage.yml"
                    or job.get("with", {}).get("stage") != stage):
                errors.append(f"{stage}: parser stages must use the helper and run sequentially")
            previous = stage
        months = workflow.get("jobs", {}).get("finance-months", {})
        strategy = months.get("strategy", {})
        if (months.get("needs") != ["finance-audit", "policies"]
                or months.get("uses") != "./.github/workflows/parser-stage.yml"
                or months.get("with", {}).get("stage") != "finance-month"
                or months.get("with", {}).get("month") != "${{ matrix.month }}"
                or str(strategy.get("max-parallel")) != "1"
                or str(strategy.get("fail-fast")).lower() != "true"
                or strategy.get("matrix") != {
                    "month": "${{ fromJSON(needs.finance-audit.outputs.months) }}"}):
            errors.append("finance-months: require the complete frozen matrix, one job at a time")
        finish = workflow.get("jobs", {}).get("finish", {})
        if set(finish.get("needs", [])) != {"validate", "policies", "finance-months", *STAGES}:
            errors.append("finish: must await every parser job before releasing the lock")
        if finish.get("if") != (
            "always() && needs.validate.result == 'success'"
            " && needs.legislature.result != 'skipped'"
        ):
            errors.append("finish: must not publish or acquire a lock during policy-only runs")
    if name == "parser-stage.yml":
        job = workflow.get("jobs", {}).get("stage", {})
        if job.get("env", {}).get("CYCLE") != "${{ vars.PIPELINE_CYCLE || '' }}":
            errors.append("parser helper must use the configured pipeline cycle")
        if (set(events) != {"workflow_call"} or job.get("environment") != "nightly-parser"
                or job.get("if") != "github.ref == 'refs/heads/main'"
                or str(job.get("timeout-minutes")) != "330"):
            errors.append("parser helper requires main, its environment, and bounded runtime")
        if job.get("env", {}).get("SOURCE_POLICY_REPORT") != (
            "${{ github.workspace }}/.private/policies/report.json"
        ):
            errors.append("parser helper requires a private shared policy report")
        steps = job.get("steps", [])
        policy_indices = [i for i, s in enumerate(steps)
                          if s.get("run") == (
                              "uv run --locked python -m nightly.policies restore --scoped")]
        run_indices = [i for i, s in enumerate(steps)
                       if s.get("name") == "Run collection or parsing (private diagnostics)"]
        if (len(policy_indices) != 1 or len(run_indices) != 1
                or policy_indices[0] >= run_indices[0]
                or steps[policy_indices[0]].get("if") != "steps.restore.outputs.needed == 'true'"):
            errors.append("parser helper must restore policy checks before collection")
        strategy = job.get("strategy", {})
        if (str(strategy.get("max-parallel")) != "1"
                or str(strategy.get("fail-fast")).lower() != "false"):
            errors.append("collector units must run serially and preserve independent progress")
        for operation in ("restore-progress", "save-progress"):
            matching = [s for s in steps if f"nightly {operation}" in s.get("run", "")]
            if (len(matching) != 1 or operation == "save-progress"
                    and matching[0].get("if") != (
                        "always() && steps.restore.outputs.needed == 'true'")):
                errors.append("collector units require verified restore and unconditional save")
        diagnostics = [s for s in steps if "nightly logs" in s.get("run", "")]
        if (len(diagnostics) != 1
                or '--unit "$COLLECTOR_UNIT"' not in diagnostics[0]["run"]):
            errors.append("collector diagnostics must preserve each unit's identity")
        for step in job.get("steps", []):
            if step.get("uses", "").startswith(("actions/cache", "actions/upload-artifact")):
                errors.append("parser data must not enter Actions caches or artifacts")
    return errors


def main() -> int:
    failures = []
    for path in sorted(Path(sys.argv[1]).glob("*.yml")):
        # BaseLoader preserves GitHub's `on` key instead of YAML 1.1's boolean.
        workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        errors = validate(workflow, path.name)
        failures.extend(f"{path.name}: {error}" for error in errors)
        if not errors:
            print(f"ok: {path.name}")
    for error in failures:
        print(error, file=sys.stderr)
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
