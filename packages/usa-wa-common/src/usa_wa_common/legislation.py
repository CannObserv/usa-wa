"""WA legislative practice the legislation harvest schedules by, and the bill key (#28).
Source-free.

**The cosponsor window** (owner, 2026-12-14): in Washington, cosponsors may sign on to a bill
for 24 hours after it is introduced, and its sponsor list does not change after that. It is
WA's rule, not a general one, so it lives here and not in the framework. The harvest asks a
version's list twice in session — when first seen, and once settled — and a closed
biennium's once (#641 Q3, Q4).
"""

from __future__ import annotations

from datetime import date, timedelta

#: How long after introduction cosponsors may still sign on.
COSPONSOR_WINDOW = timedelta(hours=24)


def sponsors_settled_on(introduced: date | None) -> date | None:
    """The first date a version's sponsor list is sure to be settled, or ``None`` before it is
    introduced.

    ``IntroducedDate`` carries no time of day (all 5,245 rows of 2025-26 read ``T00:00:00``),
    so a version introduced late on day *d* is still inside its window on *d* + 1: the second
    calendar day after is the earliest that is past it whatever the hour. A version not yet
    introduced — a prefiled bill, whose wire carries the 0001-01-01 sentinel — has no window
    open yet, so nothing about its list is settled."""
    if introduced is None:
        return None
    window_days = -(-COSPONSOR_WINDOW // timedelta(days=1))  # rounded up to whole days: 1
    return introduced + timedelta(days=window_days + 1)


#: **The bill key's namespace** (#641 Q2, owner 2026-12-14). WSL's own ``(biennium, number)``
#: identifies a bill, except for an initiative: one measure filed in both chambers (``HI n``
#: and ``SI n``), whose number may also be a House bill's (2023-24's 2081, 2109, …). So an
#: initiative keys in a namespace of its own and every other type keys as a bill —
#: gubernatorial appointments included (owner: shown like a bill all session).
NAMESPACE_BILL = "bill"
NAMESPACE_INITIATIVE = "initiative"

#: ``GetLegislationTypes``' codes → namespace: the seven #641 Q1 measured. A code missing
#: here is refused (:class:`UnknownLegislationType`), never guessed into a namespace.
LEGISLATION_NAMESPACES: dict[str, str] = {
    "B": NAMESPACE_BILL,
    "CR": NAMESPACE_BILL,
    "JM": NAMESPACE_BILL,
    "JR": NAMESPACE_BILL,
    "R": NAMESPACE_BILL,
    "GA": NAMESPACE_BILL,
    "I": NAMESPACE_INITIATIVE,
}


class UnknownLegislationType(ValueError):
    """A legislation-type code with no namespace: a new upstream type to decide on."""


def bill_key(type_code: str | None, biennium: str, number: int) -> str:
    """The structural key of a bill (``bill:2025-26:1217``) or an initiative
    (``initiative:2025-26:26638``): no registry entry, since nothing about a bill merges or
    renames, and no identity crosses bienniums (#641 Q2.5)."""
    namespace = LEGISLATION_NAMESPACES.get(type_code or "")
    if namespace is None:
        raise UnknownLegislationType(f"legislation type {type_code!r} has no bill namespace")
    return f"{namespace}:{biennium}:{number}"
