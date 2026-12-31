"""Ordered stages reuse the existing policy-checked collectors and importers."""

import os
from datetime import date
from pathlib import Path

from scraper.fetch_wec import CYCLES

# Bundle one directory at a time: jobs only download the inputs they use.
STATIC = ("sessions", "lobbying", "wiseye", "rosters", "districts", "ftm", "legacy")
DYNAMIC = ("wi", "people", "cfis", "subjects", "contacts", "federal", "local",
           "wec", "wec-results", "lrb_cache", "companions_cache", "scraper_cache")
SOURCES = STATIC + DYNAMIC
STAGES = ("legislature", "finance", "finance-receipts", "finance-audit", "finance-committees",
          "community", "federal", "import", "enrich")
READS = {
    "legislature": ("wi", "people", "scraper_cache"),
    # Committee matching rebuilds legislative history, including roster/term supplements.
    "finance": ("wi", "people", "sessions", "rosters", "legacy", "cfis"),
    "finance-receipts": ("cfis",),
    "finance-audit": ("cfis",),
    "finance-committees": ("cfis",),
    "community": ("people", "subjects", "contacts", "local"),
    "federal": ("federal",),
    "import": tuple(s for s in SOURCES
                    if s not in ("lrb_cache", "companions_cache", "scraper_cache")),
    "enrich": ("database", "wi", "sessions", "wec", "lrb_cache", "companions_cache"),
}
WRITES = {
    "legislature": ("wi", "people", "scraper_cache"),
    "finance": ("cfis",),
    "finance-receipts": ("cfis",),
    "finance-audit": ("cfis",),
    "finance-committees": ("cfis",),
    "community": ("subjects", "contacts", "local"),
    "federal": ("federal",),
    "import": ("wec", "wec-results", "database"),
    "enrich": ("lrb_cache", "companions_cache", "database"),
}


def candidate_cycle(as_of: str) -> str:
    year = date.fromisoformat(as_of).year
    upcoming = year + year % 2
    # An off-year has no new partisan ballot files; retain their actual prior cycle.
    return str(year - 1 if year % 2 and upcoming not in CYCLES else upcoming)


def validate_cycle(cycle: str, as_of: str) -> str:
    expected = candidate_cycle(as_of)
    if cycle != expected or int(cycle) not in CYCLES:
        raise ValueError("Election cycle is stale or unreviewed; review WEC source pins first")
    return cycle


def configured_cycle(as_of: str) -> str:
    return validate_cycle(os.environ.get("CYCLE") or candidate_cycle(as_of), as_of)


def historical_councils(context: dict) -> bool:
    from importer.historical_local import SOURCE_SHA256

    if "historical_database" not in context:
        return False
    source = context["historical_database"]
    if (not isinstance(source, dict) or source.get("sha256") != SOURCE_SHA256
            or type(source.get("bytes")) is not int or source["bytes"] <= 0):
        raise ValueError("Unreviewed historical council source descriptor")
    return True


def commands(stage: str, root: Path, cycle: str, context: dict) -> list[list[str]]:
    if context.get("offline_build") and stage not in ("import", "enrich"):
        raise ValueError("Offline replay cannot execute source collection")
    if stage == "finance-month":
        month = context["month"]
        return [["scraper.fetch_cf_committees", "--since", month, "--until", month]]
    db = "../data/wi.sqlite"
    year = date.fromisoformat(context["finance_as_of"]).year
    upcoming = str(year + year % 2)
    sessions = sorted(str(p.relative_to(root)) for p in (root / "_data/sessions").iterdir()
                      if p.is_dir()) if stage in ("finance", "import") else []
    if stage in ("finance", "import") and not sessions:
        raise ValueError("Historical sessions missing; restore a complete source seed")
    rebuild = ["importer.import_openstates", "_data/wi", *sessions, db]
    stages = {
        "legislature": [["scraper.scrape", "bills", "--as-of", context["finance_as_of"]],
                        ["scraper.scrape", "events", "--as-of", context["finance_as_of"]],
                        ["scraper.fetch_people", "--retired"], ["scraper.fetch_committees"]],
        "finance": [rebuild, ["scraper.fetch_cfis", "map", db]],
        "finance-receipts": [["scraper.fetch_cfis", "transactions",
                              "--as-of", context["finance_as_of"]]],
        "finance-audit": [["scraper.fetch_cfis", "audit", "--sample", "3",
                           "--as-of", context["finance_as_of"]]],
        "finance-committees": [["nightly.finance"]],
        # Check council access before the long subject crawl. Bind retained
        # profiles to archived members before refreshing office records.
        "community": [["scraper.fetch_local_profiles"], ["scraper.fetch_local_votes"],
                      ["scraper.fetch_subjects", "--as-of", context["finance_as_of"]],
                      ["scraper.fetch_executive_orders"],
                      ["scraper.fetch_contacts", "--refresh", "--as-of", context["finance_as_of"]]],
        "federal": [["scraper.fetch_federal_votes", "--as-of", context["finance_as_of"]],
                    ["scraper.fetch_federal_finance", "--as-of", context["finance_as_of"]],
                    ["scraper.fetch_court_dockets"]],
        "import": [rebuild,
                   # pinned per cycle; fetched once, then carried in the wec bundle
                   ["scraper.fetch_wec", "--cycle", cycle],
                   ["importer.wec_pdf", "_data/wec/ballot-access.pdf",
                    f"_data/wec/candidates-{cycle}.csv"],
                   ["importer.elections", db, "--cycle", upcoming],
                   ["importer.import_wec", f"_data/wec/candidates-{cycle}.csv",
                    db, "--cycle", cycle, "--primary", f"_data/wec/primary-{cycle}.xlsx"],
                   ["scraper.fetch_wec_results"],
                   ["importer.import_wec_results", "_data/wec-results", db],
                   ["importer.import_cfis", "_data/cfis", db],
                   ["importer.import_cf_committees", "_data/cfis", db],
                   ["importer.import_lobbying", "_data/lobbying", db],
                   ["importer.import_subjects", "_data/subjects", db],
                   # archived inside the subjects bundle (scraper.fetch_executive_orders)
                   ["importer.import_executive_orders", "_data/subjects/executive_orders", db],
                   ["importer.import_wiseye", "_data/wiseye/videos.json", db],
                   ["importer.import_contacts", "_data/contacts/contacts.json", db],
                   ["importer.import_federal", "_data/federal", db],
                   ["importer.federal_finance", "_data/federal", db],
                   ["importer.court_challenges", "_data/federal/court-dockets.json", db],
                   ["importer.import_local", "_data/local", db],
                   # pinned ACS release, committed; fetches only when the pin moves
                   ["scraper.fetch_census"],
                   ["importer.import_census", db]],
        "enrich": [["importer.enrich_lrb", db], ["importer.enrich_companions", db],
                   # enrolled resolution pages share the LRB page cache
                   ["importer.import_amendments", db, "--cycle", cycle],
                   ["importer.checks", db]],
    }
    selected = stages[stage]
    if stage == "community" and historical_councils(context):
        selected[:2] = [["importer.historical_local", "_data/local"],
                        ["scraper.fetch_local_votes", "--tenant", "greenbaywi"]]
    if stage == "import" and int(cycle) < year:
        selected = [cmd for cmd in selected if cmd[0] != "scraper.fetch_wec"]
        next(cmd for cmd in selected if cmd[0] == "importer.elections").extend(
            ["--candidate-cycle", cycle])
    if context.get("offline_build"):
        # WEC files already belong to the verified adopted source bundle; the ACS
        # release is committed.
        selected = [cmd for cmd in selected if cmd[0] not in
                    ("scraper.fetch_wec", "scraper.fetch_wec_results", "scraper.fetch_census")]
    return selected
