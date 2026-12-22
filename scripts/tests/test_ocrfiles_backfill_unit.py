"""The OCR backfill's unit (#761): the approved per-night cap at 12:15Z, until it is complete.

``usa-wa-ocrfiles-backfill.service`` runs ``ocrfiles.raw_harvest --mode backfill`` with the
approved per-night request cap (1,600, 2026-12-22) and a time budget inside its own
``TimeoutStartSec``. Pinned by driving the harvest's own ``main()`` with the unit's argv, so a
renamed flag fails here rather than at the timer's next elapse.
"""

from __future__ import annotations

import shlex
from unittest.mock import patch

from systemd_units import DEPLOY, parse_seconds, unit_value, unit_values

from clearinghouse_core.job import EXIT_DEGRADED, EXIT_OK
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_legislature.ocrfiles import raw_harvest as harvest_module
from usa_wa_adapter_legislature.ocrfiles.raw_harvest import MODE_BACKFILL, OcrHarvestSummary
from usa_wa_adapter_legislature.ocrfiles.transport import DEFAULT_BACKOFF, DEFAULT_TIMEOUT

SERVICE = DEPLOY / "usa-wa-ocrfiles-backfill.service"
TIMER = DEPLOY / "usa-wa-ocrfiles-backfill.timer"
MODULE = "usa_wa_adapter_legislature.ocrfiles.raw_harvest"

#: The owner's approval (2026-12-22): about 6,280 GETs over about four nights.
APPROVED_PER_NIGHT = 1600


def _argv() -> list[str]:
    commands = unit_values(SERVICE, "Service", "ExecStart")
    assert len(commands) == 1, f"{SERVICE.name}: expected one ExecStart, found {commands}"
    tokens = shlex.split(commands[0])
    assert tokens[tokens.index("-m") + 1] == MODULE, f"{SERVICE.name} no longer runs the harvest"
    return tokens[tokens.index("-m") + 2 :]


def _flag(name: str) -> str:
    argv = _argv()
    return argv[argv.index(name) + 1]


def _run(monkeypatch, tmp_path, summary: OcrHarvestSummary) -> tuple[int, dict]:
    patch_job_runtime(monkeypatch)
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path))
    seen: dict = {}

    async def _fake(root, **kwargs):
        seen.update(kwargs)
        return summary

    with patch.object(harvest_module, "harvest_ocrfiles_raw", _fake):
        code = harvest_module.main(_argv())
    return code, seen


def test_the_unit_runs_the_backfill_at_the_approved_cap(monkeypatch, tmp_path) -> None:
    paused = OcrHarvestSummary(mode=MODE_BACKFILL, max_requests=1600, paused="the cap is spent")
    code, seen = _run(monkeypatch, tmp_path, paused)
    assert code == EXIT_OK  # a pause is the plan, not a fault
    assert seen["mode"] == MODE_BACKFILL
    assert seen["max_requests"] == APPROVED_PER_NIGHT
    assert int(_flag("--max-requests")) <= APPROVED_PER_NIGHT


def test_a_failed_fetch_reaches_the_operator(monkeypatch, tmp_path) -> None:
    failed = OcrHarvestSummary(mode=MODE_BACKFILL, max_requests=1600)
    failed.codes["rcw"] = {"probe": "failed", "unreadable": [], "errors": 0}
    code, _ = _run(monkeypatch, tmp_path, failed)
    assert code == EXIT_DEGRADED
    assert unit_value(SERVICE, "Unit", "OnFailure") == "usa-wa-notify-failure@%n.service"


def test_the_cap_fits_the_budget_at_the_hosts_floor() -> None:
    """1,600 requests at least a second apart take about 27 minutes plus the host's latency
    (0.03-0.19 s in the audit): inside the budget, so the cap, not the clock, ends a night."""
    assert APPROVED_PER_NIGHT * 1.2 <= float(_flag("--budget-minutes")) * 60


def test_the_timeout_outlasts_the_budget_and_one_slow_request() -> None:
    """A oneshot is bounded by ``TimeoutStartSec``. The budget is checked before each request,
    so a run overshoots it by at most one request's attempts and their backoff."""
    budget = float(_flag("--budget-minutes")) * 60
    one_request = DEFAULT_TIMEOUT * (len(DEFAULT_BACKOFF) + 1) + sum(DEFAULT_BACKOFF)
    timeout = parse_seconds(unit_value(SERVICE, "Service", "TimeoutStartSec"))
    assert budget + one_request <= timeout


def test_the_timer_is_daily_at_12_15z() -> None:
    """Clear of the 08:00Z nightly (whose refresh shares the lock) and of the 11:00Z legislation
    backfill, which asks a different host."""
    assert unit_value(TIMER, "Timer", "OnCalendar") == "*-*-* 12:15:00 UTC"
    assert unit_value(TIMER, "Timer", "Persistent") == "true"


PIPELINE = DEPLOY / "usa-wa-pipeline.service"


def test_the_refresh_budget_fits_the_nightly_timeout() -> None:
    """The nightly's refresh stage runs bare: its default budget, plus one slow request, takes
    at most half the pipeline's ``TimeoutStartSec``, leaving the rest for the chain (about 7
    minutes, 2026-12-21)."""
    budget = harvest_module.DEFAULT_BUDGET_MINUTES[harvest_module.MODE_REFRESH] * 60
    one_request = DEFAULT_TIMEOUT * (len(DEFAULT_BACKOFF) + 1) + sum(DEFAULT_BACKOFF)
    timeout = parse_seconds(unit_value(PIPELINE, "Service", "TimeoutStartSec"))
    assert budget + one_request <= timeout * 0.6
