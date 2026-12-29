"""The WAC and RCW section-text unit (#762): 02:00Z daily, clear of the disk GC and the pipeline.

It runs ``section_text.harvest`` bare of caps, so the harvest's own defaults are what production
runs: 8,000 requests a UTC day. Pinned by driving ``main()`` with the unit's argv and by checking
its worst case against ``TimeoutStartSec``, as the bill-text units are.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from unittest.mock import patch

import pytest
from systemd_units import DEPLOY, parse_seconds, unit_value, unit_values

from clearinghouse_core.job import EXIT_DEGRADED, EXIT_OK, JobResult
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_legislature.ocrfiles.transport import DEFAULT_BACKOFF, DEFAULT_TIMEOUT
from usa_wa_adapter_legislature.section_text import harvest as harvest_module
from usa_wa_adapter_legislature.text_capture import LOCK_WAIT, POLL_SECONDS

SERVICE = DEPLOY / "usa-wa-section-text.service"
TIMER = DEPLOY / "usa-wa-section-text.timer"
MODULE = "usa_wa_adapter_legislature.section_text.harvest"

#: What both codes' first copies and each publication's changes may take of a UTC day.
PER_DAY = 8000

#: The canonical disk GC's daily run (``cannobserv-disk-gc.timer``, not in this repo).
DISK_GC = 5 * 3600 + 15 * 60


def _starts(timer: Path) -> int:
    """The second of the day ``timer`` elapses, before jitter."""
    calendar = unit_value(timer, "Timer", "OnCalendar")
    hours, minutes = re.fullmatch(r"\*-\*-\* (\d\d):(\d\d):00 UTC", calendar).groups()
    return int(hours) * 3600 + int(minutes) * 60


@pytest.mark.parametrize(
    ("result", "code"), [(JobResult.ok({}), EXIT_OK), (JobResult.degraded({}), EXIT_DEGRADED)]
)
def test_the_unit_runs_the_harvest_at_its_own_limits(monkeypatch, result, code) -> None:
    [command] = unit_values(SERVICE, "Service", "ExecStart")
    tokens = shlex.split(command)
    assert tokens[tokens.index("-m") + 1] == MODULE
    patch_job_runtime(monkeypatch)
    seen = {}

    async def _fake(ctx):
        seen.update(vars(ctx.args))
        return result

    with patch.object(harvest_module, "_harvest_job", _fake):
        assert harvest_module.main(tokens[tokens.index("-m") + 2 :]) == code
    limits = ("max_requests", "budget_minutes", "root", "text_root")
    assert {name: seen[name] for name in limits} == dict.fromkeys(limits)


def test_the_days_cap_is_the_one_asked_for() -> None:
    assert harvest_module.DAILY_CAP == PER_DAY


def test_a_fault_reaches_the_operator_with_its_meaning() -> None:
    assert unit_value(SERVICE, "Unit", "OnFailure") == "usa-wa-notify-failure@%n.service"
    meanings = unit_values(SERVICE, "Unit", "X-ExitMeaning")
    assert {meaning.split()[0] for meaning in meanings} == {"1", "4"}


def test_the_timeout_outlasts_the_wait_the_budget_and_one_slow_request() -> None:
    wait = LOCK_WAIT.total_seconds() + 2 * POLL_SECONDS
    budget = harvest_module.DEFAULT_BUDGET_MINUTES * 60
    one_request = DEFAULT_TIMEOUT * (len(DEFAULT_BACKOFF) + 1) + sum(DEFAULT_BACKOFF)
    timeout = parse_seconds(unit_value(SERVICE, "Service", "TimeoutStartSec"))
    assert wait + budget + one_request <= timeout


def test_it_ends_before_the_disk_gc_and_the_pipeline() -> None:
    jitter = parse_seconds(unit_value(TIMER, "Timer", "RandomizedDelaySec"))
    timeout = parse_seconds(unit_value(SERVICE, "Service", "TimeoutStartSec"))
    end = _starts(TIMER) + jitter + timeout
    assert _starts(TIMER) == 2 * 3600
    assert end <= DISK_GC
    assert end <= _starts(DEPLOY / "usa-wa-pipeline.timer")


def test_a_missed_run_waits_for_the_next_night() -> None:
    """Caught up by day, two and a half hours of it would hold the lock the bill-text history
    waits ten minutes for. Nothing is lost by waiting: a file stands until the next publication."""
    assert unit_value(TIMER, "Timer", "Persistent") == "false"
