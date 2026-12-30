"""Official enumeration must prove completeness before retiring provider error XML."""
import hashlib
import json
from pathlib import Path

import pytest
import requests
from test_federal_collection import house, listing
from test_federal_collection import source as source  # noqa: F401

from importer.import_federal import import_house_votes
from scraper import fetch_federal_votes as votes

INDEX = 'https://clerk.house.gov/evslegacy/2026/index.asp'
PAGE = 'https://clerk.house.gov/evslegacy/2026/ROLL_000.asp'
ERROR = b'<xml>Error sanitizing file "roll004.xml". Please try again.</xml>'


def test_official_house_index_declares_the_complete_page_range():
    assert votes.house_listing(listing(2026, ranges=[('ROLL_000.asp', 1, 3)]), 2026) == (
        [3, 2, 1], {'ROLL_000.asp': (1, 3)})


@pytest.mark.parametrize('bad', [
    b'<html>unavailable</html>', listing(2025),
    listing(2026).replace(b'year=2026', b'year=2025'),
    listing(2026).replace(b'>3</A>', b'>4</A>'), listing(2026, numbers=[1, 1]),
    listing(2026).replace(b'http://clerk.house.gov/', b'https://unreviewed.example/'),
])
def test_malformed_wrong_period_or_duplicate_house_listing_is_rejected(bad):
    with pytest.raises(ValueError):
        votes.house_listing(bad, 2026)


@pytest.mark.parametrize('bad', [
    listing(2026, numbers=[3, 1]), listing(2025), listing(2026, numbers=[3, 2, 1, 1]),
])
def test_missing_or_wrong_range_page_preserves_error_files(source, bad):
    root, replies, _ = source
    (root / 'house').mkdir()
    path = root / 'house/roll_2026_0004.xml'
    path.write_bytes(ERROR)
    replies[PAGE] = (200, bad)
    with pytest.raises(ValueError):
        votes.collect_house(votes.http_session(), 2026)
    assert path.read_bytes() == ERROR and not (root / 'house-rejected').exists()


@pytest.mark.parametrize('ranges', [[], [('ROLL_100.asp', 100, 199)],
                                  [('ROLL_000.asp', 1, 2)],
                                  [('ROLL_000.asp', 1, 3), ('ROLL_100.asp', 3, 5)]])
def test_incomplete_index_ranges_cannot_certify_a_year(source, ranges):
    _, replies, _ = source
    replies[INDEX] = (200, listing(2026, ranges=ranges))
    with pytest.raises(ValueError):
        votes.collect_house(votes.http_session(), 2026)


def test_known_unlisted_errors_are_preserved_outside_vote_inputs_and_not_fetched(source):
    root, _, seen = source
    (root / 'house').mkdir()
    for number in (1, 2, 3):
        (root / f'house/roll_2026_{number:04d}.xml').write_bytes(house(number))
    path = root / 'house/roll_2026_0004.xml'
    path.write_bytes(ERROR)
    assert votes.collect_house(votes.http_session(), 2026) == (0, 3)
    assert not path.exists()
    assert (root / 'house-rejected/roll_2026_0004.xml').read_bytes() == ERROR
    assert not any('/evs/2026/roll' in url for url in seen)
    receipt = json.loads((root / 'house-index/2026/receipt.json').read_text())
    assert receipt['complete'] and receipt['roll_numbers'] == [1, 2, 3]
    assert receipt['rejected_files'] == {'roll_2026_0004.xml': hashlib.sha256(ERROR).hexdigest()}
    assert votes.collect_house(votes.http_session(), 2026) == (0, 3)
    assert (root / 'house-rejected/roll_2026_0004.xml').read_bytes() == ERROR


@pytest.mark.parametrize('content', [house(4), b'<rollcall-vote>',
                                    ERROR.replace(b'roll004', b'roll005')])
def test_valid_or_unexplained_unlisted_cache_cannot_be_discarded(source, content):
    root, _, _ = source
    (root / 'house').mkdir()
    path = root / 'house/roll_2026_0004.xml'
    path.write_bytes(content)
    with pytest.raises(ValueError):
        votes.collect_house(votes.http_session(), 2026)
    assert path.read_bytes() == content


@pytest.mark.parametrize('status', [404, 403, 429, 503])
def test_listed_vote_http_failure_cannot_be_an_end_boundary(source, status):
    root, replies, _ = source
    replies[votes.HOUSE_URL.format(y=2026, n=2)] = (status, b'unavailable')
    with pytest.raises((ValueError, requests.HTTPError)):
        votes.collect_house(votes.http_session(), 2026)
    assert not (root / 'house-index/2026/receipt.json').exists()


def test_changed_index_during_collection_blocks_the_receipt(source):
    root, _, _ = source
    http = votes.http_session()
    original, reads = http.get, 0
    def changing(url, **kwargs):
        nonlocal reads
        response = original(url, **kwargs)
        if url == INDEX:
            reads += 1
            if reads == 2:
                response._content = listing(2026, numbers=[4, 3, 2],
                                            ranges=[('ROLL_000.asp', 1, 4)])
        return response
    http.get = changing
    with pytest.raises(ValueError):
        votes.collect_house(http, 2026)
    assert not (root / 'house-index/2026/receipt.json').exists()


def test_interrupted_quarantine_preserves_original_and_resume_finishes(source, monkeypatch):
    root, _, _ = source
    (root / 'house').mkdir()
    path = root / 'house/roll_2026_0004.xml'
    path.write_bytes(ERROR)
    original = Path.unlink
    def interrupted(self, *args, **kwargs):
        if self == path:
            raise OSError('simulated shutdown')
        return original(self, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'unlink', interrupted)
        with pytest.raises(OSError, match='shutdown'):
            votes.collect_house(votes.http_session(), 2026)
    assert path.read_bytes() == ERROR
    votes.collect_house(votes.http_session(), 2026)
    assert not path.exists() and (root / 'house-rejected/roll_2026_0004.xml').read_bytes() == ERROR


@pytest.mark.parametrize('content', [ERROR,
                                    house(1).split(b'<vote-data>')[0] + b'</rollcall-vote>'])
def test_importer_never_counts_provider_errors_or_partial_votes_as_vacated(tmp_path, content):
    (tmp_path / 'house').mkdir()
    (tmp_path / 'house/roll_2026_0001.xml').write_bytes(content)
    with pytest.raises(ValueError):
        import_house_votes(None, tmp_path)


def vacatur():
    return (house(1).split(b'<vote-question>')[0]
            + b'<vote-desc>This vote was vacated by unanimous consent.</vote-desc>'
            b'<vote-correction>Corrected record</vote-correction></vote-metadata>'
            b'<vote-data/></rollcall-vote>')


@pytest.mark.parametrize('content', [
    vacatur().replace(b'<rollcall-num>1</rollcall-num>', b''),
    vacatur().replace(b'<rollcall-num>1', b'<rollcall-num>2'),
    vacatur().replace(b'<congress>119', b'<congress>120'),
    vacatur().replace(b'<session>2nd', b'<session>1st'),
    vacatur().replace(b'5-Jan-2026', b'5-Jan-2027'),
])
def test_importer_rejects_vacatur_with_missing_or_wrong_archive_identity(tmp_path, content):
    (tmp_path / 'house').mkdir()
    (tmp_path / 'house/roll_2026_0001.xml').write_bytes(content)
    with pytest.raises(ValueError):
        import_house_votes(None, tmp_path)


def test_importer_accepts_explicit_vacatur_with_verified_archive_identity(tmp_path):
    (tmp_path / 'house').mkdir()
    (tmp_path / 'house/roll_2026_0001.xml').write_bytes(vacatur())
    assert import_house_votes(None, tmp_path) == (0, 0, 1)


def test_interrupted_new_evidence_keeps_previous_generation_intact(source, monkeypatch):
    root, replies, _ = source
    votes.collect_house(votes.http_session(), 2026)
    evidence = root / 'house-index/2026'
    previous = {p.relative_to(evidence): p.read_bytes() for p in evidence.rglob('*') if p.is_file()}
    replies[INDEX] = (200, listing(2026, ranges=[('ROLL_000.asp', 1, 3)]) + b'<!-- updated -->')
    original = votes.save
    def interrupted(path, body):
        if path.name == 'ROLL_000.asp':
            raise OSError('simulated evidence shutdown')
        original(path, body)
    with monkeypatch.context() as patch:
        patch.setattr(votes, 'save', interrupted)
        with pytest.raises(OSError, match='shutdown'):
            votes.collect_house(votes.http_session(), 2026)
    assert all((evidence / name).read_bytes() == body for name, body in previous.items())
    votes.collect_house(votes.http_session(), 2026)
    receipt = json.loads((evidence / 'receipt.json').read_bytes())
    generation = evidence / receipt['generation']
    assert (generation / 'receipt.json').read_bytes() == (evidence / 'receipt.json').read_bytes()
    for name, checksum in receipt['pages'].items():
        assert hashlib.sha256((generation / name).read_bytes()).hexdigest() == checksum
    assert all((evidence / name).read_bytes() == body for name, body in previous.items()
               if name != Path('receipt.json'))
