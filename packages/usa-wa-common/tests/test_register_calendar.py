"""When the online WAC is due to change (#792): the Register's calendar, plus seven days.

``PRINTED`` is the Code Reviser's own closing-date calendar, as WSR 26-21 prints it (recorded
2026-12-29, ``docs/research/cassettes/792/``). The holiday cases are the file dates measured in
``docs/research/2026-12-29-wsr-calendar-audit.md``.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from usa_wa_common.register_calendar import (
    WacUpdate,
    latest_wac_update,
    overdue_wac_update,
)

#: Issue, the last closing date (RDS, or 14 pages at most), and the publication date.
PRINTED = """
26-13 2026-06-17 2026-07-01
26-14 2026-07-01 2026-07-15
26-15 2026-07-22 2026-08-05
26-16 2026-08-05 2026-08-19
26-17 2026-08-19 2026-09-02
26-18 2026-09-02 2026-09-16
26-19 2026-09-23 2026-10-07
26-20 2026-10-07 2026-10-21
26-21 2026-10-21 2026-11-04
26-22 2026-11-04 2026-11-18
26-23 2026-11-18 2026-12-02
26-24 2026-12-02 2026-12-16
27-01 2026-12-23 2027-01-06
27-02 2027-01-06 2027-01-20
27-03 2027-01-20 2027-02-03
27-04 2027-02-03 2027-02-17
27-05 2027-02-17 2027-03-03
27-06 2027-03-03 2027-03-17
27-07 2027-03-24 2027-04-07
27-08 2027-04-07 2027-04-21
27-09 2027-04-21 2027-05-05
27-10 2027-05-05 2027-05-19
27-11 2027-05-19 2027-06-02
27-12 2027-06-02 2027-06-16
27-13 2027-06-23 2027-07-07
27-14 2027-07-07 2027-07-21
27-15 2027-07-21 2027-08-04
27-16 2027-08-04 2027-08-18
27-17 2027-08-18 2027-09-01
27-18 2027-09-01 2027-09-15
27-19 2027-09-22 2027-10-06
27-20 2027-10-06 2027-10-20
27-21 2027-10-20 2027-11-03
27-22 2027-11-03 2027-11-17
27-23 2027-11-17 2027-12-01
27-24 2027-12-01 2027-12-15
"""
ROWS = [
    (issue, date.fromisoformat(closing), date.fromisoformat(published))
    for issue, closing, published in (line.split() for line in PRINTED.split("\n") if line)
]


@pytest.mark.parametrize("issue,closing,published", ROWS, ids=[row[0] for row in ROWS])
def test_every_printed_issue_has_its_update(issue, closing, published):
    """The rule gives the update of every issue the Code Reviser printed: a week after it is
    published, current to its last closing date."""
    due = published + timedelta(days=7)
    if due == date(2026, 11, 11):  # Veterans Day
        due = date(2026, 11, 12)
    assert latest_wac_update(due) == WacUpdate(day=due, currency_date=closing)


def test_the_rule_gives_no_update_the_calendar_does_not():
    printed = {closing for _issue, closing, _published in ROWS}
    first, last = date(2026, 7, 8), date(2027, 12, 22)
    given = {
        latest_wac_update(first + timedelta(days=n)).currency_date
        for n in range((last - first).days + 1)
    }
    assert given == printed


@pytest.mark.parametrize(
    "holiday,due",
    [
        (date(2024, 12, 25), date(2024, 12, 26)),
        (date(2026, 11, 11), date(2026, 11, 12)),
    ],
)
def test_an_update_due_on_a_state_holiday_is_due_the_next_day(holiday, due):
    assert latest_wac_update(holiday).day == holiday - timedelta(days=14)
    assert latest_wac_update(due).day == due


@pytest.mark.parametrize("due", [date(2024, 6, 26), date(2025, 1, 8)])
def test_a_register_delayed_by_a_holiday_does_not_delay_the_update(due):
    """Juneteenth 2024 and New Year's Day 2025 were the Register's own Wednesdays."""
    assert latest_wac_update(due).day == due


def test_before_the_months_first_update_the_latest_is_last_months():
    assert latest_wac_update(date(2027, 1, 12)).day == date(2026, 12, 23)


class TestOverdue:
    """An update a week late: none of the 92 measured was more than two days late."""

    def test_an_update_seen_is_not_overdue(self):
        assert overdue_wac_update(date(2026, 12, 30), date(2026, 12, 2)) is None

    def test_a_week_past_the_day_with_the_old_currency_date_is_overdue(self):
        assert overdue_wac_update(date(2027, 1, 20), date(2026, 12, 2)) == date(2027, 1, 13)

    def test_a_day_short_of_a_week_is_not(self):
        assert overdue_wac_update(date(2027, 1, 19), date(2026, 12, 2)) is None

    def test_the_currency_date_may_differ_by_days_from_the_closing_date(self):
        """Only two are known, so a date a few days off is the same issue's."""
        assert overdue_wac_update(date(2027, 1, 20), date(2026, 12, 17)) is None

    def test_an_early_update_is_not_overdue(self):
        assert overdue_wac_update(date(2027, 1, 20), date(2027, 1, 6)) is None
