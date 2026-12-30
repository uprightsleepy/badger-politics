"""Continue a completed local finance run under the December 22 Legistar review."""

import argparse
import json
import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

from check_legistar import support_reference
from nightly import local, policies
from nightly.finance import require_complete
from nightly.local_store import LocalStore, verify
from nightly.runner import LATEST, Runner, validate_manifest
from nightly.stages import STAGES
from scraper.source_access import USER_AGENT, SourceAccess, SourceAccessError

LEGISTAR = {
    "webapi.legistar.com", "milwaukee.legistar.com", "westalliswi.legistar.com",
    "madison.legistar.com", "cityofappleton.legistar.com", "waukesha.legistar.com",
}

# The only reviewed local transition changes Appleton's profile parser and
# the order of community commands. Neither participates in finance collection.
COMMUNITY_FIX = ("76d8e7700763a35acfc358836bc9e1c51bd5e5a4",
                 "ef1c288f4c8b194382f17f07755d4ea96ba469d5")


class LocalReview(SourceAccess):
    """Policy refresh only. Record requests still use the ordinary SourceAccess."""

    def __init__(self):
        super().__init__(use_report=False)
        self.observed = {}
        for host in LEGISTAR:
            policy = self.policies[host]
            expected = {"status": 404, "url": f"https://{host}/robots.txt"}
            if policy.get("paused") or policy["robots"] != expected:
                raise SourceAccessError(f"Legistar review no longer matches {host}")
            # Bind the report to this local decision, separate from strict runs.
            policy["robots"]["unavailable_statuses"] = [403, 404]

    def verify_robots(self, host, policy):
        if host not in LEGISTAR:
            return super().verify_robots(host, policy)
        url = f"https://{host}/robots.txt"
        try:
            response = requests.get(url, headers={"User-Agent": USER_AGENT},
                                    allow_redirects=False, timeout=30)
        except requests.RequestException as error:
            raise SourceAccessError(f"Could not verify robots.txt for {host}") from error
        with response:
            status = response.status_code
            self.observed[host] = status
            support_reference(response)
            # RFC 9309 §2.3.1.3 applies only to the unavailable file itself.
            # A wait instruction, challenge or actual rules still require review.
            if (response.url != url or status not in policy["robots"]["unavailable_statuses"]
                    or any(name in response.headers for name in (
                        "Retry-After", "X-RateLimit-Reset", "RateLimit-Reset",
                        "WWW-Authenticate", "Location"))
                    or any(response.headers.get(name, "").strip() == "0" for name in (
                        "X-RateLimit-Remaining", "RateLimit-Remaining"))
                    or re.search(rb"(?im)^\s*(?:user-agent|disallow|allow|crawl-delay)\s*:",
                                 response.content)):
                self.after_response(host, response)
                raise SourceAccessError(f"Review robots.txt for {host} (HTTP {status})")
            print(f"{url} unavailable (HTTP {status}). Data access checked separately.", flush=True)


def start_community(runner, parent):
    """Derive a new working context from verified inputs. Never rewrite a receipt."""
    source = Runner(runner.store, runner.root, parent["run_id"], parent["revision"],
                    runner.execution)
    if not source.restore("community"):
        raise ValueError("Original community stage already completed")
    context = json.loads(source.context.read_text(encoding="utf-8"))
    source.same_run(context)
    context.update(run_id=runner.run_id, revision=runner.revision)
    context["bundles"]["cfis"]["finance_parent"] = parent
    runner.context.write_text(json.dumps(context), encoding="utf-8")


def check_parent(doc, parent):
    if doc["bundles"]["cfis"].get("finance_parent") != parent:
        raise ValueError("Checkpoint has a different finance parent")


def run_remaining(runner, stage, review, logs, parent=None):
    if parent and stage == "community" and not runner.store.path(
            runner.run_prefix + "community.json").exists():
        start_community(runner, parent)
    elif not runner.restore(stage):
        if parent:
            check_parent(runner.load(runner.run_prefix + stage + ".json"), parent)
        print(f"Reusing {stage}", flush=True)
        return
    report = runner.scratch / "report.json"
    policies.restore(runner.store, report, review.policies)
    local.prepare_stage(runner.root, stage)
    # Only this stage's disposable copy accepts the local review's report digest.
    (runner.root / "scraper/source_policies.json").write_text(
        json.dumps({"sources": review.policies}), encoding="utf-8")
    log = runner.scratch / f"{stage}.log"
    try:
        local.run_stage(runner, stage, "2026", report=report)
    except subprocess.CalledProcessError:
        # Keep raw records private. Only relay known, fixed diagnostics.
        if log.exists():
            with log.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    roster = re.fullmatch(
                        r"ValueError: ((?:cityofappleton|waukesha): incomplete profile roster)",
                        line.strip())
                    if roster:
                        raise RuntimeError(roster[1]) from None
                    match = re.match(
                        r"scraper\.source_access\.SourceAccessError: Collection stopped for "
                        r"([a-z0-9.-]+) \(HTTP (\d{3}), (no retry timing supplied|"
                        r"(?:Retry-After \d+s|X-RateLimit-Reset \d+|review retry headers)"
                        r"(?:, (?:X-RateLimit-Reset \d+|review retry headers))?)\)\.", line)
                    if match and match[1] in review.policies:
                        raise SourceAccessError(
                            f"Data request stopped for {match[1]} (HTTP {match[2]}, {match[3]}). "
                            "Review access and any retry delay before resuming.") from None
        raise
    finally:
        if log.exists():
            log.replace(logs / log.name)
    runner.checkpoint(stage)


def resume(store: LocalStore, run_id: str, revision: str, *, available_only=False) -> str | None:
    """Reuse the exact finance inputs and the existing local checkpoint protocol."""
    execution = f"{run_id}-{time.time_ns()}"
    with TemporaryDirectory(dir=store.root) as work:
        coordinator = Runner(store, Path(work) / "pipeline", run_id, revision, execution)
        coordinator.acquire()
        try:
            current = coordinator.load(LATEST)
            if current.get("run_id") == run_id:
                coordinator.same_run(current)
                store.verify_manifest(current)
                return current["snapshot"]["object"]
            receipt = coordinator.run_prefix + "finance-committees.json"
            finance, generation = store.read_json(receipt)
            validate_manifest(finance)
            parent = None
            if (finance.get("revision"), revision) == COMMUNITY_FIX:
                source = Runner(store, coordinator.root, run_id, COMMUNITY_FIX[0], execution)
                source.same_run(finance)
                parent = {"run_id": run_id, "revision": source.revision, "generation": generation}
                # A distinct, repeatable local ID keeps both sets of checkpoints separate.
                run_id = run_id + "01"
                coordinator = Runner(store, coordinator.root, run_id, revision, execution)
                print(f"Continuing finance run {source.run_id} as local run {run_id}", flush=True)
                if current.get("run_id") == run_id:
                    coordinator.same_run(current)
                    check_parent(current, parent)
                    store.verify_manifest(current)
                    return current["snapshot"]["object"]
                if store.path(source.run_prefix + "community.json").exists():
                    raise ValueError("Original community stage already completed")
            else:
                coordinator.same_run(finance)
            coordinator.current_base(finance)
            if finance.get("stage") != "finance-committees":
                raise ValueError("Complete the finance merge before resuming")
            require_complete(finance)
            cfis = finance["bundles"]["cfis"]
            verify(store.source(cfis), cfis)
            logs = store.root / "logs" / execution
            logs.mkdir(parents=True)
            print(f"Reusing finance for {run_id}. Private diagnostics in {logs}", flush=True)
            if available_only:
                from collect_available import collect

                collect(coordinator, finance, generation, logs)
                return None
            review = LocalReview()
            approved = policies.refresh(coordinator, review, show_reasons=True)
            (logs / "legistar-robots.json").write_text(
                json.dumps(review.observed), encoding="utf-8")
            if not approved:
                raise SourceAccessError("Policy refresh failed. No collection started")
            for stage in STAGES[STAGES.index("finance-committees") + 1:]:
                with TemporaryDirectory(dir=work) as directory:
                    root = Path(directory) / "pipeline"
                    root.mkdir()
                    runner = Runner(store, root, run_id, revision, execution)
                    run_remaining(runner, stage, review, logs, parent)
            coordinator.publish()
            return coordinator.load(LATEST)["snapshot"]["object"]
        finally:
            coordinator.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pin", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--resume-legistar")
    mode.add_argument("--collect-available")
    args = parser.parse_args()
    if os.name != "posix":
        parser.error("Use the local Linux launcher")
    os.umask(0o077)
    store = LocalStore(Path.home() / ".local/state/badger-politics")
    try:
        snapshot = resume(store, args.collect_available or args.resume_legistar,
                          local.source_revision(args.pin),
                          available_only=bool(args.collect_available))
    except SourceAccessError as error:
        raise SystemExit(str(error)) from None
    if snapshot is None:
        print("Available sources saved locally. Legistar excluded. No snapshot published.")
    else:
        print(f"Validated local snapshot in {store.path(snapshot)}")
