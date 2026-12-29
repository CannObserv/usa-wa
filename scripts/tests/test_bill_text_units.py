"""The bill and amendment text units (#748): the open biennium at 08:45Z, history at 13:30Z.

Both run ``bill_text.harvest`` bare of caps, so its own defaults are what production runs: 1,000
requests nightly and the owner's approved 5,000 a day (2026-12-22) over both. Pinned by driving
the harvest's ``main()`` with each unit's argv, so a renamed flag fails here rather than at the
timer's next elapse, and by checking each run's worst case against ``TimeoutStartSec``.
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
from usa_wa_adapter_legislature.bill_text import harvest as harvest_module
from usa_wa_adapter_legislature.bill_text.harvest import MODE_HISTORY, MODE_NIGHTLY
from usa_wa_adapter_legislature.ocrfiles.transport import DEFAULT_BACKOFF, DEFAULT_TIMEOUT
from usa_wa_adapter_legislature.text_capture import LOCK_WAIT

NIGHTLY = DEPLOY / "usa-wa-bill-text.service"
HISTORY = DEPLOY / "usa-wa-bill-text-history.service"
SERVICES = {MODE_NIGHTLY: NIGHTLY, MODE_HISTORY: HISTORY}
MODULE = "usa_wa_adapter_legislature.bill_text.harvest"

#: The owner's approval (2026-12-22): 5,000 requests a UTC day, the nightly's up to 1,000 included.
APPROVED_PER_DAY = 5000

#: The weekly patch window opens at 16:00Z (``.skills/patching-hosts``).
PATCH_WINDOW = 16 * 3600


def _argv(service: Path) -> list[str]:
    commands = unit_values(service, "Service", "ExecStart")
    assert len(commands) == 1, f"{service.name}: expected one ExecStart, found {commands}"
    tokens = shlex.split(commands[0])
    assert tokens[tokens.index("-m") + 1] == MODULE, f"{service.name} no longer runs the harvest"
    return tokens[tokens.index("-m") + 2 :]


def _starts(timer: Path) -> int:
    """The second of the day ``timer`` elapses, before jitter."""
    calendar = unit_value(timer, "Timer", "OnCalendar")
    hours, minutes = re.fullmatch(r"\*-\*-\* (\d\d):(\d\d):00 UTC", calendar).groups()
    return int(hours) * 3600 + int(minutes) * 60


def _latest_end(service: Path) -> int:
    timer = service.with_suffix(".timer")
    jitter = parse_seconds(unit_value(timer, "Timer", "RandomizedDelaySec"))
    timeout = parse_seconds(unit_value(service, "Service", "TimeoutStartSec"))
    return _starts(timer) + jitter + timeout


@pytest.mark.parametrize("mode", SERVICES)
@pytest.mark.parametrize(
    ("result", "code"), [(JobResult.ok({}), EXIT_OK), (JobResult.degraded({}), EXIT_DEGRADED)]
)
def test_each_unit_runs_its_mode_at_the_harvests_own_limits(
    monkeypatch, mode: str, result: JobResult, code: int
) -> None:
    patch_job_runtime(monkeypatch)
    seen = {}

    async def _fake(ctx):
        seen.update(vars(ctx.args))
        return result

    with patch.object(harvest_module, "_harvest_job", _fake):
        assert harvest_module.main(_argv(SERVICES[mode])) == code
    assert seen["mode"] == mode
    limits = ("biennium", "max_requests", "budget_minutes", "root", "text_root")
    assert {name: seen[name] for name in limits} == dict.fromkeys(limits)


def test_the_limits_are_the_approved_ones() -> None:
    assert harvest_module.DAILY_CAP == APPROVED_PER_DAY
    assert harvest_module.DEFAULT_MAX_REQUESTS == {MODE_NIGHTLY: 1000, MODE_HISTORY: 5000}


@pytest.mark.parametrize("mode", SERVICES)
def test_a_fault_reaches_the_operator_with_its_meaning(mode: str) -> None:
    service = SERVICES[mode]
    assert unit_value(service, "Unit", "OnFailure") == "usa-wa-notify-failure@%n.service"
    meanings = unit_values(service, "Unit", "X-ExitMeaning")
    assert {meaning.split()[0] for meaning in meanings} == {"1", "4"}


@pytest.mark.parametrize("mode", SERVICES)
def test_the_timeout_outlasts_every_wait_the_budget_and_one_slow_request(mode: str) -> None:
    """Killed by systemd, a run would lose its open manifest and read as a fault. The nightly
    alone waits for the pipeline's lists; both may wait for the host's lock."""
    waits = LOCK_WAIT.total_seconds() + 2 * harvest_module.POLL_SECONDS
    if mode == MODE_NIGHTLY:
        waits += harvest_module.LIST_WAIT.total_seconds()
    budget = harvest_module.DEFAULT_BUDGET_MINUTES[mode] * 60
    one_request = DEFAULT_TIMEOUT * (len(DEFAULT_BACKOFF) + 1) + sum(DEFAULT_BACKOFF)
    timeout = parse_seconds(unit_value(SERVICES[mode], "Service", "TimeoutStartSec"))
    assert waits + budget + one_request <= timeout


def test_the_nightly_follows_the_pipeline_that_fetches_its_lists() -> None:
    """The harvest calls a list stale by the pipeline's own clock, so the two must agree."""
    pipeline = DEPLOY / "usa-wa-pipeline.timer"
    began = harvest_module.PIPELINE_TIME
    assert _starts(pipeline) == began.hour * 3600 + began.minute * 60
    assert _starts(NIGHTLY.with_suffix(".timer")) == (8 * 60 + 45) * 60
    # A pipeline at its slowest has ended by then, jitter included.
    assert _latest_end(DEPLOY / "usa-wa-pipeline.service") <= _starts(NIGHTLY.with_suffix(".timer"))


def test_the_nightly_ends_before_the_backup() -> None:
    """The night's text is on disk when the 10:17Z backup reads the stores."""
    assert _latest_end(NIGHTLY) <= _starts(DEPLOY / "usa-wa-backup.timer")


def test_history_runs_after_the_rcw_backfill_and_before_the_patch_window() -> None:
    assert _starts(HISTORY.with_suffix(".timer")) == (13 * 60 + 30) * 60
    assert _latest_end(DEPLOY / "usa-wa-ocrfiles-backfill.service") <= _starts(
        HISTORY.with_suffix(".timer")
    )
    assert _latest_end(HISTORY) <= PATCH_WINDOW


def test_the_guard_names_the_shipped_nightly_units() -> None:
    assert (DEPLOY / harvest_module.NIGHTLY_SERVICE) == NIGHTLY
    assert (DEPLOY / harvest_module.NIGHTLY_TIMER).is_file()


@pytest.mark.parametrize("mode", SERVICES)
def test_a_missed_run_is_caught_up(mode: str) -> None:
    """The harvest itself refuses a catch-up at a bad hour (history) or waits (nightly)."""
    assert unit_value(SERVICES[mode].with_suffix(".timer"), "Timer", "Persistent") == "true"
