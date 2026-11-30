"""A biennium's House position map: even seating winners plus odd-special winners.

Pure. Read by the #302 pipeline's conformed House model. It left
``usa_wa_facts_seats.house.build``, the Postgres write path deleted in #412 PR F, so the
pipeline could compose the map without importing it.
"""

from __future__ import annotations

from usa_wa_common.ballot import HousePositionsByLd
from usa_wa_common.elections import election_years_for_biennium


def biennium_election_years(biennium: str) -> tuple[int, int]:
    """``(even_seating_year, odd_special_year)`` for a biennium (#123).

    Public since #309: the conformed tier composes the same map, and a second
    implementation of the even/odd split is a divergence waiting to happen. ``election_years_for_
    biennium`` returns ``[start-1, start]`` — the even November that seats the chamber and the odd
    November that fills mid-biennium vacancies by special. ``even == odd`` never happens (start-1 is
    always even), so the two are distinct sources to merge."""
    years = election_years_for_biennium(biennium)
    return years[0], years[-1]


def merge_positions(
    biennium: str, house_winners: dict[int, HousePositionsByLd]
) -> HousePositionsByLd:
    """The biennium's House position map: the even seating November's **winners** plus the
    odd November's special **winners** (#123 §1; winners on both sides since #590).

    ``house_winners`` is ``{election_year: map}``, each map the top-vote candidacy of every
    ``(LD, Position)`` race (``build_house_winners``). A losing candidacy is no evidence of the
    seat its candidate holds. The odd side has been filtered since #123 (hazard b), and #590
    filters the even side for the same reason: a party's losing candidate is the natural
    appointee when the LD's *other* seat opens, and their losing row would resolve them to the
    winner's Position. The comment it replaces said the #103 elimination needed the losers.
    It never did: pass 3 reasons over the resolved members' qualifiers, not candidacies.

    A loser later seated in the seat they lost (Nealey, 2009-10 LD16) is positioned by the
    special they won; an appointee who never won is left to the elimination, a back-chain seed
    or an operator event. An absent odd cohort (no special, or the odd November not yet held)
    leaves the seating winners alone. The lists are copied: every biennium's map is built from
    one ``{year: map}``, so an append must not reach another biennium."""
    even_year, odd_year = biennium_election_years(biennium)
    merged: HousePositionsByLd = {
        ld: list(entries) for ld, entries in house_winners.get(even_year, {}).items()
    }
    for ld, entries in house_winners.get(odd_year, {}).items():
        merged.setdefault(ld, []).extend(entries)
    return merged
