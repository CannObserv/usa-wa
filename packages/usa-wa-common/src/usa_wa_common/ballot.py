"""Source-agnostic ballot interfaces for the WA seat facts (#189).

The row shapes an *application* consumes and every WA ballot **source** produces: a
:class:`HousePosition` (ballot ``qualifier`` + folded ballot-name keys + party slug), the
within-LD :func:`position_for` lookup that resolves a WSL member to their ballot Position, and
:class:`SenateWinner` — the Senate half of a legislative-results wire (#106 A′), attestation
rather than structure.

A source's ``normalize`` turns its own wire into ``{LD: [HousePosition]}``; the projector
consumes that map without knowing which source produced it. (The cohort-provider Protocol
that named that seam, #189, left with the providers in #412 PR F: the pipeline stages each
source from the raw store instead.)

The file lived in `usa_wa_adapter_sos` and its docstring already said "source-agnostic" — it
just had no source-agnostic package to live in, so `usa-wa-adapter-pdc` and every SOS module
reached into the SOS *target* package for it.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass


@dataclass(frozen=True)
class HousePosition:
    """One WA House candidacy reduced to the position-lookup fields: the ballot ``qualifier``
    (Position 1/2), the folded ``name_keys`` of the ballot name (the messy side of the match,
    via :func:`~usa_wa_common.names.surname_match_set`), and the ``party_slug`` tiebreak.
    Produced by each source's ``normalize``, consumed by the House-position fact."""

    qualifier: str
    name_keys: frozenset[str]
    party_slug: str | None


@dataclass(frozen=True)
class SenateWinner:
    """The winning Senate candidacy of one LD in one general election (#106 A′).

    The Senate seat carries no ballot ``qualifier`` (one seat per LD, ``Role.qualifier`` NULL), so
    unlike :class:`HousePosition` this supplies no *structural* fact — it is **attestation**: the
    ballot evidence that a sitting senator was elected (an odd-year special winner such as Hunt,
    LD5, Nov 2025), and the independent signal that a senator seated by an operator succession
    event is corroborated upstream. Consumed by the pipeline's ``seat_winners`` model; produced by
    any SOS source whose wire names Senate contests."""

    ld: int
    ballot_name: str
    name_keys: frozenset[str]
    party_slug: str | None
    votes: int | None


#: ``{LD: [HousePosition]}`` for one election year — the map a source's ``normalize`` yields.
HousePositionsByLd = dict[int, list[HousePosition]]


def whole_surname_misses(
    positions_by_ld: dict[int, list[HousePosition]], ld: int, folded_last: str
) -> bool:
    """True when a member's whole folded surname names no candidacy in the LD: the case
    :func:`matching_candidacies` falls back on the surname's parts for (#713). A caller that
    resolved such a member logs it, since the two sources then disagree on a surname."""
    return not any(folded_last in p.name_keys for p in positions_by_ld.get(ld, []))


def matching_candidacies(
    positions_by_ld: dict[int, list[HousePosition]],
    ld: int,
    folded_last: str,
    party_slug: str | None,
    *,
    parts: Iterable[str] = (),
    taken: AbstractSet[str] = frozenset(),
) -> frozenset[HousePosition]:
    """The candidacies a WSL member's :func:`position_for` resolution rests on (#590).

    Candidacies whose ballot-name fold set contains the member's surname are considered; if they
    agree on one position, all of them are returned; a surname shared across positions is broken
    by party, and only the party's candidacies are returned. Zero-or-ambiguous → empty (never
    guessed). Naming the lines, not just the seat, lets a caller tell two members on one ballot
    line (ambiguous) from two members in one seat by two lines (a succession).

    ``parts`` (:func:`~usa_wa_common.names.surname_parts`) are read **only when the whole
    surname names no candidacy** (#713): a surname WSL lengthened after the ballot printed the
    shorter one. The candidacies any part names go through the same position and party rule.
    ``taken`` is the LD's listed members' whole folded surnames: a line one of them names is
    theirs, and a part never takes it. Without that, a fallback onto a colleague's line would
    make it shared and refuse the colleague too, so a match the whole surname makes could
    change."""
    candidacies = positions_by_ld.get(ld, [])
    if whole_surname_misses(positions_by_ld, ld, folded_last):
        keys = set(parts)
        hits = [p for p in candidacies if keys & p.name_keys and not taken & p.name_keys]
    else:
        hits = [p for p in candidacies if folded_last in p.name_keys]
    if len({p.qualifier for p in hits}) == 1:
        return frozenset(hits)
    if party_slug is not None:
        by_party = [p for p in hits if p.party_slug == party_slug]
        if len({p.qualifier for p in by_party}) == 1:
            return frozenset(by_party)
    return frozenset()


def position_for(
    positions_by_ld: dict[int, list[HousePosition]],
    ld: int,
    folded_last: str,
    party_slug: str | None,
    *,
    parts: Iterable[str] = (),
    taken: AbstractSet[str] = frozenset(),
) -> str | None:
    """The ballot ``Position`` qualifier for a WSL member (clean ``folded_last`` + party) in an
    LD, per that election's SOS positions: the one position of :func:`matching_candidacies`.
    Zero-or-ambiguous → ``None`` (never guessed); ``parts`` and ``taken`` as there."""
    candidacies = matching_candidacies(
        positions_by_ld, ld, folded_last, party_slug, parts=parts, taken=taken
    )
    return next(iter(candidacies)).qualifier if candidacies else None
