"""The published chapters tonight's build leaves out, and why (#761 PR D, spec § How the gates
apply). Absence is how a dataset retracts, so a chapter may leave only for a reason the source
gives; one the raw store lost fails the build before anything publishes (CR 57)."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import duckdb
import pytest
from dbt.cli.main import dbtRunner
from ocrfiles_store import OcrTree, Recorder, _listing, at, digest
from test_published_read import VERSION, publish

import usa_wa_pipeline
from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, STATUTE
from usa_wa_pipeline.build_warnings import INFORMATIONAL_NODES
from usa_wa_pipeline.conformed.published_chapters import GONE_SCHEMA, gone_rows
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.published_read import PublishedRows
from usa_wa_pipeline.staging import fetches, ocrfiles

TESTS = Path(usa_wa_pipeline.PROJECT_DIR) / "tests"
#: Each gate, by the severity it runs at.
GATES = {
    "published_chapters_lost.sql": "error",
    "published_chapters_left.sql": "warn",
    "published_chapters_unlisted.sql": "warn",
}

CHAPTERS = ("15.14", "15.140", "9A.04")


def _published(*chapters: str, currency: str = "2026-12-09") -> PublishedRows:
    rows = [
        {
            "chapter_key": f"rcw:{c}",
            "title_key": f"rcw:{c.split('.')[0]}",
            "chapter": c,
            "section_count": "1",
            "currency_date": currency,
            "source": STATUTE.slug,
            "resource_id": f"rcw-digest:{c}",
        }
        for c in chapters or CHAPTERS
    ]
    return PublishedRows(VERSION, rows)


def _tree(currency: str = "December 9, 2026") -> OcrTree:
    return OcrTree(
        STATUTE,
        currency,
        {
            "15": {
                "15.14": ("SEEDS", [("15.14.010", "Definitions.")]),
                "15.140": ("HEMP", [("15.140.010", "Intent.")]),
            },
            "9A": {"9A.04": ("PRELIMINARY ARTICLE", [("9A.04.010", "Title.")])},
        },
    )


def _gone(root, published: PublishedRows | None = None) -> list[dict]:
    store = RawStore(root, STATUTE.slug)
    return gone_rows(
        "statute_chapters",
        published or _published(),
        ocrfiles.title_rows(store, STATUTE),
        ocrfiles.chapter_rows(store, STATUTE),
        fetches.fetch_rows(root),
    )


def _held(root, chapter: str) -> PublishedRows:
    """The published chapters, ``chapter``'s page held from some earlier night."""
    run = RawStore(root, STATUTE.slug).open_run(run_id="earlier")
    wire = digest("RCW", "Chapter", chapter, "C", [(f"{chapter}.010", "S.")])
    run.record(f"rcw-digest:{chapter}", wire, url="https://x/", fetched_at=at(1, 1))
    run.close()
    return _published()


def _reasons(rows: list[dict]) -> dict[str, str]:
    return {r["chapter_key"]: r["reason"] for r in rows}


class TestReasons:
    def test_a_whole_build_leaves_nothing_out(self, tmp_path) -> None:
        Recorder(tmp_path, STATUTE).publish(_tree(), at(1))
        assert _gone(tmp_path) == []

    def test_nothing_published_yet_compares_nothing(self) -> None:
        assert gone_rows("statute_chapters", None, [], [], []) == []

    def test_a_chapter_that_fell_back_is_not_gone(self, tmp_path) -> None:
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_tree(), at(1))
        recorder.publish(_tree("December 20, 2026"), at(5), skip={"rcw-digest:15.140"})
        for day in (5, 6):
            recorder.answer("rcw-digest:15.140", at(day, 9), "absent")
        assert _gone(tmp_path) == []

    @pytest.mark.parametrize("how", ["unreadable", "absent"])
    def test_one_whose_pages_the_store_lost_is_lost(self, tmp_path, how) -> None:
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_tree(), at(1), skip={"rcw-digest:15.140"})
        for day in (1, 2):
            recorder.answer("rcw-digest:15.140", at(day, 9), how)
        [row] = _gone(tmp_path)
        assert row == {
            "dataset": "statute_chapters",
            "chapter_key": "rcw:15.140",
            "title_key": "rcw:15",
            "reason": "lost",
            "published_version": VERSION,
        }
        assert list(row) == list(GONE_SCHEMA)

    def test_every_one_is_lost_when_no_snapshot_stages(self, tmp_path) -> None:
        Recorder(tmp_path, STATUTE).publish(_tree(), at(1), skip={"rcw-digest:15.140"})
        assert set(_reasons(_gone(tmp_path)).values()) == {"lost"}

    def test_one_its_title_digest_stopped_naming(self, tmp_path) -> None:
        tree = _tree()
        tree.unnamed = {"15.140"}
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        assert _reasons(_gone(tmp_path)) == {"rcw:15.140": "leftover"}

    def test_one_answered_404_its_title_prints_as_repealed(self, tmp_path) -> None:
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_tree(), at(1))
        newer = _tree("December 20, 2026")
        newer.repealed = {"15.140"}
        recorder.publish(newer, at(5), skip={"rcw-digest:15.140"})
        for day in (5, 6):
            recorder.answer("rcw-digest:15.140", at(day, 9), "absent")
        assert _reasons(_gone(tmp_path)) == {"rcw:15.140": "absent"}

    def test_one_that_left_its_title_listing(self, tmp_path) -> None:
        tree = _tree()
        del tree.titles["15"]["15.140"]
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        assert _reasons(_gone(tmp_path)) == {"rcw:15.140": "unlisted"}

    def test_a_whole_title_that_left_the_root_listing(self, tmp_path) -> None:
        tree = _tree()
        del tree.titles["15"]
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        assert _reasons(_gone(tmp_path)) == {
            "rcw:15.14": "title-unlisted",
            "rcw:15.140": "title-unlisted",
        }

    def test_one_whose_title_digest_cannot_say_is_unconfirmed(self, tmp_path) -> None:
        """Left its listing, and its title's digest names it in a row that doesn't read: neither
        gone nor kept, so not quiet."""
        tree = _tree()
        del tree.titles["15"]["15.140"]
        tree.titles["15"]["Chapter 15.140*"] = ("HEMP", [])
        tree.unlisted = {"Chapter 15.140*"}
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        assert _reasons(_gone(tmp_path)) == {"rcw:15.140": "lost"}  # and no page of it is held
        assert _reasons(_gone(tmp_path, _held(tmp_path, "15.140"))) == {"rcw:15.140": "unconfirmed"}

    def test_one_whose_title_lists_no_digest_is_unconfirmed(self, tmp_path) -> None:
        """A title's listing served empty twice completes a snapshot and names no digest."""
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_tree(), at(1))
        recorder.publish(_tree("December 20, 2026"), at(5))
        empty = _listing("/Law/RCW/RCW  15  TITLE/", [])
        for day in (5, 6):
            run = recorder.store.open_run(run_id=f"empty-{day}")
            run.record("rcw-title:15", empty, url="https://x/", fetched_at=at(day, 9))
            run.close()
        assert _reasons(_gone(tmp_path)) == {
            "rcw:15.14": "unconfirmed",
            "rcw:15.140": "unconfirmed",
        }

    def test_one_its_title_still_lists_keeps_its_page(self, tmp_path) -> None:
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_tree(), at(1))
        newer = _tree("December 20, 2026")
        newer.unlisted = {"15.140"}
        recorder.publish(newer, at(5))
        assert _gone(tmp_path) == []

    def test_one_its_title_still_lists_and_no_page_is_held_of_is_lost(self, tmp_path) -> None:
        tree = _tree()
        tree.unlisted = {"15.140"}
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        assert _reasons(_gone(tmp_path)) == {"rcw:15.140": "lost"}

    @pytest.mark.parametrize("how", ["unreadable", "absent"])
    def test_one_its_title_prints_as_repealed_is_never_lost(self, tmp_path, how) -> None:
        """Else a store refetched after a loss fails every build for a page nobody can get back
        and nobody needs."""
        tree = _tree()
        tree.repealed = {"15.140"}
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(tree, at(1), skip={"rcw-digest:15.140"})
        for day in (1, 2):
            recorder.answer("rcw-digest:15.140", at(day, 9), how)
        status = {"unreadable": "never-parsed", "absent": "absent"}[how]
        assert _reasons(_gone(tmp_path)) == {"rcw:15.140": status}

    def test_one_whose_page_came_back_with_no_rows_is_emptied(self, tmp_path) -> None:
        """A page of its heading alone reads: ten RCW chapters are so. One that had sections and
        now prints none, not even retired, isn't quiet."""
        tree = _tree()
        tree.titles["15"]["15.140"] = ("HEMP", [])
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        assert _reasons(_gone(tmp_path)) == {"rcw:15.140": "emptied"}
        published = _published()
        published.rows[1]["section_count"] = "0"  # it had none before either
        assert _gone(tmp_path, published) == []

    def test_one_whose_every_section_was_repealed_is_not_emptied(self, tmp_path) -> None:
        tree = _tree()
        tree.titles["15"]["15.140"] = ("HEMP", [("15.140.010", "Repealed.")])
        Recorder(tmp_path, STATUTE).publish(tree, at(1))
        assert _gone(tmp_path) == []

    def test_one_missing_from_an_older_snapshot_with_no_page_held_is_lost(self, tmp_path) -> None:
        """A store restored from a backup made before the published publication stages the one
        before it, whose listings never named a chapter added since."""
        Recorder(tmp_path, STATUTE).publish(_tree(), at(1))
        published = _published(*CHAPTERS, "15.150", "7.01", currency="2026-12-20")
        assert _reasons(_gone(tmp_path, published)) == {
            None: "older",
            "rcw:15.150": "lost",
            "rcw:7.01": "lost",  # its title came with it
        }

    def test_so_is_one_of_a_store_restored_from_the_middle_of_a_sweep(self, tmp_path) -> None:
        """The newer publication is known, and some of its pages: not this chapter's."""
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_tree(), at(1))
        newer = _tree("December 20, 2026")
        newer.titles["15"]["15.150"] = ("NEW", [])
        newer.titles["15"]["15.160"] = ("NEWER", [])
        recorder.publish(newer, at(5), skip={"rcw-digest:15.150"})
        published = _published(*CHAPTERS, "15.150", "15.160", currency="2026-12-20")
        assert _reasons(_gone(tmp_path, published)) == {
            None: "older",
            "rcw:15.150": "lost",
            "rcw:15.160": "unconfirmed",
        }

    @pytest.mark.parametrize("how", ["leftover", "absent"])
    def test_an_older_title_digest_says_nothing_of_a_chapter_added_since(
        self, tmp_path, how
    ) -> None:
        """Its directory was there before its title named it, and no page of it is held."""
        tree = _tree()
        tree.unnamed = {"15.140"} if how == "leftover" else set()
        tree.repealed = {"15.140"} if how == "absent" else set()
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(tree, at(1), skip={"rcw-digest:15.140"})
        for day in (1, 2):
            recorder.answer("rcw-digest:15.140", at(day, 9), "absent")
        published = _published(currency="2026-12-20")
        assert _reasons(_gone(tmp_path, published)) == {None: "older", "rcw:15.140": "lost"}

    def test_a_page_whose_manifest_is_gone_is_not_held(self, tmp_path) -> None:
        """``latest.json`` still names it; staging reads the manifests, and can't see it."""
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_tree(), at(1))
        published = _held(tmp_path, "15.150")
        published.rows[:] = _published(*CHAPTERS, "15.150", currency="2026-12-20").rows
        assert _reasons(_gone(tmp_path, published))["rcw:15.150"] == "unconfirmed"
        (recorder.store.root / STATUTE.slug / "runs" / "earlier.json").unlink()
        assert _reasons(_gone(tmp_path, published))["rcw:15.150"] == "lost"

    def test_an_older_snapshot_is_said_even_when_no_chapter_is_missing(self, tmp_path) -> None:
        """Its chapters may still have lost the sections the newer one added."""
        Recorder(tmp_path, STATUTE).publish(_tree(), at(1))
        assert _reasons(_gone(tmp_path, _published(currency="2026-12-20"))) == {None: "older"}

    def test_a_later_publication_ends_it_though_the_published_one_is_never_seen_again(
        self, tmp_path
    ) -> None:
        """Else a chapter that then left the code would fail every build for good."""
        Recorder(tmp_path, STATUTE).publish(_tree("December 30, 2026"), at(1))
        published = _published(*CHAPTERS, "15.150", currency="2026-12-20")
        assert _reasons(_gone(tmp_path, published)) == {"rcw:15.150": "unlisted"}

    def test_a_published_version_that_cannot_be_read_is_said_once(self, tmp_path) -> None:
        Recorder(tmp_path, STATUTE).publish(_tree(), at(1))
        [row] = _gone(tmp_path, PublishedRows(VERSION, None))
        assert (row["chapter_key"], row["reason"]) == (None, "unread")


def _wac(formerly: dict[str, list[str]] | None = None) -> OcrTree:
    """Title 317 keeps a chapter and lost one; Title 98 lost every one (98, 170 and 465 did)."""
    tree = OcrTree(
        CODE,
        "December 2, 2026",
        {
            "317": {
                "317-05": ("DEFINITIONS", [("317-05-010", "Terms.")]),
                "317-50": ("SPILLS", [("317-50-010", "Old.")]),
            },
            "98": {c: ("CEMETERIES", [(f"{c}-010", "Old.")]) for c in ("98-08", "98-11")},
        },
        issue="27-01",
    )
    tree.formerly = formerly or {}
    tree.unnamed = {c for chapters in tree.formerly.values() for c in chapters}
    return tree


WAC_GONE = {"317": ["317-50"], "98": ["98-08", "98-11"]}


def _wac_gone(root, *chapters: str) -> dict[str, str]:
    """Why each of the published ``chapters`` isn't built, over the staged WAC."""
    rows = [
        {
            "chapter_key": f"wac:{c}",
            "title_key": f"wac:{c.split('-')[0]}",
            "chapter": c,
            "section_count": "1",
            "currency_date": "2026-12-02",
            "source": CODE.slug,
            "resource_id": f"wac-digest:{c}",
        }
        for c in chapters
    ]
    store = RawStore(root, CODE.slug)
    titles, staged = ocrfiles.title_rows(store, CODE), ocrfiles.chapter_rows(store, CODE)
    published = PublishedRows(VERSION, rows)
    return _reasons(gone_rows("code_chapters", published, titles, staged, fetches.fetch_rows(root)))


class TestFormerlyCodified:
    """A chapter its title's page heads as formerly codified is not in the code (#787): the gates
    must not take one for law the store lost."""

    @pytest.mark.parametrize("held", [False, True])
    @pytest.mark.parametrize("answered", [False, True])
    def test_each_is_a_leftover_whatever_it_answered_or_the_store_holds(
        self, tmp_path, held, answered
    ) -> None:
        recorder = Recorder(tmp_path, CODE)
        gone = [c for chapters in WAC_GONE.values() for c in chapters]
        skip = {f"wac-digest:{c}" for c in gone}
        if held:
            recorder.publish(_wac(), at(1))
        recorder.publish(_wac(WAC_GONE), at(3), skip=skip)
        for day in (3, 4) if answered else ():
            for rid in skip:
                recorder.answer(rid, at(day, 9), "absent")
        store = RawStore(tmp_path, CODE.slug)
        chapters = {r["chapter"]: r for r in ocrfiles.chapter_rows(store, CODE)}
        assert {c: r["status"] for c, r in chapters.items()} == {
            "317-05": "current",
            **dict.fromkeys(gone, "leftover"),
        }
        assert not [c for c in gone if chapters[c]["listed_current"]]
        titles = ocrfiles.title_rows(store, CODE)
        assert [r["unlisted_chapters"] for r in titles] == [None, None]
        assert _wac_gone(tmp_path, "317-05", *gone) == {f"wac:{c}": "leftover" for c in gone}
        assert _wac_gone(tmp_path, "317-05") == {}

    def test_one_whose_directory_went_too_properly_left(self, tmp_path) -> None:
        """No page held, in a title that keeps a chapter and in one that keeps none."""
        tree = _wac(WAC_GONE)
        del tree.titles["317"]["317-50"], tree.titles["98"]["98-08"], tree.titles["98"]["98-11"]
        Recorder(tmp_path, CODE).publish(tree, at(3))
        assert _wac_gone(tmp_path, "317-05", "317-50", "98-08", "98-11") == {
            "wac:317-50": "unlisted",
            "wac:98-08": "unlisted",
            "wac:98-11": "unlisted",
        }

    def test_one_of_an_emptied_title_whose_page_says_nothing_is_lost(self, tmp_path) -> None:
        """No heading, no list, no directory: nothing says it left."""
        tree = _wac()
        tree.titles["98"] = {}
        Recorder(tmp_path, CODE).publish(tree, at(3))
        assert _wac_gone(tmp_path, "98-08") == {"wac:98-08": "lost"}


def _count(gate: str, reason: str) -> int:
    con = duckdb.connect()
    try:
        row = dict.fromkeys(GONE_SCHEMA, "x") | {"reason": reason}
        typed_relation(con, [row], GONE_SCHEMA).create("published_chapters_gone")
        sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", (TESTS / gate).read_text())
        return len(con.execute(re.sub(r"\{\{\s*ref\('(\w+)'\)\s*\}\}", r"\1", sql)).fetchall())
    finally:
        con.close()


@pytest.mark.parametrize(
    ("reason", "gate"),
    [
        ("lost", "published_chapters_lost.sql"),
        ("leftover", "published_chapters_left.sql"),
        ("title-unlisted", "published_chapters_left.sql"),
        ("unconfirmed", "published_chapters_left.sql"),
        ("unread", "published_chapters_left.sql"),
        ("older", "published_chapters_left.sql"),
        ("emptied", "published_chapters_left.sql"),
        ("never-parsed", None),  # as ocr_chapters_never_parsed does
        ("unlisted", "published_chapters_unlisted.sql"),
        ("absent", None),  # ocr_digests_absent names it already
    ],
)
def test_each_reason_sounds_in_one_gate(reason, gate) -> None:
    assert {g: _count(g, reason) for g in GATES} == {g: int(g == gate) for g in GATES}


def test_only_a_loss_fails_the_build_and_only_a_departure_is_quiet() -> None:
    for gate, severity in GATES.items():
        assert f"config(severity='{severity}')" in (TESTS / gate).read_text(), gate
    quiet = {n.rsplit(".", 1)[1] for n in INFORMATIONAL_NODES if "published_chapters" in n}
    assert quiet == {"published_chapters_unlisted"}


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_real_build_finds_the_last_catalog_at_the_default_root(tmp_path, monkeypatch) -> None:
    """The gate reads ``data/datasets`` relative to the caller, as the nightly leaves it unset. A
    build that looked anywhere else would find no catalog and pass whatever was lost."""
    raw = tmp_path / "raw"
    Recorder(raw, STATUTE).publish(_tree(), at(1))
    Recorder(raw, CODE)  # nothing held, nothing published: no row
    root = tmp_path / "data" / "datasets"
    rows = _published("15.14", "15.150").rows
    lines = [",".join(rows[0]), *(",".join(r.values()) for r in rows)]
    publish(root, "statute_chapters", "\n".join(lines) + "\n")
    monkeypatch.chdir(tmp_path)
    for name in ("USA_WA_DATASETS_ROOT", "USA_WA_PIPELINE_HERMETIC"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(raw))
    monkeypatch.setenv("USA_WA_PIPELINE_DB", str(tmp_path / "gate.duckdb"))

    def build():
        project = str(usa_wa_pipeline.PROJECT_DIR)
        return dbtRunner().invoke(
            [
                "build",
                "--project-dir",
                project,
                "--profiles-dir",
                project,
                "--target-path",
                str(tmp_path / "target"),
                "--log-path",
                str(tmp_path / "logs"),
                "--quiet",
                "--select",
                "+published_chapters_gone",
                "--indirect-selection",
                "buildable",  # only tests whose every parent this selects
            ]
        )

    assert build().success  # 15.150 left its listing: counted, never blocking
    con = duckdb.connect(str(tmp_path / "gate.duckdb"))
    try:
        rows = con.execute("select chapter_key, reason from published_chapters_gone").fetchall()
    finally:
        con.close()
    assert rows == [("rcw:15.150", "unlisted")]
    assert os.getcwd() == str(tmp_path)

    shutil.rmtree(raw)  # the store lost its wires
    ocrfiles._PINNED.clear()
    result = build()
    assert not result.success
    failed = {r.node.name for r in result.result if str(r.status) == "fail"}
    assert failed == {"published_chapters_lost"}
