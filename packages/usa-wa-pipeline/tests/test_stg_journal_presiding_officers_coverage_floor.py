"""The presiding-President coverage floor (#695): the 2025 Senate day one reads a President.

The predicate is read out of ``dbt/tests/stg_journal_presiding_officers_coverage_floor.sql``
and run against synthetic rows, never restated here (as ``test_persons_named``).
"""

import re
from pathlib import Path

import duckdb

TEST_SQL = (
    Path(__file__).resolve().parents[1]
    / "dbt"
    / "tests"
    / "stg_journal_presiding_officers_coverage_floor.sql"
)


def _violations(rows: list[tuple[str | None, str | None]]) -> int:
    """``rows``: ``(biennium, refusal)`` per staged Journal."""
    sql = re.sub(
        r"\{\{\s*ref\('stg_journal_presiding_officers'\)\s*\}\}",
        "stg_journal_presiding_officers",
        TEST_SQL.read_text(),
    )
    assert "{{" not in sql
    con = duckdb.connect()
    try:
        con.execute(
            "create table stg_journal_presiding_officers (biennium varchar, refusal varchar)"
        )
        if rows:
            con.executemany("insert into stg_journal_presiding_officers values (?, ?)", rows)
        return len(con.execute(sql).fetchall())
    finally:
        con.close()


def test_the_2025_reading_passes() -> None:
    assert _violations([("2025-26", None), ("2027-28", None)]) == 0


def test_a_later_refusal_beside_the_2025_reading_passes() -> None:
    """A Pro Tem opening 2029 is a refused row, not a broken reader."""
    assert _violations([("2025-26", None), ("2029-30", "no_opening")]) == 0


def test_a_lost_2025_reading_fails() -> None:
    assert _violations([("2025-26", "unsigned"), ("2027-28", None)]) == 1


def test_no_reading_at_all_fails() -> None:
    assert _violations([("2025-26", "no_opening")]) == 1


def test_an_empty_store_is_vacuous() -> None:
    assert _violations([]) == 0
