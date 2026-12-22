"""The OCR index's loud-not-blocking gates (#761, spec § How the gates apply).

Each warn in ``dbt/tests/ocr_*.sql`` runs here over the staging tables the real builders
stage from a raw store written as the harvest writes it, so the SQL shipped is the SQL
pinned: a fell-back chapter, a never-parsed one and a settled absence each warn, and a clean
snapshot warns nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest
from ocrfiles_store import OcrTree, Recorder, at, digest

import usa_wa_pipeline
from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import OCR_CODES, STATUTE
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import ocrfiles

TESTS = Path(usa_wa_pipeline.PROJECT_DIR) / "tests"
GATES = sorted(p.name for p in TESTS.glob("ocr_*.sql"))
_REF = re.compile(r"\{\{\s*ref\('(\w+)'\)\s*\}\}")
_TABLES = {
    "titles": (ocrfiles.title_rows, ocrfiles.TITLE_SCHEMA),
    "chapters": (ocrfiles.chapter_rows, ocrfiles.CHAPTER_SCHEMA),
    "sections": (ocrfiles.section_rows, ocrfiles.SECTION_SCHEMA),
}


def _tree() -> OcrTree:
    return OcrTree(
        STATUTE,
        "December 9, 2026",
        {
            "15": {
                "15.14": ("SEEDS", [("15.14.010", "Definitions.")]),
                "15.140": ("HEMP", [("15.140.010", "Intent.")]),
                "15.150": ("NEW", [("15.150.010", "New.")]),
                "15.160": ("GONE", [("15.160.010", "Gone.")]),
            },
        },
    )


def _count(root: Path, gate: str) -> int:
    con = duckdb.connect()
    try:
        for code in OCR_CODES:
            store = RawStore(root, code.slug)
            for table, (rows, schema) in _TABLES.items():
                typed_relation(con, rows(store, code), schema).create(f"stg_{code.key}_{table}")
        sql = (TESTS / gate).read_text()
        sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", sql)
        sql = _REF.sub(lambda m: m.group(1), sql)
        assert "{{" not in sql and "{%" not in sql
        return len(con.execute(sql).fetchall())
    finally:
        con.close()


def test_every_gate_is_a_warn() -> None:
    assert GATES
    for gate in GATES:
        assert "config(severity='warn')" in (TESTS / gate).read_text(), gate


@pytest.mark.parametrize("gate", GATES)
def test_a_clean_snapshot_warns_nothing(tmp_path, gate) -> None:
    Recorder(tmp_path, STATUTE).publish(_tree(), at(1))
    assert _count(tmp_path, gate) == 0


@pytest.mark.parametrize(
    ("gate", "expected"),
    [
        ("ocr_chapters_fell_back.sql", 1),
        ("ocr_chapters_never_parsed.sql", 1),
        ("ocr_digests_absent.sql", 1),
        ("ocr_chapters_cite_mismatch.sql", 0),
        ("ocr_sections_duplicate_cites.sql", 0),
    ],
)
def test_each_trouble_warns_its_own(tmp_path, gate, expected) -> None:
    recorder = Recorder(tmp_path, STATUTE)
    recorder.publish(_tree(), at(1), skip={"rcw-digest:15.150", "rcw-digest:15.160"})
    newer = _tree()
    newer.currency = "December 20, 2026"
    recorder.publish(newer, at(5), skip={f"rcw-digest:15.1{n}0" for n in (4, 5, 6)})
    for day in (5, 6):
        recorder.answer("rcw-digest:15.140", at(day, 9), "unreadable")
        recorder.answer("rcw-digest:15.150", at(day, 9), "unreadable")
        recorder.answer("rcw-digest:15.160", at(day, 9), "absent")
    assert _count(tmp_path, gate) == expected


def test_a_cite_listed_twice_warns(tmp_path) -> None:
    tree = _tree()
    tree.titles["15"]["15.14"] = ("SEEDS", [("15.14.010", "One."), ("15.14.010", "Again.")])
    Recorder(tmp_path, STATUTE).publish(tree, at(1))
    assert _count(tmp_path, "ocr_sections_duplicate_cites.sql") == 1


def test_a_digest_filed_under_another_chapter_warns(tmp_path) -> None:
    recorder = Recorder(tmp_path, STATUTE)
    recorder.publish(_tree(), at(1))
    run = recorder.store.open_run(run_id="misfiled")
    wire = digest("RCW", "Chapter", "15.140", "HEMP", [("15.140.010", "Intent.")])
    run.record("rcw-digest:15.14", wire, url="https://x/15.14.htm", fetched_at=at(1, 9))
    run.close()
    assert _count(tmp_path, "ocr_chapters_cite_mismatch.sql") == 1
