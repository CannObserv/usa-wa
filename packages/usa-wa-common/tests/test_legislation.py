"""WA legislation facts (#28): the cosponsor window, and the bill key's namespace."""

from datetime import date, timedelta

import pytest

from usa_wa_common.legislation import (
    COSPONSOR_WINDOW,
    LEGISLATION_NAMESPACES,
    NAMESPACE_BILL,
    NAMESPACE_INITIATIVE,
    UnknownLegislationType,
    bill_key,
    sponsors_settled_on,
)


def test_the_window_is_a_day() -> None:
    """Owner, 2026-12-14: cosponsors may sign on for 24 hours after introduction."""
    assert COSPONSOR_WINDOW == timedelta(hours=24)


def test_a_list_is_settled_from_the_second_day_after_introduction() -> None:
    """``IntroducedDate`` carries no time of day, so the day after may still be inside the
    window: the second calendar day is the earliest sure to be past it."""
    assert sponsors_settled_on(date(2027, 1, 11)) == date(2027, 1, 13)


def test_a_version_not_yet_introduced_has_no_settle_date() -> None:
    """A prefiled bill carries no real ``IntroducedDate`` until it is introduced (the
    2026-12-16 recording): its window has not opened, so nothing about it is settled."""
    assert sponsors_settled_on(None) is None


# --- #28: the bill key's namespace, a typed vocabulary over GetLegislationTypes' codes ---


def test_every_harvested_type_code_has_a_namespace() -> None:
    """#641 Q1 measured seven codes; Q2.3: an initiative is one measure filed in both
    chambers, so it keys apart. Gubernatorial appointments are bills here (owner, 12-14)."""
    assert LEGISLATION_NAMESPACES == {
        "B": NAMESPACE_BILL,
        "CR": NAMESPACE_BILL,
        "JM": NAMESPACE_BILL,
        "JR": NAMESPACE_BILL,
        "R": NAMESPACE_BILL,
        "GA": NAMESPACE_BILL,
        "I": NAMESPACE_INITIATIVE,
    }


def test_a_bill_key_is_structural() -> None:
    assert bill_key("B", "2025-26", 1217) == "bill:2025-26:1217"
    assert bill_key("GA", "2025-26", 9061) == "bill:2025-26:9061"
    assert bill_key("I", "2025-26", 26638) == "initiative:2025-26:26638"


def test_an_unknown_type_is_refused_not_guessed() -> None:
    with pytest.raises(UnknownLegislationType, match="ZZ"):
        bill_key("ZZ", "2025-26", 1)
    with pytest.raises(UnknownLegislationType):
        bill_key(None, "2025-26", 1)
