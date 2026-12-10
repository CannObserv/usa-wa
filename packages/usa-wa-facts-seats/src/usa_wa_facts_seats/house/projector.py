"""Pure House-seat projector (#101/#103) — WSL roster + SOS position → tenure observations.

The re-partition's core projection. The House Position seat is now **WSL+SOS-primary,
symmetric with the Senate** (#75): WSL owns *who sits* (the sponsor roster — LD + party), SOS
owns *which position* (the ballot Position 1/2 from the SOS results feed, ``results.normalize``
since #101; the votewa filings normalizer it once read was deleted in #471). This projector
joins them per biennium into
:class:`~clearinghouse_domain_legislative.tenure_spans.Observation`s the merged-span builder
consumes — the House analog of :func:`sponsors.projector.build_sponsor_observations` (which emits
the Senate seat). No PDC winner cohort: PDC is demoted to the ``person_wa_pdc`` cross-link only.

Pure — no DB, no session. A sitting member with **no resolvable SOS position** (LD not in the
archive, an SOS match miss, or a biennium no ballot covers: before 1991-92 since #140) emits
**nothing**, counted ``missing_position`` (OQ1 / #101: a post-1965 unknown position is a data gap,
not a position-less ``state_representative`` seat, which would be a false structural claim — PM's
``requires_qualifier`` refused the same shape; the genuine pre-1965 at-large seat is #230) —
**unless** the within-LD elimination (#103) resolves it: the chamber seats exactly 2 members/LD, so
an LD with exactly one ballot-claimed seat and exactly one unmatched sitting member gives that
member the remaining position deterministically. This seats a mid-biennium appointee (never on the
ballot — Obras/Salahuddin 2025-26) and heals a ballot↔roster name change (Caldier→Valdez,
McCabe→Mosbrucker) alike; inferred seats are tracked in ``inferred_keys`` (the PDC #74 precedent) so
the operator can audit them (the emitter, until #412 PR F, also cited the roster wire).

A ``seed_positions`` entry (#118, from :mod:`.backchain`) likewise seats an otherwise-unmatched
member rostered in that LD — a Position back-chained from a later biennium's ballot anchor — and
feeds the elimination like a ballot-claimed seat. Seeded seats join ``inferred_keys`` (roster-
cited) and are also tracked in ``seeded_keys`` for the back-chain's carry-back bookkeeping.

Two rostered members whose matches rest on one ballot line are both **refused** (#590, counted
``refused`` and logged ``house_position_shared_candidacy``): the line cannot say which of them it
names, and accepting both seats two members in one Position for the whole biennium. Two members
in one Position by *distinct* lines stay: that is a succession, the seating general's winner
then the special's (six LD-bienniums live, 2009-10 → 2025-26).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from clearinghouse_core.logging import get_logger
from clearinghouse_domain_legislative.span_kinds import KIND_HOUSE
from clearinghouse_domain_legislative.tenure_spans import Observation
from usa_wa_common.ballot import HousePosition, matching_candidacies, whole_surname_misses
from usa_wa_common.seats import house_span_discriminator
from usa_wa_facts_seats.house.roster import HouseRosterEntry, listed_surnames

logger = get_logger(__name__)

#: The two WA House seats per LD — the closed world the elimination inference (#103) rests on.
_HOUSE_QUALIFIERS = frozenset({"Position 1", "Position 2"})


@dataclass(frozen=True)
class HouseSeatProjection:
    """One biennium's House-seat projection — the positioned observations plus a per-cohort
    tally so a coverage shortfall (members whose position SOS couldn't supply) is visible.
    ``inferred_keys`` marks the roster-cited ``(member_id, biennium)`` pairs — elimination-seated
    (#103) **and** back-chain-seeded (#118). ``matched_keys`` (ballot-matched) and ``seeded_keys``
    (back-chain-seeded, a subset of ``inferred_keys``) are the ballot-class members the #118
    orchestrator carries back to earlier biennia."""

    observations: list[Observation] = field(default_factory=list)
    inferred_keys: list[tuple[str, str]] = field(default_factory=list)
    matched_keys: list[tuple[str, str]] = field(default_factory=list)
    seeded_keys: list[tuple[str, str]] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)


def build_house_seat_observations(
    house_roster: dict[int, list[HouseRosterEntry]],
    sos_positions: dict[int, list[HousePosition]],
    *,
    biennium: str,
    seed_positions: dict[int, dict[str, str]] | None = None,
) -> HouseSeatProjection:
    """Project the sitting House roster + the seating election's SOS positions into positioned
    :class:`Observation`s for ``biennium``.

    For each rostered member, look up the ballot Position for their ``(LD, folded surname,
    party)`` in the SOS positions (:func:`matching_candidacies` — zero/ambiguous → no match, never
    guessed; two members on one candidacy → both refused, #590; a surname WSL lengthened after the
    ballot falls back on its parts, never onto a colleague's line, and is logged as
    ``house_ballot_surname_part_match``, #713). A resolved position yields one
    observation keyed on the House span discriminator
    (``ld-{n}-position-{p}``, identical to the retired PDC-built key so the migration is a
    re-point, #101). An LD left with exactly one unmatched member takes the remaining position
    by elimination (#103) when the roster has exactly 2 sitting members and exactly one seat is
    ballot-claimed — no party constraint (the position is the seat, not the ballot name).
    Guardrails decline everything else: a 3-member roster (a named predecessor still claims
    their seat — sequential occupancy), a double-unmatched LD, and a biennium no ballot covers
    (no seat is ever ballot-claimed) all stay honest ``missing_position`` gaps.

    ``seed_positions`` (``{ld: {member_id: qualifier}}``, #118) back-chains a member's Position
    from a later biennium's ballot anchor. A seed is applied only to an otherwise-unmatched
    member **rostered in that LD** whose seeded qualifier isn't already ballot-claimed there — so
    an LD move or a tenure gap breaks the chain at the roster, and ballot evidence always wins.
    An applied seed counts a claimed position (feeding the #103 elimination of its mate — the
    1-hop within-biennium cascade) and cites the roster (joins ``inferred_keys``)."""
    seed_positions = seed_positions or {}
    observations: list[Observation] = []
    inferred_keys: list[tuple[str, str]] = []
    matched_keys: list[tuple[str, str]] = []
    seeded_keys: list[tuple[str, str]] = []
    matched = seeded = inferred = missing_position = members = refused = 0
    for ld, entries in house_roster.items():
        members += len(entries)
        # Pass 1 — ballot matches (the strongest evidence, always wins), less the members
        # who share a ballot line (#590).
        resolved, unmatched, shared = _ballot_matches(sos_positions, ld, entries, biennium)
        if shared:
            refused += len(shared)
            logger.warning(
                "house_position_shared_candidacy",
                extra={
                    "biennium": biennium,
                    "ld": ld,
                    "member_ids": sorted(entry.member_id for entry in shared),
                },
            )
        for entry, _ in resolved:
            matched_keys.append((entry.member_id, biennium))
            matched += 1
        # Pass 2 — apply back-chain seeds (#118) to still-unmatched members in this LD, unless
        # the seeded qualifier is already ballot-claimed here.
        ld_seeds = seed_positions.get(ld, {})
        if ld_seeds:
            claimed = {qualifier for _, qualifier in resolved}
            still_unmatched: list[HouseRosterEntry] = []
            for entry in unmatched:
                qualifier = ld_seeds.get(entry.member_id)
                if qualifier is None or qualifier in claimed:
                    still_unmatched.append(entry)
                    continue
                resolved.append((entry, qualifier))
                claimed.add(qualifier)
                seeded_keys.append((entry.member_id, biennium))
                inferred_keys.append((entry.member_id, biennium))
                seeded += 1
            unmatched = still_unmatched
        # Pass 3 — #103 within-LD elimination over the combined resolved set.
        remaining = _HOUSE_QUALIFIERS - {qualifier for _, qualifier in resolved}
        if len(entries) == 2 and len(unmatched) == 1 and len(remaining) == 1:
            entry = unmatched.pop()
            resolved.append((entry, next(iter(remaining))))
            inferred_keys.append((entry.member_id, biennium))
            inferred += 1
        missing_position += len(unmatched)
        for entry, qualifier in resolved:
            observations.append(
                Observation(
                    entry.member_id, KIND_HOUSE, house_span_discriminator(ld, qualifier), biennium
                )
            )
    return HouseSeatProjection(
        observations=observations,
        inferred_keys=inferred_keys,
        matched_keys=matched_keys,
        seeded_keys=seeded_keys,
        summary={
            "members": members,
            "matched": matched,
            "seeded": seeded,
            "inferred": inferred,
            "missing_position": missing_position,
            "refused": refused,
        },
    )


def _ballot_matches(
    sos_positions: dict[int, list[HousePosition]],
    ld: int,
    entries: list[HouseRosterEntry],
    biennium: str,
) -> tuple[list[tuple[HouseRosterEntry, str]], list[HouseRosterEntry], list[HouseRosterEntry]]:
    """Pass 1 for one LD: ``(resolved, unmatched, shared)``.

    A member resolves to the Position of the candidacies their match rests on
    (:func:`matching_candidacies`). Two members whose candidacies overlap are matched
    through one ballot line, which cannot say which of them it names (#590): both are
    refused, returned in ``shared`` and also in ``unmatched``, so a back-chain seed or the
    elimination may still seat them on other evidence. Two members in one Position by
    *distinct* lines are a succession (the seating winner, then the special's) and both
    resolve."""
    taken = listed_surnames(entries)
    lines = {
        entry.member_id: matching_candidacies(
            sos_positions,
            ld,
            entry.folded_last,
            entry.party_slug,
            parts=entry.surname_parts,
            taken=taken,
        )
        for entry in entries
    }
    shared = [
        entry
        for entry in entries
        if any(
            lines[entry.member_id] & lines[other.member_id]
            for other in entries
            if other.member_id != entry.member_id
        )
    ]
    shared_ids = {entry.member_id for entry in shared}
    resolved: list[tuple[HouseRosterEntry, str]] = []
    unmatched: list[HouseRosterEntry] = []
    for entry in entries:
        candidacies = lines[entry.member_id]
        if not candidacies or entry.member_id in shared_ids:
            unmatched.append(entry)
        else:
            qualifier = next(iter(candidacies)).qualifier
            resolved.append((entry, qualifier))
            if whole_surname_misses(sos_positions, ld, entry.folded_last):
                logger.info(
                    "house_ballot_surname_part_match",
                    extra={
                        "biennium": biennium,
                        "ld": ld,
                        "member_id": entry.member_id,
                        "wsl_last_name": entry.folded_last,
                        "surname_parts": list(entry.surname_parts),
                        "position": qualifier,
                    },
                )
    return resolved, unmatched, shared
