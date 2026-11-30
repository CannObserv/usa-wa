"""Unit tests for the source-agnostic ballot lookup (#590: the candidacies behind a match).

``position_for`` resolves a member to a Position; ``matching_candidacies`` names the
candidacies that resolution rests on, so a caller can tell two members matched through one
ballot line (an ambiguity) from two members in one seat by two lines (a succession).
"""

from __future__ import annotations

from usa_wa_common.ballot import HousePosition, matching_candidacies, position_for
from usa_wa_common.names import fold_token, surname_match_set


def _candidacy(qualifier: int, ballot_name: str, party: str | None = "democratic") -> HousePosition:
    return HousePosition(
        qualifier=f"Position {qualifier}",
        name_keys=frozenset(surname_match_set(ballot_name)),
        party_slug=party,
    )


def test_a_match_names_the_candidacy_it_rests_on() -> None:
    hart, vance = _candidacy(1, "Pat Hart"), _candidacy(2, "Chris Vance")
    assert matching_candidacies({5: [hart, vance]}, 5, fold_token("Hart"), "democratic") == {hart}


def test_every_line_for_the_same_position_is_named() -> None:
    """A member on two lines for one seat (seated by the general, re-elected at a special)
    rests on both."""
    general, special = _candidacy(2, "Terry Nealey"), _candidacy(2, "T. Nealey", "republican")
    by_ld = {16: [general, special]}
    assert matching_candidacies(by_ld, 16, fold_token("Nealey"), None) == {general, special}


def test_party_narrows_a_surname_shared_across_positions() -> None:
    al = _candidacy(1, "Al Smith", "democratic")
    bo = _candidacy(2, "Bo Smith", "republican")
    by_ld = {5: [al, bo]}
    assert matching_candidacies(by_ld, 5, fold_token("Smith"), "republican") == {bo}


def test_no_resolution_names_no_candidacy() -> None:
    al = _candidacy(1, "Al Smith", "democratic")
    bo = _candidacy(2, "Bo Smith", "democratic")
    by_ld = {5: [al, bo]}
    assert matching_candidacies(by_ld, 5, fold_token("Smith"), "democratic") == frozenset()
    assert matching_candidacies(by_ld, 5, fold_token("Jones"), "democratic") == frozenset()
    assert matching_candidacies(by_ld, 9, fold_token("Smith"), "democratic") == frozenset()


def test_position_for_is_the_qualifier_of_the_named_candidacies() -> None:
    al = _candidacy(1, "Al Smith", "democratic")
    bo = _candidacy(2, "Bo Smith", "republican")
    by_ld = {5: [al, bo]}
    assert position_for(by_ld, 5, fold_token("Smith"), "democratic") == "Position 1"
    assert position_for(by_ld, 5, fold_token("Smith"), None) is None
