"""The committee-meeting gates (#67), run as shipped over real-shaped rows."""

from __future__ import annotations

import re
from datetime import datetime

import duckdb
import yaml

from usa_wa_pipeline import PROJECT_DIR
from usa_wa_pipeline.conformed.meetings import COMMITTEE_MEETING_SCHEMA, MEETING_COMMITTEE_SCHEMA
from usa_wa_pipeline.frames import typed_relation

TESTS = PROJECT_DIR / "tests"
GATE = TESTS / "committee_meetings_committee_unregistered.sql"
MASS_WITHDRAWAL = TESTS / "committee_meetings_mass_withdrawal.sql"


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


def _withdrawals(*nights: tuple[datetime | None, int]) -> int:
    """How many rows the mass-withdrawal gate returns over ``(withdrawn_seen_at, how many)``."""
    rows = [
        {
            **dict.fromkeys(COMMITTEE_MEETING_SCHEMA),
            "withdrawn_seen_at": seen,
            "withdrawn": bool(seen),
        }
        for seen, count in nights
        for _ in range(count)
    ]
    sql = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", MASS_WITHDRAWAL.read_text())
    assert "{{" not in sql, "an error, so no severity config"
    con = duckdb.connect()
    try:
        typed_relation(con, rows, COMMITTEE_MEETING_SCHEMA).create("committee_meetings")
        return len(con.execute(sql).fetchall())
    finally:
        con.close()


def test_one_fetch_withdrawing_a_window_stops_the_publish() -> None:
    """A truncated answer reads as withdrawals, and the row count no longer falls."""
    assert _withdrawals((None, 3000), (datetime(2027, 2, 1, 8), 26)) == 1


def test_withdrawals_over_many_nights_pass() -> None:
    nights = [(datetime(2027, 2, day, 8), 25) for day in (1, 2, 3)]
    assert _withdrawals((None, 3000), *nights) == 0


def test_a_new_committee_type_warns_only_where_wsl_keeps_a_closed_list() -> None:
    """#797: before 2017-18 the type is free text (about 130 values), so an unscoped test
    would warn every night and hide a value that is news."""
    schema = yaml.safe_load((PROJECT_DIR / "models" / "staging" / "schema.yml").read_text())
    [model] = [m for m in schema["models"] if m["name"] == "stg_wsl_committee_meetings"]
    [column] = [c for c in model["columns"] if c["name"] == "committee_type"]
    [accepted] = [t["accepted_values"] for t in column["data_tests"]]
    assert accepted["config"] == {"severity": "warn", "where": "biennium >= '2017-18'"}
