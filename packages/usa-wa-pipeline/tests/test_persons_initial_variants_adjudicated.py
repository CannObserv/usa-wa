"""The initial-variant gate's dbt half (#383).

`test_conformed_namesakes` owns the rule. As with the collision gate
(`test_persons_distinct_identities`), the SQL is a `select *` and every decision
sits in a python model, so what is left to prove is the seam: the test refs the
model, the model calls `initial_variant_rows` over `persons` and
`person_crosswalk`, and rows mean failure.
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb

from usa_wa_pipeline.conformed.namesakes import INITIAL_VARIANT_COLUMNS

_DBT = Path(__file__).resolve().parents[1] / "dbt"
TEST_SQL = _DBT / "tests" / "persons_initial_variants_adjudicated.sql"
MODEL_PY = _DBT / "models" / "conformed" / "person_initial_variants.py"


def _predicate() -> str:
    """The shipped test SQL with dbt's jinja resolved against a local table."""
    sql = TEST_SQL.read_text()
    sql = re.sub(r"\{\{\s*ref\('person_initial_variants'\)\s*\}\}", "person_initial_variants", sql)
    assert "{{" not in sql and "{%" not in sql, f"unresolved jinja in {TEST_SQL.name}"
    return sql


def _violations(rows: list[tuple]) -> int:
    con = duckdb.connect()
    try:
        columns = ", ".join(f"{c} varchar" for c in INITIAL_VARIANT_COLUMNS)
        con.execute(f"create table person_initial_variants ({columns})")
        # duckdb's executemany refuses an empty parameter list, and the empty
        # table is the case this gate lives in every other night.
        if rows:
            marks = ", ".join("?" for _ in INITIAL_VARIANT_COLUMNS)
            con.executemany(f"insert into person_initial_variants values ({marks})", rows)
        return len(con.execute(_predicate()).fetchall())
    finally:
        con.close()


def test_an_empty_model_passes_the_gate() -> None:
    """Every live pair adjudicated: the everyday case."""
    assert _violations([]) == 0


def test_an_unadjudicated_pair_fails_the_gate() -> None:
    """dbt's singular-test contract: rows returned are the failure."""
    row = (
        "johnson",
        "W",
        "Stanley Johnson",
        "usa_wa_legislature:9001",
        "R",
        "Stanley C. Johnson",
        "usa_wa_legislature_roster:stanleycjohnson:1977",
    )
    assert _violations([row]) == 1


def test_the_gate_reads_the_model_the_package_builds() -> None:
    """The one link a `select *` cannot make for itself."""
    assert "ref('person_initial_variants')" in TEST_SQL.read_text()
    model = MODEL_PY.read_text()
    assert "from usa_wa_pipeline.conformed.namesakes import" in model
    assert "initial_variant_rows(" in model
    assert 'dbt.ref("persons")' in model
    assert 'dbt.ref("person_crosswalk")' in model


def test_the_gate_selects_the_work_order_not_a_count() -> None:
    """A reviewer adjudicating a pair needs both ids, both names and both key sets."""
    sql = TEST_SQL.read_text()
    for column in INITIAL_VARIANT_COLUMNS:
        assert column in sql
    assert "count(" not in sql.lower()
