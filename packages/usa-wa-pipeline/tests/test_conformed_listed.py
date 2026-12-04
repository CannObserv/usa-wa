"""Listed officers (#678): a directory edition's printed names → WSL ids, exact or refused."""

from __future__ import annotations

from typing import Any

import pytest

from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_VICE_CHAIR,
)
from usa_wa_pipeline.conformed import listed
from usa_wa_pipeline.conformed.adopted import PRINTED_NAME_ALIASES
from usa_wa_pipeline.conformed.listed import ListingReport, list_officers
from usa_wa_pipeline.conformed.printed_names import name_key

pytestmark = pytest.mark.usefixtures("no_dns")

_EDITION = "1995-telephone-directory"
_WIRE = "legdir:1995-telephone-directory:aaaaaaaaaaaa"


def _staged(**over: Any) -> dict[str, Any]:
    row = {
        "edition": _EDITION,
        "chamber": "Senate",
        "printed_year": 1995,
        "biennium": "1995-96",
        "committee_name": "Ways & Means",
        "committee_size": 9,
        "printed_name": "Rinehart",
        "surname": "Rinehart",
        "initials": None,
        "position": "Chair",
        "officer_kind": KIND_COMMITTEE_CHAIR,
        "qualifier": None,
        "qualifier_slug": None,
        "refusal": None,
        "membership_type": "principal",
        "unplaced_line": None,
        "source": "usa_wa_legislature_directory",
        "resource_id": _WIRE,
    }
    row.update(over)
    return row


def _sponsor(member_id, agency, first, last, biennium="1995-96"):
    return {
        "biennium": biennium,
        "member_id": member_id,
        "agency": agency,
        "first_name": first,
        "last_name": last,
    }


def _committee(committee_id, agency, name, biennium="1995-96"):
    return {"biennium": biennium, "committee_id": committee_id, "agency": agency, "name": name}


SPONSORS = [
    _sponsor("362", "Senate", "Nita", "Rinehart"),
    _sponsor("400", "Senate", "Sid", "Snyder"),
    _sponsor("198", "House", "Jim", "Horn"),
    _sponsor("406", "House", "Duane", "Sommers"),
    _sponsor("407", "House", "Helen", "Sommers"),
]
COMMITTEES = [
    _committee("456", "Senate", "Ways & Means"),
    _committee("209", "Senate", "Rules"),
    _committee("1626", "House", "Ag/Ecology"),
    _committee("875", "House", "Appropriations"),
]


def _list(*rows, report=None):
    return list_officers(rows, sponsors=SPONSORS, committees=COMMITTEES, report=report)


def test_a_listed_officer_joins_its_committee_and_member_ids():
    (row,) = _list(_staged())
    assert (row["committee_id"], row["member_id"], row["officer_kind"]) == (
        "456",
        "362",
        KIND_COMMITTEE_CHAIR,
    )
    assert (row["edition"], row["biennium"], row["source"], row["resource_id"]) == (
        _EDITION,
        "1995-96",
        "usa_wa_legislature_directory",
        _WIRE,
    )


def test_a_committee_named_as_the_edition_prints_it_joins_through_the_curated_map():
    """1995 House prints ``Agriculture & Ecology``; WSL's 1995-96 roster, ``Ag/Ecology``."""
    row = _staged(
        chamber="House",
        committee_name="Agriculture & Ecology",
        printed_name="Horn",
        surname="Horn",
    )
    (joined,) = _list(row)
    assert joined["committee_id"] == "1626"


def test_an_ocr_reading_of_a_surname_joins_through_the_curated_aliases():
    """The 1995 House prints ``Horn`` as the OCR reads it, ``Hom``."""
    row = _staged(
        chamber="House", committee_name="Appropriations", printed_name="Hom", surname="Hom"
    )
    (joined,) = _list(row)
    assert joined["member_id"] == "198"


def test_a_surname_two_members_share_with_no_initial_is_refused():
    report = ListingReport()
    row = _staged(
        chamber="House",
        committee_name="Appropriations",
        printed_name="Sommers",
        surname="Sommers",
    )
    assert _list(row, report=report) == []
    assert report.refusals[0]["reason"] == listed.REFUSAL_NAME_AMBIGUOUS


def test_the_senate_rules_chair_is_the_presiding_officer_however_it_reads():
    """``'Lt. Gov. Owen`` (2003, 2004) stages unreadable; it is refused as the presiding
    officer all the same, never as an unreadable name."""
    report = ListingReport()
    unreadable = _staged(
        committee_name="Rules",
        printed_name="'Lt. Gov. Owen",
        surname=None,
        refusal="entry_unreadable",
    )
    printed = _staged(committee_name="Rules", printed_name="Pritchard", surname="Pritchard")
    assert _list(unreadable, printed, report=report) == []
    assert [r["reason"] for r in report.refusals] == [listed.REFUSAL_PRESIDING_OFFICER] * 2


def test_a_staged_refusal_is_kept_and_a_cabinet_counted_apart():
    report = ListingReport()
    refused = _staged(officer_kind=None, refusal="size_mismatch", printed_name=None)
    cabinet = _staged(officer_kind=None, refusal="not_an_officer")
    assert _list(refused, cabinet, report=report) == []
    assert [r["reason"] for r in report.refusals] == ["size_mismatch"]
    assert report.excluded[_EDITION] == 1
    assert report.staged[_EDITION] == 1


def test_an_unplaced_line_and_a_list_unread_are_refused_by_their_own_names():
    report = ListingReport()
    line = _staged(
        committee_name=None,
        printed_name=None,
        officer_kind=None,
        refusal="line_unplaced",
        unplaced_line="Housing (B)-Nelson, Chair;",
    )
    unread = {**{k: None for k in _staged()}, "edition": "1996-x", "refusal": "list_unread"}
    assert _list(line, unread, report=report) == []
    assert [r["reason"] for r in report.refusals] == ["line_unplaced", "list_unread"]


def test_the_report_counts_per_edition():
    report = ListingReport()
    _list(
        _staged(),
        _staged(
            officer_kind=KIND_COMMITTEE_VICE_CHAIR,
            printed_name="Snyder",
            surname="Snyder",
            committee_name="No Such",
        ),
        report=report,
    )
    counters = report.counters()
    assert counters["editions"][_EDITION]["staged"] == 2
    assert counters["editions"][_EDITION]["joined"] == 1
    assert counters["editions"][_EDITION]["refused"] == {listed.REFUSAL_COMMITTEE_NOT_LISTED: 1}
    assert counters["refused"] == 1


def test_every_curated_committee_key_is_a_folded_name():
    for biennium, chamber, key in listed.DIRECTORY_COMMITTEES:
        assert chamber in ("House", "Senate")
        assert name_key(key.replace("-", " ")) == key


def test_the_curated_aliases_carry_every_rename_the_journals_carry():
    assert PRINTED_NAME_ALIASES.items() <= listed.DIRECTORY_NAME_ALIASES.items()
