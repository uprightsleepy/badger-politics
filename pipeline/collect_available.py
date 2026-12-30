"""Private local collection receipts. No complete stages, import snapshot or publication."""

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime

from nightly import local, policies
from nightly.__main__ import run_local_command
from nightly.archive import pack, unpack
from nightly.local_store import verify
from nightly.runner import validate_bundle
from nightly.stages import commands
from scraper.source_access import SourceAccess, SourceAccessError, policy_digest


def groups(root, finance):
    """Disjoint host scopes. A denial stops every subsequent use of that host."""
    profiles, votes, subjects, orders, contacts = commands("community", root, "2026", finance)
    if votes != ["scraper.fetch_local_votes"]:
        raise ValueError("Review the local council command before partial collection")
    federal = commands("federal", root, "2026", finance)
    lrb, companions, amendments, _ = commands("enrich", root, "2026", finance)
    return [
        (("city.milwaukee.gov", "www.westalliswi.gov", "appletonwi.gov", "www.waukesha-wi.gov"),
         [("local", profiles)]),
        (("greenbaywi.api.civicclerk.com", "www.greenbaywi.gov"),
         [("greenbaywi", [*votes, "--tenant", "greenbaywi"])]),
        (("elections.wi.gov",),
         [("wec", ["scraper.fetch_wec", "--cycle", "2026"]),
          ("wec-results", ["scraper.fetch_wec_results"])]),
        (("unitedstates.github.io", "www.senate.gov", "clerk.house.gov", "www.fec.gov",
          "cg-519a459a-0ea3-42c2-b7bc-fa1143481f74.s3-us-gov-west-1.amazonaws.com",
          "www.courtlistener.com"),
         [("federal", command) for command in federal]),
        (("docs.legis.wisconsin.gov",),
         [("subjects", subjects), ("subjects", orders), ("contacts", contacts),
          ("lrb_cache", lrb), ("companions_cache", companions), ("lrb_cache", amendments)]),
    ]


def run_command(runner, command, report, logs, deadline):
    runner.check_lock()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Local collection group reached five hours")
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TZ") if k in os.environ}
    env.update(HOME=str(runner.scratch), SOURCE_POLICY_REPORT=str(report))
    print(f"Running {' '.join(command)}", flush=True)
    with (logs / f"{command[0]}.log").open("wb") as log:
        run_local_command([sys.executable, "-u", "-m", *command], remaining, cwd=runner.root,
                          env=env, stdout=log, stderr=subprocess.STDOUT)


def verified_progress(runner, finance, generation):
    store, root = runner.store, runner.root
    prefix = f"parser-state/checkpoints/available/{runner.run_id}/"
    refs = finance["bundles"].copy()
    pending = []
    done = set()
    # Verify saved work before making any source requests. A per-command receipt
    # never lives under runs/, so it cannot satisfy Runner.restore or publish.
    for hosts, steps in groups(root, finance):
        access = SourceAccess(use_report=False)
        access.policies = {h: access.policies[h] for h in hosts}
        tasks = []
        for bundle, command in steps:
            name = command[0]
            receipt = prefix + name + ".json"
            expected = {
                "version": 1, "run_id": runner.run_id, "revision": runner.revision,
                "finance_generation": generation, "base_generation": finance["base_generation"],
                "command": command, "bundle": bundle,
                "policy_sha256": policy_digest(access.policies),
            }
            if not store.path(receipt).exists():
                tasks.append((receipt, expected))
                continue
            saved, _ = store.read_json(receipt)
            if tasks or any(saved.get(k) != v for k, v in expected.items()):
                raise ValueError(f"Inconsistent saved collection for {name}")
            ref = saved["output"]
            validate_bundle(bundle, ref)
            if not ref["object"].startswith(prefix + name + "-"):
                raise ValueError(f"Wrong saved archive for {name}")
            verify(store.source(ref), ref)
            refs[bundle] = ref
            done.add(name)
            print(f"Verified saved {name}", flush=True)
        if tasks:
            pending.append((access, tasks))
    return refs, pending, done


def collect(runner, finance, generation, logs):
    store, root = runner.store, runner.root
    prefix = f"parser-state/checkpoints/available/{runner.run_id}/"
    data = root / "_data"
    refs, pending, done = verified_progress(runner, finance, generation)
    if not pending:
        return
    root.mkdir(exist_ok=True)
    local.prepare_stage(root, "community")
    report = runner.scratch / "available.json"
    db = root.parent / "data/wi.sqlite"
    db.parent.mkdir(exist_ok=True)

    def restore(*names):
        for name in names:
            if not (data / name).exists():
                ref = refs[name]
                source = store.source(ref)
                verify(source, ref)
                unpack(source, name, data, ref["expanded_bytes"])

    failures = []
    for access, tasks in pending:
        if not policies.refresh(runner, access, show_reasons=True):
            failures.append(tasks[0][1]["command"][0] + " policy")
            continue
        policies.restore(store, report, access.policies)
        (root / "scraper/source_policies.json").write_text(
            json.dumps({"sources": access.policies}), encoding="utf-8")
        deadline = time.monotonic() + 5 * 3600
        for receipt, expected in tasks:
            command, bundle = expected["command"], expected["bundle"]
            name = command[0]
            restore("local" if bundle == "greenbaywi" else bundle)
            if bundle == "contacts":
                restore("people")
            if name == "importer.import_amendments":
                if "scraper.fetch_wec" not in done:
                    failures.append(name + " requires election records")
                    break
                restore("wec")
            try:
                if name.startswith("importer.") and not db.exists():
                    # Only a temporary bill index is needed to populate the source caches.
                    restore("wi", "sessions", "people", "legacy", "rosters")
                    rebuild = commands("finance", root, "2026", finance)[0]
                    run_command(runner, rebuild, report, logs, deadline)
                run_command(runner, command, report, logs, deadline)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                failed = error.cmd[3]
                failures.append(failed)
                print(f"Stopped {failed}. Check the private log before retrying.", flush=True)
                break
            runner.check_lock()
            runner.current_base(finance)
            directory = data / "local/greenbaywi" if bundle == "greenbaywi" else data / bundle
            archive = runner.scratch / f"{bundle}.tar.gz"
            expanded = pack(directory, bundle, archive)
            obj = prefix + name + "-" + runner.execution + ".tar.gz"
            ref = {**store.upload(obj, archive), "expanded_bytes": expanded}
            archive.unlink()
            validate_bundle(bundle, ref)
            verify(store.source(ref), ref)
            store.put_json(receipt, {**expected, "output": ref,
                           "saved_at": datetime.now(UTC).isoformat()}, runner.scratch)
            done.add(name)
            print(f"Saved {name}", flush=True)
    if failures:
        raise SourceAccessError("Local collection incomplete. Saved completed steps. "
                                "No snapshot published. Review " + ", ".join(failures))
