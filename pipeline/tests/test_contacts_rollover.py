"""Contacts use the frozen legislative period and cannot reuse another session's page."""
import json
from types import SimpleNamespace

import pytest
import yaml

from nightly.stages import commands
from scraper import fetch_contacts


@pytest.fixture
def contacts(tmp_path, monkeypatch):
    people, output = tmp_path / "people", tmp_path / "contacts"
    people.mkdir()
    monkeypatch.setattr(fetch_contacts, "PEOPLE_DIR", people)
    monkeypatch.setattr(fetch_contacts, "DATA_DIR", output)
    fetched = []

    def get(url, timeout):
        fetched.append(url)
        year = url.split('/')[3]
        return SimpleNamespace(text=f"Room 1 North Rep.Example@legis.wisconsin.gov "
                               f"(608) 555-{year}", raise_for_status=lambda: None)

    monkeypatch.setattr(fetch_contacts, "session", lambda: SimpleNamespace(get=get))

    def roster(urls):
        (people / "member.yml").write_text(yaml.safe_dump({
            "id": "fixture-person", "name": "Example Member",
            "links": [{"url": url} for url in urls],
        }))

    return roster, output, fetched


def test_new_session_contacts_use_the_reviewed_roster_url(contacts):
    roster, output, fetched = contacts
    url = "https://docs.legis.wisconsin.gov/2027/legislators/assembly/1"
    roster([url])
    assert fetch_contacts.main(["--as-of", "2027-01-04"]) == 0
    assert json.loads((output / "contacts.json").read_text())[0]["source_url"] == url
    assert fetched == [url]


def test_same_member_path_in_a_new_session_cannot_reuse_old_cached_contacts(contacts):
    roster, output, fetched = contacts
    old = "https://docs.legis.wisconsin.gov/2025/legislators/assembly/1"
    new = "https://docs.legis.wisconsin.gov/2027/legislators/assembly/1"
    roster([old, new])
    assert fetch_contacts.main(["--as-of", "2026-12-31"]) == 0
    assert fetch_contacts.main(["--as-of", "2027-01-04"]) == 0
    assert json.loads((output / "contacts.json").read_text())[0]["phone"] == "(608) 555-2027"
    assert fetched == [old, new]


@pytest.mark.parametrize("as_of", ["2026-12-31", "2027-01-03"])
def test_frozen_outgoing_period_ignores_future_roster_links(contacts, as_of):
    roster, output, fetched = contacts
    old = "https://docs.legis.wisconsin.gov/2025/legislators/assembly/1"
    roster(["https://docs.legis.wisconsin.gov/2027/legislators/assembly/1", old])
    assert fetch_contacts.main(["--as-of", as_of]) == 0
    assert json.loads((output / "contacts.json").read_text())[0]["source_url"] == old
    assert fetched == [old]


@pytest.mark.parametrize("urls", [
    ["https://docs.legis.wisconsin.gov/2025/legislators/assembly/1"],
    ["https://unreviewed.example/2027/legislators/assembly/1"],
    ["https://docs.legis.wisconsin.gov/2027/legislators/assembly/1",
     "https://docs.legis.wisconsin.gov/2027/legislators/assembly/2"],
])
def test_missing_or_ambiguous_current_url_preserves_accepted_contacts(contacts, urls):
    roster, output, fetched = contacts
    roster(urls)
    output.mkdir()
    accepted = output / "contacts.json"
    accepted.write_text('[{"accepted":true}]')
    assert fetch_contacts.main(["--as-of", "2027-01-04"]) == 1
    assert accepted.read_text() == '[{"accepted":true}]'
    assert fetched == []


def test_community_contacts_are_bound_to_the_frozen_run_date(tmp_path):
    selected = commands("community", tmp_path, "2026", {"finance_as_of": "2026-12-31"})
    contact = next(cmd for cmd in selected if cmd[0] == "scraper.fetch_contacts")
    assert contact == ["scraper.fetch_contacts", "--refresh", "--as-of", "2026-12-31"]
