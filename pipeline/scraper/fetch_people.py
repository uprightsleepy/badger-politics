"""Fetch Wisconsin legislator rosters from the openstates/people repo.

Usage: python -m scraper.fetch_people [--retired]

Downloads data/wi/legislature/*.yml (sitting members) into _data/people/wi/,
and with --retired also data/wi/retired/*.yml plus data/wi/executive/*.yml
(needed for historical vote attribution) into sibling directories.
This is data (CC0), not GPL code.
"""

import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from scraper.http import fetch_github_dir, replace_directory

API_BASE = "https://api.github.com/repos/openstates/people/contents/data/wi"
PEOPLE_ROOT = Path(__file__).resolve().parents[1] / "_data" / "people"


def fetch_dir(repo_dir: str, dest: Path) -> int:
    minimum = {"legislature": 120, "retired": 150, "executive": 1}[repo_dir]
    return fetch_github_dir(f"{API_BASE}/{repo_dir}", dest, minimum=minimum)


def person_ids(root: Path) -> set[str]:
    identities = set()
    for name in ("wi", "wi-retired", "wi-executive"):
        for path in (root / name).glob("*.yml"):
            person = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not isinstance(person, dict) or not isinstance(person.get("id"), str):
                raise RuntimeError("Invalid historical person identity in roster")
            identities.add(person["id"])
    return identities


def main(argv: list[str]) -> int:
    before = person_ids(PEOPLE_ROOT)
    PEOPLE_ROOT.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=PEOPLE_ROOT.parent) as work:
        prepared = Path(work) / "people"
        if PEOPLE_ROOT.exists():
            shutil.copytree(PEOPLE_ROOT, prepared)
        else:
            prepared.mkdir()
        selected = [("legislature", "wi", 120)]
        if "--retired" in argv:
            selected.extend([("retired", "wi-retired", 150), ("executive", "wi-executive", 1)])
        for source, directory, minimum in selected:
            target = prepared / directory
            if target.exists():
                shutil.rmtree(target)  # Only the new disposable snapshot is replaced.
            count = fetch_dir(source, target)
            if count < minimum:
                raise RuntimeError(f"Incomplete {source} roster: expected at least {minimum}")
            print(f"fetched {count} {source} files", flush=True)
        missing = before - person_ids(prepared)
        if missing:
            raise RuntimeError(f"Refreshed roster loses {len(missing)} historical identities;"
                               " refresh retired/executive records and review source changes")
        replace_directory(prepared, PEOPLE_ROOT)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
