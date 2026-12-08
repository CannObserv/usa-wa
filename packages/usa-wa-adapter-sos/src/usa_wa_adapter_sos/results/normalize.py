"""Pure WA SOS results → House-position primitives (#101): the CSV or 2026+ workbook (#575).

Parses the legislative election-**results** CSV rows into the shared ``{LD: [HousePosition]}`` map
the ``house/`` application consumes, **and** the ``{LD: SenateWinner}`` map (#106 A′) — the wire is
one CSV carrying both chambers, so parsing only the House left the Senate ballot evidence invisible
(the *yes-and* rule in ARCHITECTURE.md). The position interface lives in
:mod:`usa_wa_adapter_sos.positions`; the parsing here is results-CSV-specific. The results wire
differs from the filings export: office + LD + position live in one combined ``Race`` string
(``"LEGISLATIVE DISTRICT N - State Representative Pos. 1"``), the ballot name in ``Candidate``,
party in ``Party``, and the vote count (the Senate winner tiebreak) in ``Votes``.

**Audited (#101): the race label is inconsistent** — WA SOS labels the House seat three ways
(``State Representative Pos. N`` ~99%, ``Representative, Position N`` at 2020 LD15, a bare
``State Representative N`` at 2014 LD30 — sometimes differing between one district's two seats in a
single file). An exact-match parser silently drops real seats, so the rule is tolerant: a row
whose ``Race`` names a *Representative* (not a *Senator*) yields ``LD`` = the digits after
``DISTRICT`` and ``position`` = the trailing ``1``/``2``. ``State Senator`` rows carry no trailing
position digit and separate cleanly; ``WRITE-IN`` candidacies are dropped.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from usa_wa_common.ballot import HousePosition, SenateWinner
from usa_wa_common.names import surname_match_set
from usa_wa_common.parties import sos_party_slug
from usa_wa_common.seats import canonical_position

#: The LD number in a results ``Race`` label (``"LEGISLATIVE DISTRICT 15 - …"``).
_LD_RE = re.compile(r"LEGISLATIVE DISTRICT\s+(\d+)", re.IGNORECASE)

#: The ballot position as the **trailing** ``1``/``2`` of a House ``Race`` label — the one part
#: common to all three audited variants (``Pos. 1`` / ``Position 1`` / bare ``… Representative 1``).
_TRAILING_POSITION_RE = re.compile(r"([12])\s*$")

#: The ``Candidate`` value for the write-in aggregate row (dropped — not a real candidacy).
_WRITE_IN = "WRITE-IN"


def _parse_votes(raw: Any) -> int | None:
    """The integer ``Votes`` count of a results row, or ``None`` when absent/blank/non-numeric
    (thousands separators tolerated). ``None`` means "can't be used to rank" — never zero."""
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    return int(text) if text.isdigit() else None


def parse_house_race(race: str) -> tuple[int, str] | None:
    """``(LD, qualifier)`` for a House Representative contest, else ``None``.

    Robust to the three audited label variants, case-insensitive. A ``State Senator`` row (no
    trailing position digit) or a non-legislative office returns ``None``."""
    if "representative" not in race.lower():
        return None  # State Senator / statewide / judicial / other office
    ld_match = _LD_RE.search(race)
    position_match = _TRAILING_POSITION_RE.search(race.strip())
    if ld_match is None or position_match is None:
        return None
    qualifier = canonical_position(position_match.group(1))
    if qualifier is None:
        return None
    return int(ld_match.group(1)), qualifier


def parse_senate_race(race: str) -> int | None:
    """The ``LD`` of a ``State Senator`` contest, else ``None`` — the mirror of
    :func:`parse_house_race` (a House contest, a non-legislative office, or a blank returns
    ``None``). The Senate seat has no ballot position, so this yields the LD alone.

    Keys on the ``"senator"`` substring, consistent with ``parse_house_race``'s Senate exclusion.
    **Audited clean across every archived cohort 2008→2025 (#123)**: WA SOS labels the Senate seat
    exactly one way — ``Legislative District N - State Senator`` (title-case pre-2020, all-caps
    since; this parser is case-insensitive) — with **zero** variants (no ``"State Senate"`` /
    positioned-senator form the ARCHITECTURE.md exact-string anti-pattern warns of). Simpler than
    the three House label variants (#101) because the Senate seat carries no ballot position."""
    lowered = race.lower()
    if "senator" not in lowered or "representative" in lowered:
        return None  # House / statewide / judicial / other office
    ld_match = _LD_RE.search(race)
    return int(ld_match.group(1)) if ld_match else None


def _top_vote_winner(candidacies: list[tuple[Any, int | None]]) -> Any | None:
    """The unambiguous top-``Votes`` candidacy of one race, or ``None`` when it can't be ranked.

    The shared never-guess discipline (:func:`position_for`): a sole **uncontested** candidacy is
    returned even with no vote count; a **contested** race is ranked only if EVERY candidacy carries
    a parseable count (a missing count could be the real top, so the ranking is untrustworthy) and
    a **tie** on the top count is unresolvable. ``candidacies`` is ``[(value, votes)]``; the winning
    ``value`` is returned. Used by both the Senate winner and the House-position winner filters."""
    if len(candidacies) == 1:
        return candidacies[0][0]  # uncontested — unambiguous without a vote count
    if any(votes is None for _, votes in candidacies):
        return None
    top = max(votes for _, votes in candidacies)
    leaders = [value for value, votes in candidacies if votes == top]
    return leaders[0] if len(leaders) == 1 else None


def build_senate_winners(rows: list[dict[str, Any]]) -> dict[int, SenateWinner]:
    """Group a legislative-results cohort's **Senate** rows by LD → the winning candidacy (#106).

    The wire lists every candidacy, not just the winner (as it does for the House), so the winner
    is the top-``Votes`` non-write-in row of each LD (:func:`_top_vote_winner`). An LD whose winner
    is ambiguous is **omitted** rather than guessed. ``WRITE-IN`` rows, House / other offices, and
    blank-name rows are skipped.

    Unlike the House map this carries no structural fact (the Senate seat is unqualified) — it is
    attestation the pipeline's ``seat_winners`` model uses to corroborate a seated senator (see
    :class:`SenateWinner`)."""
    by_ld: dict[int, list[tuple[SenateWinner, int | None]]] = {}
    for row in rows:
        candidate = (row.get("Candidate") or "").strip()
        if candidate.upper() == _WRITE_IN or not candidate:
            continue
        ld = parse_senate_race(row.get("Race") or "")
        if ld is None:
            continue
        name_keys = surname_match_set(candidate)
        if not name_keys:
            continue
        votes = _parse_votes(row.get("Votes"))
        winner = SenateWinner(
            ld=ld,
            ballot_name=candidate,
            name_keys=frozenset(name_keys),
            party_slug=sos_party_slug(row.get("Party")),
            votes=votes,
        )
        by_ld.setdefault(ld, []).append((winner, votes))

    winners: dict[int, SenateWinner] = {}
    for ld, candidacies in by_ld.items():
        winner = _top_vote_winner(candidacies)
        if winner is not None:
            winners[ld] = winner
    return winners


@dataclass(frozen=True)
class HouseCandidacy:
    """One parsed House candidacy, whatever wire it came from (#140): the results CSV's
    ``Race`` label and the results archive's office columns both reduce to this.

    ``alias_keys`` are curated canonical folds a spelling variant also answers to (the
    archive's alias table); a wire with no alias step leaves it empty."""

    ld: int
    qualifier: str
    candidate: str
    party: str | None
    votes: int | None
    alias_keys: frozenset[str] = frozenset()


def house_winners(candidacies: Iterable[HouseCandidacy]) -> dict[int, list[HousePosition]]:
    """``{LD: [HousePosition]}`` of each ``(LD, qualifier)`` race's **winner**, the House
    position map's only input (#123 hazard b for the odd specials, #590 for the even seating
    general — a losing candidacy is no evidence of a seat).

    The top-``Votes`` candidacy per race by :func:`_top_vote_winner` (a tie or an untrustworthy
    count omits that seat; a sole candidacy is kept). A candidacy whose name folds to no key is
    skipped. Shared by every ballot producer, so each reduces its races by one rule."""
    by_race: dict[tuple[int, str], list[tuple[HousePosition, int | None]]] = {}
    for candidacy in candidacies:
        name_keys = surname_match_set(candidacy.candidate)
        if not name_keys:
            continue
        position = HousePosition(
            qualifier=candidacy.qualifier,
            name_keys=frozenset(name_keys) | candidacy.alias_keys,
            party_slug=sos_party_slug(candidacy.party),
        )
        by_race.setdefault((candidacy.ld, candidacy.qualifier), []).append(
            (position, candidacy.votes)
        )

    winners: dict[int, list[HousePosition]] = {}
    for (ld, _qualifier), ranked in by_race.items():
        winner = _top_vote_winner(ranked)
        if winner is not None:
            winners.setdefault(ld, []).append(winner)
    return winners


def build_house_winners(rows: list[dict[str, Any]]) -> dict[int, list[HousePosition]]:
    """Group a legislative-results cohort's **House** rows by LD → the winning candidacy **per
    (LD, position) race**: :func:`house_winners` over the cohort's parsed rows.

    ``WRITE-IN`` rows, Senate / other offices, and unparseable rows are skipped."""
    candidacies = []
    for row in rows:
        candidate = (row.get("Candidate") or "").strip()
        if candidate.upper() == _WRITE_IN or not candidate:
            continue
        parsed = parse_house_race(row.get("Race") or "")
        if parsed is None:
            continue
        ld, qualifier = parsed
        candidacies.append(
            HouseCandidacy(
                ld, qualifier, candidate, row.get("Party"), _parse_votes(row.get("Votes"))
            )
        )
    return house_winners(candidacies)


def build_house_positions(rows: list[dict[str, Any]]) -> dict[int, list[HousePosition]]:
    """Group a legislative-results cohort's **House** candidacy rows by LD → ``[HousePosition]``.

    A row participates when its ``Race`` is a State Representative contest (any audited variant)
    with a parseable LD + trailing position + a non-blank ballot name; ``WRITE-IN`` rows, Senate /
    other offices, and unparseable rows are skipped.

    Every candidacy, losers included, so the House position map no longer reads it (#590:
    :func:`build_house_winners` does); kept as the parser's own view of a cohort."""
    by_ld: dict[int, list[HousePosition]] = {}
    for row in rows:
        candidate = (row.get("Candidate") or "").strip()
        if candidate.upper() == _WRITE_IN:
            continue
        parsed = parse_house_race(row.get("Race") or "")
        if parsed is None:
            continue
        ld, qualifier = parsed
        name_keys = surname_match_set(candidate)
        if not name_keys:
            continue
        by_ld.setdefault(ld, []).append(
            HousePosition(
                qualifier=qualifier,
                name_keys=frozenset(name_keys),
                party_slug=sos_party_slug(row.get("Party")),
            )
        )
    return by_ld
