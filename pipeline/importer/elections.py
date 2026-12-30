"""Wisconsin legislative election-cycle rules + elections table population.

Usage: python -m importer.elections <sqlite_path> --cycle 2026

Hardcoded WI rules (tested; see plan §4):
- Assembly: all 99 districts every even year.
- Senate: 4-year terms, staggered — odd-numbered districts in midterm years
  (2026, 2030, ...), even-numbered districts in presidential years
  (2028, 2032, ...).

Populates one elections row per sitting legislator: the next election their
seat faces. on_ballot/opponents_json stay NULL until the WEC overlay
(import_wec) fills them.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path


def assembly_districts_on_ballot(cycle_year: int) -> list[int]:
    if cycle_year % 2:
        return []
    return list(range(1, 100))


def senate_districts_on_ballot(cycle_year: int) -> list[int]:
    if cycle_year % 2:
        return []
    if cycle_year % 4 == 2:  # midterm: 2026, 2030, ...
        return [d for d in range(1, 34) if d % 2 == 1]
    return [d for d in range(1, 34) if d % 2 == 0]  # presidential: 2028, ...


def next_election_year(chamber: str, district: int, from_year: int) -> int:
    """The next year this seat is on the ballot, starting at from_year."""
    year = from_year + (from_year % 2)  # next even year (or this one)
    while True:
        on_ballot = (
            assembly_districts_on_ballot(year)
            if chamber == "lower"
            else senate_districts_on_ballot(year)
        )
        if district in on_ballot:
            return year
        year += 2


def general_election_date(cycle: int) -> str:
    november = date(cycle, 11, 1)
    return (november + timedelta(days=(7 - november.weekday()) % 7 + 1)).isoformat()


def populate(db_path: Path, cycle_year: int, *, candidate_cycle: int | None = None) -> None:
    candidate_cycle = candidate_cycle or cycle_year
    if cycle_year % 2 or candidate_cycle not in (cycle_year, cycle_year - 2):
        raise ValueError("Candidate records must belong to the current or preceding election cycle")
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("DELETE FROM elections")
        conn.execute("INSERT OR REPLACE INTO meta VALUES ('elections_cycle', ?)",
                     (str(cycle_year),))
        people = conn.execute(
            "SELECT id, chamber, district FROM people"
            " WHERE chamber IN ('lower', 'upper') AND district IS NOT NULL"
            # sitting members only — the table also carries former
            # legislators ('Former Representative'/'Former Senator')
            " AND current_role IN ('Representative', 'Senator')"
        ).fetchall()
        for person_id, chamber, district in people:
            year = next_election_year(chamber, district, cycle_year)
            office = "State Assembly" if chamber == "lower" else "State Senate"
            conn.execute(
                "INSERT INTO elections (person_id, cycle_year, office, district,"
                " is_incumbent, source) VALUES (?, ?, ?, ?, 1, 'manual')",
                (person_id, year, office, district),
            )
        if candidate_cycle < cycle_year:
            election = general_election_date(candidate_cycle)
            previous = conn.execute(
                "SELECT DISTINCT person_id,chamber,district FROM person_terms"
                " WHERE start <= ? AND (end IS NULL OR end > ?)"
                " AND chamber IN ('lower','upper') AND district IS NOT NULL",
                (election, election)).fetchall()
            if not previous:
                raise ValueError("Historical candidate cycle has no verified incumbent terms")
            for person_id, chamber, district in previous:
                if next_election_year(chamber, district, candidate_cycle) != candidate_cycle:
                    continue
                office = "State Assembly" if chamber == "lower" else "State Senate"
                conn.execute(
                    "INSERT INTO elections"
                    " (person_id,cycle_year,office,district,is_incumbent,source)"
                    " VALUES (?,?,?,?,1,'manual')", (person_id, candidate_cycle, office, district))
    count = conn.execute("SELECT COUNT(*) FROM elections").fetchone()[0]
    on_cycle = conn.execute(
        "SELECT COUNT(*) FROM elections WHERE cycle_year = ?", (cycle_year,)
    ).fetchone()[0]
    conn.close()
    print(f"elections: {count} seats populated, {on_cycle} on the {cycle_year} ballot")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db_path", type=Path)
    parser.add_argument("--cycle", type=int, required=True)
    parser.add_argument("--candidate-cycle", type=int)
    ns = parser.parse_args(argv)
    populate(ns.db_path, ns.cycle, candidate_cycle=ns.candidate_cycle)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
