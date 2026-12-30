"""Fetch U.S. Senate and House roll-call votes and the congressional roster.

The Senate publishes every roll call as XML on senate.gov: a per-session
menu listing vote numbers, and a per-vote file carrying every senator's
position with a stable LIS member id. Both are U.S. government works.
This fetcher mirrors them under _data/federal/ -- the menu is refetched
every run (it grows), per-vote files are immutable once cast and are
cached forever.

The roster (unitedstates/congress-legislators, public domain) maps ids
to people and districts for the whole Wisconsin delegation.

Usage: python -m scraper.fetch_federal_votes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import requests
from lxml import html

from importer.import_federal import (
    NAY_CASTS,
    YEA_CASTS,
    house_identity,
    house_vacated,
    parse_date,
)
from scraper.http import save_json
from scraper.http import session as http_session

DATA_DIR = Path(__file__).resolve().parents[1] / "_data" / "federal"

# congress, session, calendar year. Starts at the 112th (2011): Ron
# Johnson's first Congress, so both sitting senators' entire Senate
# careers are covered (Baldwin joined in the 113th). Per-vote files are immutable, so the
# backfill costs one pass and the cache carries it forever.

MENU_URL = "https://www.senate.gov/legislative/LIS/roll_call_lists/vote_menu_{c}_{s}.xml"
VOTE_URL = (
    "https://www.senate.gov/legislative/LIS/roll_call_votes/vote{c}{s}/vote_{c}_{s}_{n:05d}.xml"
)
ROSTER_URL = "https://unitedstates.github.io/congress-legislators/legislators-current.json"

# The Clerk's official legacy listings enumerate the complete archive and pages.
# Nonexistent XML URLs can return HTTP 200 error bodies, so never probe for an end.
# 2005 is Gwen Moore's first year, the earliest any current WI member
# served. Reuse verified cached rolls and fill holes before probing the next one.
HOUSE_URL = "https://clerk.house.gov/evs/{y}/roll{n:03d}.xml"
HOUSE_INDEX = "https://clerk.house.gov/evslegacy/{year}/{page}"


def senate_periods(as_of: date):
    # Date-only UTC plans start a new period after January 3 noon Eastern has passed.
    # https://www.senate.gov/legislative/DatesofSessionsofCongress.htm
    last = as_of.year - (as_of < date(as_of.year, 1, 4))
    return [((year - 1789) // 2 + 1, 2 - year % 2) for year in range(2011, last + 1)]


def save(path: Path, content: bytes):
    pending = path.with_suffix(path.suffix + ".pending")
    pending.write_bytes(content)
    pending.replace(path)


def xml(content: bytes, tag: str, identity: dict):
    try:
        root = ET.fromstring(content)
    except ET.ParseError as error:
        raise ValueError("Invalid federal XML") from error
    if root.tag != tag or any(int(root.findtext(key, "")) != value
                              for key, value in identity.items()):
        raise ValueError("Federal XML identity differs from the requested record")
    return root


def senate_vote(content, congress, session, number):
    root = xml(content, "roll_call_vote", {"congress": congress, "session": session,
                                         "vote_number": number})
    parse_date(root.findtext("vote_date", ""))
    members = root.findall("members/member")
    ids = [m.findtext("lis_member_id", "") for m in members]
    casts = [m.findtext("vote_cast", "") for m in members]
    if (not all(ids) or len(set(ids)) != len(ids) or not all(casts)
            or sum(m.findtext("state") == "WI" for m in members) != 2):
        raise ValueError("Incomplete Senate vote members")
    if (sum(c in YEA_CASTS for c in casts) != int(root.findtext("count/yeas", ""))
            or sum(c in NAY_CASTS for c in casts) != int(root.findtext("count/nays", ""))):
        raise ValueError("Senate vote tally differs from member positions")


def house_vote(content, year, number):
    root = xml(content, "rollcall-vote", {"vote-metadata/rollcall-num": number})
    house_identity(root, year, number)
    md = root.find("vote-metadata")
    members = root.findall("vote-data/recorded-vote")
    if not members:
        # Known official vacatur format; an empty/partial/error response is not a vote.
        if house_vacated(root):
            return
        raise ValueError("House vote lacks positions or explicit vacatur evidence")
    legislators = [m.find("legislator") for m in members]
    if any(m is None for m in legislators):
        raise ValueError("Incomplete House member identity")
    ids = [m.get("name-id", "") for m in legislators]
    casts = [m.findtext("vote", "") for m in members]
    if (not all(ids) or len(set(ids)) != len(ids) or not all(casts)
            or not 1 <= sum(m.get("state") == "WI" for m in legislators) <= 10):
        raise ValueError("Incomplete House vote members")
    totals = md.find("vote-totals/totals-by-vote")
    if totals is not None and (
        sum(c in YEA_CASTS for c in casts) != int(totals.findtext("yea-total", ""))
        or sum(c in NAY_CASTS for c in casts) != int(totals.findtext("nay-total", ""))
    ):
        raise ValueError("House vote tally differs from member positions")


def senate_menu(content, congress, session):
    root = xml(content, "vote_summary", {"congress": congress, "session": session})
    if root.find("votes") is None:
        raise ValueError("Senate menu lacks its votes section")
    numbers = [int(el.findtext("vote_number", "")) for el in root.findall("votes/vote")]
    if sorted(numbers) != list(range(1, len(numbers) + 1)):
        raise ValueError("Invalid, duplicate or missing Senate menu vote numbers")
    return numbers


def cached(path, validator, *identity):
    if not path.exists():
        return False
    try:
        validator(path.read_bytes(), *identity)
    except ValueError:
        return False  # Replace an interrupted/invalid cache only after validating a new response.
    return True


def validate_roster(content):
    try:
        people = json.loads(content)
        members = [p for p in people if p["terms"][-1]["state"] == "WI"]
        identities = [p["id"]["bioguide"] for p in members]
        chambers = [p["terms"][-1]["type"] for p in members]
        if (len(members) != 10 or len(set(identities)) != 10
                or not all(isinstance(value, str) and value for value in identities)
                or chambers.count("sen") != 2 or chambers.count("rep") != 8):
            raise ValueError("Federal roster requires ten distinct Wisconsin members")
        for member in members:
            term = member["terms"][-1]
            if not all(isinstance(value, str) and value.strip()
                       for value in (member["name"]["official_full"], term["party"])):
                raise ValueError("Federal roster requires a name and party for each member")
            if date.fromisoformat(term["start"]) >= date.fromisoformat(term["end"]):
                raise ValueError("Invalid federal roster term dates")
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("Invalid federal roster") from error


def fetch(http: requests.Session, url: str) -> bytes:
    response = http.get(url, timeout=60)
    response.raise_for_status()
    return response.content


def house_listing(content: bytes, year: int):
    try:
        root = html.fromstring(content)
    except (ValueError, html.etree.ParserError) as error:
        raise ValueError("Invalid House listing") from error
    heading = "".join("".join(root.xpath("//h2//text()")).split())
    congress, session = (year - 1789) // 2 + 1, 2 - year % 2
    if not re.search(rf"(?<!\d){congress}(?:st|nd|rd|th)Congress-"
                     rf"{session}(?:st|nd)Session\({year}\)", heading):
        raise ValueError("House listing period differs from the requested archive")
    numbers, ranges = [], {}
    for link in root.xpath("//table//tr/td[1]/a[@href]"):
        url = urlsplit(link.get("href"))
        query = parse_qs(url.query)
        if (url.scheme not in ("http", "https") or url.netloc != "clerk.house.gov"
                or url.path != "/cgi-bin/vote.asp" or url.fragment
                or set(query) != {"year", "rollnumber"} or query["year"] != [str(year)]
                or len(query["rollnumber"]) != 1):
            raise ValueError("Unrecognized House roll link")
        number = int(query["rollnumber"][0])
        if number <= 0 or link.text_content().strip() != str(number):
            raise ValueError("House roll link differs from its label")
        numbers.append(number)
    if not numbers or len(set(numbers)) != len(numbers):
        raise ValueError("House listing is empty or contains duplicate rolls")
    for link in root.xpath("//a[@href]"):
        label = " ".join(link.text_content().split())
        if not label.startswith("Roll Calls"):
            continue
        match = re.fullmatch(r"Roll Calls (\d+) Thru (\d+)", label)
        page = link.get("href")
        if not match or not re.fullmatch(r"ROLL_\d{3,4}\.asp", page) or page in ranges:
            raise ValueError("Invalid or duplicate House range link")
        ranges[page] = tuple(map(int, match.groups()))
    return numbers, ranges


def house_error(content: bytes, number: int) -> bool:
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return False
    match = re.fullmatch(r'Error sanitizing file "roll(\d+)\.xml"\. Please try again\.',
                         (root.text or "").strip())
    return root.tag == "xml" and len(root) == 0 and bool(match and int(match[1]) == number)


def preserve_house_error(path: Path):
    target = DATA_DIR / "house-rejected" / path.name
    content = path.read_bytes()
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        if target.read_bytes() != content:
            raise ValueError("Saved House error evidence differs; preserve both for review")
    else:
        save(target, content)


def collect_house(http, year: int):
    index_url = HOUSE_INDEX.format(year=year, page="index.asp")
    content = fetch(http, index_url)
    recent, ranges = house_listing(content, year)
    highest = max(recent)
    expected = {f"ROLL_{start:03d}.asp": (max(1, start), min(start + 99, highest))
                for start in range(0, highest + 1, 100)}
    if ranges != expected:
        raise ValueError("House index has incomplete or inconsistent page ranges")
    pages = {"index.asp": content}
    for page, (start, end) in ranges.items():
        page_content = fetch(http, HOUSE_INDEX.format(year=year, page=page))
        numbers, _ = house_listing(page_content, year)
        if sorted(numbers) != list(range(start, end + 1)):
            raise ValueError("House range page has missing or unexpected rolls")
        pages[page] = page_content
    confirmed = fetch(http, index_url)
    if house_listing(confirmed, year) != (recent, ranges):
        raise ValueError("House index changed during enumeration; retry the complete year")
    pages["confirmed-index.asp"] = confirmed
    house = DATA_DIR / "house"
    house.mkdir(parents=True, exist_ok=True)
    rejected = []
    for path in house.glob(f"roll_{year}_*.xml"):
        number = int(path.stem.split("_")[2])
        if not 1 <= number <= highest:
            if not house_error(path.read_bytes(), number):
                raise ValueError(f"{path.name}: unlisted cache is not a verified provider error")
            rejected.append(path)
    fetched = reused = 0
    for number in range(1, highest + 1):
        path = house / f"roll_{year}_{number:04d}.xml"
        if cached(path, house_vote, year, number):
            reused += 1
            continue
        response = http.get(HOUSE_URL.format(y=year, n=number), timeout=60)
        if response.status_code == 404:
            raise ValueError(f"House {year} has a missing listed roll at {number}")
        response.raise_for_status()
        house_vote(response.content, year, number)
        if path.exists() and house_error(path.read_bytes(), number):
            preserve_house_error(path)
        save(path, response.content)
        fetched += 1
    evidence = DATA_DIR / "house-index" / str(year)
    generation = uuid4().hex
    saved = evidence / generation
    saved.mkdir(parents=True, exist_ok=False)
    for name, body in pages.items():
        save(saved / name, body)
    for path in rejected:
        preserve_house_error(path)
        path.unlink()
    receipt = {
        "complete": True, "year": year, "checked_at": datetime.now(UTC).isoformat(),
        "generation": generation,
        "source_url": index_url, "roll_numbers": list(range(1, highest + 1)),
        "pages": {name: hashlib.sha256(body).hexdigest() for name, body in pages.items()},
        "rejected_files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in sorted((DATA_DIR / "house-rejected").glob(
                               f"roll_{year}_*.xml"))},
    }
    save_json(saved / "receipt.json", receipt)
    save_json(evidence / "receipt.json", receipt)
    return fetched, reused


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(UTC).date())
    args = parser.parse_args(argv)

    http = http_session()
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    roster = fetch(http, ROSTER_URL)
    validate_roster(roster)
    save(DATA_DIR / "legislators-current.json", roster)

    fetched = reused = 0
    for congress, session in senate_periods(args.as_of):
        senate = DATA_DIR / "senate"
        senate.mkdir(exist_ok=True)
        menu = fetch(http, MENU_URL.format(c=congress, s=session))
        numbers = senate_menu(menu, congress, session)
        menu_path = senate / f"vote_menu_{congress}_{session}.xml"
        if cached(menu_path, senate_menu, congress, session):
            previous = senate_menu(menu_path.read_bytes(), congress, session)
            if len(numbers) < len(previous):
                raise ValueError("Senate menu regressed from its accepted cache")
        save(menu_path, menu)
        for n in sorted(numbers):
            dest = senate / f"vote_{congress}_{session}_{n:05d}.xml"
            if cached(dest, senate_vote, congress, session, n):
                reused += 1
                continue
            content = fetch(http, VOTE_URL.format(c=congress, s=session, n=n))
            senate_vote(content, congress, session, n)
            save(dest, content)
            fetched += 1

    for year in range(2005, args.as_of.year + 1):
        new, kept = collect_house(http, year)
        fetched += new
        reused += kept

    print(f"federal votes: {fetched} fetched, {reused} already cached")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
