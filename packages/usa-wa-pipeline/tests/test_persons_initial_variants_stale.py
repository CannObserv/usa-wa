"""The stale-entry gate's dbt half (#383 CR 6).

`test_conformed_namesakes` owns what makes an entry stale. This tests the seam,
and the two things the SQL itself decides: it warns rather than errors (the
#360 stale-acceptance rule, so `build_warnings` fails the nightly without
aborting publish), and it is not judged in the hermetic build, where every
entry would read stale.
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb

from usa_wa_pipeline.conformed.namesakes import STALE_ENTRY_COLUMNS

_DBT = Path(__file__).resolve().parents[1] / "dbt"
TEST_SQL = _DBT / "tests" / "persons_initial_variants_stale.sql"
MODEL_PY = _DBT / "models" / "conformed" / "person_initial_variant_stale_entries.py"
_HERMETIC = re.compile(
    r"\{%\s*if env_var\('USA_WA_PIPELINE_HERMETIC'.*?%\}(.*?)"
    r"\{%\s*else\s*%\}(.*?)\{%\s*endif\s*%\}",
    re.DOTALL,
)


def _predicate(hermetic: bool) -> str:
    """The shipped SQL with its jinja resolved: config dropped, one hermetic branch kept."""
    sql = TEST_SQL.read_text()
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", sql)
    sql = _HERMETIC.sub(lambda m: m.group(1) if hermetic else m.group(2), sql)
    sql = re.sub(
        r"\{\{\s*ref\('person_initial_variant_stale_entries'\)\s*\}\}",
        "person_initial_variant_stale_entries",
        sql,
    )
    assert "{{" not in sql and "{%" not in sql, f"unresolved jinja in {TEST_SQL.name}"
    return sql


def _violations(rows: list[tuple], *, hermetic: bool = False) -> int:
    con = duckdb.connect()
    try:
        columns = ", ".join(f"{c} varchar" for c in STALE_ENTRY_COLUMNS)
        con.execute(f"create table person_initial_variant_stale_entries ({columns})")
        if rows:
            marks = ", ".join("?" for _ in STALE_ENTRY_COLUMNS)
            con.executemany(
                f"insert into person_initial_variant_stale_entries values ({marks})", rows
            )
        return len(con.execute(_predicate(hermetic)).fetchall())
    finally:
        con.close()


_ROW = ("usa_wa_legislature:402", "usa_wa_legislature_roster:aasmith:1915", "evidence here")


def test_no_stale_entry_passes() -> None:
    assert _violations([]) == 0


def test_a_stale_entry_is_reported() -> None:
    assert _violations([_ROW]) == 1


def test_the_hermetic_build_judges_nothing() -> None:
    """Conformed models build empty there, so every entry would read stale every run."""
    assert _violations([_ROW], hermetic=True) == 0


def test_a_stale_entry_warns_and_does_not_abort_publish() -> None:
    """The #360 rule: housekeeping, so warn; `build_warnings` still fails the nightly."""
    assert "config(severity='warn')" in TEST_SQL.read_text()


def test_the_gate_reads_the_model_the_package_builds() -> None:
    assert "ref('person_initial_variant_stale_entries')" in TEST_SQL.read_text()
    model = MODEL_PY.read_text()
    assert "from usa_wa_pipeline.conformed.namesakes import" in model
    assert "stale_initial_variant_entries(" in model
    assert 'dbt.ref("persons")' in model
    assert 'dbt.ref("person_crosswalk")' in model
