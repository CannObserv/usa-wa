"""Committee officer role keys (#650): structural, one per (title, committee, qualifier)."""

from __future__ import annotations

import pytest

from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_VICE_CHAIR,
)
from usa_wa_adapter_legislature.role_keys import (
    chamber_officer_role_source_id,
    committee_member_role_source_id,
    committee_officer_role_source_id,
    committee_officer_span_discriminator,
    parse_committee_officer_span_discriminator,
    qualifier_slug,
)


def test_the_member_role_key_is_unchanged():
    assert committee_member_role_source_id("28240") == "committee-member-role:28240"


def test_an_unqualified_title_keys_on_its_committee():
    assert committee_officer_span_discriminator("902", None) == "902"
    assert (
        committee_officer_role_source_id(KIND_COMMITTEE_CHAIR, "902") == "committee-chair-role:902"
    )


def test_a_qualified_title_is_its_own_role():
    disc = committee_officer_span_discriminator("4024", "operating")
    assert disc == "4024-operating"
    assert (
        committee_officer_role_source_id(KIND_COMMITTEE_VICE_CHAIR, disc)
        == "committee-vice-chair-role:4024:operating"
    )
    assert committee_officer_role_source_id(
        KIND_COMMITTEE_VICE_CHAIR, "4024-capital"
    ) != committee_officer_role_source_id(KIND_COMMITTEE_VICE_CHAIR, disc)


def test_the_discriminator_round_trips():
    assert parse_committee_officer_span_discriminator("4024-early-learning-and-k-12") == (
        "4024",
        "early-learning-and-k-12",
    )
    assert parse_committee_officer_span_discriminator("902") == ("902", None)


@pytest.mark.parametrize(
    ("text", "slug"),
    [
        ("Operating", "operating"),
        ("  Capital   Budget ", "capital-budget"),
        ("Early Learning & K-12", "early-learning-and-k-12"),
        ("operating & revenue", "operating-and-revenue"),
        ("OPERATING", "operating"),
    ],
)
def test_the_qualifier_folds_case_spacing_and_punctuation_only(text, slug):
    """Never an exact upstream string: a respelling that changes only case, spacing or
    punctuation keys the same role; a different word is a different title."""
    assert qualifier_slug(text) == slug


def test_a_qualifier_with_no_letters_or_digits_is_refused():
    with pytest.raises(ValueError, match="qualifier"):
        qualifier_slug(" , & ")


def test_a_non_numeric_committee_id_is_refused():
    """The parse splits at the first hyphen, so the id must not carry one."""
    with pytest.raises(ValueError, match="committee id"):
        committee_officer_span_discriminator("90-2", None)


def test_a_non_officer_kind_is_refused():
    with pytest.raises(ValueError, match="officer"):
        committee_officer_role_source_id("committee", "902")


def test_the_assistant_ranking_member_key():
    assert (
        committee_officer_role_source_id(KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER, "3518-capital")
        == "committee-assistant-ranking-member-role:3518:capital"
    )


def test_the_president_key_is_the_kind_on_the_chamber_org():
    """#479: the President of the Senate's role, the shipped ``<kind>-role:<org source id>``
    shape (#231) on the Senate org."""
    assert chamber_officer_role_source_id("president", "usa_wa_senate") == (
        "president-role:usa_wa_senate"
    )


def test_a_chamber_officer_key_refuses_an_unknown_kind_or_org():
    """A chamber officer is a declared kind on a chamber org: a typo would mint a role
    nothing else names."""
    with pytest.raises(ValueError):
        chamber_officer_role_source_id("presdent", "usa_wa_senate")
    with pytest.raises(ValueError):
        chamber_officer_role_source_id("president", "usa_wa_senat")


def test_a_projected_officer_keys_like_its_officer_under_its_own_kind():
    """#676: ``committee-chair-elect-role:<committee id>[:<qualifier>]`` — the officer key's
    shape under the projected kind, so a Chair-elect and the Chair the chamber adopts are two
    roles on one committee, and a consumer pairs them by committee and title."""
    from clearinghouse_domain_legislative.span_kinds import (
        KIND_COMMITTEE_CHAIR_ELECT,
        KIND_COMMITTEE_VICE_CHAIR_ELECT,
    )

    assert (
        committee_officer_role_source_id(KIND_COMMITTEE_CHAIR_ELECT, "31649")
        == "committee-chair-elect-role:31649"
    )
    assert (
        committee_officer_role_source_id(KIND_COMMITTEE_VICE_CHAIR_ELECT, "456-operating")
        == "committee-vice-chair-elect-role:456:operating"
    )


_PROVISIONAL = "provisional_committee_2027_28_senate_housing_and_local_government"


@pytest.mark.parametrize("slug", [None, "housing", "local-government"])
def test_a_provisional_committee_s_discriminator_round_trips(slug):
    """#722: SDC prints two qualified vice chairs on a committee WSL has not listed."""
    disc = committee_officer_span_discriminator(_PROVISIONAL, slug)
    assert disc == (_PROVISIONAL if slug is None else f"{_PROVISIONAL}-{slug}")
    assert parse_committee_officer_span_discriminator(disc) == (_PROVISIONAL, slug)


def test_an_undeclared_provisional_id_is_refused():
    with pytest.raises(ValueError, match="provisional"):
        committee_officer_span_discriminator("provisional_committee_2027_28_house_nope", None)
    with pytest.raises(ValueError, match="provisional"):
        parse_committee_officer_span_discriminator("provisional_committee_2027_28_house_nope")
