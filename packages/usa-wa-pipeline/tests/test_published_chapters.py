"""The published chapters tonight's build leaves out, and why (#761 PR D, spec § How the gates
apply). Absence is how a dataset retracts, so a chapter may leave only for a reason the source
gives; one the raw store lost fails the build before anything publishes (CR 57)."""

from __future__ import annotations

import os
import re
import shutil
from datetime import date
from pathlib import Path

import duckdb
import pytest
from dbt.cli.main import dbtRunner
from ocrfiles_store import OcrTree, Recorder, at
from test_published_read import VERSION, publish

import usa_wa_pipeline
from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, STATUTE
from usa_wa_pipeline.build_warnings import INFORMATIONAL_NODES
from usa_wa_pipeline.conformed.published_chapters import GONE_SCHEMA, gone_rows
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.published_read import PublishedRows
from usa_wa_pipeline.staging import ocrfiles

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
            "currency_date": currency,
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
        ocrfiles.publication_rows(store, STATUTE),
    )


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

    @pytest.mark.parametrize("digest_status", [None, "absent"])
    def test_one_unlisted_with_no_title_digest_to_ask_is_unconfirmed(self, digest_status) -> None:
        """A title's listing served empty twice completes a snapshot and names no digest, so
        ``ocr_titles_unlisted_chapters`` can't say that its chapters are still law."""
        titles = [
            {"title_key": "rcw:15", "digest_status": digest_status},
            {"title_key": "rcw:9A", "digest_status": "current"},
        ]
        titles = [t | {"currency_date": date(2026, 12, 20)} for t in titles]
        rows = gone_rows("statute_chapters", _published(), titles, [], [])
        assert _reasons(rows) == {
            "rcw:15.14": "unconfirmed",
            "rcw:15.140": "unconfirmed",
            "rcw:9A.04": "unlisted",
        }

    def test_one_added_by_a_publication_the_store_no_longer_holds_is_lost(self, tmp_path) -> None:
        """A store restored from a backup made before the published publication stages the one
        before it, whose listings never named a chapter added since: no page of it is held."""
        Recorder(tmp_path, STATUTE).publish(_tree(), at(1))
        published = _published(*CHAPTERS, "15.150", "7.01", currency="2026-12-20")
        assert _reasons(_gone(tmp_path, published)) == {
            None: "older",
            "rcw:15.150": "lost",
            "rcw:7.01": "lost",  # its title came with it
        }

    def test_an_older_snapshot_of_a_store_that_holds_the_published_one_is_unconfirmed(
        self, tmp_path
    ) -> None:
        """The newer publication is known and its snapshot isn't complete any more: which
        chapters it had can't be told."""
        recorder = Recorder(tmp_path, STATUTE)
        recorder.publish(_tree(), at(1))
        recorder.publish(_tree("December 20, 2026"), at(5), skip={"rcw-digest:15.14"})
        published = _published(*CHAPTERS, "15.150", currency="2026-12-20")
        assert _reasons(_gone(tmp_path, published)) == {None: "older", "rcw:15.150": "unconfirmed"}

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
    header = "chapter_key,title_key,currency_date\n"
    rows = [f"rcw:{c},rcw:15,2026-12-09\n" for c in ("15.14", "15.150")]
    publish(root, "statute_chapters", header + "".join(rows))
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
