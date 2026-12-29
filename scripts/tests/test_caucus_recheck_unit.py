"""The caucus proposal re-check is the raw harvest, bare, on a daily timer (#647).

``usa-wa-caucus-coc-recheck.service`` runs
``usa_wa_adapter_legislature.caucus.raw_harvest`` with **no arguments**, and that's the
design:

* **No** ``--dry-run``. Unlike the roster's monthly check (#237), this one *is* the capture.
  A revision missed before day one is lost upstream, so the run archives it the day it
  appears. The harvest writes only on a changed digest, so a quiet day leaves ``raw/``
  untouched.
* **No** ``--caucus``. All four, every day.
* **No date of its own.** The end date lives in ``CURRENT_CYCLE``. Past day one the run exits
  ``4`` (cycle closed), so the timer is retired, or the cycle rolled, by a person rather than
  forgotten.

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
from usa_wa_adapter_legislature.caucus import raw_harvest as harvest_module
from usa_wa_adapter_legislature.caucus import transport as transport_module
from usa_wa_adapter_legislature.caucus.coverage import CAUCUSES
from usa_wa_adapter_legislature.caucus.raw_harvest import CaucusHarvestSummary
from usa_wa_adapter_legislature.caucus.resources import CURRENT_CYCLE

SERVICE = DEPLOY / "usa-wa-caucus-coc-recheck.service"
TIMER = DEPLOY / "usa-wa-caucus-coc-recheck.timer"
HARVEST_MODULE = "usa_wa_adapter_legislature.caucus.raw_harvest"


def _harvest_argv() -> list[str]:
    """The arguments the unit passes the harvest module: everything after ``-m <module>``."""
    commands = unit_values(SERVICE, "Service", "ExecStart")
    assert len(commands) == 1, f"{SERVICE.name}: expected one ExecStart, found {commands}"
    tokens = shlex.split(commands[0])
    assert tokens[tokens.index("-m") + 1] == HARVEST_MODULE, (
        f"{SERVICE.name} no longer runs the caucus harvest"
    )
    return tokens[tokens.index("-m") + 2 :]


def test_the_unit_archives_every_caucus_for_real(monkeypatch) -> None:
    """The unit's argv, parsed by the harvest itself: all four caucuses, not a dry run."""
    patch_job_runtime(monkeypatch)
    calls: list[dict] = []

    async def _fake_harvest(_root, **kwargs):
        calls.append(kwargs)
        return CaucusHarvestSummary(biennium="2027-28", today="2026-12-01")

    with patch.object(harvest_module, "harvest_caucus_raw", _fake_harvest):
        assert harvest_module.main(_harvest_argv()) == EXIT_OK

    [call] = calls
    assert call["caucuses"] == CAUCUSES
    assert call["dry_run"] is False


def test_the_unit_takes_no_arguments() -> None:
    assert _harvest_argv() == []


#: A caucus outcome as ``raw_harvest._outcome`` builds it, settled by ``_judge`` (#816).
_SETTLED = {"unreadable": None, "vanished": False, "stale": False, "alert_deferred": False}


@pytest.mark.parametrize(
    "condition",
    [
        {"cycle_closed": True},
        {"caucuses": {"sdc": {**_SETTLED, "unreadable": "503"}}},
        {"caucuses": {"src": {**_SETTLED, "stale": True}}},
        {"caucuses": {"sdc": {**_SETTLED, "vanished": True}}},
    ],
    ids=["cycle-closed", "unreadable", "stale", "vanished"],
)
def test_operator_conditions_exit_degraded_so_the_alert_fires(monkeypatch, condition) -> None:
    patch_job_runtime(monkeypatch)

    async def _degraded(_root, **_kwargs):
        return CaucusHarvestSummary(biennium="2027-28", today="2027-01-12", **condition)

    with patch.object(harvest_module, "harvest_caucus_raw", _degraded):
        assert harvest_module.main(_harvest_argv()) == EXIT_DEGRADED
    assert unit_values(SERVICE, "Unit", "OnFailure") == ["usa-wa-notify-failure@%n.service"]


def test_a_new_revision_is_not_an_alert(monkeypatch) -> None:
    """News, not a fault: the run exits 0 and ``OnFailure=`` stays quiet."""
    patch_job_runtime(monkeypatch)

    async def _news(_root, **_kwargs):
        return CaucusHarvestSummary(
            biennium="2027-28",
            today="2027-01-08",
            caucuses={"sdc": {**_SETTLED, "new_revisions": 1}},
            new_revisions=["coc:2027-28:2027-01-08:abcdefabcdef:x.pdf"],
        )

    with patch.object(harvest_module, "harvest_caucus_raw", _news):
        assert harvest_module.main(_harvest_argv()) == EXIT_OK


def test_the_timer_is_daily_and_catches_up_after_downtime() -> None:
    """Daily, because SDC's 2025 revision landed three days before day one."""
    (on_calendar,) = unit_values(TIMER, "Timer", "OnCalendar")
    assert on_calendar.startswith("*-*-* "), f"{TIMER.name}: {on_calendar!r} is not daily"
    assert unit_value(TIMER, "Timer", "Persistent") == "true"


def test_the_timeout_outlasts_the_archives_worst_case() -> None:
    """CR 9: each Archive caucus (SRC, HRC) makes one CDX query per upload month of the
    cycle. If every attempt of each times out and every backoff is waited, the run must
    still end inside ``TimeoutStartSec``, with a fifth of it left for everything else."""
    queries = 2 * len(CURRENT_CYCLE.months())
    attempts = len(transport_module.DEFAULT_BACKOFF) + 1
    per_get = attempts * transport_module.DEFAULT_TIMEOUT + sum(transport_module.DEFAULT_BACKOFF)
    timeout = parse_seconds(unit_value(SERVICE, "Service", "TimeoutStartSec"))
    assert queries * per_get <= timeout * 4 / 5
