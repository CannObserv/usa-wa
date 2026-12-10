"""The WSL House roster the House Position seat matches the ballot against (#79/#105) — pure.

Extracted from the retired per-biennium house-positions normalizer. No DB access — everything
here operates on a ``GetSponsors`` pull, built into ``{LD: [HouseRosterEntry]}``. Lived in
``usa_wa_facts_seats.pdc.matching`` until #471 deleted the PDC winner matchers that shared it
(``match_house_member``, ``find_confirming_senator``) with their one caller, ``pdc.observations``.
"""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

from clearinghouse_core.logging import get_logger
from usa_wa_common.names import fold_token, surname_parts
from usa_wa_common.parties import canonicalize_party
from usa_wa_common.seats import district_number

logger = get_logger(__name__)


@dataclass(frozen=True)
class HouseRosterEntry:
    """One WSL House member for the within-LD match: the stable member id, the folded
    surname tested against a ballot name's keys, and the party for a tiebreak.

    ``surname_parts`` (:func:`~usa_wa_common.names.surname_parts`) is what the ballot match
    falls back on when the whole surname names no candidacy (#713). It is ``()`` for a
    one-part surname."""

    member_id: str
    folded_last: str
    party_slug: str | None
    surname_parts: tuple[str, ...] = ()


def listed_surnames(entries: list[HouseRosterEntry]) -> frozenset[str]:
    """The whole folded surnames of one LD's listed members: the ballot lines they name are
    theirs, never a colleague's surname-part fallback (#713, ``matching_candidacies``'s
    ``taken``)."""
    return frozenset(entry.folded_last for entry in entries)


def _senate_named_ids(sponsor_members: list[dict[str, Any]]) -> set[str]:
    """Member ids of the fully-named Senate rows in one wire — the mover signal (a House row
    sharing one of these ids is a mid-biennium House→Senate mover). Name-blanked stubs excluded."""
    return {
        str(member["Id"])
        for member in sponsor_members
        if member.get("Agency") == "Senate" and (member.get("LastName") or "").strip()
    }


def _parse_house_row(member: dict[str, Any]) -> tuple[str, int] | None:
    """A House row's ``(stripped surname, LD number)`` if it can seat a member, else ``None``
    (non-House agency, name-blanked stub, or unparseable district). The **one** definition of
    "a House row that participates" — shared by :func:`build_house_roster` (uses the values) and
    :func:`house_mover_ids` (checks membership), so the mover set the overlay gates on and the set
    the roster excludes cannot drift (#145)."""
    if member.get("Agency") != "House":
        return None
    last = (member.get("LastName") or "").strip()
    ld = district_number(member.get("District"))
    if not last or ld is None:
        return None
    return last, ld


def house_mover_ids(sponsor_members: list[dict[str, Any]]) -> set[str]:
    """The #105 (a) mover set for one biennium — parseable House rows whose stable ``Id`` also
    appears in a named Senate row (#145). Identical to the set :func:`build_house_roster`
    excludes (both route through :func:`_parse_house_row` + :func:`_senate_named_ids`), exposed so
    the operator overlay can synthesize a mover's closed House tenure (`vacated`) **without**
    re-including them in the roster (which perturbs the #103 elimination and splits the
    backfiller). Pure; no keep_ids exemption — the true mover set, gate-only."""
    senate_ids = _senate_named_ids(sponsor_members)
    return {
        str(member["Id"])
        for member in sponsor_members
        if _parse_house_row(member) is not None and str(member["Id"]) in senate_ids
    }


def build_house_roster(
    sponsor_members: list[dict[str, Any]],
    exclude_ids: AbstractSet[str] = frozenset(),
    keep_ids: AbstractSet[str] = frozenset(),
) -> dict[int, list[HouseRosterEntry]]:
    """Group WSL ``GetSponsors`` **House** rows by LD number for the winner match.

    Only House rows with a parseable district + last name participate (Senate rows,
    name-blanked stubs, and blank districts are skipped — they can't seat a House member).

    **Mover exclusion (#105 (a)).** A mid-biennium House→Senate mover keeps a fully-named
    House row under the *same* stable ``Id`` as their Senate row (Alvarado ``34024``, Hunt
    ``35410`` — the same wire identifies the move), so any House row whose ``Id`` also appears
    in a named Senate row is dropped: the LD then reads 2-member and the #103 elimination can
    seat the real appointed replacement. Id-keyed (no name folding), so it survives a mover who
    also changed LDs. Directional by design — WA mid-biennium chamber moves are House→Senate
    appointments; the per-exclusion log line is the tripwire if the reverse ever appears.

    ``exclude_ids`` drops additional member ids the caller has corroborated as stale
    (:func:`usa_wa_adapter_legislature.sponsors.roster_hygiene.stale_member_ids`, #105 (b)).

    ``keep_ids`` **exempts** ids from BOTH the mover and stale exclusions. Since #145 the House
    builder passes ``event_members − house_mover_ids(...)`` here, so keep_ids serves only the
    **non-mover** event members (a stale/departed member the overlay dates, whose span must be
    built): an operator-touched **mover** is deliberately NOT kept — re-including them would
    re-run the #103 elimination and split the backfiller, so the overlay synthesizes their closed
    House tenure from the ``vacated`` instead (:func:`house_mover_ids` is that gate signal)."""
    senate_ids = _senate_named_ids(sponsor_members)
    roster: dict[int, list[HouseRosterEntry]] = {}
    for member in sponsor_members:
        parsed = _parse_house_row(member)
        if parsed is None:
            continue
        last, ld = parsed
        member_id = str(member["Id"])
        if member_id not in keep_ids and member_id in senate_ids:
            logger.info(
                "house_roster_mover_excluded",
                extra={"member_id": member_id, "member_name": member.get("Name"), "ld": ld},
            )
            continue
        if member_id not in keep_ids and member_id in exclude_ids:
            continue
        roster.setdefault(ld, []).append(
            HouseRosterEntry(
                member_id=str(member["Id"]),
                folded_last=fold_token(last),
                party_slug=canonicalize_party(member.get("Party")),
                surname_parts=surname_parts(last),
            )
        )
    return roster
