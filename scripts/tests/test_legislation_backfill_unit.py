"""The legislation backfill's unit (#28, D6): an hour a day at 11:00Z until it is complete.

``usa-wa-legislation-backfill.service`` runs ``legislation.raw_backfill`` with a 55-minute
budget and every guard on. Pinned by driving the backfill's own ``main()`` with the unit's
argv, so a renamed flag fails here rather than at the timer's next elapse.
"""

from __future__ import annotations

import shlex
from unittest.mock import patch

from systemd_units import DEPLOY, parse_seconds, unit_value, unit_values

from clearinghouse_core.job import EXIT_DEGRADED, EXIT_OK
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_legislature.committee_actions.passes import GUARD_SECONDS
from usa_wa_adapter_legislature.legislation import raw_backfill as backfill_module
from usa_wa_adapter_legislature.legislation.passes import SPONSOR_ASKS_PER_NIGHT
from usa_wa_adapter_legislature.transport import (
    DEFAULT_WSL_MIN_REQUEST_INTERVAL,
    DEFAULT_WSL_OPERATION_TIMEOUT,
)

SERVICE = DEPLOY / "usa-wa-legislation-backfill.service"
TIMER = DEPLOY / "usa-wa-legislation-backfill.timer"
MODULE = "usa_wa_adapter_legislature.legislation.raw_backfill"


def _argv() -> list[str]:
    commands = unit_values(SERVICE, "Service", "ExecStart")
    assert len(commands) == 1, f"{SERVICE.name}: expected one ExecStart, found {commands}"
    tokens = shlex.split(commands[0])
    assert tokens[tokens.index("-m") + 1] == MODULE, f"{SERVICE.name} no longer runs the backfill"
    return tokens[tokens.index("-m") + 2 :]


def _run(monkeypatch, result: dict) -> tuple[int, dict]:
    patch_job_runtime(monkeypatch)
    seen: dict = {}

    async def _fake(store, client, bienniums, *, guard, gate, every):
        seen.update(bienniums=bienniums, guard=guard, gate=gate)
        return result

    monkeypatch.setattr(backfill_module, "WSLClient", lambda service: None)
    with patch.object(backfill_module, "run_backfill", _fake):
        code = backfill_module.main(_argv())
    return code, seen


def test_the_unit_runs_a_budgeted_guarded_backfill_to_the_floor(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path))
    code, seen = _run(monkeypatch, {"complete": False, "paused": "the 55-minute budget is spent"})
    assert code == EXIT_OK  # a pause is the plan, not a fault
    assert seen["bienniums"][-1] == "1991-92"
    assert callable(seen["guard"]) and callable(seen["gate"])


def test_the_unit_budget_is_55_minutes() -> None:
    argv = _argv()
    assert argv[argv.index("--budget-minutes") + 1] == "55"
    assert "--no-nightly-guard" not in argv and "--no-harvest-guard" not in argv


def test_a_failed_fetch_reaches_the_operator(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path))
    code, _ = _run(monkeypatch, {"complete": False, "paused": None})
    assert code == EXIT_DEGRADED
    assert unit_value(SERVICE, "Unit", "OnFailure") == "usa-wa-notify-failure@%n.service"


def test_the_timer_is_daily_at_11z() -> None:
    """D6: three hours after the 08:00Z nightly, clear of the 09:20Z availability probe."""
    assert unit_value(TIMER, "Timer", "OnCalendar") == "*-*-* 11:00:00 UTC"
    assert unit_value(TIMER, "Timer", "Persistent") == "true"


def test_the_timeout_outlasts_the_budget_and_one_slow_stretch() -> None:
    """A oneshot is bounded by ``TimeoutStartSec`` (``RuntimeMaxSec`` does not apply). The
    guard is asked after each call and at least every ``GUARD_SECONDS``, so the run overshoots
    its budget by at most one guard interval and one read timed out."""
    budget = 55 * 60
    timeout = parse_seconds(unit_value(SERVICE, "Service", "TimeoutStartSec"))
    assert budget + GUARD_SECONDS + DEFAULT_WSL_OPERATION_TIMEOUT <= timeout


PIPELINE = DEPLOY / "usa-wa-pipeline.service"


def test_the_nightly_sponsor_cap_fits_half_the_pipeline_timeout() -> None:
    """CR 3: the cap is what keeps a heavy session night inside the nightly's bound. At the
    limiter's pace its asks take at most half the unit's ``TimeoutStartSec``, leaving the other
    half for the rest of the stage, the other harvests and the build (about 7 min, 12-16)."""
    timeout = parse_seconds(unit_value(PIPELINE, "Service", "TimeoutStartSec"))
    assert SPONSOR_ASKS_PER_NIGHT * DEFAULT_WSL_MIN_REQUEST_INTERVAL <= timeout / 2
