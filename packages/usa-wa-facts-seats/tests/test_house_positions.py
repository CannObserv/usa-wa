"""Unit tests for the biennium's House position map (#123, winners-only since #590).

The map is what all three House readers resolve a member against: projector pass 1, the
#118 back-chain seeds and the mover seat. A candidacy in it is evidence that its candidate
holds that Position, so only winners belong: the even November's seating winners and the odd
November's special winners.
"""

from __future__ import annotations

from usa_wa_common.ballot import HousePosition, position_for
from usa_wa_common.names import fold_token, surname_match_set
from usa_wa_facts_seats.house.positions import merge_positions


def _winner(qualifier: int, ballot_name: str, party: str = "democratic") -> HousePosition:
    return HousePosition(
        qualifier=f"Position {qualifier}",
        name_keys=frozenset(surname_match_set(ballot_name)),
        party_slug=party,
    )


def test_the_map_is_the_seating_winners_plus_the_special_winners() -> None:
    """2009-10 is seated by the 2008 general and filled by the 2009 specials."""
    hart, vance = _winner(1, "Pat Hart"), _winner(2, "Chris Vance")
    cole = _winner(2, "Sam Cole")
    merged = merge_positions("2009-10", {2008: {31: [hart, vance]}, 2009: {31: [cole]}})
    assert merged == {31: [hart, vance, cole]}


def test_another_bienniums_winners_stay_out() -> None:
    """The 2010 general seats 2011-12, not 2009-10."""
    merged = merge_positions("2009-10", {2010: {5: [_winner(1, "Pat Hart")]}})
    assert merged == {}


def test_no_special_leaves_the_seating_winners_alone() -> None:
    hart = _winner(1, "Pat Hart")
    assert merge_positions("2009-10", {2008: {31: [hart]}}) == {31: [hart]}


def test_the_merge_does_not_alias_its_input() -> None:
    """The caller builds every biennium's map from one ``{year: map}``; appending a special
    must never reach another biennium's lists."""
    seating = {31: [_winner(1, "Pat Hart")]}
    merge_positions("2009-10", {2008: seating, 2009: {31: [_winner(2, "Sam Cole")]}})
    assert len(seating[31]) == 1


def test_a_seating_winner_resolves_through_the_map() -> None:
    merged = merge_positions("2009-10", {2008: {31: [_winner(1, "Pat Hart")]}})
    assert position_for(merged, 31, fold_token("Hart"), "democratic") == "Position 1"
