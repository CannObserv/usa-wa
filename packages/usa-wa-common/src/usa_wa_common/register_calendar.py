"""When the online WAC is due to change (#792): a rule, not a table.

**The Washington State Register** comes out on the first and third Wednesdays of each month
(WAC 1-21-030, which outranks the schedule the Code Reviser prints: "the rules have priority").
**The online WAC changes seven days after each**, current to that issue's last closing date, 14
days before the issue. No official source says so: it is measured, 70 of 92 updates from 2023-03 to
2026-12 on the day, and the rest from 7 days early to 2 days late
(``docs/research/2026-12-29-wsr-calendar-audit.md``).

**Holidays.** An update due on a state holiday comes the next day (2024-12-26, 2026-11-12). An
issue the holiday itself delays to Thursday doesn't delay its update (2024-06-26, 2025-01-08).

The RCW has no such calendar: it changes after a session, and at odd times between.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

#: From an issue's Wednesday to the WAC's update.
UPDATE_LAG = timedelta(days=7)
#: From an issue's last closing date to its Wednesday (WAC 1-21-040).
CLOSING_LEAD = timedelta(days=14)
#: How late an update may be before it is overdue, and how far its currency date may sit from the
#: closing date.
GRACE = timedelta(days=7)

#: The state holidays with a fixed date (RCW 1.16.050), month and day: the only ones a Wednesday
#: can be. The others are Mondays, Thursdays and Fridays, and one that falls on a weekend is kept on
#: the Friday or the Monday.
_FIXED_HOLIDAYS = frozenset({(1, 1), (6, 19), (7, 4), (11, 11), (12, 25)})

_WEDNESDAY = 2


@dataclass(frozen=True)
class WacUpdate:
    """One expected update of the online WAC."""

    #: The day it is due, in Olympia.
    day: date
    #: The date the WAC then says it is current to.
    currency_date: date


def _updates(year: int, month: int) -> tuple[WacUpdate, WacUpdate]:
    """The two updates that follow ``month``'s issues, in order."""
    first = date(year, month, 1)
    first += timedelta(days=(_WEDNESDAY - first.weekday()) % 7)
    return _update(first), _update(first + timedelta(days=14))


def _update(issue: date) -> WacUpdate:
    day = issue + UPDATE_LAG
    if (day.month, day.day) in _FIXED_HOLIDAYS:
        day += timedelta(days=1)
    return WacUpdate(day=day, currency_date=issue - CLOSING_LEAD)


def latest_wac_update(day: date) -> WacUpdate:
    """The newest update due on or before ``day``."""
    last_month = day.replace(day=1) - timedelta(days=1)
    updates = (*_updates(last_month.year, last_month.month), *_updates(day.year, day.month))
    return max((u for u in updates if u.day <= day), key=lambda update: update.day)


def overdue_wac_update(day: date, currency_date: date) -> date | None:
    """The day the newest update was due, if :data:`GRACE` has passed since and the WAC, still
    current to ``currency_date``, hasn't had it; else ``None``."""
    due = latest_wac_update(day - GRACE)
    return due.day if currency_date < due.currency_date - GRACE else None
