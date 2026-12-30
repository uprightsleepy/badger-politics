"""A new legislative session must not erase earlier collected records."""

import json

import pytest

from scraper import scrape


def record(folder, name, value):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def catalog(folder, year):
    wi = folder / "scrapers/wi"
    wi.mkdir(parents=True)
    (wi / "__init__.py").write_text(
        "class Wisconsin:\n    legislative_sessions = " + repr([{
            "identifier": str(year), "classification": "primary",
            "_scraped_name": f"{year} Regular Session", "start_date": f"{year}-01-01",
            "active": True,
        }]), encoding="utf-8")
    (wi / "common.py").write_text(
        f"SESSION_TERMS = {{'{year}': '{year}-{year + 1}'}}", encoding="utf-8")
    (wi / "events.py").write_text(
        f"calurl = 'https://committeeschedule.legis.wisconsin.gov/?StartDate={year}-01-01'",
        encoding="utf-8")
    return folder


def test_preflight_stops_unreviewed_2027_without_running_collector(tmp_path, monkeypatch):
    vendor = catalog(tmp_path / "vendor", 2025)
    monkeypatch.setattr(scrape, "VENDOR_DIR", vendor)
    monkeypatch.setattr(scrape, "apply_patches", lambda: pytest.fail("collector prepared"))
    with pytest.raises(ValueError, match="2027"):
        scrape.main(["bills", "--as-of", "2027-01-04"])


def test_frozen_2026_resume_uses_its_reviewed_catalog(tmp_path):
    scrape.preflight("2026-12-31", catalog(tmp_path / "vendor", 2025))


@pytest.mark.parametrize("as_of", ["2027-01-01", "2027-01-02", "2027-01-03"])
def test_reviewed_outgoing_session_remains_valid_before_january_four(tmp_path, as_of):
    scrape.preflight(as_of, catalog(tmp_path / "vendor", 2025))


def test_reviewed_2027_requires_consistent_session_term(tmp_path):
    vendor = catalog(tmp_path / "vendor", 2027)
    scrape.preflight("2027-01-04", vendor)
    (vendor / "scrapers/wi/common.py").write_text("SESSION_TERMS = {'2027': '2025-2026'}")
    with pytest.raises(ValueError, match="2027"):
        scrape.preflight("2027-01-04", vendor)


@pytest.mark.parametrize("damage", ["calendar", "active"])
def test_new_catalog_cannot_authorize_old_collector_period(tmp_path, damage):
    vendor = catalog(tmp_path / "vendor", 2027)
    if damage == "calendar":
        (vendor / "scrapers/wi/events.py").write_text(
            "calurl = 'https://committeeschedule.legis.wisconsin.gov/?StartDate=2025-01-30'")
    else:
        source = vendor / "scrapers/wi/__init__.py"
        source.write_text(source.read_text().replace("'active': True", "'active': False"))
    with pytest.raises(ValueError, match="2027"):
        scrape.preflight("2027-01-04", vendor)


@pytest.fixture()
def archives(tmp_path, monkeypatch):
    fresh, old = tmp_path / "fresh", tmp_path / "old"
    for session in ("2025", "2026S1"):
        for prefix in ("bill", "vote_event"):
            record(old, f"{prefix}_{session}.json", {"legislative_session": session})
    for prefix in ("bill", "vote_event"):
        record(fresh, f"{prefix}_2027.json", {"legislative_session": "2027"})
    record(fresh, "jurisdiction_wi.json", {"legislative_sessions": [
        {"identifier": s} for s in ("2025", "2026S1", "2027")]})
    monkeypatch.setattr(scrape, "RAW_DIR", fresh)
    return fresh, old


def test_new_session_keeps_all_previous_bill_and_vote_bytes(archives):
    fresh, old = archives
    previous = {p.name: p.read_bytes() for p in old.iterdir()}
    scrape.archive_output(("bill", "vote_event"), old)
    assert all((old / name).read_bytes() == data for name, data in previous.items())
    assert len(list(old.glob("bill_*.json"))) == 3
    assert len(list(old.glob("vote_event_*.json"))) == 3
    scrape.archive_output(("bill", "vote_event"), old)
    assert len(list(old.glob("bill_*.json"))) == 3


def test_refresh_replaces_only_its_own_session(archives):
    fresh, old = archives
    record(old, "bill_obsolete.json", {"legislative_session": "2027"})
    scrape.archive_output(("bill", "vote_event"), old)
    assert not (old / "bill_obsolete.json").exists()
    assert (old / "bill_2025.json").exists()


@pytest.mark.parametrize("damage", ["missing-session", "malformed", "collision", "catalog"])
def test_invalid_rollover_does_not_delete_any_archive(archives, damage):
    fresh, old = archives
    if damage == "missing-session":
        record(fresh, "vote_event_2027.json", {})
    elif damage == "malformed":
        (old / "vote_event_2025.json").write_text("broken json")
    elif damage == "collision":
        record(fresh, "bill_2025.json", {"legislative_session": "2027"})
    else:
        record(fresh, "jurisdiction_wi.json", {"legislative_sessions": [
            {"identifier": "2027"}]})
    previous = {p.name: p.read_bytes() for p in old.iterdir()}
    with pytest.raises(ValueError):
        scrape.archive_output(("bill", "vote_event"), old)
    assert {p.name: p.read_bytes() for p in old.iterdir()} == previous
