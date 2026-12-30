"""Interrupted restore charges attempted transfers, never untouched archives."""
import json

import pytest
from test_nightly import REV, runner
from test_nightly import seeded as seeded

from nightly.runner import LATEST
from nightly.storage import StorageError


def test_restore_failure_does_not_charge_archives_it_never_attempted(tmp_path, seeded, monkeypatch):
    r = runner(tmp_path, seeded)
    r.acquire()
    expected = seeded.read_json(LATEST)[0]["bundles"]["wi"]["bytes"]

    def interrupted(ref, target):
        raise StorageError("transfer interrupted")

    monkeypatch.setattr(seeded, "download", interrupted)
    with pytest.raises(StorageError, match="interrupted"):
        r.restore("legislature")
    reservations = [seeded.read_json(name)[0]["bytes"]
                    for name in seeded.list_names(r.run_prefix + "downloads/")]
    assert reservations == [expected]


def test_resume_rejects_insufficient_remaining_budget_before_any_transfer(
    tmp_path, seeded, monkeypatch,
):
    from nightly import runner as protocol

    first = runner(tmp_path, seeded)
    first.acquire()
    refs = seeded.read_json(LATEST)[0]["bundles"]
    total = sum(refs[name]["bytes"] for name in ("wi", "people", "scraper_cache"))
    first.reserve_download(refs["wi"]["bytes"])
    monkeypatch.setattr(protocol, "MAX_DOWNLOAD", total)

    def forbidden(*args):
        pytest.fail("Insufficient remaining budget must stop before transfer")

    monkeypatch.setattr(seeded, "download", forbidden)
    with pytest.raises(ValueError, match="budget"):
        first.restore("legislature")
    assert seeded.read_json(LATEST)[0]["revision"] == REV


def test_restored_counter_includes_retry_reservations(tmp_path, seeded, monkeypatch):
    r = runner(tmp_path, seeded)
    r.acquire()
    refs = seeded.read_json(LATEST)[0]["bundles"]
    original = seeded.download

    def retry_last_archive(ref, target):
        if ref["object"] == refs["scraper_cache"]["object"]:
            seeded.reserve_retry(ref["bytes"])
        original(ref, target)

    monkeypatch.setattr(seeded, "download", retry_last_archive)
    assert r.restore("legislature")
    observed = json.loads(r.context.read_text())["downloaded_bytes"]
    assert observed == (refs["wi"]["bytes"] + refs["people"]["bytes"]
                        + 2 * refs["scraper_cache"]["bytes"])
