"""Which versions the legislation harvest asks about (#28), read off parsed wire rows.

A version is ``(Biennium, BillId)`` (#641 Q2); ``BillId`` is WSL's opaque version id and is
never parsed. What decides is data: ``EngrossedVersion``, and the type's code from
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
    """Whether the version's sponsor list is asked for: not engrossed (owner, 2026-12-14:
    engrossing never changes the list) and not a sponsorless type."""
    return not row.get("EngrossedVersion") and type_code(row) not in SPONSORLESS_TYPES


def sponsor_versions(rows: Iterable[dict[str, Any]], biennium: str) -> dict[str, date | None]:
    """``BillId`` → introduced date for ``biennium``'s versions that are asked for sponsors.

    Rows may span bienniums and repeat a version (#641 Q1); a copy's real ``IntroducedDate``
    wins over a sentinel copy's, whichever comes first."""
    versions: dict[str, date | None] = {}
    for row in rows:
        if row.get("Biennium") != biennium or not asks_sponsors(row):
            continue
        introduced = real_date(row.get("IntroducedDate"))
        if versions.get(row["BillId"]) is None:
            versions[row["BillId"]] = introduced
    return versions


def bill_numbers(rows: Iterable[dict[str, Any]], biennium: str) -> set[int]:
    """The bill numbers ``rows`` list for ``biennium``."""
    return {row["BillNumber"] for row in rows if row.get("Biennium") == biennium}
