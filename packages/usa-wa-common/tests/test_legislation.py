"""WA's cosponsor window (#28): when a version's sponsor list stops changing."""

from datetime import date, timedelta

from usa_wa_common.legislation import COSPONSOR_WINDOW, sponsors_settled_on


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
