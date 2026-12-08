"""The results archive's House generals floor (#140): every even year 1990-2006, and no other.

The predicate is read out of ``dbt/tests/stg_sos_archive_house_coverage_floor.sql`` and run
against synthetic rows, never restated here (as ``test_stg_roster_officers_coverage_floor``).
"""

import re
from pathlib import Path

import duckdb

TEST_SQL = (
    Path(__file__).resolve().parents[1]
    / "dbt"
    / "tests"
    / "stg_sos_archive_house_coverage_floor.sql"
)

GENERALS = list(range(1990, 2007, 2))


def _violations(races: dict[int, int]) -> int:
    """``races``: election year → its number of (LD, Position) races."""
    sql = re.sub(
        r"\{\{\s*ref\('stg_sos_archive_house'\)\s*\}\}",
        "stg_sos_archive_house",
        TEST_SQL.read_text(),
    )
    assert "{{" not in sql
    con = duckdb.connect()
    try:
        con.execute(
            "create table stg_sos_archive_house"
            " (election_year integer, ld integer, position varchar)"
        )
        rows = [(year, 1 + i // 2, str(1 + i % 2)) for year, n in races.items() for i in range(n)]
        if rows:
            con.executemany("insert into stg_sos_archive_house values (?, ?, ?)", rows)
        return len(con.execute(sql).fetchall())
    finally:
        con.close()


def test_nine_full_generals_pass() -> None:
    assert _violations({year: 98 for year in GENERALS} | {1990: 97, 1996: 96}) == 0


def test_a_lost_general_fails() -> None:
    assert _violations({year: 98 for year in GENERALS if year != 1994}) == 1


def test_an_odd_year_special_fails() -> None:
    assert _violations({year: 98 for year in GENERALS} | {2005: 1}) >= 1


def test_a_general_outside_the_window_fails() -> None:
    assert _violations({year: 98 for year in GENERALS} | {1988: 98}) >= 1


def test_a_general_missing_most_races_fails() -> None:
    assert _violations({year: 98 for year in GENERALS} | {2000: 40}) == 1


def test_an_empty_store_is_vacuous() -> None:
    assert _violations({}) == 0
