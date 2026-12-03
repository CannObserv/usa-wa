"""Day-one Journal staging (#675): the standing issue's adopted officers, names only."""

from __future__ import annotations

from datetime import UTC, date, datetime

import yaml

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.leg_documents.journal_officers import (
    PROBLEM_SIZE_MISMATCH,
    AdoptedCommittee,
    AdoptedEntry,
    AdoptedList,
)
from usa_wa_pipeline import PROJECT_DIR
from usa_wa_pipeline.staging import journal

_SLUG = "usa_wa_legislature_journal"
_DAY = date(2025, 1, 13)


def _entry(surname: str, position: str | None = None, initials: str | None = None):
    printed = surname if initials is None else f"{surname}, {initials}."
    return AdoptedEntry(printed=printed, surname=surname, initials=initials, position=position)


_RULES = AdoptedCommittee(
    "Rules",
    4,
    (
        _entry("Heck", "Chair"),
        _entry("Conway", "Vice Chair"),
        _entry("Braun", "Ranking Member"),
        _entry("Wilson", None, "C"),
    ),
)
_WAYS = AdoptedCommittee(
    "Ways & Means",
    3,
    (
        _entry("Robinson", "Chair"),
        _entry("Trudeau", "Vice Chair, Capital"),
        _entry("Torres", "Asst. Ranking Member, Operating"),
    ),
)


def _adopted(*committees: AdoptedCommittee, chamber="Senate", day=_DAY, as_of=None):
    return AdoptedList(chamber=chamber, day=day, list_as_of=as_of, committees=tuple(committees))


def _store(tmp_path, wires: dict[str, bytes]) -> RawStore:
    """A journal store holding each wire, fetched in the order given."""
    store = RawStore(tmp_path, _SLUG)
    for minute, (resource_id, wire) in enumerate(wires.items()):
        run = store.open_run()
        run.record(
            resource_id, wire, url="u", fetched_at=datetime(2026, 12, 1, 15, minute, tzinfo=UTC)
        )
        run.close()
    return store


def _parser(readings: dict[bytes, tuple[AdoptedList | None, datetime | None]]):
    """The two readers over canned readings: the list (``None``: no readable PDF) and the
    document's own modification date."""
    return {"read": lambda wire: readings[wire][0], "modified": lambda wire: readings[wire][1]}


_ONE = "legjournal:sj_25_001:aaaaaaaaaaaa"
_TWO = "legjournal:sj_25_001:bbbbbbbbbbbb"


def test_an_empty_store_stages_nothing(tmp_path):
    assert journal.journal_officer_rows(RawStore(tmp_path, _SLUG), **_parser({})) == []


def test_one_row_per_adopted_officer_and_none_for_a_plain_member(tmp_path):
    store = _store(tmp_path, {_ONE: b"one"})
    stamp = datetime(2025, 9, 10, tzinfo=UTC)
    rows = journal.journal_officer_rows(store, **_parser({b"one": (_adopted(_RULES), stamp)}))
    assert [(r["printed_name"], r["position"], r["officer_kind"]) for r in rows] == [
        ("Heck", "Chair", "committee-chair"),
        ("Conway", "Vice Chair", "committee-vice-chair"),
        ("Braun", "Ranking Member", "committee-ranking-member"),
    ]
    assert rows[0] == {
        "journal": "sj_25_001",
        "chamber": "Senate",
        "biennium": "2025-26",
        "adopted_on": _DAY,
        "committee_name": "Rules",
        "committee_size": 4,
        "printed_name": "Heck",
        "surname": "Heck",
        "initials": None,
        "position": "Chair",
        "officer_kind": "committee-chair",
        "qualifier": None,
        "qualifier_slug": None,
        "refusal": None,
        "membership_type": "principal",
        "revisions": 1,
        "latest_issue": True,
        "source": _SLUG,
        "resource_id": _ONE,
    }


def test_a_qualified_title_keys_as_cas_keys_it(tmp_path):
    store = _store(tmp_path, {_ONE: b"one"})
    rows = journal.journal_officer_rows(store, **_parser({b"one": (_adopted(_WAYS), None)}))
    assert [(r["officer_kind"], r["qualifier"], r["qualifier_slug"]) for r in rows] == [
        ("committee-chair", None, None),
        ("committee-vice-chair", "Capital", "capital"),
        ("committee-assistant-ranking-member", "Operating", "operating"),
    ]


def test_the_standing_issue_is_the_latest_modified_never_the_latest_fetched(tmp_path):
    """`sj_25_001`'s September issue was fetched first; fetch order says nothing (#675)."""
    store = _store(tmp_path, {_ONE: b"late", _TWO: b"early"})
    readings = {
        b"late": (_adopted(_RULES), datetime(2025, 9, 10, tzinfo=UTC)),
        b"early": (_adopted(_RULES), datetime(2025, 1, 14, tzinfo=UTC)),
    }
    rows = journal.journal_officer_rows(store, **_parser(readings))
    assert {r["resource_id"] for r in rows} == {_ONE}
    assert {(r["revisions"], r["latest_issue"]) for r in rows} == {(2, True)}


def test_an_issue_that_dates_nothing_never_outranks_one_that_does(tmp_path):
    store = _store(tmp_path, {_ONE: b"dated", _TWO: b"undated"})
    readings = {
        b"dated": (_adopted(_RULES), datetime(2025, 1, 14, tzinfo=UTC)),
        b"undated": (_adopted(_RULES), None),
    }
    rows = journal.journal_officer_rows(store, **_parser(readings))
    assert {r["resource_id"] for r in rows} == {_ONE}


def test_issues_modified_together_stand_by_digest_so_the_choice_is_stable(tmp_path):
    store = _store(tmp_path, {_TWO: b"two", _ONE: b"one"})
    stamp = datetime(2025, 1, 14, tzinfo=UTC)
    readings = {b"one": (_adopted(_RULES), stamp), b"two": (_adopted(_RULES), stamp)}
    rows = journal.journal_officer_rows(store, **_parser(readings))
    assert {r["resource_id"] for r in rows} == {_TWO}


def test_a_latest_issue_that_reads_no_list_gives_way_and_the_rows_say_so(tmp_path):
    """A later issue the reader finds no list in never silently drops its Journal (#675 CR 3):
    the next by rank stands in, and every row says it is not the latest."""
    store = _store(tmp_path, {_ONE: b"empty", _TWO: b"listed"})
    readings = {
        b"empty": (_adopted(), datetime(2025, 9, 10, tzinfo=UTC)),
        b"listed": (_adopted(_RULES), datetime(2025, 1, 14, tzinfo=UTC)),
    }
    rows = journal.journal_officer_rows(store, **_parser(readings))
    assert {r["resource_id"] for r in rows} == {_TWO}
    assert {(r["revisions"], r["latest_issue"]) for r in rows} == {(2, False)}
    assert len(rows) == 3


def test_an_issue_no_reader_can_open_gives_way(tmp_path):
    store = _store(tmp_path, {_ONE: b"broken", _TWO: b"listed"})
    readings = {
        b"broken": (None, datetime(2025, 9, 10, tzinfo=UTC)),
        b"listed": (_adopted(_RULES), datetime(2025, 1, 14, tzinfo=UTC)),
    }
    rows = journal.journal_officer_rows(store, **_parser(readings))
    assert {(r["resource_id"], r["latest_issue"]) for r in rows} == {(_TWO, False)}


def test_a_journal_no_issue_reads_is_one_row_naming_it(tmp_path):
    """Never nothing: a Journal that stages no row is a Journal nobody counts."""
    store = _store(tmp_path, {_ONE: b"broken", _TWO: b"empty"})
    readings = {
        b"broken": (None, datetime(2025, 9, 10, tzinfo=UTC)),
        b"empty": (_adopted(), datetime(2025, 1, 14, tzinfo=UTC)),
    }
    [row] = journal.journal_officer_rows(store, **_parser(readings))
    assert (row["journal"], row["refusal"], row["committee_name"], row["revisions"]) == (
        "sj_25_001",
        journal.REFUSAL_LIST_UNREAD,
        None,
        2,
    )
    # named at the latest issue, the one that should have held the list
    assert (row["resource_id"], row["latest_issue"]) == (_ONE, True)


def test_each_journal_stands_alone(tmp_path):
    house = "legjournal:hj_25_001:cccccccccccc"
    store = _store(tmp_path, {_ONE: b"senate", house: b"house"})
    readings = {
        b"senate": (_adopted(_RULES), None),
        b"house": (_adopted(_WAYS, chamber="House"), None),
    }
    rows = journal.journal_officer_rows(store, **_parser(readings))
    assert [(r["journal"], r["chamber"], r["committee_name"]) for r in rows[::3]] == [
        ("hj_25_001", "House", "Ways & Means"),
        ("sj_25_001", "Senate", "Rules"),
    ]


def test_the_biennium_is_the_one_serving_on_the_adoption_day(tmp_path):
    store = _store(tmp_path, {_ONE: b"one"})
    reading = (_adopted(_WAYS, day=date(2027, 1, 11)), None)
    rows = journal.journal_officer_rows(store, **_parser({b"one": reading}))
    assert {(r["biennium"], r["adopted_on"]) for r in rows} == {("2027-28", date(2027, 1, 11))}


def test_a_title_nothing_recognizes_is_staged_refused_never_dropped(tmp_path):
    committee = AdoptedCommittee("Housing", 2, (_entry("Bateman", "Chair"), _entry("Goehner", "*")))
    store = _store(tmp_path, {_ONE: b"one"})
    rows = journal.journal_officer_rows(store, **_parser({b"one": (_adopted(committee), None)}))
    assert [(r["printed_name"], r["officer_kind"], r["refusal"]) for r in rows] == [
        ("Bateman", "committee-chair", None),
        ("Goehner", None, "title_unrecognized"),
    ]
    assert rows[1]["membership_type"] is None


def test_a_block_the_parser_refused_stages_one_row_naming_why(tmp_path):
    committee = AdoptedCommittee("Housing", 3, (), PROBLEM_SIZE_MISMATCH)
    store = _store(tmp_path, {_ONE: b"one"})
    [row] = journal.journal_officer_rows(store, **_parser({b"one": (_adopted(committee), None)}))
    assert (row["committee_name"], row["printed_name"], row["position"], row["refusal"]) == (
        "Housing",
        None,
        None,
        PROBLEM_SIZE_MISMATCH,
    )


def test_a_journal_whose_chamber_or_day_is_unread_dates_nothing(tmp_path):
    store = _store(tmp_path, {_ONE: b"one"})
    for reading, refusal in (
        (_adopted(_WAYS, chamber=None), journal.REFUSAL_CHAMBER_UNREAD),
        (_adopted(_WAYS, day=None), journal.REFUSAL_DAY_UNREAD),
    ):
        rows = journal.journal_officer_rows(store, **_parser({b"one": (reading, None)}))
        assert {r["refusal"] for r in rows} == {refusal}
        assert len(rows) == 3


def test_a_list_dated_another_day_than_its_journal_is_refused(tmp_path):
    """The list is the adoption's only if it is as of the day the Journal records."""
    store = _store(tmp_path, {_ONE: b"one"})
    agreeing = (_adopted(_WAYS, as_of=_DAY), None)
    rows = journal.journal_officer_rows(store, **_parser({b"one": agreeing}))
    assert {r["refusal"] for r in rows} == {None}
    conflicting = (_adopted(_WAYS, as_of=date(2025, 2, 3)), None)
    rows = journal.journal_officer_rows(store, **_parser({b"one": conflicting}))
    assert {r["refusal"] for r in rows} == {journal.REFUSAL_DATE_CONFLICT}


def test_one_name_under_one_title_twice_is_one_refused_row(tmp_path):
    """Two rows on one key would break the model's key, and the join could not tell them
    apart: the list is saying something this reader does not understand."""
    committee = AdoptedCommittee(
        "Housing", 3, (_entry("Smith", "Vice Chair"), _entry("Smith", "Vice Chair"), _entry("Lee"))
    )
    store = _store(tmp_path, {_ONE: b"one"})
    [row] = journal.journal_officer_rows(store, **_parser({b"one": (_adopted(committee), None)}))
    assert (row["printed_name"], row["refusal"]) == ("Smith", journal.REFUSAL_LISTED_TWICE)


def test_only_the_standing_issue_is_read_when_it_reads_a_list(tmp_path):
    """A parse costs ~40 s an issue; the ranking reads metadata only (#675 CR 4)."""
    store = _store(tmp_path, {_ONE: b"late", _TWO: b"early"})
    dates = {
        b"late": datetime(2025, 9, 10, tzinfo=UTC),
        b"early": datetime(2025, 1, 14, tzinfo=UTC),
    }
    read: list[bytes] = []

    def reader(wire: bytes):
        read.append(wire)
        return _adopted(_RULES)

    journal.journal_officer_rows(store, read=reader, modified=dates.__getitem__)
    assert read == [b"late"]


def test_dbt_accepts_exactly_the_refusals_staging_can_write():
    """A refusal dbt does not accept fails the night it first appears."""
    schema = yaml.safe_load((PROJECT_DIR / "models" / "staging" / "schema.yml").read_text())
    [model] = [m for m in schema["models"] if m["name"] == "stg_journal_committee_officers"]
    [column] = [c for c in model["columns"] if c["name"] == "refusal"]
    [test] = column["data_tests"]
    assert set(test["accepted_values"]["arguments"]["values"]) == set(journal.REFUSALS)


def test_a_committee_printed_twice_stages_each_name_once(tmp_path):
    """A Journal reprinting a block (a list read twice into the record) would break the
    model's key and abort the nightly: the repeat is refused, one row a name and title."""
    store = _store(tmp_path, {_ONE: b"one"})
    reading = (_adopted(_RULES, _WAYS, _RULES), None)
    rows = journal.journal_officer_rows(store, **_parser({b"one": reading}))
    rules = [r for r in rows if r["committee_name"] == "Rules"]
    assert [(r["printed_name"], r["refusal"]) for r in rules] == [
        ("Heck", journal.REFUSAL_LISTED_TWICE),
        ("Conway", journal.REFUSAL_LISTED_TWICE),
        ("Braun", journal.REFUSAL_LISTED_TWICE),
    ]
    assert [r["refusal"] for r in rows if r["committee_name"] == "Ways & Means"] == [None] * 3


def test_two_refused_blocks_under_one_name_are_one_row(tmp_path):
    refused = AdoptedCommittee("Housing", 3, (), PROBLEM_SIZE_MISMATCH)
    store = _store(tmp_path, {_ONE: b"one"})
    rows = journal.journal_officer_rows(
        store, **_parser({b"one": (_adopted(refused, refused), None)})
    )
    assert [(r["committee_name"], r["refusal"]) for r in rows] == [
        ("Housing", journal.REFUSAL_LISTED_TWICE)
    ]
