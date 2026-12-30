"""Frozen periods and recoverable caches must not omit new or interrupted roll calls."""
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from nightly.stages import commands
from scraper import fetch_federal_votes as votes


def roster():
    return [{"id": {"bioguide": f"W{i:06d}", "fec": [f"H0WI{i:05d}"]},
             "name": {"official_full": f"Example Member {i}"},
             "terms": [{"state": "WI", "type": "sen" if i < 2 else "rep",
                        "district": i - 1, "party": "Independent",
                        "start": "2025-01-03", "end": "2027-01-03"}]}
            for i in range(10)]


def menu(congress, session, numbers=()):
    entries = ''.join(f'<vote><vote_number>{n}</vote_number></vote>' for n in numbers)
    return (f'<vote_summary><congress>{congress}</congress><session>{session}</session>'
            f'<votes>{entries}</votes></vote_summary>').encode()


def senate(number, congress=119, session=2):
    return (f'<roll_call_vote><congress>{congress}</congress><session>{session}</session>'
            f'<vote_number>{number}</vote_number><vote_date>January 5, 2026</vote_date>'
            '<count><yeas>1</yeas><nays>1</nays></count><members>'
            '<member><lis_member_id>S001</lis_member_id><state>WI</state>'
            '<vote_cast>Yea</vote_cast></member><member><lis_member_id>S002</lis_member_id>'
            '<state>WI</state><vote_cast>Nay</vote_cast></member></members></roll_call_vote>').encode()


def house(number, year=2026):
    congress = (year - 1789) // 2 + 1
    session = '1st' if year % 2 else '2nd'
    return (f'<rollcall-vote><vote-metadata><rollcall-num>{number}</rollcall-num>'
            f'<action-date>5-Jan-{year}</action-date><congress>{congress}</congress>'
            f'<session>{session}</session><vote-question>On Passage</vote-question>'
            '<vote-result>Passed</vote-result><vote-totals><totals-by-vote>'
            '<yea-total>1</yea-total><nay-total>0</nay-total></totals-by-vote></vote-totals>'
            '</vote-metadata><vote-data><recorded-vote>'
            '<legislator name-id="W000001" state="WI">Example</legislator><vote>Yea</vote>'
            '</recorded-vote></vote-data></rollcall-vote>').encode()


def listing(year, numbers=(3, 2, 1), ranges=()):
    congress = (year - 1789) // 2 + 1
    session = '1<SUP>st</SUP>' if year % 2 else '2<SUP>nd</SUP>'
    rows = ''.join(f'<TR><TD><A HREF="http://clerk.house.gov/cgi-bin/vote.asp?year={year}'
                   f'&rollnumber={n}">{n}</A></TD></TR>' for n in numbers)
    links = ''.join(f'<A HREF="{name}">Roll Calls {start} Thru {end}</A><BR>'
                    for name, start, end in ranges)
    return (f'<HTML><BODY><H2>U.S. House of Representatives Roll Call Votes<BR>'
            f'{congress}<SUP>th</SUP> Congress - {session} Session ({year})</H2>'
            f'<TABLE><TR><TH>Roll</TH></TR>{rows}</TABLE>{links}</BODY></HTML>').encode()


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(votes, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(votes, 'datetime', SimpleNamespace(
        now=lambda tz: datetime(2026, 12, 31, tzinfo=UTC)), raising=False)
    replies, seen = {}, []

    def get(url, **kwargs):
        seen.append(url)
        status, content = replies.get(url, (None, None))
        if status is None:
            match = re.search(r'vote_menu_(\d+)_(\d+)\.xml$', url)
            if url == votes.ROSTER_URL:
                status, content = 200, json.dumps(roster()).encode()
            elif match:
                status, content = 200, menu(*map(int, match.groups()))
            elif match := re.search(r'/evslegacy/(\d+)/(index|ROLL_000)\.asp$', url):
                ranges = [('ROLL_000.asp', 1, 3)] if match[2] == 'index' else []
                status, content = 200, listing(int(match[1]), ranges=ranges)
            elif '/evs/' in url:
                year, number = map(int, re.search(r'/evs/(\d+)/roll(\d+)\.xml$', url).groups())
                status, content = (200, house(number, year)) if number <= 3 else (404, b'not found')
            else:
                pytest.fail(f'Unexpected data request: {url}')
        response = requests.Response()
        response.status_code, response._content, response.url = status, content, url
        return response

    monkeypatch.setattr(votes, 'http_session', lambda: SimpleNamespace(get=get))
    return tmp_path, replies, seen


@pytest.mark.parametrize('day,latest', [
    ('2026-12-31', (119, 2)), ('2027-01-01', (119, 2)),
    ('2027-01-02', (119, 2)), ('2027-01-03', (119, 2)),
    ('2027-01-04', (120, 1)), ('2027-12-31', (120, 1)),
    ('2028-01-04', (120, 2)),
])
def test_frozen_date_selects_current_period_without_future_sessions(source, day, latest):
    _, _, seen = source
    assert votes.main(['--as-of', day]) == 0
    menus = [url for url in seen if 'vote_menu_' in url]
    assert menus[-1] == votes.MENU_URL.format(c=latest[0], s=latest[1])
    if latest != (120, 2):
        assert votes.MENU_URL.format(c=120, s=2) not in menus
    assert votes.HOUSE_URL.format(y=int(day[:4]), n=1) in seen
    assert votes.HOUSE_URL.format(y=int(day[:4]) + 1, n=1) not in seen


def test_nightly_federal_collector_receives_frozen_date(tmp_path):
    assert ['scraper.fetch_federal_votes', '--as-of', '2027-01-04'] in commands(
        'federal', tmp_path, '2026', {'finance_as_of': '2027-01-04'})


def test_house_resume_fills_a_missing_middle_roll_before_advancing(source):
    root, replies, seen = source
    (root / 'house').mkdir()
    for n in (1, 3):
        (root / f'house/roll_2026_{n:04d}.xml').write_bytes(house(n))
    replies[votes.HOUSE_URL.format(y=2026, n=2)] = (200, house(2))
    assert votes.main([]) == 0
    assert (root / 'house/roll_2026_0002.xml').read_bytes() == house(2)
    assert votes.HOUSE_URL.format(y=2026, n=1) not in seen
    assert votes.HOUSE_URL.format(y=2026, n=3) not in seen


def test_house_missing_cached_gap_is_not_the_end_of_the_year(source):
    root, replies, _ = source
    (root / 'house').mkdir()
    path = root / 'house/roll_2026_0003.xml'
    path.write_bytes(house(3))
    replies[votes.HOUSE_URL.format(y=2026, n=1)] = (404, b'not found')
    with pytest.raises(ValueError, match='gap|missing|Missing'):
        votes.main([])
    assert path.read_bytes() == house(3)


@pytest.mark.parametrize('bad', [b'<roll_call_vote>', senate(2), b'<html/>'])
def test_senate_corrupt_or_wrong_identity_cache_is_refetched(source, bad):
    root, replies, _ = source
    (root / 'senate').mkdir()
    path = root / 'senate/vote_119_2_00001.xml'
    path.write_bytes(bad)
    replies[votes.MENU_URL.format(c=119, s=2)] = (200, menu(119, 2, [1]))
    replies[votes.VOTE_URL.format(c=119, s=2, n=1)] = (200, senate(1))
    assert votes.main([]) == 0
    assert path.read_bytes() == senate(1)


@pytest.mark.parametrize('content', [b'<html/>', b'<vote_summary>', menu(120, 1),
                                    menu(119, 2, [1, 1]),
                                    menu(119, 2, [1]).replace(b'<vote_number>1</vote_number>', b''),
                                    menu(119, 2, [1]).replace(b'>1<', b'><')])
def test_invalid_menu_preserves_the_previous_menu(source, content):
    root, replies, _ = source
    (root / 'senate').mkdir()
    path = root / 'senate/vote_menu_119_2.xml'
    original = menu(119, 2)
    path.write_bytes(original)
    replies[votes.MENU_URL.format(c=119, s=2)] = (200, content)
    with pytest.raises(ValueError):
        votes.main([])
    assert path.read_bytes() == original


@pytest.mark.parametrize('bad', [
    menu(119, 2, [1, 3]), menu(119, 2).replace(b'<votes></votes>', b''),
])
def test_incomplete_senate_menu_preserves_cache(source, bad):
    root, replies, _ = source
    (root / 'senate').mkdir()
    path = root / 'senate/vote_menu_119_2.xml'
    path.write_bytes(menu(119, 2, [1, 2, 3]))
    replies[votes.MENU_URL.format(c=119, s=2)] = (200, bad)
    with pytest.raises(ValueError):
        votes.main([])
    assert path.read_bytes() == menu(119, 2, [1, 2, 3])


def test_senate_menu_cannot_shrink(source):
    root, replies, _ = source
    (root / 'senate').mkdir()
    path = root / 'senate/vote_menu_119_2.xml'
    path.write_bytes(menu(119, 2, [1, 2]))
    replies[votes.MENU_URL.format(c=119, s=2)] = (200, menu(119, 2, [1]))
    with pytest.raises(ValueError, match='regress|missing|shrink'):
        votes.main([])
    assert path.read_bytes() == menu(119, 2, [1, 2])


@pytest.mark.parametrize('kind', ['house', 'senate'])
def test_partial_vote_cache_is_refetched(source, kind):
    root, replies, seen = source
    (root / kind).mkdir()
    if kind == 'house':
        path = root / 'house/roll_2026_0001.xml'
        good = house(1)
        bad = good.split(b'<vote-data>')[0] + b'</rollcall-vote>'
        url = votes.HOUSE_URL.format(y=2026, n=1)
    else:
        path = root / 'senate/vote_119_2_00001.xml'
        good = senate(1)
        bad = good.split(b'<count>')[0] + b'</roll_call_vote>'
        url = votes.VOTE_URL.format(c=119, s=2, n=1)
        replies[votes.MENU_URL.format(c=119, s=2)] = (200, menu(119, 2, [1]))
    path.write_bytes(bad)
    replies[url] = (200, good)
    votes.main([])
    assert url in seen and path.read_bytes() == good


def test_explicit_house_vacatur_is_valid():
    content = house(1).split(b'<vote-data>')[0].replace(
        b'</vote-metadata>', b'<vote-desc>This vote was vacated by unanimous consent.</vote-desc>'
        b'<vote-correction>See Congressional Record.</vote-correction></vote-metadata>')
    votes.house_vote(content + b'<vote-data/></rollcall-vote>', 2026, 1)


@pytest.mark.parametrize('day', [1, 2, 3])
def test_outgoing_house_archive_can_include_early_january(day):
    content = house(655, 2012).replace(b'5-Jan-2012', f'{day}-Jan-2013'.encode())
    votes.house_vote(content, 2012, 655)


@pytest.mark.parametrize('old,new', [(b'5-Jan-2012', b'4-Jan-2013'),
                                    (b'<congress>112', b'<congress>113')])
def test_house_archive_rejects_wrong_congress_or_date(old, new):
    with pytest.raises(ValueError):
        votes.house_vote(house(655, 2012).replace(old, new), 2012, 655)


@pytest.mark.parametrize('content', [b'<xml>Error sanitizing file. Please try again.</xml>',
                                    house(1).replace(b'<yea-total>1', b'<yea-total>2')])
def test_invalid_house_response_never_replaces_cache(source, content):
    root, replies, _ = source
    (root / 'house').mkdir()
    path = root / 'house/roll_2026_0001.xml'
    path.write_bytes(b'interrupted prior response')
    replies[votes.HOUSE_URL.format(y=2026, n=1)] = (200, content)
    with pytest.raises(ValueError):
        votes.main([])
    assert path.read_bytes() == b'interrupted prior response'


@pytest.mark.parametrize('field', ['name', 'party', 'start', 'end'])
def test_incomplete_roster_preserves_previous_roster(source, field):
    root, replies, _ = source
    path = root / 'legislators-current.json'
    original = json.dumps(roster()).encode()
    path.write_bytes(original)
    people = roster()
    if field == 'name':
        del people[0]['name']['official_full']
    else:
        del people[0]['terms'][-1][field]
    replies[votes.ROSTER_URL] = (200, json.dumps(people).encode())
    with pytest.raises(ValueError):
        votes.main([])
    assert path.read_bytes() == original


def test_interrupted_menu_install_keeps_previous_bytes(source, monkeypatch):
    root, _, _ = source
    (root / 'senate').mkdir()
    path = root / 'senate/vote_menu_119_2.xml'
    path.write_bytes(b'previous accepted menu')
    original = Path.replace

    def interrupted(self, target):
        if Path(target) == path:
            raise OSError('simulated shutdown during replacement')
        return original(self, target)

    monkeypatch.setattr(Path, 'replace', interrupted)
    with pytest.raises(OSError, match='shutdown'):
        votes.main([])
    assert path.read_bytes() == b'previous accepted menu'


@pytest.mark.parametrize('status', [403, 429, 500, 404])
def test_unavailable_senate_menu_cannot_be_certified_empty(source, status):
    root, replies, _ = source
    replies[votes.MENU_URL.format(c=119, s=2)] = (status, b'unavailable')
    with pytest.raises(requests.HTTPError):
        votes.main([])
    assert not (root / 'senate/vote_menu_119_2.xml').exists()


@pytest.mark.parametrize('content', [b'<html/>', b'{', b'[]'])
def test_invalid_roster_preserves_previous_roster(source, content):
    root, replies, _ = source
    path = root / 'legislators-current.json'
    original = json.dumps(roster()).encode()
    path.write_bytes(original)
    replies[votes.ROSTER_URL] = (200, content)
    with pytest.raises(ValueError):
        votes.main([])
    assert path.read_bytes() == original
