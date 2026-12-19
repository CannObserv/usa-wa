"""The joins a printed officer list shares (#675, #678): exact or refused, never fuzzy."""

from __future__ import annotations

from usa_wa_pipeline.conformed import printed_names

_COMMITTEES = printed_names.committee_index(
    [
        {"biennium": "1995-96", "agency": "Senate", "committee_id": "7", "name": "Rules"},
        {"biennium": "1995-96", "agency": "Senate", "committee_id": "8", "name": "Ways & Means"},
    ]
)
_MEMBERS = printed_names.member_index(
    [
        {
            "biennium": "1995-96",
            "agency": "Senate",
            "member_id": "1",
            "last_name": "Smith",
            "first_name": "Linda",
        },
        {
            "biennium": "1995-96",
            "agency": "Senate",
            "member_id": "2",
            "last_name": "Smith",
            "first_name": "Adam",
        },
    ]
)


def _row(**cells):
    return {"biennium": "1995-96", "chamber": "Senate", **cells}


def test_a_committee_joins_on_its_folded_name():
    row = _row(committee_name="WAYS AND MEANS")
    assert printed_names.committee_for(row, _COMMITTEES, curated={}) == ("8", None)


def test_a_curated_name_joins_only_the_id_it_names_where_listed():
    row = _row(committee_name="Ways and Means Committee")
    key = ("1995-96", "Senate", "ways-and-means-committee")
    assert printed_names.committee_for(row, _COMMITTEES, curated={key: "8"}) == ("8", None)
    assert printed_names.committee_for(row, _COMMITTEES, curated={key: "99"}) == (
        None,
        printed_names.REFUSAL_COMMITTEE_NOT_LISTED,
    )


def test_a_surname_two_members_share_needs_the_printed_initial():
    assert printed_names.member_for(_row(surname="Smith"), _MEMBERS, aliases={}) == (
        None,
        printed_names.REFUSAL_NAME_AMBIGUOUS,
    )
    assert printed_names.member_for(_row(surname="Smith", initials="L"), _MEMBERS, aliases={}) == (
        "1",
        None,
    )


def test_only_senate_rules_chair_is_the_presiding_officers():
    chair = _row(officer_kind="committee-chair", committee_name="Rules")
    assert printed_names.presiding_chair(chair)
    assert not printed_names.presiding_chair({**chair, "officer_kind": "committee-vice-chair"})
    assert not printed_names.presiding_chair({**chair, "chamber": "House"})


def test_a_stub_lists_no_one():
    """#755: the flag is the rule, never the blank surname a WSL stub happens to carry."""
    flagged = {
        "biennium": "1995-96",
        "agency": "Senate",
        "member_id": "3",
        "last_name": "Jones",
        "first_name": "Ann",
        "stub": True,
    }
    assert printed_names.member_index([flagged]) == {}
