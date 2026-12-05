"""Day-one Journal staging (#695): each Senate Journal's presiding President, names only."""

from __future__ import annotations

from datetime import UTC, date, datetime

import yaml

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.leg_documents.journal_presiding import (
    PROBLEM_NO_OPENING,
    PresidingReading,
)
from usa_wa_pipeline import PROJECT_DIR
from usa_wa_pipeline.staging import journal_presiding

_SLUG = "usa_wa_legislature_journal"
_DAY = date(2025, 1, 13)
_ONE = "legjournal:sj_25_001:aaaaaaaaaaaa"
_TWO = "legjournal:sj_25_001:bbbbbbbbbbbb"
_HOUSE = "legjournal:hj_25_001:cccccccccccc"


def _reading(*, chamber="Senate", day=_DAY, problem=None) -> PresidingReading:
    named = problem is None
    return PresidingReading(
        chamber=chamber,
        day=day,
        printed_name="Denny Heck" if named else None,
        title="Lieutenant Governor" if named else None,
        signed_name="DENNY HECK",
        problem=problem,
    )


def _store(tmp_path, wires: dict[str, bytes]) -> RawStore:
    store = RawStore(tmp_path, _SLUG)
    for minute, (resource_id, wire) in enumerate(wires.items()):
        run = store.open_run()
        run.record(
            resource_id, wire, url="u", fetched_at=datetime(2026, 12, 1, 15, minute, tzinfo=UTC)
        )
        run.close()
    return store


def _parser(readings: dict[bytes, tuple[PresidingReading | None, datetime | None]]):
    return {"read": lambda wire: readings[wire][0], "modified": lambda wire: readings[wire][1]}


def test_an_empty_store_stages_nothing(tmp_path):
    assert journal_presiding.presiding_rows(RawStore(tmp_path, _SLUG), **_parser({})) == []


def test_the_standing_issue_stages_its_president(tmp_path):
    store = _store(tmp_path, {_ONE: b"one"})
    [row] = journal_presiding.presiding_rows(store, **_parser({b"one": (_reading(), None)}))
    assert {k: row[k] for k in journal_presiding.PRESIDING_COLUMNS[:10]} == {
        "journal": "sj_25_001",
        "chamber": "Senate",
        "biennium": "2025-26",
        "presided_on": _DAY,
        "printed_name": "Denny Heck",
        "title": "Lieutenant Governor",
        "signed_name": "DENNY HECK",
        "refusal": None,
        "revisions": 1,
        "latest_issue": True,
    }
    assert (row["source"], row["resource_id"]) == (_SLUG, _ONE)


def test_a_house_journal_stages_nothing(tmp_path):
    """The House's day one has no President of the Senate to open it; not this model's."""
    store = _store(tmp_path, {_HOUSE: b"house"})
    readings = {b"house": (_reading(chamber="House", problem=PROBLEM_NO_OPENING), None)}
    assert journal_presiding.presiding_rows(store, **_parser(readings)) == []


def test_the_biennium_is_the_one_serving_on_the_day(tmp_path):
    store = _store(tmp_path, {_ONE: b"one"})
    readings = {b"one": (_reading(day=date(2027, 1, 11)), None)}
    [row] = journal_presiding.presiding_rows(store, **_parser(readings))
    assert (row["biennium"], row["presided_on"]) == ("2027-28", date(2027, 1, 11))


def test_a_latest_issue_that_reads_no_president_gives_way_and_says_so(tmp_path):
    store = _store(tmp_path, {_ONE: b"late", _TWO: b"early"})
    readings = {
        b"late": (_reading(problem=PROBLEM_NO_OPENING), datetime(2025, 9, 10, tzinfo=UTC)),
        b"early": (_reading(), datetime(2025, 1, 14, tzinfo=UTC)),
    }
    [row] = journal_presiding.presiding_rows(store, **_parser(readings))
    assert (row["resource_id"], row["latest_issue"], row["revisions"]) == (_TWO, False, 2)


def test_a_journal_no_issue_reads_is_one_row_naming_the_latest_issues_refusal(tmp_path):
    """Never nothing: a Journal that stages no row is a Journal nobody counts."""
    store = _store(tmp_path, {_ONE: b"late", _TWO: b"early"})
    readings = {
        b"late": (_reading(problem=PROBLEM_NO_OPENING), datetime(2025, 9, 10, tzinfo=UTC)),
        b"early": (None, datetime(2025, 1, 14, tzinfo=UTC)),
    }
    [row] = journal_presiding.presiding_rows(store, **_parser(readings))
    assert (row["refusal"], row["printed_name"], row["resource_id"], row["latest_issue"]) == (
        PROBLEM_NO_OPENING,
        None,
        _ONE,
        True,
    )


def test_a_journal_no_reader_can_open_is_refused_unreadable(tmp_path):
    store = _store(tmp_path, {_ONE: b"broken"})
    [row] = journal_presiding.presiding_rows(store, **_parser({b"broken": (None, None)}))
    assert (row["refusal"], row["chamber"], row["biennium"]) == (
        journal_presiding.REFUSAL_UNREADABLE,
        None,
        None,
    )


def test_an_unread_chamber_or_day_dates_nothing(tmp_path):
    store = _store(tmp_path, {_ONE: b"a", "legjournal:sj_27_001:dddddddddddd": b"b"})
    readings = {b"a": (_reading(chamber=None), None), b"b": (_reading(day=None), None)}
    rows = journal_presiding.presiding_rows(store, **_parser(readings))
    assert [(r["journal"], r["refusal"], r["printed_name"]) for r in rows] == [
        ("sj_25_001", journal_presiding.REFUSAL_CHAMBER_UNREAD, None),
        ("sj_27_001", journal_presiding.REFUSAL_DAY_UNREAD, None),
    ]


def test_no_issue_past_the_standing_one_is_read(tmp_path):
    store = _store(tmp_path, {_ONE: b"late", _TWO: b"early"})
    dates = {
        b"late": datetime(2025, 9, 10, tzinfo=UTC),
        b"early": datetime(2025, 1, 14, tzinfo=UTC),
    }
    read: list[bytes] = []

    def reader(wire: bytes) -> PresidingReading:
        read.append(wire)
        return _reading()

    journal_presiding.presiding_rows(store, read=reader, modified=dates.__getitem__)
    assert read == [b"late"]


def test_dbt_accepts_exactly_the_refusals_staging_can_write():
    schema = yaml.safe_load((PROJECT_DIR / "models" / "staging" / "schema.yml").read_text())
    [model] = [m for m in schema["models"] if m["name"] == "stg_journal_presiding_officers"]
    [column] = [c for c in model["columns"] if c["name"] == "refusal"]
    [test] = column["data_tests"]
    assert set(test["accepted_values"]["arguments"]["values"]) == set(journal_presiding.REFUSALS)
