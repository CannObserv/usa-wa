"""OCR staging (#761, spec § P1): each code's newest complete snapshot → rows.

Stores are written as the harvest writes them (``ocrfiles_store``); the completeness rules
are the adapter's (``snapshot.CodeState.assess``), tested there, so these tests pin what the
rows say: keys, captions, legal order, retired rows, and which publication each row's wire
came from (the owner's stamping, 2026-12-22).
"""

from __future__ import annotations

from datetime import date, datetime

from ocrfiles_store import LAST_MODIFIED, OcrTree, Recorder, at

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, STATUTE
from usa_wa_pipeline.staging import ocrfiles


def _rcw(currency: str = "December 9, 2026") -> OcrTree:
    return OcrTree(
        STATUTE,
        currency,
        {
            "15": {
                "15.14": ("SEEDS", [("15.14.010", "Definitions.")]),
                "15.140": (
                    "HEMP PRODUCTION",
                    [
                        ("15.140.010", "Intent."),
                        ("15.140.020", "Repealed."),
                        ("15.140.030", "Hemp  plan —  rules."),
                    ],
                ),
            },
            "9A": {"9A.04": ("PRELIMINARY ARTICLE", [("9A.04.010", "Title.")])},
        },
        captions={"15": "AGRICULTURE AND MARKETING"},
    )


def _store(tmp_path, code=STATUTE) -> RawStore:
    return RawStore(tmp_path, code.slug)


def _by(rows, key):
    return {r[key]: r for r in rows}


class TestNothing:
    def test_an_empty_store_stages_nothing(self, tmp_path) -> None:
        store = _store(tmp_path)
        assert ocrfiles.title_rows(store, STATUTE) == []
        assert ocrfiles.chapter_rows(store, STATUTE) == []
        assert ocrfiles.section_rows(store, STATUTE) == []
        assert ocrfiles.publication_rows(store, STATUTE) == []

    def test_an_incomplete_backfill_stages_no_snapshot(self, tmp_path) -> None:
        Recorder(tmp_path, STATUTE).publish(_rcw(), at(1), skip={"rcw-digest:9A.04"})
        store = _store(tmp_path)
        assert ocrfiles.chapter_rows(store, STATUTE) == []
        assert len(ocrfiles.publication_rows(store, STATUTE)) == 1  # every one observed


class TestComplete:
    def test_titles(self, tmp_path) -> None:
        Recorder(tmp_path, STATUTE).publish(_rcw(), at(1))
        titles = _by(ocrfiles.title_rows(_store(tmp_path), STATUTE), "title_key")
        assert list(titles) == ["rcw:15", "rcw:9A"]
        title = titles["rcw:15"]
        assert title["title"] == "15"
        assert title["caption"] == "AGRICULTURE AND MARKETING"
        assert title["digest_status"] == "current"
        assert title["currency_date"] == date(2026, 12, 9)
        assert title["source_url"].endswith("15%20%20%20TITLE.htm")
        assert title["source"] == STATUTE.slug
        assert title["resource_id"] == "rcw-title-digest:15"

    def test_chapters(self, tmp_path) -> None:
        Recorder(tmp_path, STATUTE).publish(_rcw(), at(1))
        chapters = _by(ocrfiles.chapter_rows(_store(tmp_path), STATUTE), "chapter_key")
        assert list(chapters) == ["rcw:15.14", "rcw:15.140", "rcw:9A.04"]
        chapter = chapters["rcw:15.140"]
        assert chapter["title_key"] == "rcw:15"
        assert chapter["chapter"] == "15.140"
        assert chapter["caption"] == "HEMP PRODUCTION"
        assert chapter["status"] == "current"
        assert chapter["digest_cite"] == "15.140"
        assert chapter["unread_rows"] == 0
        assert chapter["digest_modified"] == datetime(2026, 12, 9, 16, 18, 8)
        assert chapter["currency_date"] == chapter["wire_currency_date"] == date(2026, 12, 9)
        assert chapter["source_url"].endswith("15%20.%20140%20%20CHAPTER.htm")
        assert chapter["resource_id"] == "rcw-digest:15.140"

    def test_sections_keep_legal_order_and_the_retired(self, tmp_path) -> None:
        Recorder(tmp_path, STATUTE).publish(_rcw(), at(1))
        rows = [
            r
            for r in ocrfiles.section_rows(_store(tmp_path), STATUTE)
            if r["chapter_key"] == "rcw:15.140"
        ]
        assert [(r["section_key"], r["ordinal"], r["retired"]) for r in rows] == [
            ("rcw:15.140.010", 1, None),
            ("rcw:15.140.020", 2, "repealed"),
            ("rcw:15.140.030", 3, None),
        ]
        last = rows[-1]
        assert last["caption"] == "Hemp plan — rules."
        assert last["cite"] == "15.140.030"
        assert last["title_key"] == "rcw:15"
        assert last["currency_date"] == last["wire_currency_date"] == date(2026, 12, 9)
        assert last["resource_id"] == "rcw-digest:15.140"

    def test_a_cite_with_letters_keeps_them(self, tmp_path) -> None:
        Recorder(tmp_path, STATUTE).publish(_rcw(), at(1))
        keys = {r["section_key"] for r in ocrfiles.section_rows(_store(tmp_path), STATUTE)}
        assert "rcw:9A.04.010" in keys

    def test_the_uniform_commercial_codes_sections_keep_their_hyphen(self, tmp_path) -> None:
        """Title 62A's digests are headed ``Article 1`` and cite ``62A.1-101`` (#761)."""
        rows = [("62A.1-101", "Short titles."), ("62A.1-102", "Scope of Article.")]
        tree = OcrTree(
            STATUTE, "December 9, 2026", {"62A": {"62A.1": ("GENERAL PROVISIONS", rows)}}
        )
        tree.headings = {"62A.1": "Article 1"}
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        [chapter] = ocrfiles.chapter_rows(_store(tmp_path), STATUTE)
        assert (chapter["digest_cite"], chapter["unread_rows"]) == (None, 0)
        sections = ocrfiles.section_rows(_store(tmp_path), STATUTE)
        assert [(s["section_key"], s["cite"], s["ordinal"]) for s in sections] == [
            ("rcw:62A.1-101", "62A.1-101", 1),
            ("rcw:62A.1-102", "62A.1-102", 2),
        ]
        assert {(s["chapter_key"], s["title_key"]) for s in sections} == {("rcw:62A.1", "rcw:62A")}

    def test_the_wac_keys_and_its_issue(self, tmp_path) -> None:
        wac = OcrTree(
            CODE,
            "November 18, 2026",
            {"314": {"314-55": ("LICENSES", [("314-55-005", "Purpose.")])}},
            issue="26-24",
        )
        Recorder(tmp_path, CODE).publish(wac, at(1))
        store = _store(tmp_path, CODE)
        [section] = ocrfiles.section_rows(store, CODE)
        assert section["section_key"] == "wac:314-55-005"
        assert section["chapter_key"] == "wac:314-55"
        assert section["title_key"] == "wac:314"
        [publication] = ocrfiles.publication_rows(store, CODE)
        assert publication["wsr_issue"] == "26-24"


class TestPublications:
    def test_one_row_per_currency_date_ever_observed(self, tmp_path) -> None:
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_rcw(), at(1))
        recorder.publish(_rcw("December 20, 2026"), at(5))
        recorder.publish(_rcw(), at(7))  # the first one, back again
        rows = ocrfiles.publication_rows(_store(tmp_path), STATUTE)
        assert [(r["currency_date"], r["first_seen"]) for r in rows] == [
            (date(2026, 12, 9), datetime(2026, 12, 1, 8)),
            (date(2026, 12, 20), datetime(2026, 12, 5, 8)),
        ]
        assert rows[0]["last_modified"] == datetime(2026, 12, 9, 16, 18, 8)
        assert rows[0]["wsr_issue"] is None
        assert rows[0]["resource_id"] == "rcw-publish"
        assert LAST_MODIFIED.endswith("GMT")


class TestSnapshots:
    def test_the_previous_snapshot_stands_until_the_next_completes(self, tmp_path) -> None:
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_rcw(), at(1))
        newer = _rcw("December 20, 2026")
        newer.titles["9A"]["9A.04"][1].append(("9A.04.020", "Purposes."))
        recorder.publish(newer, at(5), skip={"rcw-digest:15.14"})
        store = _store(tmp_path)
        sections = ocrfiles.section_rows(store, STATUTE)
        assert {r["currency_date"] for r in sections} == {date(2026, 12, 9)}
        assert "rcw:9A.04.020" not in {r["section_key"] for r in sections}
        recorder.answer("rcw-digest:15.14", at(6), "not-modified")
        sections = ocrfiles.section_rows(_store(tmp_path), STATUTE)
        assert {r["currency_date"] for r in sections} == {date(2026, 12, 20)}
        assert "rcw:9A.04.020" in {r["section_key"] for r in sections}

    def test_a_chapter_that_fell_back_says_where_its_wire_came_from(self, tmp_path) -> None:
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_rcw(), at(1))
        recorder.publish(_rcw("December 20, 2026"), at(5), skip={"rcw-digest:15.140"})
        for day in (5, 6):
            recorder.answer("rcw-digest:15.140", at(day, 9), "unreadable")
        store = _store(tmp_path)
        chapter = _by(ocrfiles.chapter_rows(store, STATUTE), "chapter_key")["rcw:15.140"]
        assert chapter["status"] == "fell-back"
        assert chapter["caption"] == "HEMP PRODUCTION"
        assert chapter["currency_date"] == date(2026, 12, 20)
        assert chapter["wire_currency_date"] == date(2026, 12, 9)
        rows = [
            r for r in ocrfiles.section_rows(store, STATUTE) if r["chapter_key"] == "rcw:15.140"
        ]
        assert {r["wire_currency_date"] for r in rows} == {date(2026, 12, 9)}
        assert {r["currency_date"] for r in rows} == {date(2026, 12, 20)}
        others = _by(ocrfiles.chapter_rows(store, STATUTE), "chapter_key")["rcw:15.14"]
        assert others["wire_currency_date"] == date(2026, 12, 20)

    def test_a_chapter_that_never_parsed_is_staged_without_sections(self, tmp_path) -> None:
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_rcw(), at(1), skip={"rcw-digest:15.140"})
        for day in (1, 2):
            recorder.answer("rcw-digest:15.140", at(day, 9), "unreadable")
        store = _store(tmp_path)
        chapter = _by(ocrfiles.chapter_rows(store, STATUTE), "chapter_key")["rcw:15.140"]
        assert chapter["status"] == "never-parsed"
        assert chapter["caption"] is None
        assert chapter["wire_currency_date"] is None
        assert chapter["source_url"].endswith(".htm")
        assert not [
            r for r in ocrfiles.section_rows(store, STATUTE) if r["chapter_key"] == "rcw:15.140"
        ]

    def test_a_leftover_is_staged_as_one_without_sections(self, tmp_path) -> None:
        """A chapter its title's digest doesn't name: never asked, so no answer to point at.
        The title digest is the evidence."""
        tree = _rcw()
        tree.unnamed = {"15.140"}
        Recorder(tmp_path, STATUTE).publish(tree, at(1), skip={"rcw-digest:15.140"})
        store = _store(tmp_path)
        chapter = _by(ocrfiles.chapter_rows(store, STATUTE), "chapter_key")["rcw:15.140"]
        assert chapter["status"] == "leftover"
        assert chapter["resource_id"] == "rcw-title-digest:15"
        for column in ("caption", "wire_currency_date", "source_url", "wire_sha256"):
            assert chapter[column] is None
        assert "rcw:15.140" not in {r["chapter_key"] for r in ocrfiles.section_rows(store, STATUTE)}

    def test_a_settled_absence_is_staged_absent(self, tmp_path) -> None:
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_rcw(), at(1), skip={"rcw-digest:15.140"})
        for day in (1, 2):
            recorder.answer("rcw-digest:15.140", at(day, 9), "absent")
        chapter = _by(ocrfiles.chapter_rows(_store(tmp_path), STATUTE), "chapter_key")["rcw:15.140"]
        assert chapter["status"] == "absent"
        assert chapter["caption"] is None

    def _gone(self, tmp_path, **tree) -> dict:
        """15.140 held at one publication, answered 404 twice at the next."""
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_rcw(), at(1))
        newer = _rcw("December 20, 2026")
        for name, value in tree.items():
            setattr(newer, name, value)
        recorder.publish(newer, at(5), skip={"rcw-digest:15.140"})
        for day in (5, 6):
            recorder.answer("rcw-digest:15.140", at(day, 9), "absent")
        return _by(ocrfiles.chapter_rows(_store(tmp_path), STATUTE), "chapter_key")["rcw:15.140"]

    def test_a_404_its_title_digest_still_lists_falls_back(self, tmp_path) -> None:
        """#761 PR D: its sections stay, dated by the publication they were read from."""
        chapter = self._gone(tmp_path)
        assert chapter["status"] == "fell-back"
        assert chapter["caption"] == "HEMP PRODUCTION"
        assert chapter["wire_currency_date"] == date(2026, 12, 9)
        assert chapter["currency_date"] == date(2026, 12, 20)
        assert chapter["listed_current"] is True
        sections = ocrfiles.section_rows(_store(tmp_path), STATUTE)
        assert {r["wire_currency_date"] for r in sections if r["chapter_key"] == "rcw:15.140"} == {
            date(2026, 12, 9)
        }

    def test_a_404_its_title_digest_prints_as_repealed_is_absent(self, tmp_path) -> None:
        """Nothing is built from its old page, though the store still holds it."""
        chapter = self._gone(tmp_path, repealed={"15.140"})
        assert chapter["status"] == "absent"
        assert chapter["caption"] is None
        assert chapter["listed_current"] is False

    def test_digest_rows_counts_every_row_of_the_page_read(self, tmp_path) -> None:
        tree = _rcw()
        tree.titles["9A"]["9A.04"] = ("RESERVED", [])
        Recorder(tmp_path, STATUTE).publish(tree, at(1), skip={"rcw-digest:15.14"})
        recorder = Recorder(tmp_path, STATUTE)
        for day in (1, 2):
            recorder._runs += 10
            recorder.answer("rcw-digest:15.14", at(day, 9), "unreadable")
        chapters = _by(ocrfiles.chapter_rows(_store(tmp_path), STATUTE), "chapter_key")
        assert chapters["rcw:15.140"]["digest_rows"] == 3  # the repealed one too
        assert chapters["rcw:9A.04"]["digest_rows"] == 0
        assert chapters["rcw:15.14"]["digest_rows"] is None  # no page read

    def test_a_title_names_the_chapters_its_listing_leaves_out(self, tmp_path) -> None:
        tree = _rcw()
        tree.unlisted = {"15.140"}
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        titles = _by(ocrfiles.title_rows(_store(tmp_path), STATUTE), "title_key")
        assert titles["rcw:15"]["unlisted_chapters"] == "15.140"
        assert titles["rcw:9A"]["unlisted_chapters"] is None
        assert titles["rcw:15"]["digest_decides"] is True

    def test_a_title_whose_digest_leaves_a_row_unread_decides_nothing(self, tmp_path) -> None:
        tree = _rcw()
        tree.titles["15"]["Chapter 15.150*"] = ("NEW", [])
        tree.unlisted = {"Chapter 15.150*"}
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        titles = _by(ocrfiles.title_rows(_store(tmp_path), STATUTE), "title_key")
        assert titles["rcw:15"]["digest_decides"] is False
        assert titles["rcw:9A"]["digest_decides"] is True

    def test_a_title_whose_digest_holds_a_note_decides_nothing(self, tmp_path, monkeypatch) -> None:
        """No title digest on file holds one (2026-12-26): until one is read, a row of its list
        that names no chapter leaves the listing to decide, as one unread does."""
        note = (
            b'<tr><td colspan="3">PART A<table><tr><td>Note:</td><td>Moved.</td></tr></table>'
            b"</td></tr></table>"
        )
        tree = _rcw()
        wire = tree.title_digest_wire
        monkeypatch.setattr(
            tree,
            "title_digest_wire",
            lambda title: wire(title).replace(b"</table>", note, 1 if title == "15" else 0),
        )
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        titles = _by(ocrfiles.title_rows(_store(tmp_path), STATUTE), "title_key")
        assert titles["rcw:15"]["digest_decides"] is False
        assert titles["rcw:9A"]["digest_decides"] is True

    def test_a_title_digest_settled_absent_has_no_source_url(self, tmp_path) -> None:
        """Spec § Dataset contracts: caption and source_url are null (PR B review)."""
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_rcw(), at(1), skip={"rcw-title-digest:15"})
        for day in (1, 2):
            recorder.answer("rcw-title-digest:15", at(day, 9), "absent")
        title = _by(ocrfiles.title_rows(_store(tmp_path), STATUTE), "title_key")["rcw:15"]
        assert title["digest_status"] == "absent"
        assert title["caption"] is None
        assert title["source_url"] is None
        assert title["wire_sha256"] is None


class TestTheWireRead:
    def test_rows_name_the_bytes_they_were_read_from(self, tmp_path) -> None:
        """PR B review: ``resource_id`` resolves through latest.json to the newest wire, but
        an older snapshot reads an older one; the row names the bytes it read."""
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_rcw(), at(1))
        store = _store(tmp_path)
        held = store.latest()["rcw-digest:15.140"]["sha256"]
        held_title = store.latest()["rcw-title-digest:15"]["sha256"]
        newer = _rcw("December 20, 2026")
        newer.titles["15"]["15.140"][1].append(("15.140.040", "New."))
        recorder.publish(newer, at(5), skip={"rcw-digest:15.14"})  # B incomplete
        store = _store(tmp_path)
        assert store.latest()["rcw-digest:15.140"]["sha256"] != held
        chapter = _by(ocrfiles.chapter_rows(store, STATUTE), "chapter_key")["rcw:15.140"]
        assert chapter["currency_date"] == date(2026, 12, 9)
        assert chapter["wire_sha256"] == held
        title = _by(ocrfiles.title_rows(store, STATUTE), "title_key")["rcw:15"]
        assert title["wire_sha256"] == held_title
        assert {
            r["wire_sha256"]
            for r in ocrfiles.section_rows(store, STATUTE)
            if r["chapter_key"] == "rcw:15.140"
        } == {held}


class TestPinned:
    def test_one_build_reads_one_set_of_manifests(self, tmp_path) -> None:
        """PR B review: the four models build one after another, and a harvest may close a
        manifest between two; the binders pin the manifests the first one saw, so every model
        of one dbt run stages the same snapshot."""
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_rcw(), at(1))
        store = _store(tmp_path)
        pinned = ocrfiles.pinned(store)
        before = ocrfiles.chapter_rows(store, STATUTE, manifests=pinned)
        recorder.publish(_rcw("December 20, 2026"), at(5))
        assert ocrfiles.pinned(store) == pinned
        assert ocrfiles.chapter_rows(store, STATUTE, manifests=ocrfiles.pinned(store)) == before
        unpinned = ocrfiles.chapter_rows(store, STATUTE)
        assert {r["currency_date"] for r in unpinned} == {date(2026, 12, 20)}
