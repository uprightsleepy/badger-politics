"""Subject collection stays in the frozen run's reviewed legislative period."""
import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from nightly.stages import commands
from scraper import fetch_subjects


@pytest.mark.parametrize("as_of,wanted", [
    ("2026-12-31", [2025]), ("2027-01-03", [2025]), ("2027-01-04", [2025, 2027]),
])
def test_subject_archive_dates_follow_the_run_not_the_resuming_host(
    tmp_path, monkeypatch, as_of, wanted,
):
    monkeypatch.setattr(fetch_subjects, "DATA_DIR", tmp_path)
    monkeypatch.setattr(fetch_subjects, "session", lambda: object())
    monkeypatch.setattr(fetch_subjects, "date", SimpleNamespace(today=lambda: date(2027, 2, 1)),
                        raising=False)
    monkeypatch.setattr(fetch_subjects, "datetime", SimpleNamespace(
        now=lambda tz: datetime(2027, 2, 1, tzinfo=UTC)), raising=False)

    def source(http, year):
        return {"Example subject": [f"{year}-AB1"]}

    monkeypatch.setattr(fetch_subjects, "fetch_year", source)
    assert fetch_subjects.main(["--since", "2025", "--as-of", as_of]) == 0
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        f"subjects-{year}.json" for year in wanted]
    for year in wanted:
        assert json.loads((tmp_path / f"subjects-{year}.json").read_text())["subjects"] == {
            "Example subject": [f"{year}-AB1"]}


def test_subject_stage_receives_the_original_run_date(tmp_path):
    selected = commands("community", tmp_path, "2026", {"finance_as_of": "2026-12-31"})
    subject = next(cmd for cmd in selected if cmd[0] == "scraper.fetch_subjects")
    assert subject == ["scraper.fetch_subjects", "--as-of", "2026-12-31"]
