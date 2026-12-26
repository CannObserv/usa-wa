"""The conformed RCW and WAC index (#761, spec § Dataset contracts): staging → the P1 datasets.

Pure over staged rows: current sections only, chapters that built (current or fell back),
counts from what is kept, and each row's two dates (the owner's stamping, 2026-12-22).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from usa_wa_adapter_legislature.ocrfiles.coverage import STATUTE_SOURCE_SLUG
from usa_wa_pipeline.conformed import ocrfiles

D9, D20 = date(2026, 12, 9), date(2026, 12, 20)
PROV = {"source": STATUTE_SOURCE_SLUG, "resource_id": "rcw-digest:x"}


def _chapter(chapter: str, status: str = "current", **over: Any) -> dict[str, Any]:
    title = chapter.split(".")[0]
    row = {
        "chapter_key": f"rcw:{chapter}",
        "title_key": f"rcw:{title}",
        "chapter": chapter,
        "caption": f"CHAPTER {chapter}",
        "status": status,
        "digest_cite": chapter,
        "unread_rows": 0,
        "unread_after_list": 0,
        "note_rows": 0,
        "digest_modified": datetime(2026, 12, 9, 16, 18, 8),
        "currency_date": D20,
        "wire_currency_date": D20 if status == "current" else D9,
        "source_url": f"https://x/{chapter}.htm",
        "wire_sha256": f"sha-{chapter}",
        **PROV,
    }
    row.update(over)
    return row


def _section(cite: str, ordinal: int, retired: str | None = None, **over: Any) -> dict[str, Any]:
    chapter = cite.rsplit(".", 1)[0]
    row = {
        "section_key": f"rcw:{cite}",
        "chapter_key": f"rcw:{chapter}",
        "title_key": f"rcw:{chapter.split('.')[0]}",
        "cite": cite,
        "caption": f"Section {cite}.",
        "ordinal": ordinal,
        "retired": retired,
        "currency_date": D20,
        "wire_currency_date": D20,
        "source_url": f"https://x/{chapter}.htm",
        "wire_sha256": f"sha-{chapter}",
        **PROV,
    }
    row.update(over)
    return row


def _title(title: str, **over: Any) -> dict[str, Any]:
    row = {
        "title_key": f"rcw:{title}",
        "title": title,
        "caption": f"TITLE {title}",
        "digest_status": "current",
        "currency_date": D20,
        "source_url": f"https://x/{title}.htm",
        "wire_sha256": f"sha-{title}",
        **PROV,
    }
    row.update(over)
    return row


SECTIONS = [
    _section("15.140.010", 1),
    _section("15.140.020", 2, "repealed"),
    _section("15.140.030", 3),
    _section("15.14.010", 1),
]
CHAPTERS = [
    _chapter("15.14"),
    _chapter("15.140", "fell-back"),
    _chapter("15.150", "never-parsed", caption=None, wire_currency_date=None),
    _chapter("15.160", "absent", caption=None, wire_currency_date=None),
    _chapter("15.170", "leftover", caption=None, wire_currency_date=None),
    _chapter("9A.04"),
]


class TestSections:
    def test_only_current_sections_of_built_chapters(self) -> None:
        rows = ocrfiles.section_rows(SECTIONS, CHAPTERS)
        assert [r["section_key"] for r in rows] == [
            "rcw:15.14.010",
            "rcw:15.140.010",
            "rcw:15.140.030",
        ]
        assert list(rows[0]) == list(ocrfiles.SECTION_SCHEMA)
        assert rows[1]["ordinal"] == 1
        assert rows[2]["ordinal"] == 3  # legal order kept, gaps and all

    def test_a_cite_listed_twice_keeps_its_first_place(self) -> None:
        rows = ocrfiles.section_rows(
            [_section("15.14.010", 1), _section("15.14.010", 2, caption="Again.")], CHAPTERS
        )
        assert [(r["section_key"], r["ordinal"]) for r in rows] == [("rcw:15.14.010", 1)]

    def test_a_chapter_that_did_not_build_has_no_sections(self) -> None:
        rows = ocrfiles.section_rows([_section("15.160.010", 1)], CHAPTERS)
        assert rows == []


class TestChapters:
    def test_built_chapters_with_their_counts_and_two_dates(self) -> None:
        rows = {r["chapter_key"]: r for r in ocrfiles.chapter_rows(CHAPTERS, SECTIONS)}
        assert list(rows) == ["rcw:15.14", "rcw:15.140", "rcw:9A.04"]
        assert rows["rcw:15.140"]["section_count"] == 2
        assert rows["rcw:9A.04"]["section_count"] == 0  # listed, nothing current: published
        assert rows["rcw:15.140"]["currency_date"] == D20
        assert rows["rcw:15.140"]["wire_currency_date"] == D9
        assert rows["rcw:15.140"]["wire_sha256"] == "sha-15.140"
        assert list(rows["rcw:15.14"]) == list(ocrfiles.CHAPTER_SCHEMA)


class TestTitles:
    def test_every_title_with_its_built_chapters_counted(self) -> None:
        titles = [_title("15"), _title("9A"), _title("7", caption=None, digest_status=None)]
        rows = {r["title_key"]: r for r in ocrfiles.title_rows(titles, CHAPTERS)}
        assert rows["rcw:15"]["chapter_count"] == 2
        assert rows["rcw:9A"]["chapter_count"] == 1
        assert rows["rcw:7"]["chapter_count"] == 0
        assert rows["rcw:15"]["wire_sha256"] == "sha-15"
        assert list(rows["rcw:15"]) == list(ocrfiles.TITLE_SCHEMA)


class TestPublications:
    def _staged(self) -> list[dict[str, Any]]:
        return [
            {
                "currency_date": D9,
                "wsr_issue": "26-24",
                "first_seen": datetime(2026, 12, 1, 8),
                "last_modified": datetime(2026, 12, 9, 16, 18, 8),
                **PROV,
            }
        ]

    def test_the_statute_has_no_issue(self) -> None:
        [row] = ocrfiles.publication_rows(self._staged(), ocrfiles.STATUTE_PUBLICATION_SCHEMA)
        assert "wsr_issue" not in row
        assert list(row) == list(ocrfiles.STATUTE_PUBLICATION_SCHEMA)

    def test_the_code_keeps_its_issue(self) -> None:
        [row] = ocrfiles.publication_rows(self._staged(), ocrfiles.CODE_PUBLICATION_SCHEMA)
        assert row["wsr_issue"] == "26-24"
        assert list(row) == list(ocrfiles.CODE_PUBLICATION_SCHEMA)
