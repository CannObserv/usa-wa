"""Unit tests for the source-agnostic ballot lookup (#590: the candidacies behind a match).

``position_for`` resolves a member to a Position; ``matching_candidacies`` names the
candidacies that resolution rests on, so a caller can tell two members matched through one
ballot line (an ambiguity) from two members in one seat by two lines (a succession).
"""

from __future__ import annotations

from usa_wa_common.ballot import HousePosition, matching_candidacies, position_for
from usa_wa_common.names import fold_token, surname_match_set, surname_parts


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


def _member(last_name: str) -> tuple[str, tuple[str, ...]]:
    """A WSL ``LastName`` as the roster carries it: the whole fold and its parts."""
    return fold_token(last_name), surname_parts(last_name)


def test_a_lengthened_surname_matches_on_its_parts() -> None:
    """#713: WSL renamed LD 49's member-elect "Harless" to "Harless Felix" after the
    2026 general printed "Kim D. Harless"; the whole fold ``harlessfelix`` is no ballot key."""
    harless = _candidacy(1, "Kim D. Harless")
    other = _candidacy(2, "Pat Ruiz")
    folded, parts = _member("Harless Felix")
    by_ld = {49: [harless, other]}
    assert matching_candidacies(by_ld, 49, folded, "democratic") == frozenset()
    assert matching_candidacies(by_ld, 49, folded, "democratic", parts=parts) == {harless}
    assert position_for(by_ld, 49, folded, "democratic", parts=parts) == "Position 1"


def test_the_parts_never_override_a_whole_surname_match() -> None:
    """The fallback reads the parts only on a miss: a member the whole surname places keeps
    exactly that placement, even when a part would name another line too."""
    whole = _candidacy(1, "Ann Harless Felix")
    part = _candidacy(2, "Bo Felix")
    folded, parts = _member("Harless Felix")
    by_ld = {49: [whole, part]}
    assert matching_candidacies(by_ld, 49, folded, None, parts=parts) == {whole}


def test_parts_that_name_two_positions_still_never_guess() -> None:
    """The fallback keeps the never-guess rule: parts naming both positions resolve only
    through the party tiebreak, and otherwise name nothing."""
    harless = _candidacy(1, "Kim Harless", "democratic")
    felix = _candidacy(2, "Bo Felix", "republican")
    folded, parts = _member("Harless Felix")
    by_ld = {49: [harless, felix]}
    assert matching_candidacies(by_ld, 49, folded, None, parts=parts) == frozenset()
    assert matching_candidacies(by_ld, 49, folded, "democratic", parts=parts) == {harless}
    same_party = {49: [harless, _candidacy(2, "Bo Felix", "democratic")]}
    assert matching_candidacies(same_party, 49, folded, "democratic", parts=parts) == frozenset()


def test_the_parts_never_take_a_line_another_members_whole_surname_names() -> None:
    """A fallback must not unseat a member the whole surname places: "Felix" holds Bo Felix's
    line, so "Harless Felix" may not fall back onto it and make it shared."""
    harless = _candidacy(1, "Kim Harless", "republican")
    felix = _candidacy(2, "Bo Felix", "democratic")
    folded, parts = _member("Harless Felix")
    by_ld = {49: [harless, felix]}
    assert matching_candidacies(by_ld, 49, folded, "democratic", parts=parts) == {felix}
    taken = {fold_token("Felix"), folded}
    assert matching_candidacies(by_ld, 49, folded, "democratic", parts=parts, taken=taken) == {
        harless
    }
