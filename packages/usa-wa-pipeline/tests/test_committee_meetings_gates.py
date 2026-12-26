"""``committee_meetings_committee_unregistered`` (#67), run as shipped over real-shaped rows."""

from __future__ import annotations

import re
from pathlib import Path

import duckdb

import usa_wa_pipeline
from usa_wa_pipeline.conformed.meetings import COMMITTEE_MEETING_SCHEMA, MEETING_COMMITTEE_SCHEMA
from usa_wa_pipeline.frames import typed_relation

GATE = Path(usa_wa_pipeline.PROJECT_DIR) / "tests" / "committee_meetings_committee_unregistered.sql"


def _failures(agenda_ids: list[str], refs: list[tuple[str, str, str | None]]) -> list[tuple]:
    meetings = [{**dict.fromkeys(COMMITTEE_MEETING_SCHEMA), "agenda_id": a} for a in agenda_ids]
    committees = [
        {
            **dict.fromkeys(MEETING_COMMITTEE_SCHEMA),
            "agenda_id": agenda_id,
            "committee_wsl_id": wsl_id,
            "committee_entity_id": entity,
        }
        for agenda_id, wsl_id, entity in refs
    ]
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", GATE.read_text())
    sql = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", sql)
    assert "{{" not in sql
    con = duckdb.connect()
    try:
        typed_relation(con, meetings, COMMITTEE_MEETING_SCHEMA).create("committee_meetings")
        typed_relation(con, committees, MEETING_COMMITTEE_SCHEMA).create(
            "committee_meeting_committees"
        )
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_registered_committees_pass() -> None:
    assert _failures(["1", "2"], [("1", "10", "E10"), ("2", "10", "E10"), ("2", "11", "E11")]) == []


def test_an_unregistered_committee_is_named() -> None:
    [(agenda_id, wsl_id, _)] = _failures(["1"], [("1", "10", "E10"), ("1", "-9", None)])
    assert (agenda_id, wsl_id) == ("1", "-9")


def test_a_meeting_naming_no_committee_is_named() -> None:
    [(agenda_id, wsl_id, _)] = _failures(["1", "2"], [("1", "10", "E10")])
    assert (agenda_id, wsl_id) == ("2", None)


def test_it_warns_never_blocks() -> None:
    """An error would hold every dataset's publish over one committee."""
    assert "severity='warn'" in GATE.read_text()
