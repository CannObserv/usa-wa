"""The directories' and journals' re-check is the raw harvest, bare, on a monthly timer (#648).

``usa-wa-leg-documents-recheck.service`` runs
``usa_wa_adapter_legislature.leg_documents.raw_harvest`` with **no arguments**, and that's the
design:

* **No** ``--dry-run``. Unlike the roster's monthly check (#237), this one *is* the capture: a
  new edition or a re-issued journal is archived the month it appears. The harvest GETs only
  hrefs it hasn't recorded and writes only on new bytes, so a quiet month leaves ``raw/``
  untouched.
* **No** ``--refetch``. The site serves no validators and mints a new media key per upload,
  so the href is the change signal; re-downloading 116 MiB a month to compare digests is the
  operator's audit, by hand.
* **No** ``--feed`` or ``--journal-year``. Both feeds, and each biennium's day one from 2025
  through this year, so 2027's arrives with no change here.

Pinned by driving the harvest's own ``main()`` with the unit's argv rather than by matching
strings. No DB: ``patch_job_runtime`` stands in for the session.
"""

from __future__ import annotations

import shlex
from unittest.mock import patch

import pytest
from systemd_units import DEPLOY, parse_seconds, unit_value, unit_values

from clearinghouse_core.job import EXIT_DEGRADED, EXIT_OK
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_legislature.leg_documents import raw_harvest as harvest_module
from usa_wa_adapter_legislature.leg_documents.coverage import FEEDS
from usa_wa_adapter_legislature.leg_documents.raw_harvest import LegDocumentsSummary
from usa_wa_adapter_legislature.roster_pdf.transport import DEFAULT_LEG_MIN_REQUEST_INTERVAL

SERVICE = DEPLOY / "usa-wa-leg-documents-recheck.service"
TIMER = DEPLOY / "usa-wa-leg-documents-recheck.timer"
ROSTER_TIMER = DEPLOY / "usa-wa-roster-pdf-recheck.timer"
HARVEST_MODULE = "usa_wa_adapter_legislature.leg_documents.raw_harvest"

#: A first run's requests: 70 directory editions, five journal issues, eight index pages,
#: with headroom for the editions to come.
FIRST_RUN_GETS = 100
#: Per GET on top of the courtesy gate: the largest edition (7.5 MB) took ~2 s live.
SECONDS_PER_GET = 10


def _harvest_argv() -> list[str]:
    """The arguments the unit passes the harvest module: everything after ``-m <module>``."""
    commands = unit_values(SERVICE, "Service", "ExecStart")
    assert len(commands) == 1, f"{SERVICE.name}: expected one ExecStart, found {commands}"
    tokens = shlex.split(commands[0])
    assert tokens[tokens.index("-m") + 1] == HARVEST_MODULE, (
        f"{SERVICE.name} no longer runs the directories' and journals' harvest"
    )
    return tokens[tokens.index("-m") + 2 :]


def test_the_unit_takes_no_arguments() -> None:
    assert _harvest_argv() == []


def test_the_unit_archives_both_feeds_for_real(monkeypatch) -> None:
    """The unit's argv, parsed by the harvest itself: both feeds, not a dry run, no refetch."""
    patch_job_runtime(monkeypatch)
    calls: list[dict] = []

    async def _fake_harvest(_root, **kwargs):
        calls.append(kwargs)
        return LegDocumentsSummary(today="2027-01-02")

    with patch.object(harvest_module, "harvest_leg_documents_raw", _fake_harvest):
        assert harvest_module.main(_harvest_argv()) == EXIT_OK

    [call] = calls
    assert call["feeds"] == FEEDS
    assert call["dry_run"] is False
    assert call["refetch"] is False
    assert not call["journal_years"]
    assert not call["stated_urls"]


@pytest.mark.parametrize(
    "condition",
    [
        {"directory": {"unreadable": "UnreadableIndex", "vanished": False}},
        {"journal": {"unreadable": None, "vanished": True}},
    ],
    ids=["unreadable", "vanished"],
)
def test_operator_conditions_exit_degraded_so_the_alert_fires(monkeypatch, condition) -> None:
    patch_job_runtime(monkeypatch)

    async def _degraded(_root, **_kwargs):
        return LegDocumentsSummary(today="2027-01-02", feeds=condition)

    with patch.object(harvest_module, "harvest_leg_documents_raw", _degraded):
        assert harvest_module.main(_harvest_argv()) == EXIT_DEGRADED
    assert unit_values(SERVICE, "Unit", "OnFailure") == ["usa-wa-notify-failure@%n.service"]


def test_a_new_edition_is_not_an_alert(monkeypatch) -> None:
    """News, not a fault: the run exits 0 and ``OnFailure=`` stays quiet."""
    patch_job_runtime(monkeypatch)

    async def _news(_root, **_kwargs):
        return LegDocumentsSummary(
            today="2027-02-02",
            feeds={"journal": {"unreadable": None, "vanished": False, "new": 2}},
            new_resources=["legjournal:sj_27_001:abcdefabcdef"],
        )

    with patch.object(harvest_module, "harvest_leg_documents_raw", _news):
        assert harvest_module.main(_harvest_argv()) == EXIT_OK


def test_the_timer_is_monthly_and_catches_up_after_downtime() -> None:
    (on_calendar,) = unit_values(TIMER, "Timer", "OnCalendar")
    assert on_calendar.split()[0].startswith("*-*-"), f"{TIMER.name}: {on_calendar!r}"
    assert unit_value(TIMER, "Timer", "Persistent") == "true"


def test_it_never_shares_a_day_with_the_roster_check() -> None:
    """The ``leg.wa.gov`` limiter is in-process: two processes on one host would double the
    rate, so the two monthly checks keep different days."""
    (ours,) = unit_values(TIMER, "Timer", "OnCalendar")
    (roster,) = unit_values(ROSTER_TIMER, "Timer", "OnCalendar")
    assert ours.split()[0] != roster.split()[0]


def test_the_timeout_outlasts_a_first_full_harvest() -> None:
    """A by-hand first run of the unit fetches every edition; it must end inside the bound."""
    timeout = parse_seconds(unit_value(SERVICE, "Service", "TimeoutStartSec"))
    assert FIRST_RUN_GETS * (DEFAULT_LEG_MIN_REQUEST_INTERVAL + SECONDS_PER_GET) <= timeout
