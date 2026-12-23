"""``legislative_document_versions_in_sequence`` (#748), run as shipped over real-shaped rows."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import duckdb
import pytest

import usa_wa_pipeline
from usa_wa_pipeline.conformed.documents import DOCUMENT_VERSION_SCHEMA
from usa_wa_pipeline.frames import typed_relation

GATE = Path(usa_wa_pipeline.PROJECT_DIR) / "tests" / "legislative_document_versions_in_sequence.sql"
D1, D2, D3 = (datetime(2027, 1, day) for day in (1, 2, 3))


def _failures(*spans: tuple[str, datetime, datetime | None]) -> int:
    rows = [
        {
            **dict.fromkeys(DOCUMENT_VERSION_SCHEMA),
            "biennium": "2027-28",
            "document_class": "Bills",
            "document_name": name,
            "captured_at": start,
            "superseded_at": end,
        }
        for name, start, end in spans
    ]
    sql = re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", GATE.read_text())
    assert "{{" not in sql
    con = duckdb.connect()
    try:
        typed_relation(con, rows, DOCUMENT_VERSION_SCHEMA).create("legislative_document_versions")
        return len(con.execute(sql).fetchall())
    finally:
        con.close()


@pytest.mark.parametrize(
    "spans",
    [
        [("1", D1, D2), ("1", D2, None)],
        [("1", D1, None), ("2", D2, None)],
        [("1", D1, D2)],  # the newer version isn't confirmed yet
        [("1", D1, D2), ("1", D3, None)],  # nor is the one between
    ],
)
def test_versions_that_follow_one_another_pass(spans) -> None:
    assert _failures(*spans) == 0


@pytest.mark.parametrize(
    "spans",
    [
        [("1", D1, None), ("1", D2, None)],  # two open at once
        [("1", D1, D3), ("1", D2, None)],  # overlapping
        [("1", D2, D2)],  # ends when it starts
    ],
)
def test_versions_that_do_not_fail_the_build(spans) -> None:
    assert _failures(*spans) == 1
