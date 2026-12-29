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
from ocrfiles_store import ORIGIN, OcrTree, Recorder, _dir_line, _listing, at, digest

import usa_wa_pipeline
from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, OCR_CODES, STATUTE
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
        ("ocr_chapters_unread_rows.sql", 0),
        ("ocr_sections_duplicate_cites.sql", 0),
        ("ocr_titles_undecided.sql", 0),
        ("ocr_titles_unlisted_chapters.sql", 0),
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


def test_a_404_an_older_page_stands_in_for_warns_as_fallen_back(tmp_path) -> None:
    """#761 PR D: once, not as absent too."""
    recorder = Recorder(tmp_path, STATUTE)
    recorder.publish(_tree(), at(1))
    newer = _tree()
    newer.currency = "December 20, 2026"
    recorder.publish(newer, at(5), skip={"rcw-digest:15.160"})
    for day in (5, 6):
        recorder.answer("rcw-digest:15.160", at(day, 9), "absent")
    counts = {gate: _count(tmp_path, gate) for gate in GATES}
    assert counts == {gate: int(gate == "ocr_chapters_fell_back.sql") for gate in GATES}


def test_a_chapter_its_title_lists_and_its_listing_does_not_warns(tmp_path) -> None:
    """Only the title's digest says what the listing left out."""
    tree = _tree()
    tree.unlisted = {"15.160"}
    Recorder(tmp_path, STATUTE).publish(tree, at(1))
    counts = {gate: _count(tmp_path, gate) for gate in GATES}
    assert counts == {gate: int(gate == "ocr_titles_unlisted_chapters.sql") for gate in GATES}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"</html>", b""),  # cut short
        (b"<td>15.140</td>", b"<td>15:140</td>"),  # a row that did not read
    ],
)
def test_a_title_digest_that_cannot_say_what_its_title_holds_warns(tmp_path, old, new) -> None:
    """A chapter it lists as current no longer keeps an older page, and its silence means nothing:
    without this, only a chapter already lost would show it (#761)."""
    tree = _tree()
    recorder = Recorder(tmp_path, STATUTE)
    recorder.publish(tree, at(1), skip={"rcw-title-digest:15"})
    run = recorder.store.open_run(run_id="title")
    wire = tree.title_digest_wire("15").replace(old, new)
    run.record("rcw-title-digest:15", wire, url="https://x/15.htm", fetched_at=at(1, 9))
    run.close()
    counts = {gate: _count(tmp_path, gate) for gate in GATES}
    assert counts == {gate: int(gate == "ocr_titles_undecided.sql") for gate in GATES}


def test_a_title_listing_that_names_no_digest_warns_while_it_names_chapters(tmp_path) -> None:
    """No page says which of them left the code, so a leftover directory's old page publishes as
    current law. A title with nothing in it has none to doubt, and stays quiet."""
    tree = _tree()
    tree.titles["98"] = {}
    recorder = Recorder(tmp_path, STATUTE)
    recorder.publish(tree, at(1))
    name = "RCW  15   TITLE"
    own = _dir_line(f"{tree.title_dir('15')}{name}/", name).encode()
    assert own in tree.title_wire("15")
    bare = _listing(tree.title_dir("98"), [])
    for hour in (9, 10):
        run = recorder.store.open_run(run_id=f"bare-{hour}")
        wires = {"15": tree.title_wire("15").replace(own, b""), "98": bare}
        for title, wire in wires.items():
            run.record(f"rcw-title:{title}", wire, url=ORIGIN, fetched_at=at(1, hour))
        run.close()
    [fifteen, empty] = ocrfiles.title_rows(recorder.store, STATUTE)
    assert (fifteen["digest_status"], empty["digest_status"]) == (None, None)
    counts = {gate: _count(tmp_path, gate) for gate in GATES}
    assert counts == {gate: int(gate == "ocr_titles_undecided.sql") for gate in GATES}


def test_a_cite_listed_twice_warns(tmp_path) -> None:
    tree = _tree()
    tree.titles["15"]["15.14"] = ("SEEDS", [("15.14.010", "One."), ("15.14.010", "Again.")])
    Recorder(tmp_path, STATUTE).publish(tree, at(1))
    assert _count(tmp_path, "ocr_sections_duplicate_cites.sql") == 1


#: What the RCW's digests hold (2026-12-22): a section a session amended twice prints once per
#: act, and once more unmarked where a version stands from before.
_VERSIONS = {
    "18.79.070": [
        "Board established (as amended by 2025 c 58).",
        "Board of nursing established (as amended by 2025 c 5).",
    ],
    "35.92.385": [
        "Connection charge waivers.",
        "Connection charge waivers (as amended by 2026 c 127).",
    ],
    "41.31A.020": [
        "Extraordinary investment gain (as amended by 2007 c 491).",
        "Extraordinary investment gain (as amended by 2007 c 492).",
        "Extraordinary investment gain.",
    ],
    # Forms session laws take that none of the held repeats shows.
    "43.155.050": [
        "Public works assistance account (as amended by 2011 1st sp.s. c 48).",
        "Public works assistance account (as amended by 2017 c 3 (Initiative Measure No. 5))",
    ],
    # The page's own markup lists one act's version twice (2026-12-23).
    "82.04.050": [
        '"Sale at retail" (as amended by 2026 c 238).',
        '"Sale at retail" (as amended by 2026 c 250).',
        '"Sale at retail" (as amended by 2026 c 238).',
    ],
}


def _with_cite(cite: str, captions: list[str]) -> OcrTree:
    chapter = cite.rsplit(".", 1)[0]
    title = chapter.split(".")[0]
    rows = [(cite, caption) for caption in captions]
    return OcrTree(STATUTE, "December 9, 2026", {title: {chapter: ("C", rows)}})


@pytest.mark.parametrize("cite", _VERSIONS)
def test_versions_of_a_section_amended_twice_warn_nothing(tmp_path, cite) -> None:
    Recorder(tmp_path, STATUTE).publish(_with_cite(cite, _VERSIONS[cite]), at(1))
    assert _count(tmp_path, "ocr_sections_duplicate_cites.sql") == 0


@pytest.mark.parametrize(
    "captions",
    [
        ["One.", "Again.", "One (as amended by 2025 c 5)."],
        ["One (as amended by 2025 c 5) and more.", "One."],  # the mark ends the caption
        ["One (as amended by the board).", "One."],
        ["One.", "One."],  # one version, twice
        ["One (as amended by 2025 c 5).", "One (as amended by 2025 c 5)."],
        ["One.", "One.", "One (as amended by 2025 c 5)."],
        [  # a page read twice repeats every version, marked or not
            "One (as amended by 2025 c 5).",
            "One (as amended by 2025 c 58).",
            "One (as amended by 2025 c 5).",
            "One (as amended by 2025 c 58).",
        ],
    ],
)
def test_two_unmarked_versions_or_every_one_twice_warns(tmp_path, captions) -> None:
    Recorder(tmp_path, STATUTE).publish(_with_cite("18.79.070", captions), at(1))
    assert _count(tmp_path, "ocr_sections_duplicate_cites.sql") == 1


def test_a_leftover_chapter_warns_nothing(tmp_path) -> None:
    """Else one directory left behind fails every nightly (#761 PR C)."""
    tree = _tree()
    tree.unnamed = {"15.160"}
    recorder = Recorder(tmp_path, STATUTE)
    recorder.publish(tree, at(1), skip={"rcw-digest:15.160"})
    for day in (1, 2):
        recorder.answer("rcw-digest:15.160", at(day, 9), "absent")
    assert {gate: _count(tmp_path, gate) for gate in GATES} == dict.fromkeys(GATES, 0)


def test_a_repealed_chapter_answered_404_twice_warns_nothing(tmp_path) -> None:
    """The WAC's 133 (2026-12-24): in a title that keeps a chapter, and in one that keeps none."""
    titles = {
        "317": {"317-05": ("DEFINITIONS", []), "317-50": ("OLD", [])},
        "98": {"98-08": ("OLD", [])},
    }
    gone = ("317-50", "98-08")
    tree = OcrTree(CODE, "December 2, 2026", titles, issue="27-01", unnamed=set(gone))
    tree.formerly = {"317": ["317-50"], "98": ["98-08"]}
    recorder = Recorder(tmp_path, CODE)
    recorder.publish(tree, at(3), skip={f"wac-digest:{c}" for c in gone})
    for day in (3, 4):
        for chapter in gone:
            recorder.answer(f"wac-digest:{chapter}", at(day, 9), "absent")
    assert {gate: _count(tmp_path, gate) for gate in GATES} == dict.fromkeys(GATES, 0)
    rows = ocrfiles.chapter_rows(RawStore(tmp_path, CODE.slug), CODE)
    assert len([r for r in rows if r["status"] == "leftover"]) == 2


def test_a_digest_filed_under_another_chapter_warns(tmp_path) -> None:
    recorder = Recorder(tmp_path, STATUTE)
    recorder.publish(_tree(), at(1))
    run = recorder.store.open_run(run_id="misfiled")
    wire = digest("RCW", "Chapter", "15.140", "HEMP", [("15.140.010", "Intent.")])
    run.record("rcw-digest:15.14", wire, url="https://x/15.14.htm", fetched_at=at(1, 9))
    run.close()
    assert _count(tmp_path, "ocr_chapters_cite_mismatch.sql") == 1


def _article(rows: list[tuple[str, str]]) -> OcrTree:
    """Title 62A's first chapter: its digest's heading names no chapter (#761)."""
    tree = OcrTree(STATUTE, "December 9, 2026", {"62A": {"62A.1": ("GENERAL PROVISIONS", rows)}})
    tree.headings = {"62A.1": "Article 1"}
    return tree


def test_an_article_of_its_own_sections_warns_nothing(tmp_path) -> None:
    tree = _article([("62A.1-101", "Short titles."), ("62A.1-102", "Scope.")])
    Recorder(tmp_path, STATUTE).publish(tree, at(1))
    assert {gate: _count(tmp_path, gate) for gate in GATES} == dict.fromkeys(GATES, 0)


def test_another_articles_sections_warn_though_the_heading_names_no_chapter(tmp_path) -> None:
    """One row per chapter, whatever it lists; 62A.10 is not 62A.1."""
    tree = _article([("62A.10-101", "Effective date."), ("62A.10-102", "Repealer.")])
    Recorder(tmp_path, STATUTE).publish(tree, at(1))
    assert _count(tmp_path, "ocr_chapters_cite_mismatch.sql") == 1


def test_another_chapters_dispositions_warn_nothing_though_the_heading_names_no_chapter(
    tmp_path,
) -> None:
    """The block is the title's ("formerly codified in this title"), so it may name another
    chapter's sections: not current law, never a warn that would stand every night (#761)."""
    rows = [("314-55-005", "Purpose.")]
    tree = OcrTree(CODE, "December 9, 2026", {"314": {"314-55": ("CANNABIS", rows)}})
    tree.headings = {"314-55": "See chapter 314-56 WAC"}
    tree.dispositions = {"314-55": [("314-12-010", "Repealed by WSR 18-22-055.")]}
    Recorder(tmp_path, CODE).publish(tree, at(1))
    assert {gate: _count(tmp_path, gate) for gate in GATES} == dict.fromkeys(GATES, 0)


@pytest.mark.parametrize(
    ("code", "title", "chapter", "cites"),
    [
        (STATUTE, "15", "15.14", ["15.14.010", "15.14.0x0", "Subject"]),
        (CODE, "314", "314-55", ["314-55-010", "314-55-0x0", "Subject"]),
    ],
)
def test_a_row_that_fits_no_shape_warns(tmp_path, code, title, chapter, cites) -> None:
    """656 sections went unread and nothing said so (#761)."""
    rows = [(cite, "A caption.") for cite in cites]
    tree = OcrTree(code, "December 9, 2026", {title: {chapter: ("C", rows)}})
    Recorder(tmp_path, code).publish(tree, at(1))
    assert _count(tmp_path, "ocr_chapters_unread_rows.sql") == 1


def test_a_note_in_the_list_is_counted_and_warns_nothing(tmp_path) -> None:
    """Nine WAC chapters' editorial lines (2026-12-26): no section, so no warn every night."""
    rows = [("296-24-005", "Purpose."), ("296-24-010", "Scope.")]
    tree = OcrTree(CODE, "December 2, 2026", {"296": {"296-24": ("SAFETY", rows)}})
    recorder = Recorder(tmp_path, CODE)
    recorder.publish(tree, at(1), skip={"wac-digest:296-24"})
    note = (
        b'<tr><td colspan="3">PART A-2<table><tr><td>Note:</td><td>Moved to chapter 296-800 WAC.'
        b"</td></tr></table></td></tr></table>"
    )
    run = recorder.store.open_run(run_id="notes")
    wire = tree.chapter_wire("296", "296-24").replace(b"</table>", note)
    run.record("wac-digest:296-24", wire, url="https://x/296-24.htm", fetched_at=at(1, 9))
    run.close()
    assert {gate: _count(tmp_path, gate) for gate in GATES} == dict.fromkeys(GATES, 0)
    [chapter] = ocrfiles.chapter_rows(RawStore(tmp_path, CODE.slug), CODE)
    assert (chapter["unread_rows"], chapter["note_rows"]) == (0, 1)
    assert len(ocrfiles.section_rows(RawStore(tmp_path, CODE.slug), CODE)) == 2


def test_an_odd_cite_among_the_dispositions_warns_nothing(tmp_path) -> None:
    """Not current law, so no section is lost: counted in staging, never a warn that would
    stand every night (#761)."""
    rows = [("314-55-005", "Purpose.")]
    tree = OcrTree(CODE, "December 9, 2026", {"314": {"314-55": ("CANNABIS", rows)}})
    tree.dispositions = {"314-55": [("314-55-081", "Repealed."), ("314-55-081-A", "Repealed.")]}
    Recorder(tmp_path, CODE).publish(tree, at(1))
    assert {gate: _count(tmp_path, gate) for gate in GATES} == dict.fromkeys(GATES, 0)
    [chapter] = ocrfiles.chapter_rows(RawStore(tmp_path, CODE.slug), CODE)
    assert (chapter["unread_rows"], chapter["unread_after_list"]) == (0, 1)
