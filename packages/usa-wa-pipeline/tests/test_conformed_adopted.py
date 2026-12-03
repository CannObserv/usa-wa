"""Adopted officers (#675): a Journal's printed names → WSL ids, joined exactly or refused."""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd
import pytest

from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_VICE_CHAIR,
)
from usa_wa_pipeline.conformed import adopted
from usa_wa_pipeline.conformed.adopted import AdoptionReport, adopt_officers

CURRENT = "2025-26"
_DAY = date(2025, 1, 13)
_WIRE = "legjournal:sj_25_001:d7e025565c75"


def _staged(**over: Any) -> dict[str, Any]:
    row = {
        "journal": "sj_25_001",
        "chamber": "Senate",
        "biennium": CURRENT,
        "adopted_on": _DAY,
        "committee_name": "Law & Justice",
        "committee_size": 9,
        "printed_name": "Dhingra",
        "surname": "Dhingra",
        "initials": None,
        "position": "Chair",
        "officer_kind": KIND_COMMITTEE_CHAIR,
        "qualifier": None,
        "qualifier_slug": None,
        "refusal": None,
        "membership_type": "principal",
        "revisions": 3,
        "latest_issue": True,
        "source": "usa_wa_legislature_journal",
        "resource_id": _WIRE,
    }
    row.update(over)
    if "surname" not in over and "printed_name" in over and over["printed_name"]:
        row["surname"] = over["printed_name"].split(",")[0]
    return row


def _house(**over: Any) -> dict[str, Any]:
    return _staged(
        journal="hj_25_001",
        chamber="House",
        resource_id="legjournal:hj_25_001:8c6b86077669",
        **over,
    )


def _sponsor(member_id: str, agency: str, first: str | None, last: str | None, biennium=CURRENT):
    return {
        "biennium": biennium,
        "member_id": member_id,
        "agency": agency,
        "first_name": first,
        "last_name": last,
    }


def _committee(committee_id: str, agency: str, name: str, biennium: str = CURRENT):
    return {"biennium": biennium, "committee_id": committee_id, "agency": agency, "name": name}


SPONSORS = [
    _sponsor("28022", "Senate", "Manka", "Dhingra"),
    _sponsor("29090", "Senate", "Claire", "Wilson"),
    _sponsor("31537", "Senate", "Jeff", "Wilson"),
    _sponsor("27975", "Senate", "Javier", "Valdez"),
    _sponsor("972", "Senate", "Steve", "Conway"),
    _sponsor("27290", "Senate", "Rebecca", "Saldaña"),
    _sponsor("20760", "House", "Michelle", "Valdez"),
    _sponsor("35410", "House", "Victoria", "Hunt"),
    _sponsor("35410", "Senate", "Victoria", "Hunt"),
    _sponsor("15817", "House", "Laurie", "Jinkins"),
    _sponsor("15736", "House", "Cindy", "Ryu"),
    # a name-blanked stub lists no one
    _sponsor("99999", "Senate", " ", None),
]
COMMITTEES = [
    _committee("17548", "Senate", "Law & Justice"),
    _committee("29195", "Senate", "Business, Trade & Economic Development"),
    _committee("209", "Senate", "Rules"),
    _committee("28244", "Senate", "Labor & Commerce"),
    _committee("31652", "House", "Rules"),
    _committee("31644", "House", "Health Care & Wellness"),
    _committee("31632", "House", "Technology, Economic Development, & Veterans"),
]


def _adopt(rows, *, sponsors=SPONSORS, committees=COMMITTEES):
    report = AdoptionReport()
    return adopt_officers(rows, sponsors=sponsors, committees=committees, report=report), report


def _refusal(row, **kwargs) -> dict[str, Any]:
    joined, report = _adopt([row], **kwargs)
    assert joined == []
    [refusal] = report.refusals
    return refusal


def test_a_printed_officer_joins_its_committee_and_member_by_id():
    [row], report = _adopt([_staged()])
    assert row == {
        "biennium": CURRENT,
        "committee_id": "17548",
        "committee_agency": "Senate",
        "committee_name": "Law & Justice",
        "member_id": "28022",
        "name": "Dhingra",
        "position": "Chair",
        "officer_kind": KIND_COMMITTEE_CHAIR,
        "qualifier": None,
        "qualifier_slug": None,
        "membership_type": "principal",
        "adopted_on": _DAY,
        "journal": "sj_25_001",
        "source": "usa_wa_legislature_journal",
        "resource_id": _WIRE,
    }
    assert report.counters()["journals"]["sj_25_001"]["joined"] == 1


def test_printed_initials_tell_two_members_apart():
    rows = [
        _staged(
            printed_name="Wilson, C.",
            initials="C",
            committee_name="Rules",
            position="Vice Chair",
            officer_kind=KIND_COMMITTEE_VICE_CHAIR,
        ),
        _staged(printed_name="Wilson, J.", initials="J"),
    ]
    joined, _ = _adopt(rows)
    assert [r["member_id"] for r in joined] == ["29090", "31537"]


def test_a_surname_two_members_share_with_no_initial_is_refused_never_guessed():
    refusal = _refusal(_staged(printed_name="Wilson"))
    assert refusal["reason"] == adopted.REFUSAL_NAME_AMBIGUOUS
    assert (refusal["journal"], refusal["committee_name"], refusal["printed_name"]) == (
        "sj_25_001",
        "Law & Justice",
        "Wilson",
    )


def test_an_initial_no_member_carries_is_refused():
    refusal = _refusal(_staged(printed_name="Wilson, K.", initials="K"))
    assert refusal["reason"] == adopted.REFUSAL_MEMBER_NOT_LISTED


def test_an_initial_is_checked_even_where_the_surname_is_alone():
    refusal = _refusal(_staged(printed_name="Dhingra, Q.", initials="Q"))
    assert refusal["reason"] == adopted.REFUSAL_MEMBER_NOT_LISTED


def test_the_join_never_crosses_chambers_or_bienniums():
    # Senator Javier Valdez shares a surname with Representative Michelle Valdez
    [row], _ = _adopt([_house(printed_name="Valdez", committee_name="Health Care & Wellness")])
    assert row["member_id"] == "20760"
    assert _refusal(_house(printed_name="Dhingra", committee_name="Rules"))["reason"] == (
        adopted.REFUSAL_MEMBER_NOT_LISTED
    )
    earlier = _staged(biennium="2023-24")
    assert _refusal(earlier)["reason"] == adopted.REFUSAL_COMMITTEE_NOT_LISTED


def test_a_surname_folds_case_accents_and_punctuation_only():
    [row], _ = _adopt([_staged(printed_name="SALDANA", committee_name="Labor & Commerce")])
    assert row["member_id"] == "27290"


def test_a_committee_name_folds_case_spacing_and_punctuation_only():
    row = _house(printed_name="Ryu", committee_name="Technology,  Economic Development & VETERANS")
    [joined], _ = _adopt([row])
    assert joined["committee_id"] == "31632"


def test_a_committee_renamed_after_day_one_joins_by_its_curated_day_one_name():
    """WSL lists the Senate committee by today's name; the Journal by day one's (#675)."""
    row = _staged(committee_name="Business, Financial Services & Trade")
    [joined], _ = _adopt([row])
    assert joined["committee_id"] == "29195"
    # the curated name is that biennium's and that chamber's alone
    assert _refusal(_house(printed_name="Ryu", committee_name=row["committee_name"]))["reason"] == (
        adopted.REFUSAL_COMMITTEE_NOT_LISTED
    )


def test_a_curated_committee_the_roster_no_longer_lists_is_refused():
    committees = [c for c in COMMITTEES if c["committee_id"] != "29195"]
    refusal = _refusal(
        _staged(committee_name="Business, Financial Services & Trade"), committees=committees
    )
    assert refusal["reason"] == adopted.REFUSAL_COMMITTEE_NOT_LISTED


def test_a_committee_no_roster_names_is_refused_by_name():
    refusal = _refusal(_staged(committee_name="Fisheries"))
    assert (refusal["reason"], refusal["committee_name"]) == (
        adopted.REFUSAL_COMMITTEE_NOT_LISTED,
        "Fisheries",
    )


def test_two_committees_under_one_folded_name_are_refused():
    committees = [*COMMITTEES, _committee("17549", "Senate", "LAW AND JUSTICE")]
    refusal = _refusal(_staged(), committees=committees)
    assert refusal["reason"] == adopted.REFUSAL_COMMITTEE_AMBIGUOUS


def test_a_member_renamed_after_day_one_joins_by_the_curated_printed_name():
    """`Caldier` is WSL member 20760, whom the sponsors wire now lists as Valdez (#675)."""
    row = _house(printed_name="Caldier", committee_name="Health Care & Wellness")
    [joined], _ = _adopt([row])
    assert (joined["member_id"], joined["name"]) == ("20760", "Caldier")
    # the alias is that biennium's and that chamber's alone
    senate = _staged(printed_name="Caldier")
    assert _refusal(senate)["reason"] == adopted.REFUSAL_MEMBER_NOT_LISTED


def test_an_alias_to_a_member_the_chamber_no_longer_lists_is_refused():
    sponsors = [s for s in SPONSORS if s["member_id"] != "20760"]
    row = _house(printed_name="Caldier", committee_name="Health Care & Wellness")
    assert _refusal(row, sponsors=sponsors)["reason"] == adopted.REFUSAL_MEMBER_NOT_LISTED


def test_an_alias_beside_a_listed_member_of_that_name_is_ambiguous():
    sponsors = [*SPONSORS, _sponsor("40000", "House", "Pat", "Caldier")]
    row = _house(printed_name="Caldier", committee_name="Health Care & Wellness")
    assert _refusal(row, sponsors=sponsors)["reason"] == adopted.REFUSAL_NAME_AMBIGUOUS


def test_the_senate_rules_chair_is_the_presiding_officer_whoever_is_printed():
    """The Lt. Governor chairs Senate Rules (Senate Rule 50) and is no senator (#479, #644):
    the adopted chair is refused by rule, so a senator sharing the name can never take it."""
    heck = _staged(printed_name="Heck", committee_name="Rules")
    assert _refusal(heck)["reason"] == adopted.REFUSAL_PRESIDING_OFFICER
    sponsors = [*SPONSORS, _sponsor("50000", "Senate", "Dana", "Heck")]
    assert _refusal(heck, sponsors=sponsors)["reason"] == adopted.REFUSAL_PRESIDING_OFFICER


def test_the_other_senate_rules_officers_and_the_house_rules_chair_join():
    rows = [
        _staged(printed_name="Conway", committee_name="Rules", position="Vice Chair",
                officer_kind=KIND_COMMITTEE_VICE_CHAIR),
        _house(printed_name="Jinkins", committee_name="Rules"),
    ]  # fmt: skip
    joined, _ = _adopt(rows)
    assert [(r["committee_id"], r["member_id"]) for r in joined] == [
        ("209", "972"),
        ("31652", "15817"),
    ]


@pytest.mark.parametrize("reason", ["title_unrecognized", "size_mismatch", "date_conflict"])
def test_a_row_staged_refused_keeps_its_reason(reason):
    row = _staged(officer_kind=None, membership_type=None, refusal=reason)
    assert _refusal(row)["reason"] == reason


def test_a_refused_block_is_named_by_its_committee():
    row = _staged(
        printed_name=None, surname=None, position=None, officer_kind=None, refusal="size_mismatch"
    )
    refusal = _refusal(row)
    assert (refusal["committee_name"], refusal["printed_name"]) == ("Law & Justice", None)


def test_a_title_that_is_no_officer_is_excluded_not_refused():
    joined, report = _adopt([_staged(officer_kind=None, refusal="not_an_officer")])
    assert joined == [] and report.refusals == []
    assert report.counters()["journals"]["sj_25_001"] == {
        "staged": 0,
        "joined": 0,
        "dated": 0,
        "journal_only": 0,
        "kept_observed": 0,
        "refused": {},
        "excluded": 1,
    }


def test_the_report_counts_each_journal_and_names_every_refusal():
    rows = [
        _staged(),
        _staged(printed_name="Heck", committee_name="Rules"),
        _house(printed_name="Jinkins", committee_name="Rules"),
    ]
    _, report = _adopt(rows)
    counters = report.counters()
    assert counters["staged"] == 3 and counters["joined"] == 2 and counters["refused"] == 1
    assert counters["journals"]["sj_25_001"]["refused"] == {adopted.REFUSAL_PRESIDING_OFFICER: 1}
    assert counters["journals"]["hj_25_001"]["joined"] == 1
    assert [r["printed_name"] for r in counters["refusals"]] == ["Heck"]


def test_the_report_names_at_most_a_sample_and_counts_every_refusal():
    rows = [_staged(printed_name=f"Nobody{n}") for n in range(30)]
    _, report = _adopt(rows)
    counters = report.counters(sample=20)
    assert counters["refused"] == 30 and len(counters["refusals"]) == 20


def test_a_journal_read_from_an_earlier_issue_is_named():
    rows = [_staged(latest_issue=False), _house(printed_name="Jinkins", committee_name="Rules")]
    _, report = _adopt(rows)
    assert report.counters()["not_latest"] == ["sj_25_001"]


def test_a_dbt_frames_nulls_read_as_absent():
    """A dbt frame hands NaN for a null VARCHAR and a Timestamp for a DATE."""
    nan = float("nan")
    row = _staged(
        initials=nan, qualifier=nan, qualifier_slug=nan, refusal=nan, adopted_on=pd.Timestamp(_DAY)
    )
    [joined], _ = _adopt([row])
    assert joined["qualifier_slug"] is None and joined["adopted_on"] == _DAY
