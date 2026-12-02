"""Run a stale-acceptance dbt test's SQL on rows, its jinja resolved (#636 CR 6, #637).

The person stale gates share one shape: ``config(severity='warn')``, one ``ref`` to the
model the package builds, and a ``where false`` branch under
``USA_WA_PIPELINE_HERMETIC``. This resolves that shape, refusing anything left
unresolved, so each gate's test file pins its own SQL rather than a copy of the harness.
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb

_HERMETIC = re.compile(
    r"\{%\s*if env_var\('USA_WA_PIPELINE_HERMETIC'.*?%\}(.*?)\{%\s*endif\s*%\}",
    re.DOTALL,
)


def predicate(test_sql: Path, model: str, *, hermetic: bool) -> str:
    """The shipped SQL with its jinja resolved: config dropped, one hermetic branch kept."""
    sql = test_sql.read_text()
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", sql)
    sql = _HERMETIC.sub(lambda m: m.group(1) if hermetic else "", sql)
    sql = re.sub(r"\{\{\s*ref\('" + re.escape(model) + r"'\)\s*\}\}", model, sql)
    assert "{{" not in sql and "{%" not in sql, f"unresolved jinja in {test_sql.name}"
    return sql


def violations(
    test_sql: Path,
    model: str,
    schema: dict[str, str],
    rows: list[tuple],
    *,
    hermetic: bool = False,
) -> int:
    """How many rows the gate returns over a ``model`` table of ``schema`` holding ``rows``."""
    con = duckdb.connect()
    try:
        columns = ", ".join(f"{name} {type_}" for name, type_ in schema.items())
        con.execute(f"create table {model} ({columns})")
        if rows:
            marks = ", ".join("?" for _ in schema)
            con.executemany(f"insert into {model} values ({marks})", rows)
        return len(con.execute(predicate(test_sql, model, hermetic=hermetic)).fetchall())
    finally:
        con.close()
