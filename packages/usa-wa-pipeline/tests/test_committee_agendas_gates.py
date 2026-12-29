"""The agenda warnings (#67), run as shipped: a query that names nothing looks like a clean one."""

from __future__ import annotations

import re
from typing import Any

import duckdb
import pytest

from usa_wa_pipeline import PROJECT_DIR
from usa_wa_pipeline.conformed.agendas import AGENDA_ITEM_SCHEMA
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging.agendas import AGENDA_SCHEMA
from usa_wa_pipeline.staging.meetings import COMMITTEE_MEETING_SCHEMA

SCHEMAS = {
    "committee_meeting_items": AGENDA_ITEM_SCHEMA,
    "stg_wsl_meeting_agendas": AGENDA_SCHEMA,
    "stg_wsl_committee_meetings": COMMITTEE_MEETING_SCHEMA,
}
GATES = (
    "committee_meeting_items_bill_unmatched",
    "stg_wsl_meeting_agendas_meeting_unknown",
    "stg_wsl_meeting_agendas_unreadable",
)


def _sql(gate: str) -> str:
    return (PROJECT_DIR / "tests" / f"{gate}.sql").read_text()


def _failures(gate: str, **tables: list[dict[str, Any]]) -> list[tuple]:
    """What ``gate`` returns over ``tables``, each row's unnamed columns null."""
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", _sql(gate))
    sql = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", sql)
    assert "{{" not in sql
    con = duckdb.connect()
    try:
        for name, rows in tables.items():
            schema = SCHEMAS[name]
            full = [{**dict.fromkeys(schema), **row} for row in rows]
            typed_relation(con, full, schema).create(name)
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_only_an_item_naming_a_bill_we_lack_is_unmatched() -> None:
    items = [
        {"agenda_id": "1", "position": 1, "bill_id": "HB 1", "bill_key": "bill:2025-26:1"},
        {"agenda_id": "1", "position": 2},
        {"agenda_id": "1", "position": 3, "bill_id": "HB 9"},
    ]
    [row] = _failures("committee_meeting_items_bill_unmatched", committee_meeting_items=items)
    assert (row[2], row[4]) == (3, "HB 9")


def test_only_an_agenda_without_its_meeting_is_unknown() -> None:
    [(agenda_id, count)] = _failures(
        "stg_wsl_meeting_agendas_meeting_unknown",
        stg_wsl_meeting_agendas=[
            {"agenda_id": "1", "item_count": 2},
            {"agenda_id": "2", "item_count": 5},
        ],
        stg_wsl_committee_meetings=[{"agenda_id": "1"}],
    )
    assert (agenda_id, count) == ("2", 5)


def test_an_unreadable_answer_is_named_whether_or_not_an_earlier_one_stands() -> None:
    agendas = [
        {"agenda_id": "1", "item_count": 0, "unreadable": False},
        {"agenda_id": "2", "item_count": 3, "unreadable": True},
        {"agenda_id": "3", "item_count": None, "unreadable": True},
    ]
    rows = _failures("stg_wsl_meeting_agendas_unreadable", stg_wsl_meeting_agendas=agendas)
    assert sorted(row[:2] for row in rows) == [("2", 3), ("3", None)]


@pytest.mark.parametrize("gate", GATES)
def test_each_warns_never_blocks(gate: str) -> None:
    """An error would hold every dataset's publish over one agenda."""
    assert "severity='warn'" in _sql(gate)
