"""Shared HTTP plumbing for fetchers and the patched upstream subprocess.

One place for the identifying User-Agent, transient-failure retries, the
on-disk page cache the enrichment steps share, and the GitHub-contents-
directory download pattern used by the roster fetchers.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import requests
from requests.adapters import HTTPAdapter

from scraper.source_access import ACCESS, USER_AGENT, SourceAccessError, github_api_headers


def save_json(path: Path, value) -> None:
    pending = path.with_suffix(".json.tmp")
    pending.write_text(json.dumps(value, indent=0), encoding="utf-8")
    pending.replace(path)


class PolicyAdapter(HTTPAdapter):
    """Guard every network hop, including redirects and transient retries."""

    def send(self, request, **kwargs):
        if not kwargs.get("verify", True):
            raise SourceAccessError("TLS verification cannot be disabled for collection")
        request.headers["User-Agent"] = USER_AGENT
        for attempt in range(4):
            host, _ = ACCESS.before_request(request.url, request.method)
            try:
                response = super().send(request, **kwargs)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 3 or request.method != "GET":
                    raise
            else:
                try:
                    ACCESS.after_response(host, response)
                except SourceAccessError:
                    response.close()
                    raise
                if (
                    response.status_code not in (502, 503, 504)
                    or attempt == 3
                    or request.method != "GET"
                ):
                    return response
                response.close()
            time.sleep(1.5 * 2**attempt)
        raise AssertionError("unreachable retry state")


def configure_session(http: requests.Session) -> requests.Session:
    """Also used by our runtime patch inside the upstream subprocess."""
    http.headers["User-Agent"] = USER_AGENT
    http.verify = True
    # Retries live above the adapter so every attempt respects source pacing.
    http.mount("https://", PolicyAdapter(max_retries=0))
    http.mount("http://", PolicyAdapter(max_retries=0))
    # scrapelib otherwise supplies its own FTP transport outside this gate.
    http.mount("ftp://", PolicyAdapter(max_retries=0))
    return http


def session() -> requests.Session:
    return configure_session(requests.Session())


def cached_page(http: requests.Session, url: str, cache_dir: Path) -> tuple[str, bool]:
    """A page through an on-disk cache keyed by URL, not by record: a
    bill's text URL can change (an enrolled version replacing the proposal
    text) and must refetch. Returns (html, was_cached) so callers throttle
    only the fetches that actually went out."""
    cache_file = cache_dir / f"{hashlib.sha256(url.encode()).hexdigest()[:16]}.html"
    if cache_file.exists():
        return cache_file.read_text(encoding="utf-8", errors="replace"), True
    response = http.get(url, timeout=60)
    response.raise_for_status()
    cache_dir.mkdir(parents=True, exist_ok=True)
    # write-then-rename: a run killed mid-write must not leave a truncated
    # page that every later run would trust
    pending = cache_file.with_suffix(".html.tmp")
    pending.write_text(response.text, encoding="utf-8")
    pending.replace(cache_file)
    return response.text, False


def replace_directory(prepared: Path, dest: Path) -> None:
    """Install a validated directory; retain the previous one until rename succeeds."""
    # A failed restoration must survive the caller's temporary-directory cleanup.
    previous = dest.with_name(dest.name + ".previous")
    if previous.exists():
        raise FileExistsError(previous)
    try:
        if dest.exists():
            dest.rename(previous)
        prepared.rename(dest)
    except BaseException:
        if previous.exists() and not dest.exists():
            previous.rename(dest)
        raise
    if previous.exists():
        shutil.rmtree(previous)


def fetch_github_dir(repo_path: str, dest: Path, *, minimum: int = 1) -> int:
    """Download every .yml file in a GitHub contents directory."""
    http = session()
    listing_url = f"{repo_path}?per_page=1000"
    listing = http.get(listing_url, timeout=30, headers=github_api_headers(listing_url))
    listing.raise_for_status()
    entries = [e for e in listing.json() if e["name"].endswith(".yml")]
    if len(entries) < minimum or len({e["name"] for e in entries}) != len(entries):
        raise RuntimeError(f"Incomplete or duplicate YAML listing at {repo_path};"
                           f" expected at least {minimum} files")
    for entry in entries:
        # the name is remote JSON used as a filename: never let it escape dest
        name = entry["name"]
        if "/" in name or "\\" in name or ".." in name:
            raise RuntimeError(f"unsafe filename from GitHub listing: {name!r}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as work:
        prepared = Path(work) / "download"
        prepared.mkdir()
        for entry in entries:
            response = http.get(entry["download_url"], timeout=30)
            response.raise_for_status()
            (prepared / entry["name"]).write_bytes(response.content)
            time.sleep(0.1)
        replace_directory(prepared, dest)
    return len(entries)
