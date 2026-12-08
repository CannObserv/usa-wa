"""Pure results-archive workbook → House general candidacies and winners (#140).

The third producer of the House Position map, after the results CSV and the 2026 platform
workbook: the SOS *Washington State Elections Results Archive* (1910–2006), audited in #585 and
archived by #638. One sheet, one row per candidacy, with no winner flag.

:func:`house_general_rows` stages the House candidacies of every even-year **general**, behind
the guards #585 measured (Recommendation, item 4):

- **Elections keyed on year and type.** The year is the one ``Description`` leads with and the
  type is ``ElectionTypeID``'s; ``ElectionDate`` is wrong for 31 of 59 generals and is never read.
- **No odd-year row.** Six of the sixteen real House specials carry the wrong Position.
- **No repeated race.** Most of ``1983 General`` repeats 1982 vote for vote under re-keyed names.
  A race whose sorted vote counts equal the same office's in an earlier election of the same
  type is dropped, found by the counts over the whole legislative sheet (both chambers, every
  year), never by a list of districts. On the held file it drops exactly that block's 19 races.
  The type is in the comparison because an unopposed candidate's primary and general can
  honestly carry one count.
- **No re-filing.** A House race filed under the Senate office (1990 LD 39 Position 1, 1996 LD 43)
  is not a House row here, so it stages nothing; the district's correctly labelled races stay.
- **``BallotName``**, never ``LastName`` (a boolean cell for the surname ``True``).
- **By shape, never an exact label.** Columns are found by header keyword, the chamber by the
  office naming a representative inside a legislative office type, the LD by the digits after
  ``District``, the Position by ``OfficePosition``'s trailing digits.

:func:`archive_house_winners` reduces staged rows to each race's winner through the same
:func:`~usa_wa_adapter_sos.results.normalize.house_winners` the results CSV uses, with the curated
:data:`~usa_wa_adapter_sos.archive.aliases.BALLOT_ALIASES`. Winners only: fed every candidacy,
five members publish at a Position they lost (#585 Recommendation 2).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from usa_wa_adapter_sos.archive.aliases import BALLOT_ALIASES
from usa_wa_adapter_sos.results.normalize import HouseCandidacy, house_winners
from usa_wa_adapter_sos.results.workbook import Row, WorkbookUnreadable, sheet_tables
from usa_wa_common.ballot import HousePositionsByLd
from usa_wa_common.names import surname_match_set
from usa_wa_common.seats import canonical_position

#: Header keyword (lower-cased, spaces dropped) → the column it locates. ``officetype`` and
#: ``officename`` before a bare ``office`` would be ambiguous, so every keyword is specific.
_COLUMNS = {
    "election": "electionid",
    "description": "description",
    "kind": "electiontype",
    "office_type": "officetype",
    "office": "officename",
    "position": "officeposition",
    "candidate": "ballotname",
    "party": "party",
    "votes": "votes",
}

_YEAR = re.compile(r"\b(1[89]\d\d|20\d\d)\b")
_DISTRICT = re.compile(r"district\D*(\d+)", re.IGNORECASE)
_TRAILING_NUMBER = re.compile(r"(\d+)\s*$")

#: ``(chamber, LD, Position)``: one office. The Senate's Position is ``None``.
Office = tuple[str, int, str | None]


def house_general_rows(wire: bytes) -> list[dict[str, Any]]:
    """Every even-year general House candidacy in the archive, in sheet order, guarded.

    Each row: ``election_year``, ``ld``, ``position`` (the ballot's digit), ``candidate``
    (``BallotName``, stripped), ``party`` (``PartyName``) and ``votes`` (``None`` when blank).
    Raises :class:`WorkbookUnreadable` when no sheet carries the archive's columns, or when one
    year's House rows come from two general elections that do not repeat each other: pooled,
    their candidacies would make one race."""
    columns, rows = _archive_table(wire)
    races = _legislative_races(rows, columns)
    repeats = _repeated_races(races)
    out = []
    elections: dict[int, set[str]] = {}
    for (year, kind, election, office), candidacies in races.items():
        chamber, ld, position = office
        if (
            chamber != "house"
            or position is None
            or year % 2
            or "general" not in kind
            or (election, office) in repeats
        ):
            continue
        elections.setdefault(year, set()).add(election)
        for candidate, party, votes in candidacies:
            out.append(
                {
                    "election_year": year,
                    "ld": ld,
                    "position": position,
                    "candidate": candidate,
                    "party": party,
                    "votes": votes,
                }
            )
    pooled = {year: sorted(ids) for year, ids in elections.items() if len(ids) > 1}
    if pooled:
        raise WorkbookUnreadable(f"more than one House general election in a year: {pooled}")
    return out


def archive_house_winners(rows: Iterable[Mapping[str, Any]]) -> dict[int, HousePositionsByLd]:
    """Staged archive rows → ``{election year: {LD: [HousePosition]}}``, each race's winner.

    A Position the seat model has no qualifier for (LD 42's third seat, 1966–1970) is skipped.
    Each candidacy carries the curated alias of its own race, if any."""
    by_year: dict[int, list[HouseCandidacy]] = {}
    for row in rows:
        qualifier = canonical_position(row["position"])
        if qualifier is None:
            continue
        year, ld = int(row["election_year"]), int(row["ld"])
        candidate = str(row["candidate"])
        votes = row.get("votes")
        by_year.setdefault(year, []).append(
            HouseCandidacy(
                ld,
                qualifier,
                candidate,
                row.get("party"),
                None if votes is None or votes != votes else int(votes),
                alias_keys=_alias_keys(year, ld, candidate),
            )
        )
    return {year: house_winners(candidacies) for year, candidacies in by_year.items()}


def _alias_keys(year: int, ld: int, candidate: str) -> frozenset[str]:
    """The canonical folds the curated table gives this candidacy's own race."""
    return frozenset(
        BALLOT_ALIASES[(year, ld, key)]
        for key in surname_match_set(candidate)
        if (year, ld, key) in BALLOT_ALIASES
    )


def _archive_table(wire: bytes) -> tuple[dict[str, int], list[Row]]:
    """The archive sheet's column indexes and data rows: the first sheet whose header
    carries every wanted column."""
    for _name, rows in sheet_tables(wire):
        if not rows:
            continue
        names = [re.sub(r"\s+", "", (cell or "")).lower() for cell in rows[0]]
        columns = {}
        for key, keyword in _COLUMNS.items():
            index = next((i for i, name in enumerate(names) if keyword in name), None)
            if index is None:
                break
            columns[key] = index
        else:
            return columns, rows[1:]
    raise WorkbookUnreadable("no sheet carries the results archive's columns")


#: ``(year, election type, election id, office)`` → ``[(candidate, party, votes)]``.
Races = dict[tuple[int, str, str, Office], list[tuple[str, str | None, int | None]]]


def _legislative_races(rows: list[Row], columns: dict[str, int]) -> Races:
    """Every legislative candidacy, grouped by election and office, in sheet order. A row
    with no year, no office shape or a blank ballot name is skipped."""
    races: Races = {}
    for row in rows:
        if "legislative" not in _cell(row, columns["office_type"]).lower():
            continue
        office = _office(_cell(row, columns["office"]), _cell(row, columns["position"]))
        year = _YEAR.search(_cell(row, columns["description"]))
        candidate = _cell(row, columns["candidate"])
        if office is None or year is None or not candidate:
            continue
        kind = _cell(row, columns["kind"]).lower()
        election = _cell(row, columns["election"]) or _cell(row, columns["description"])
        party = _cell(row, columns["party"]) or None
        races.setdefault((int(year.group(1)), kind, election, office), []).append(
            (candidate, party, _votes(_cell(row, columns["votes"])))
        )
    return races


def _office(name: str, position: str) -> Office | None:
    """A legislative office by shape: the chamber its name names, its LD and House Position."""
    lowered = name.lower()
    district = _DISTRICT.search(name)
    if district is None:
        return None
    if "representative" in lowered and "senator" not in lowered:
        number = _TRAILING_NUMBER.search(position)
        return ("house", int(district.group(1)), number.group(1) if number else None)
    if "senator" in lowered and "representative" not in lowered:
        return ("senate", int(district.group(1)), None)
    return None


def _repeated_races(races: Races) -> set[tuple[str, Office]]:
    """``(election id, office)`` of every race whose sorted vote counts equal the same office's
    in an earlier election of the same type. A race with a blank count is never compared."""
    first: dict[tuple[str, Office, tuple[int, ...]], tuple[int, str]] = {}
    repeats: set[tuple[str, Office]] = set()
    for year, kind, election, office in sorted(races, key=lambda k: (k[0], k[2])):
        candidacies = races[(year, kind, election, office)]
        counts = [votes for _, _, votes in candidacies if votes is not None]
        if len(counts) < len(candidacies):
            continue
        signature = (kind, office, tuple(sorted(counts)))
        seen = first.setdefault(signature, (year, election))
        if seen != (year, election):
            repeats.add((election, office))
    return repeats


def _cell(row: Row, index: int) -> str:
    """A row's stripped cell text, ``""`` when absent."""
    value = row[index] if index < len(row) else None
    return (value or "").strip()


def _votes(text: str) -> int | None:
    """A vote count (a number cell reads ``"41"`` or ``"41.0"``), else ``None``."""
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else None
