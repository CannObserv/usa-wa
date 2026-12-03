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
    ],
)
def test_a_title_is_its_kind_and_its_qualifier(position, kind, qualifier):
    assert classify_position(position) == Title(kind=kind, qualifier=qualifier)


@pytest.mark.parametrize("position", ["Member", "member", " Member "])
def test_a_plain_member_is_no_officer(position):
    assert classify_position(position) == Title(kind=None, qualifier=None)


@pytest.mark.parametrize(
    "position", ["Co-Chair", "Secretary", "", None, "Former Chair", "Ranking Chair", "Member, X"]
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
