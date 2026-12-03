"""Staged cells as the dbt frame hands them (#650, #675): one reading, shared."""

from __future__ import annotations

from datetime import date, datetime

import duckdb
import pandas as pd
import pytest

from usa_wa_pipeline.conformed.cells import day, text


def _frame_row() -> dict:
    """A row exactly as a model reads its staging: ``.df().to_dict("records")``."""
    con = duckdb.connect()
    con.execute("create table t (v varchar, d date, n varchar, nd date)")
    con.execute("insert into t values ('x', date '2025-01-13', null, null)")
    return con.table("t").df().to_dict("records")[0]


def test_a_frame_s_cells_read_as_the_builders_expect() -> None:
    row = _frame_row()
    assert isinstance(row["d"], pd.Timestamp)
    assert (text(row["v"]), day(row["d"])) == ("x", date(2025, 1, 13))
    assert (text(row["n"]), day(row["nd"])) == (None, None)


@pytest.mark.parametrize("absent", [None, float("nan"), pd.NaT])
def test_every_null_reads_as_absent(absent) -> None:
    assert day(absent) is None
    if absent is not pd.NaT:
        assert text(absent) is None


@pytest.mark.parametrize(
    "value",
    [
        date(2025, 1, 13),
        datetime(2025, 1, 13, 9, 30),
        pd.Timestamp("2025-01-13"),
        "2025-01-13",
        "2025-01-13T00:00:00",
    ],
)
def test_every_shape_of_a_day_reads_as_that_day(value) -> None:
    assert day(value) == date(2025, 1, 13)


def test_text_keeps_a_value_s_text() -> None:
    assert (text("Rules"), text(29195)) == ("Rules", "29195")
