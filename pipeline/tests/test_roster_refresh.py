"""A complete roster replaces stale files only after every download succeeds."""
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from nightly.stages import commands
from scraper import fetch_people, http


@pytest.fixture
def source(tmp_path, monkeypatch):
    destination = tmp_path / "people"
    destination.mkdir()
    (destination / "old.yml").write_text("id: old\n")
    responses = {"a.yml": b"id: new-a\n", "b.yml": b"id: new-b\n"}

    def get(url, timeout, headers=None):
        if "api.github.com" in url:
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: [
                {"name": name, "download_url": "https://raw.githubusercontent.com/x/" + name}
                for name in responses])
        value = responses[url.rsplit('/', 1)[-1]]
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(raise_for_status=lambda: None, content=value)

    monkeypatch.setattr(http, "session", lambda: SimpleNamespace(get=get))
    monkeypatch.setattr(http.time, "sleep", lambda _: None)
    return destination, responses


def test_completed_roster_removes_stale_current_member_files(source):
    destination, responses = source
    assert http.fetch_github_dir("https://api.github.com/fixture", destination) == 2
    assert {p.name: p.read_bytes() for p in destination.iterdir()} == responses


def test_interrupted_roster_download_keeps_all_previous_bytes(source):
    destination, responses = source
    responses["b.yml"] = requests.Timeout("fixture timeout")
    with pytest.raises(requests.Timeout):
        http.fetch_github_dir("https://api.github.com/fixture", destination)
    assert {p.name: p.read_bytes() for p in destination.iterdir()} == {"old.yml": b"id: old\n"}


def test_suspiciously_short_roster_does_not_replace_accepted_files(source):
    destination, _ = source
    with pytest.raises(RuntimeError, match="listing|expected"):
        http.fetch_github_dir("https://api.github.com/fixture", destination, minimum=3)
    assert {p.name: p.read_bytes() for p in destination.iterdir()} == {"old.yml": b"id: old\n"}


def test_roster_rename_failure_restores_the_previous_directory(source, monkeypatch):
    destination, _ = source
    rename = Path.rename
    interrupted = False

    def fail_once(path, target):
        nonlocal interrupted
        if Path(target) == destination and not interrupted:
            interrupted = True
            raise OSError("fixture rename failure")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_once)
    with pytest.raises(OSError, match="rename failure"):
        http.fetch_github_dir("https://api.github.com/fixture", destination)
    assert {p.name: p.read_bytes() for p in destination.iterdir()} == {"old.yml": b"id: old\n"}


def test_failed_roster_restore_keeps_original_outside_temporary_cleanup(source, monkeypatch):
    destination, _ = source
    rename = Path.rename

    def fail_install_and_restore(path, target):
        if Path(target) == destination:
            raise OSError("fixture destination unavailable")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_install_and_restore)
    with pytest.raises(OSError, match="destination unavailable"):
        http.fetch_github_dir("https://api.github.com/fixture", destination)
    previous = destination.with_name(destination.name + ".previous")
    assert {p.name: p.read_bytes() for p in previous.iterdir()} == {"old.yml": b"id: old\n"}
    with pytest.raises(FileExistsError):
        http.fetch_github_dir("https://api.github.com/fixture", destination)
    assert (previous / "old.yml").read_bytes() == b"id: old\n"


def test_nightly_fetches_retired_rosters_before_importing_new_session(tmp_path):
    selected = commands("legislature", tmp_path, "2026", {"finance_as_of": "2026-12-31"})
    people = next(cmd for cmd in selected if cmd[0] == "scraper.fetch_people")
    assert people == ["scraper.fetch_people", "--retired"]


@pytest.mark.parametrize("problem", [None, "failed-retired", "missing-history"])
def test_people_bundle_keeps_historical_identities_and_commits_as_one_snapshot(
    tmp_path, monkeypatch, problem,
):
    root = tmp_path / "people"
    for directory, identity in (("wi", "leaving"), ("wi-retired", "former"),
                                ("wi-committees", "committee")):
        (root / directory).mkdir(parents=True)
        (root / directory / (identity + ".yml")).write_text(f"id: {identity}\n")
    before = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*.yml')}
    monkeypatch.setattr(fetch_people, "PEOPLE_ROOT", root)

    def fetch(directory, destination):
        if directory == "retired" and problem == "failed-retired":
            raise requests.Timeout("retired source interrupted")
        ids = ([f"new-{i}" for i in range(120)] if directory == "legislature" else
               ["executive"] if directory == "executive" else
               [f"old-{i}" for i in range(150)] if problem == "missing-history" else
               ["leaving", "former", *[f"old-{i}" for i in range(148)]])
        destination.mkdir(parents=True, exist_ok=True)
        for identity in ids:
            (destination / (identity + '.yml')).write_text(f"id: {identity}\n")
        return len(ids)

    monkeypatch.setattr(fetch_people, "fetch_dir", fetch)
    if problem:
        with pytest.raises((requests.Timeout, RuntimeError), match="retired|historical"):
            fetch_people.main(["--retired"])
        assert {p.relative_to(root).as_posix(): p.read_bytes()
                for p in root.rglob('*.yml')} == before
    else:
        assert fetch_people.main(["--retired"]) == 0
        assert len(list((root / 'wi').glob('*.yml'))) == 120
        assert not (root / 'wi/leaving.yml').exists()
        assert (root / 'wi-retired/leaving.yml').read_text() == 'id: leaving\n'
        assert (root / 'wi-retired/former.yml').read_text() == 'id: former\n'
        assert (root / 'wi-committees/committee.yml').read_text() == 'id: committee\n'
