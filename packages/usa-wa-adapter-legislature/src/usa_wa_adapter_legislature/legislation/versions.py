"""Which versions the legislation harvest asks about (#28), read off parsed wire rows.

A version is ``(Biennium, BillId)`` (#641 Q2); ``BillId`` is WSL's opaque version id and is
never parsed (:func:`names_before_engrossing` builds names from a field, and checks the id against
it). What decides is data: ``EngrossedVersion``, and the type's code from
``ShortLegislationType`` — ARCHITECTURE rule 2.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from typing import Any

#: Types whose versions are not asked for sponsors (#641 Q4): a gubernatorial appointment has
#: none (an empty list), and an initiative's sponsor is "the People" (id 5592) while its
#: ``IL26-…`` ids fault ``GetSponsors``. Codes from ``GetLegislationTypes``.
SPONSORLESS_TYPES = frozenset({"GA", "I"})


def real_date(value: datetime | date | None) -> date | None:
    """A wire date, or ``None`` for an absent one: WSL writes the .NET minimum, 0001-01-01,
    for a version not yet introduced and on inactive copies (#641 Q1, the 2026-12-16 prefile
    recording)."""
    if value is None or value.year == 1:
        return None
    return value.date() if isinstance(value, datetime) else value


def type_code(row: dict[str, Any]) -> str | None:
    """The version's legislation-type code (``B``, ``GA``, …)."""
    nested = row.get("ShortLegislationType") or {}
    return nested.get("ShortLegislationType") if isinstance(nested, dict) else nested


def asks_sponsors(row: dict[str, Any]) -> bool:
    """Whether the version's type has a sponsor list to ask for."""
    return type_code(row) not in SPONSORLESS_TYPES


def sponsor_list_versions(rows: Iterable[dict[str, Any]], biennium: str) -> dict[str, str]:
    """``BillId`` → the ``BillId`` whose sponsor list it takes, for ``biennium``'s versions.

    Owner, 2026-12-14: engrossing never changes the list, so an engrossed version takes the
    list of the version with its number, type and ``SubstituteVersion`` and
    ``EngrossedVersion = 0``. Where WSL lists no such version (``ESSB 5167`` in 2025-26, a few
    hundred in 2023-24) the lowest engrossed one stands in and is itself asked (#641 Q4). A
    substitute's list is its own."""
    groups: dict[tuple[Any, Any, Any], set[tuple[int, str]]] = {}
    for row in rows:
        if row.get("Biennium") != biennium:
            continue
        key = (row.get("BillNumber"), row.get("SubstituteVersion"), type_code(row))
        groups.setdefault(key, set()).add((row.get("EngrossedVersion") or 0, row["BillId"]))
    lists = {}
    for members in groups.values():
        source = min(members)[1]
        lists.update({bill_id: source for _, bill_id in members})
    return lists


def _engrossing_mark(engrossed: int) -> str:
    """What WSL puts before a version's id at its ``engrossed``-th engrossing."""
    return "" if engrossed == 0 else "E" if engrossed == 1 else f"{engrossed}E"


def names_before_engrossing(bill_id: str, engrossed: int | None) -> list[str]:
    """The ids a version had before its latest engrossing, earliest first (#828).

    Engrossing renames a version (``SB 5175`` → ``ESB 5175``), and once a biennium closes WSL
    lists only the last name; an agenda keeps the one it was heard under. The mark comes from
    ``EngrossedVersion``, and every engrossed id from 1991-92 to 2025-26 opens with its own
    (6,622 of 6,622, 2027-01-01). One that doesn't gets no earlier names, so an item heard under
    one stays unmatched and warns."""
    mark = _engrossing_mark(engrossed or 0)
    if not engrossed or not bill_id.startswith(mark):
        return []
    return [_engrossing_mark(n) + bill_id.removeprefix(mark) for n in range(engrossed)]


def sponsor_versions(rows: Iterable[dict[str, Any]], biennium: str) -> dict[str, date | None]:
    """``BillId`` → introduced date for ``biennium``'s versions that are asked for sponsors:
    each version whose list is its own (:func:`sponsor_list_versions`), of a type that has one.

    Rows may span bienniums and repeat a version (#641 Q1); a copy's real ``IntroducedDate``
    wins over a sentinel copy's, whichever comes first."""
    rows = list(rows)
    lists = sponsor_list_versions(rows, biennium)
    versions: dict[str, date | None] = {}
    for row in rows:
        if row.get("Biennium") != biennium or not asks_sponsors(row):
            continue
        if lists[row["BillId"]] != row["BillId"]:
            continue
        introduced = real_date(row.get("IntroducedDate"))
        if versions.get(row["BillId"]) is None:
            versions[row["BillId"]] = introduced
    return versions


def bill_numbers(rows: Iterable[dict[str, Any]], biennium: str) -> set[int]:
    """The bill numbers ``rows`` list for ``biennium``."""
    return {row["BillNumber"] for row in rows if row.get("Biennium") == biennium}
