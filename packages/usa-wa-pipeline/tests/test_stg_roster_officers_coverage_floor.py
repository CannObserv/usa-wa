"""The *Presidents of the Senate* coverage floor (#479): one session per odd year from 1889.

The predicate is read out of ``dbt/tests/stg_roster_officers_coverage_floor.sql`` and run
against synthetic rows, never restated here (as ``test_persons_named``).
"""

import re
from pathlib import Path

import duckdb

TEST_SQL = (
    Path(__file__).resolve().parents[1] / "dbt" / "tests" / "stg_roster_officers_coverage_floor.sql"
)


def _violations(years: list[int]) -> int:
    sql = re.sub(
        r"\{\{\s*ref\('stg_roster_officers'\)\s*\}\}", "stg_roster_officers", TEST_SQL.read_text()
    )
    assert "{{" not in sql
    con = duckdb.connect()
    try:
        con.execute('create table stg_roster_officers (year bigint, "order" bigint)')
        if years:
            con.executemany("insert into stg_roster_officers values (?, 1)", [(y,) for y in years])
        return len(con.execute(sql).fetchall())
    finally:
        con.close()


def test_every_odd_year_from_1889_passes() -> None:
    assert _violations(list(range(1889, 2026, 2))) == 0


def test_a_lost_session_fails() -> None:
    assert _violations([y for y in range(1889, 2026, 2) if y != 1951]) == 1


def test_a_late_start_fails() -> None:
    assert _violations(list(range(1891, 2026, 2))) == 1


def test_an_even_year_standing_in_for_an_odd_one_fails() -> None:
    """CR 8: the count alone passes a 1910 that replaced 1909."""
    years = [1910 if y == 1909 else y for y in range(1889, 2026, 2)]
    assert _violations(years) == 1


def test_an_empty_store_is_vacuous() -> None:
    """The hermetic gate builds an empty store, as every sibling floor allows."""
    assert _violations([]) == 0
