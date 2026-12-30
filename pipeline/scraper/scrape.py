"""Invoke openstates-scrapers as a subprocess CLI (GPL boundary: never
imported). Applies patches/ first, then archives output to _data/ because
os-update clears its own output dir each run. Never run two concurrently.

Usage: python -m scraper.scrape bills|events [--session ID]
"""

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from scraper.source_access import REPORT_ENV

PIPELINE_DIR = Path(__file__).resolve().parents[1]
VENDOR_DIR = PIPELINE_DIR / "vendor" / "openstates-scrapers"
PATCHES_DIR = PIPELINE_DIR / "patches"
RAW_DIR = VENDOR_DIR / "_data" / "wi"
ARCHIVE_DIR = PIPELINE_DIR / "_data" / "wi"

SCRAPERS = {
    # target -> (os-update args, output file prefixes this run owns)
    "bills": (["wi", "bills", "--scrape"], ("bill", "vote_event")),
    "events": (["wi", "events", "--scrape"], ("event",)),
}
SHARED_PREFIXES = ("jurisdiction", "organization")

# Reviewed 2026-12-28: https://docs.legis.wisconsin.gov/2025/related/enrolled/sjr1
# The outgoing biennium continues until January 4; later catalogs still need review.
SESSION_STARTS = {2027: date(2027, 1, 4)}


def legislative_year(as_of: str) -> int:
    day = date.fromisoformat(as_of)
    year = day.year - (1 - day.year % 2)
    if year in SESSION_STARTS and day < SESSION_STARTS[year]:
        year -= 2
    return year


def preflight(as_of: str, vendor_dir: Path | None = None) -> None:
    """Check pinned metadata without importing or contacting the upstream scraper."""
    year = legislative_year(as_of)
    vendor = (vendor_dir or VENDOR_DIR) / "scrapers/wi"
    try:
        module = ast.parse((vendor / "__init__.py").read_text(encoding="utf-8"))
        state = next(n for n in module.body if isinstance(n, ast.ClassDef)
                     and n.name == "Wisconsin")
        sessions = next(ast.literal_eval(n.value) for n in state.body
                        if isinstance(n, ast.Assign) and any(
                            isinstance(t, ast.Name) and t.id == "legislative_sessions"
                            for t in n.targets))
        common = ast.parse((vendor / "common.py").read_text(encoding="utf-8"))
        terms = next(ast.literal_eval(n.value) for n in common.body
                     if isinstance(n, ast.Assign) and any(
                         isinstance(t, ast.Name) and t.id == "SESSION_TERMS" for t in n.targets))
        session = next(s for s in sessions if s["identifier"] == str(year)
                       and s["classification"] == "primary")
        if (not session.get("_scraped_name")
                or session.get("active") is not True
                or date.fromisoformat(session["start_date"]).year != year
                or terms[str(year)] != f"{year}-{year + 1}"):
            raise ValueError("Inconsistent session metadata")
        active = [s for s in sessions if s.get("active")]
        if any(terms[s["identifier"]] != f"{year}-{year + 1}" for s in active):
            raise ValueError("Active bill sessions differ from the frozen biennium")
        events = ast.parse((vendor / "events.py").read_text(encoding="utf-8"))
        calendar = next(ast.literal_eval(n.value) for n in events.body
                        if isinstance(n, ast.Assign) and any(
                            isinstance(t, ast.Name) and t.id == "calurl" for t in n.targets))
        start = parse_qs(urlsplit(calendar).query)["StartDate"]
        if len(start) != 1 or date.fromisoformat(start[0]).year != year:
            raise ValueError("Event calendar differs from the frozen biennium")
    except (OSError, SyntaxError, StopIteration, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Review the pinned {year} legislative session catalog and term mapping "
                         "before collection; offline rebuilds remain available") from exc


def apply_patches() -> None:
    for patch in sorted(PATCHES_DIR.glob("*.patch")):
        already = subprocess.run(
            ["git", "apply", "--reverse", "--check", str(patch)],
            cwd=VENDOR_DIR,
            capture_output=True,
        )
        if already.returncode == 0:
            continue  # already applied
        subprocess.run(["git", "apply", str(patch)], cwd=VENDOR_DIR, check=True)
        print(f"applied patch: {patch.name}")


def archive_output(prefixes: tuple[str, ...], archive_dir: Path) -> int:
    archive_dir.mkdir(parents=True, exist_ok=True)
    replacements = []
    sessions = set()
    for prefix in ("bill", "vote_event"):
        fresh = list(RAW_DIR.glob(f"{prefix}_*.json")) if prefix in prefixes else []
        old = list(archive_dir.glob(f"{prefix}_*.json"))

        def session(path):
            value = json.loads(path.read_text(encoding="utf-8")).get("legislative_session")
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Missing legislative session in {path.name}")
            return value

        refreshed = {session(p) for p in fresh}
        retained = [p for p in old if session(p) not in refreshed]
        if {p.name for p in retained} & {p.name for p in fresh}:
            raise ValueError("New session output collides with retained archive filenames")
        sessions.update(refreshed)
        sessions.update(session(p) for p in retained)
        replacements.append((fresh, [p for p in old if p not in retained]))
    fresh_catalog = list(RAW_DIR.glob("jurisdiction_*.json"))
    catalogs = fresh_catalog or list(archive_dir.glob("jurisdiction_*.json"))
    covered = {s["identifier"] for p in catalogs for s in
               json.loads(p.read_text(encoding="utf-8")).get("legislative_sessions", [])}
    if sessions - covered:
        raise ValueError("Jurisdiction catalog omits retained sessions: "
                         f"{sorted(sessions - covered)}")
    for prefix in (*prefixes, *SHARED_PREFIXES):
        if prefix in ("bill", "vote_event"):
            continue
        fresh = list(RAW_DIR.glob(f"{prefix}_*.json"))
        replacements.append((fresh, list(archive_dir.glob(f"{prefix}_*.json")) if fresh else []))
    # Validate every planned replacement before deleting any archived record.
    copied = 0
    for fresh, stale_paths in replacements:
        for stale in stale_paths:
            stale.unlink()
        for path in fresh:
            shutil.copy2(path, archive_dir / path.name)
            copied += 1
    return copied


def build_command(target: str, extra: list[str]) -> list[str]:
    """Keep policy checks available inside either CLI execution environment."""
    args = list(SCRAPERS[target][0])
    if any("fastmode" in arg or "resilience" in arg for arg in extra):
        raise ValueError("Fastmode and identity-rotating resilience mode are disabled")
    args.extend(extra)
    if shutil.which("os-update"):
        # Inside the pipeline image: os-update is on PATH.
        return ["os-update", *args]
    policy_args = []
    if REPORT_ENV in os.environ:
        report = Path(os.environ[REPORT_ENV]).resolve(strict=True)
        policy_args = ["--volume", f"{report}:/badger-policy-report.json:ro",
                       "--env", f"{REPORT_ENV}=/badger-policy-report.json"]
    # Local dev: run through the vendored compose 'scrape' service.
    return [
        "docker", "compose", "run", "--rm",
        "--volume", f"{PIPELINE_DIR / 'scraper'}:/badger-pipeline/scraper:ro",
        "--env", "PYTHONPATH=/badger-pipeline:./scrapers",
        *policy_args,
        "scrape", *args,
    ]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=sorted(SCRAPERS))
    parser.add_argument("--no-fastmode", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--session",
        help="scrape one historical session (exact scraper identifier, e.g."
        " '2023' or '2013 Regular Session'); archives to _data/sessions/",
    )
    parser.add_argument("--archive-dir", type=Path)
    parser.add_argument("--as-of", default=datetime.now(UTC).date().isoformat())
    parser.add_argument("extra", nargs="*", help="extra args passed through to os-update")
    ns = parser.parse_args(argv)

    if not VENDOR_DIR.exists():
        print("submodule missing: run `git submodule update --init`", file=sys.stderr)
        return 2

    if not ns.session:
        preflight(ns.as_of)
    apply_patches()
    extra = list(ns.extra)
    archive_dir = ns.archive_dir
    if ns.session:
        extra.append(f"session={ns.session}")
        if archive_dir is None:
            slug = ns.session.replace(" ", "-").lower()
            archive_dir = PIPELINE_DIR / "_data" / "sessions" / slug
    cmd = build_command(ns.target, extra=extra)
    print(f"+ {' '.join(cmd)} (cwd={VENDOR_DIR})", flush=True)
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [
        str(PIPELINE_DIR), str(VENDOR_DIR / "scrapers"), env.get("PYTHONPATH"),
    ]))
    result = subprocess.run(cmd, cwd=VENDOR_DIR, env=env, check=False)
    if result.returncode == 0:
        copied = archive_output(SCRAPERS[ns.target][1], archive_dir or ARCHIVE_DIR)
        print(f"scrape ok: archived {copied} JSON files -> {archive_dir or ARCHIVE_DIR}")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
