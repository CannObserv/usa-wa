"""CAS signer titles → officer kinds (#650): tolerant tokens, never an exact string."""

from __future__ import annotations

import pytest

from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_RANKING_MEMBER,
    KIND_COMMITTEE_VICE_CHAIR,
)
from usa_wa_adapter_legislature.committee_actions.officers import (
    Title,
    UnrecognizedTitle,
    classify_position,
    signatures,
)


@pytest.mark.parametrize(
    ("position", "kind", "qualifier"),
    [
        ("Chair", KIND_COMMITTEE_CHAIR, None),
        ("Vice Chair", KIND_COMMITTEE_VICE_CHAIR, None),
        ("Vice-Chair", KIND_COMMITTEE_VICE_CHAIR, None),
        ("Ranking Minority Member", KIND_COMMITTEE_RANKING_MEMBER, None),
        ("Ranking Member, Operating", KIND_COMMITTEE_RANKING_MEMBER, "Operating"),
        ("Assistant Ranking Minority Member", KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER, None),
        (
            "Assistant Ranking Member, Capital",
            KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
            "Capital",
        ),
        ("Vice Chair, Early Learning & K-12", KIND_COMMITTEE_VICE_CHAIR, "Early Learning & K-12"),
        ("vice chair,  operating   budget ", KIND_COMMITTEE_VICE_CHAIR, "operating budget"),
        ("CHAIR", KIND_COMMITTEE_CHAIR, None),
        # the day-one Journals abbreviate it (#675): the same title, never a new one
        ("Asst. Ranking Minority Member", KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER, None),
        (
            "Asst. Ranking Member, Operating",
            KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
            "Operating",
        ),
    ],
)
def test_a_title_is_its_kind_and_its_qualifier(position, kind, qualifier):
    assert classify_position(position) == Title(kind=kind, qualifier=qualifier)


@pytest.mark.parametrize("position", ["Member", "member", " Member "])
def test_a_plain_member_is_no_officer(position):
    assert classify_position(position) == Title(kind=None, qualifier=None)


@pytest.mark.parametrize(
    "position",
    ["Co-Secretary", "Secretary", "", None, "Former Chair", "Ranking Chair", "Member, X"],
)
def test_an_unknown_title_is_refused_never_guessed(position):
    with pytest.raises(UnrecognizedTitle):
        classify_position(position)


def _action(recommendations):
    return {"CommitteeRecommendations": {"CommitteeRecommendation": recommendations}}


def test_signatures_flatten_every_report():
    action = _action(
        [
            {"Signatures": {"Signature": [{"MemberId": 1}, {"MemberId": 2}]}},
            {"Signatures": {"Signature": {"MemberId": 3}}},  # zeep: one child is a dict
            {"Signatures": None},
        ]
    )
    assert [s["MemberId"] for s in signatures(action)] == [1, 2, 3]


def test_an_action_with_no_report_has_no_signature():
    assert list(signatures({"CommitteeRecommendations": None})) == []
    assert list(signatures(_action({"Signatures": {"Signature": [{"MemberId": 9}]}}))) == [
        {"MemberId": 9}
    ]


# ---- the titles the full build refused (owner, 2026-12-03: "go with your recommendations,
# qualified co-chair roles") ------------------------------------------------------------


@pytest.mark.parametrize(
    ("position", "kind", "qualifier"),
    [
        ("1st Vice Chair", KIND_COMMITTEE_VICE_CHAIR, "1st"),
        ("2nd Vice Chair", KIND_COMMITTEE_VICE_CHAIR, "2nd"),
        ("Second Vice Chair", KIND_COMMITTEE_VICE_CHAIR, "Second"),
        ("Co-Chair", KIND_COMMITTEE_CHAIR, "Co"),
        ("Vice Co-Chair", KIND_COMMITTEE_VICE_CHAIR, "Co"),
        ("co chair", KIND_COMMITTEE_CHAIR, "co"),
        ("Capital Budget Chair", KIND_COMMITTEE_CHAIR, "Capital Budget"),
    ],
)
def test_a_prefixed_title_is_its_kind_qualified_by_the_prefix(position, kind, qualifier):
    """A numbered vice chair, a co-chair and a curated budget prefix are each a qualified
    title — its own role, the qualifier as the source prints it."""
    assert classify_position(position) == Title(kind=kind, qualifier=qualifier)


def test_an_acting_chair_is_a_chair_held_acting():
    assert classify_position("Acting Chair") == Title(
        kind=KIND_COMMITTEE_CHAIR, qualifier=None, membership_type="acting"
    )
    assert classify_position("Acting Vice Chair, Operating") == Title(
        kind=KIND_COMMITTEE_VICE_CHAIR, qualifier="Operating", membership_type="acting"
    )


@pytest.mark.parametrize("position", ["Budget Leadership Cabinet", "Capital Budget Cabinet"])
def test_a_cabinet_is_no_officer_and_says_so(position):
    """A caucus's budget negotiators sign as a cabinet, not under a committee title: excluded
    by decision, so not a refusal — and not silently skipped like a member."""
    title = classify_position(position)
    assert title.kind is None and title.excluded


@pytest.mark.parametrize(
    "position",
    [
        "Co-Chair, Operating",  # a prefix and a suffix qualifier at once: never seen, never guessed
        "Former Chair",
        "Operating Chair",  # not a curated prefix
        "3rd Chair",  # an ordinal ranks vice chairs only
        "Acting Member",
        "Acting",
        "Cabinet Chair",
    ],
)
def test_the_new_forms_still_refuse_what_they_do_not_name(position):
    with pytest.raises(UnrecognizedTitle):
        classify_position(position)


def test_a_plain_member_is_neither_excluded_nor_acting():
    assert classify_position("Member") == Title(kind=None, qualifier=None)
