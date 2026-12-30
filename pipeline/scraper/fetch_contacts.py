"""Official Capitol office contacts for sitting members (docs.legis).

Usage: python -m scraper.fetch_contacts [--refresh] [--as-of YYYY-MM-DD]

Cache official office contacts from member-page URLs in the people files;
--refresh refetches. Check the email's chamber prefix; roster email is a fallback.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

from scraper.http import save_json, session
from scraper.scrape import legislative_year

PEOPLE_DIR = Path(__file__).resolve().parents[1] / "_data" / "people" / "wi"
DATA_DIR = Path(__file__).resolve().parents[1] / "_data" / "contacts"

EMAIL_RE = re.compile(r"\b(?:Rep|Sen)\.[\w.]+@legis\.wisconsin\.gov\b", re.I)
PHONE_RE = re.compile(r"\(608\)\s*\d{3}-\d{4}")
ROOM_RE = re.compile(r"\bRoom\s+\d+\s+\w+")
POBOX_RE = re.compile(r"P\.?O\.?\s*Box\s+\d+", re.I)


def parse_page(html: str) -> dict:
    """Room + first (608) phone + email from a member page."""
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)
    email = EMAIL_RE.search(text)
    phone = PHONE_RE.search(text)
    room = ROOM_RE.search(text)
    pobox = POBOX_RE.search(text)
    zipm = re.search(r"Madison,\s*WI\s+537\d{2}", text)
    address = None
    if room:
        parts = [room.group(0), "State Capitol"]
        if pobox:
            parts.append(pobox.group(0))
        parts.append(zipm.group(0) if zipm else "Madison, WI")
        address = ", ".join(parts)
    return {
        "email": email.group(0) if email else None,
        "phone": phone.group(0) if phone else None,
        "address": address,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--as-of", default=datetime.now(UTC).date().isoformat())
    args = parser.parse_args(argv)
    year = legislative_year(args.as_of)
    pages_dir = DATA_DIR / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    http = session()

    out = []
    failures = []
    for path in sorted(PEOPLE_DIR.glob("*.yml")):
        member = yaml.safe_load(path.read_text(encoding="utf-8"))
        links = {
            link["url"] for link in member.get("links", [])
            if re.fullmatch(rf"https://docs\.legis\.wisconsin\.gov/{year}/legislators/"
                            r"(?:assembly|senate)/[A-Za-z0-9_-]+/?", link.get("url", ""))
        }
        if len(links) != 1:
            failures.append(f"{member['name']}: expected one {year} docs.legis member link")
            continue
        url = next(iter(links))
        cache = pages_dir / f"{hashlib.sha256(url.encode()).hexdigest()}.html"
        if args.refresh or not cache.exists():
            response = http.get(url, timeout=60)
            response.raise_for_status()
            pending = cache.with_suffix(".tmp")
            pending.write_text(response.text, encoding="utf-8")
            pending.replace(cache)
        parsed = parse_page(cache.read_text(encoding="utf-8"))

        # Check the official page's chamber; roster contacts can be stale.
        chamber_prefix = "sen." if "/senate/" in url else "rep."
        if parsed["email"] and not parsed["email"].lower().startswith(chamber_prefix):
            failures.append(
                f"{member['name']}: email {parsed['email']} does not match {url}"
            )

        email = parsed["email"] or member.get("email")
        if not email or not parsed["phone"]:
            failures.append(f"{member['name']}: missing email/phone on {url}")
        out.append({
            "person_id": member["id"],
            "email": email,
            "phone": parsed["phone"],
            "address": parsed["address"],
            "source_url": url,
        })

    if failures:
        for f in failures:
            print(f"CONTACT FAILURE: {f}", file=sys.stderr)
        return 1
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    save_json(DATA_DIR / "contacts.json", out)
    print(f"{len(out)} member contacts -> {DATA_DIR / 'contacts.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
