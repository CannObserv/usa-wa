"""The agenda units (#67): the capture hourly at :35Z, the backfill at 12:45Z.

Pinned by driving each job's own ``main()`` with its unit's argv, so a renamed flag fails here
rather than at the timer's next elapse.
"""

from __future__ import annotations

import csv
import shlex
from pathlib import Path

import pytest
from systemd_units import DEPLOY, parse_seconds, unit_value, unit_values

from clearinghouse_core.job import EXIT_DEGRADED, EXIT_OK
from clearinghouse_core.rawstore import RawStore, research_resource_id
from clearinghouse_core.research_import import main as research_import
from clearinghouse_core.testing import patch_job_runtime
from usa_wa_adapter_legislature.committee_actions.passes import GUARD_SECONDS
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.meetings import agenda_backfill, agenda_capture
from usa_wa_adapter_legislature.meetings.agendas import RESEARCH_ISSUE
from usa_wa_adapter_legislature.transport import DEFAULT_WSL_OPERATION_TIMEOUT

CAPTURE = DEPLOY / "usa-wa-agenda-capture.service"
BACKFILL = DEPLOY / "usa-wa-agenda-backfill.service"
MODULES = {CAPTURE: agenda_capture, BACKFILL: agenda_backfill}
RECORDINGS = DEPLOY.parent / "docs" / "research" / "cassettes" / "67"
#: The slowest of 28,725 WSL replies (#669).
SLOWEST_REPLY = 6.1


def _argv(service: Path) -> list[str]:
    [command] = unit_values(service, "Service", "ExecStart")
    tokens = shlex.split(command)
    assert tokens[tokens.index("-m") + 1] == MODULES[service].__name__
    return tokens[tokens.index("-m") + 2 :]


def _timer(service: Path, key: str) -> str | None:
    return unit_value(service.with_suffix(".timer"), "Timer", key)


@pytest.fixture
def root(monkeypatch, tmp_path) -> Path:
    patch_job_runtime(monkeypatch)
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path))
    run = RawStore(tmp_path, WSL_SOURCE_SLUG).open_run()
    run.record("committees-roster:2027-28", b"held", url="u")
    run.close()
    for module in MODULES.values():
        monkeypatch.setattr(module, "wsl_busy", lambda lock, margin: None)
    return tmp_path


@pytest.mark.parametrize(("alert", "code"), [([], EXIT_OK), (["x"], EXIT_DEGRADED)])
def test_the_capture_unit_mails_only_on_an_alert(root, monkeypatch, alert, code) -> None:
    async def _fake(store, client, *, now):
        assert store.root == root
        return {"errors": 1, "alert": alert}

    monkeypatch.setattr(agenda_capture, "capture", _fake)
    assert agenda_capture.main(_argv(CAPTURE)) == code


@pytest.mark.parametrize(
    ("errors", "floor", "code"),
    [(0, None, EXIT_OK), (1, None, EXIT_DEGRADED), (0, "2001-02", EXIT_DEGRADED)],
)
def test_the_backfill_unit_is_budgeted_and_guarded(root, monkeypatch, errors, floor, code) -> None:
    """An all-empty biennium ends the walk, so a person is asked to believe it first."""

    async def _fake(store, client, *, today, guard):
        assert callable(guard)
        return {"errors": errors, "complete": False, "no_items_from": floor}

    monkeypatch.setattr(agenda_backfill, "backfill", _fake)
    argv = _argv(BACKFILL)
    assert argv[argv.index("--budget-minutes") + 1] == "40"
    assert agenda_backfill.main(argv) == code


def test_neither_unit_drops_the_nightly_guard() -> None:
    assert not any("--no-nightly-guard" in _argv(service) for service in MODULES)


def test_the_cadences_are_the_owners() -> None:
    """2026-12-28 and 12-29: hourly, special sessions too; one biennium a night."""
    assert _timer(CAPTURE, "OnCalendar") == "*-*-* *:35:00 UTC"
    assert _timer(CAPTURE, "Persistent") is None
    assert _timer(BACKFILL, "OnCalendar") == "*-*-* 12:45:00 UTC"


def test_the_capture_timeout_outlasts_its_wait_and_its_slowest_run() -> None:
    wait = agenda_capture.DEFAULT_WAIT_MINUTES * 60
    asks = (agenda_capture.ASKS_PER_RUN + 1) * SLOWEST_REPLY
    timeout = parse_seconds(unit_value(CAPTURE, "Service", "TimeoutStartSec"))
    assert wait + asks <= timeout


def test_the_backfill_timeout_outlasts_its_wait_and_budget() -> None:
    minutes = agenda_backfill.DEFAULT_WAIT_MINUTES + 40
    timeout = parse_seconds(unit_value(BACKFILL, "Service", "TimeoutStartSec"))
    assert minutes * 60 + GUARD_SECONDS + DEFAULT_WSL_OPERATION_TIMEOUT <= timeout


@pytest.mark.parametrize("service", MODULES)
def test_a_fault_reaches_the_operator_with_its_meaning(service) -> None:
    assert unit_value(service, "Unit", "OnFailure") == "usa-wa-notify-failure@%n.service"
    meanings = unit_values(service, "Unit", "X-ExitMeaning")
    assert {meaning.split()[0] for meaning in meanings} == {"1", "4"}


def test_the_runbooks_import_lands_every_recording_the_audit_made(root) -> None:
    """``IMPORT.tsv`` is what first install feeds the import (docs/COMMANDS-AGENDAS.md)."""
    table = RECORDINGS / "IMPORT.tsv"
    argv = ["--source", WSL_SOURCE_SLUG, "--issue", str(RESEARCH_ISSUE)]
    argv += ["--oversize", str(table), "--cassettes", str(RECORDINGS)]
    assert research_import(argv) == EXIT_OK
    names = [row["name"] for row in csv.DictReader(table.open(), delimiter="\t")]
    held = RawStore(root, WSL_SOURCE_SLUG).latest()
    assert len(names) == 41 == len(list(RECORDINGS.glob("*.yaml")))
    assert all(research_resource_id(RESEARCH_ISSUE, name) in held for name in names)
