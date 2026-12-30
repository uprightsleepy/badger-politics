"""Choose compatible unfinished work and prove cloud lock owners have stopped."""
import argparse
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import requests

from nightly.runner import LATEST, LOCK, PREFIX, Runner, validate_manifest
from nightly.stages import configured_cycle
from nightly.storage import GCS, Conflict, StorageError


def attempt(repository, run, attempt_number):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
        raise ValueError("Invalid owner repository")
    try:
        response = requests.get(
            f"https://api.github.com/repos/{repository}/actions/runs/{run}/attempts/{attempt_number}",
            headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                     "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
            timeout=(10, 30), allow_redirects=False)
        if response.status_code != 200:
            raise StorageError("Cannot prove the previous execution ended; lock preserved")
        return response.json()
    except (requests.RequestException, KeyError, ValueError):
        raise StorageError("Owner verification unavailable; lock preserved") from None


def recover_lock(runner, repository, lookup=attempt):
    try:
        owner, generation = runner.store.read_json(LOCK)
    except FileNotFoundError:
        runner.acquire()
        return
    if owner.get("execution") == runner.execution:
        runner.check_lock()
        return
    if (owner.get("repository") != repository
            or not re.fullmatch(r"[0-9]+-[0-9]+", owner.get("execution", ""))):
        raise Conflict("Legacy or foreign lock requires explicit operator recovery")
    run, number = map(int, owner["execution"].split("-"))
    proof = lookup(repository, run, number)
    if (proof.get("id") != run or proof.get("run_attempt") != number
            or proof.get("status") != "completed" or proof.get("head_sha") != owner.get("revision")
            or proof.get("repository", {}).get("full_name") != repository
            or proof.get("path", "").split("@")[0] != ".github/workflows/nightly-parser.yml"):
        raise Conflict("The exact prior parser attempt is not proven terminal; lock preserved")
    runner.store.put_json(runner.run_prefix + f"recovery-{runner.execution}-{generation}.json",
                          {"previous": owner, "generation": generation,
                           "replacement": runner.execution, "status": "completed"}, runner.scratch)
    runner.store.delete(LOCK, generation)
    runner.acquire()  # Creation remains conditional if a competitor won the race.


def choose_run(store, revision, new_run, *, requested="", now=None):
    latest, generation = store.read_json(LATEST)
    validate_manifest(latest)
    if "history" not in latest:
        raise ValueError("Adopt the reviewed historical baseline before scheduling collection")
    now = now or datetime.now(UTC)
    pattern = re.compile(re.escape(PREFIX) + r"checkpoints/runs/(\d+)/plan.json")
    names = ([f"{PREFIX}checkpoints/runs/{requested}/plan.json"] if requested else
             store.list_names(PREFIX + "checkpoints/runs/"))
    compatible = {}
    for name in names:
        match = pattern.fullmatch(name)
        if not match:
            continue
        doc, _ = store.read_json(name)
        validate_manifest(doc)
        if doc.get("offline_build") or doc.get("collection_only"):
            continue
        started = datetime.fromisoformat(doc["planned_at"])
        if (doc.get("revision") == revision and doc.get("base_generation") == generation
                and doc.get("run_id") == match[1]
                and 0 <= (now - started).total_seconds() < 6 * 86400):
            compatible[match[1]] = doc["finance_as_of"]
    if requested and requested not in compatible:
        raise Conflict("Requested continuation is expired, incompatible, or superseded")
    chosen = max(compatible, key=int) if compatible else new_run
    configured_cycle(compatible[chosen] if compatible else now.date().isoformat())
    return chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume-run", default="")
    parser.add_argument("--bucket", default="badgerpolitics-prod-snapshots")
    args = parser.parse_args()
    if args.resume_run and not args.resume_run.isdecimal():
        parser.error("resume-run must be numeric")
    root = Path(__file__).resolve().parents[1]
    run, revision = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_SHA"]
    execution = f"{run}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    runner = Runner(GCS(args.bucket), root, run, revision, execution)
    recover_lock(runner, os.environ["GITHUB_REPOSITORY"])
    chosen = choose_run(runner.store, revision, run, requested=args.resume_run)
    Runner(runner.store, root, chosen, revision, execution).reconcile_holds()
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"run_id={chosen}\n")
    print("Compatible unfinished plan selected" if chosen != run else "New plan selected")


if __name__ == "__main__":
    main()
