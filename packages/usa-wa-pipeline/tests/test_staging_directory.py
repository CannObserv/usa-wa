"""Telephone directory staging (#678): each edition's printed committee officers, names only."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import yaml

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.leg_documents.directory_officers import (
    PROBLEM_ENTRY_UNREADABLE,
    PROBLEM_SIZE_MISMATCH,
    DirectoryEdition,
    DirectoryList,
    ListedCommittee,
    ListedEntry,
)
from usa_wa_pipeline import PROJECT_DIR
from usa_wa_pipeline.staging import directory

pytestmark = pytest.mark.usefixtures("no_dns")

_SLUG = "usa_wa_legislature_directory"
_1995 = "legdir:1995-telephone-directory:aaaaaaaaaaaa"
_1996 = "legdir:1996-telephone-directory:bbbbbbbbbbbb"
_1990 = "legdir:1990-telephone-directory:cccccccccccc"


def _entry(surname, position=None, initials=None, problem=None):
    printed = surname if initials is None else f"{initials}. {surname}"
    return ListedEntry(printed, surname, initials, position, problem)


_RULES = ListedCommittee(
    "Rules",
    4,
    (
        _entry("Pritchard", "Chair"),
        _entry("Wojahn", "Vice Chair"),
        _entry("Anderson", "Ranking Minority Member", "C"),
        _entry("Bauer"),
    ),
)
_WAYS = ListedCommittee(
    "Ways and Means",
    3,
    (
        _entry("Rinehart", "Chair"),
        _entry("Spanel", "Vice Chair, Capital Budget"),
        _entry("Hargrove", "**"),
    ),
)


def _edition(*lists: DirectoryList) -> DirectoryEdition:
    return DirectoryEdition(tuple(lists))


def _list(*committees, chamber="Senate", year=1995, unplaced=()):
    return DirectoryList(chamber, year, tuple(committees), tuple(unplaced))


def _store(tmp_path, wires: dict[str, bytes]) -> RawStore:
    store = RawStore(tmp_path, _SLUG)
    for minute, (resource_id, wire) in enumerate(wires.items()):
        run = store.open_run()
        run.record(
            resource_id, wire, url="u", fetched_at=datetime(2026, 12, 1, 15, minute, tzinfo=UTC)
        )
        run.close()
    return store


def _reader(readings: dict[bytes, DirectoryEdition | None]):
    """The reader over canned readings, recording which wires it was asked to read."""
    asked: list[bytes] = []

    def read(wire, *, legends=None, ocr_stars=None):
        asked.append(wire)
        return readings[wire]

    read.asked = asked  # type: ignore[attr-defined]
    return read


def _rows(tmp_path, wires, readings):
    read = _reader(readings)
    return directory.directory_officer_rows(_store(tmp_path, wires), read=read), read


def test_an_empty_store_stages_nothing(tmp_path):
    assert directory.directory_officer_rows(RawStore(tmp_path, _SLUG), read=_reader({})) == []


def test_one_row_per_printed_officer_and_none_for_a_plain_member(tmp_path):
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(_RULES))})
    assert [(r["printed_name"], r["officer_kind"]) for r in rows] == [
        ("Pritchard", "committee-chair"),
        ("Wojahn", "committee-vice-chair"),
        ("C. Anderson", "committee-ranking-member"),
    ]
    first = rows[0]
    assert first["edition"] == "1995-telephone-directory"
    printed = (first["chamber"], first["printed_year"], first["biennium"])
    assert printed == ("Senate", 1995, "1995-96")
    assert (first["committee_name"], first["committee_size"]) == ("Rules", 4)
    assert first["membership_type"] == "principal" and first["refusal"] is None
    assert (first["source"], first["resource_id"]) == (_SLUG, _1995)
    assert rows[2]["initials"] == "C" and rows[2]["surname"] == "Anderson"


def test_an_even_years_edition_stages_into_its_biennium(tmp_path):
    rows, _ = _rows(tmp_path, {_1996: b"b"}, {b"b": _edition(_list(_RULES, year=1996))})
    assert {r["biennium"] for r in rows} == {"1995-96"}


def test_a_qualified_title_keys_as_cas_keys_it(tmp_path):
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(_WAYS))})
    vice = rows[1]
    assert (vice["officer_kind"], vice["qualifier"], vice["qualifier_slug"]) == (
        "committee-vice-chair",
        "Capital Budget",
        "capital-budget",
    )


def test_stars_no_legend_explains_are_refused_as_an_unrecognized_title(tmp_path):
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(_WAYS))})
    assert (rows[2]["position"], rows[2]["refusal"], rows[2]["officer_kind"]) == (
        "**",
        "title_unrecognized",
        None,
    )


def test_a_budget_cabinet_is_staged_as_no_officer(tmp_path):
    cabinet = ListedCommittee("Ways & Means", 1, (_entry("Mullet", "Capital Budget Cabinet"),))
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(cabinet))})
    assert rows[0]["refusal"] == "not_an_officer"


def test_a_refused_block_stages_one_row_naming_it(tmp_path):
    refused = ListedCommittee("Housing", 8, (), PROBLEM_SIZE_MISMATCH)
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(refused))})
    assert [(r["committee_name"], r["printed_name"], r["refusal"]) for r in rows] == [
        ("Housing", None, "size_mismatch")
    ]


def test_an_unreadable_officer_stages_with_its_title_and_refusal(tmp_path):
    garbled = ListedCommittee(
        "Education", 2, (ListedEntry("R~Sil", None, None, "Chair", PROBLEM_ENTRY_UNREADABLE),)
    )
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(garbled))})
    (row,) = rows
    assert (row["printed_name"], row["position"], row["officer_kind"], row["refusal"]) == (
        "R~Sil",
        "Chair",
        "committee-chair",
        "entry_unreadable",
    )


def test_an_unplaced_line_stages_one_row_naming_it(tmp_path):
    listed = _list(_RULES, unplaced=("Housing (B)-Nelson, Chair;",))
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(listed)})
    unplaced = rows[-1]
    assert (unplaced["committee_name"], unplaced["unplaced_line"], unplaced["refusal"]) == (
        None,
        "Housing (B)-Nelson, Chair;",
        "line_unplaced",
    )


def test_a_list_with_no_chamber_or_no_year_stages_its_officers_refused(tmp_path):
    rows, _ = _rows(
        tmp_path,
        {_1995: b"a"},
        {b"a": _edition(_list(_RULES, chamber=None), _list(_WAYS, year=None))},
    )
    assert {r["refusal"] for r in rows[:3]} == {"chamber_unread"}
    assert {r["refusal"] for r in rows[3:5]} == {"year_unread"}
    assert rows[3]["biennium"] is None


def test_an_edition_that_reads_no_list_stages_one_row_naming_it(tmp_path):
    rows, _ = _rows(tmp_path, {_1995: b"a", _1996: b"b"}, {b"a": None, b"b": _edition()})
    assert [(r["edition"], r["refusal"], r["committee_name"]) for r in rows] == [
        ("1995-telephone-directory", "list_unread", None),
        ("1996-telephone-directory", "list_unread", None),
    ]


def test_a_name_listed_twice_under_one_title_is_one_row_refused(tmp_path):
    twice = ListedCommittee("Rules", 2, (_entry("Owen", "Chair"), _entry("Owen", "Chair")))
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(twice))})
    assert [(r["printed_name"], r["refusal"]) for r in rows] == [("Owen", "listed_twice")]


def test_an_edition_before_the_floor_is_never_read(tmp_path):
    """#681 reads 1929 → 1990; this part reads the editions labelled 1991 on."""
    rows, read = _rows(tmp_path, {_1990: b"c", _1995: b"a"}, {b"a": _edition(_list(_RULES))})
    assert read.asked == [b"a"]
    assert {r["edition"] for r in rows} == {"1995-telephone-directory"}


def test_the_reader_is_handed_the_editions_curated_legends(tmp_path):
    seen = []

    def read(wire, *, legends=None, ocr_stars=None):
        seen.append((legends, ocr_stars))
        return _edition()

    directory.directory_officer_rows(
        _store(tmp_path, {"legdir:2019-telephone-directory:dddddddddddd": b"d"}), read=read
    )
    assert seen[0][0]["Senate"][6] == "Asst. Ranking Member, Energy & Technology"


def test_the_reader_is_handed_the_editions_curated_ocr_readings_of_stars(tmp_path):
    seen = []

    def read(wire, *, legends=None, ocr_stars=None):
        seen.append(ocr_stars)
        return _edition()

    directory.directory_officer_rows(
        _store(tmp_path, {"legdir:1993-telephone-directory:eeeeeeeeeeee": b"e"}), read=read
    )
    assert seen == [{"House": {"'": 1, '"': 1, '""': 2, "..": 2, "...": 2}}]


def test_an_unreadable_name_with_no_title_stages_refused_never_dropped(tmp_path):
    """Its title may be the stars the OCR garbled with it (1993 House ``"5ehlin``): a name
    that reads as no name is counted, never taken for a plain member."""
    garbled = ListedCommittee(
        "Capital Budget",
        2,
        (
            _entry("Wang", "Chair"),
            ListedEntry('"5ehlin', None, None, None, PROBLEM_ENTRY_UNREADABLE),
        ),
    )
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(garbled))})
    assert [(r["printed_name"], r["position"], r["refusal"]) for r in rows] == [
        ("Wang", "Chair", None),
        ('"5ehlin', None, "entry_unreadable"),
    ]


def test_the_schema_yml_accepts_every_refusal():
    """dbt's accepted_values on refusal is the module's own list."""
    schema = yaml.safe_load((PROJECT_DIR / "models" / "staging" / "schema.yml").read_text())
    (model,) = [m for m in schema["models"] if m["name"] == "stg_directory_committee_officers"]
    (refusal,) = [c for c in model["columns"] if c["name"] == "refusal"]
    (accepted,) = [t["accepted_values"] for t in refusal["data_tests"] if "accepted_values" in t]
    assert accepted["arguments"]["values"] == list(directory.REFUSALS)


def test_a_list_with_no_chamber_refuses_its_unreadable_names_as_unread_chamber(tmp_path):
    garbled = ListedCommittee(
        "Olympia. (3", 1, (ListedEntry("786-7922 SKINNER", None, None, None, "entry_unreadable"),)
    )
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(garbled, chamber=None))})
    assert [r["refusal"] for r in rows] == ["chamber_unread"]


def test_one_name_under_one_title_in_two_lists_of_an_edition_is_one_row_refused(tmp_path):
    """The model's key is per edition: a chamber printed twice (two runs) holds one key once."""
    owen = ListedCommittee("Rules", 1, (_entry("Owen", "Chair"),))
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(_list(owen), _list(owen))})
    assert [(r["printed_name"], r["refusal"]) for r in rows] == [("Owen", "listed_twice")]


def test_a_refused_block_or_unplaced_line_printed_twice_keeps_its_own_refusal(tmp_path):
    refused = ListedCommittee("Housing", 8, (), PROBLEM_SIZE_MISMATCH)
    one = _list(refused, unplaced=("Housing (B)-Nelson, Chair;",))
    rows, _ = _rows(tmp_path, {_1995: b"a"}, {b"a": _edition(one, one)})
    assert [r["refusal"] for r in rows] == ["size_mismatch", "line_unplaced"]
