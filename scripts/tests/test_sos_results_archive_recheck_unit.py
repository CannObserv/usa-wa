"""The results-archive re-check is a conditional dry run on a monthly timer (#638).

``usa-wa-sos-results-archive-recheck.service`` runs the archive raw harvest with one flag,
and that flag is the design: ``--dry-run`` compares the live workbook with the archived one
and writes nothing, so a timer can never move what ``sos-results-archive:workbook`` cites.
No ``--force`` exists or is needed: the request is conditional, not cached.

Pinned by driving the harvest's own ``main()`` with the unit's argv, as the roster re-check's
test does (#237), so a renamed flag fails here, not at the timer's next elapse.
"""

from __future__ import annotations

import shlex
from unittest.mock import patch

from systemd_units import DEPLOY, unit_value, unit_values

from clearinghouse_core.job import EXIT_DEGRADED
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_sos.archive import raw_harvest as harvest_module
from usa_wa_adapter_sos.archive.raw_harvest import ArchiveHarvestSummary

SERVICE = DEPLOY / "usa-wa-sos-results-archive-recheck.service"
TIMER = DEPLOY / "usa-wa-sos-results-archive-recheck.timer"
HARVEST_MODULE = "usa_wa_adapter_sos.archive.raw_harvest"


def _harvest_argv() -> list[str]:
    """The arguments the unit passes the module — everything after ``-m <module>``."""
    (command,) = unit_values(SERVICE, "Service", "ExecStart")
    tokens = shlex.split(command)
    assert tokens[tokens.index("-m") + 1] == HARVEST_MODULE
    return tokens[tokens.index("-m") + 2 :]


def test_the_unit_runs_a_dry_run_and_nothing_else(monkeypatch) -> None:
    patch_job_runtime(monkeypatch)
    calls: list[dict] = []

    async def _fake(_root, **kwargs):
        calls.append({k: v for k, v in kwargs.items() if k != "client"})
        return ArchiveHarvestSummary(dry_run=kwargs["dry_run"], not_modified=True)

    with patch.object(harvest_module, "harvest_archive", _fake):
        assert harvest_module.main(_harvest_argv()) == 0
    assert _harvest_argv() == ["--dry-run"]
    assert calls == [{"dry_run": True}]


def test_news_exits_4_so_the_alert_fires(monkeypatch) -> None:
    patch_job_runtime(monkeypatch)

    async def _news(_root, **kwargs):
        return ArchiveHarvestSummary(dry_run=True, changes=("new_edition",))

    with patch.object(harvest_module, "harvest_archive", _news):
        assert harvest_module.main(_harvest_argv()) == EXIT_DEGRADED
    assert unit_values(SERVICE, "Unit", "OnFailure") == ["usa-wa-notify-failure@%n.service"]


def test_the_timer_is_the_3rd_at_0900_utc_and_catches_up() -> None:
    """The 1st and 2nd at 09:00Z are the roster and leg-documents re-checks (#237, #648)."""
    assert unit_values(TIMER, "Timer", "OnCalendar") == ["*-*-03 09:00:00 UTC"]
    assert unit_value(TIMER, "Timer", "Persistent") == "true"
