"""The ``CommitteeActionService`` backfill one-shot (#649): resumable, and never beside the
nightly — the WSL limiter is per process, so two processes would double the request rate."""

import argparse
import json
import subprocess
from datetime import UTC, date, datetime, timedelta

import pytest
from cas_fakes import FakeActions, parse_roster, seeded_store

from clearinghouse_core.job import JobContext
from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.committee_actions import raw_backfill
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    LOCK_NAME,
    biennium_label,
    exclusive_lock,
    pipeline_conflict,
    run_backfill,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def _systemctl(*, state: str = "inactive", next_at: datetime | None = None, fail: bool = False):
    """A stand-in for ``subprocess.run`` answering the two ``systemctl`` questions."""
    calls: list[list[str]] = []

    def run(argv, **_kwargs):
        calls.append(argv)
        if fail:
            raise FileNotFoundError("systemctl")
        if "ActiveState" in argv:
            return subprocess.CompletedProcess(argv, 0, f"{state}\n", "")
        timers = (
            [{"next": int(next_at.timestamp() * 1_000_000), "unit": "usa-wa-pipeline.timer"}]
            if next_at
            else []
        )
        return subprocess.CompletedProcess(argv, 0, json.dumps(timers), "")

    run.calls = calls
    return run


class TestPipelineConflict:
    MARGIN = timedelta(minutes=20)

    def test_quiet_when_the_nightly_is_idle_and_far_off(self) -> None:
        run = _systemctl(next_at=NOW + timedelta(hours=3))
        assert pipeline_conflict(NOW, margin=self.MARGIN, run=run) is None

    @pytest.mark.parametrize("state", ["activating", "active", "reloading", "deactivating"])
    def test_a_running_nightly_is_a_conflict(self, state) -> None:
        """A ``Type=oneshot`` unit is ``activating`` for its whole run, which
        ``systemctl is-active`` answers with exit 3 (CR 1): the state is read instead."""
        run = _systemctl(state=state, next_at=NOW + timedelta(hours=20))
        assert state in pipeline_conflict(NOW, margin=self.MARGIN, run=run)

    def test_a_nightly_due_within_the_margin_is_a_conflict(self) -> None:
        run = _systemctl(next_at=NOW + timedelta(minutes=10))
        assert "12:10Z" in pipeline_conflict(NOW, margin=self.MARGIN, run=run)

    def test_another_daily_unit_can_be_named(self) -> None:
        """#748's text history keeps clear of the nightly text harvest too."""
        run = _systemctl(next_at=NOW + timedelta(minutes=10))
        named = {"service": "usa-wa-bill-text.service", "timer": "usa-wa-bill-text.timer"}
        assert "cannot read usa-wa-bill-text.timer" in pipeline_conflict(
            NOW, margin=self.MARGIN, run=run, **named
        )
        assert ["systemctl", "show", "usa-wa-bill-text.service", "-P", "ActiveState"] in run.calls

    def test_an_unreadable_schedule_fails_closed(self) -> None:
        assert "cannot read" in pipeline_conflict(
            NOW, margin=self.MARGIN, run=_systemctl(fail=True)
        )

    def test_no_timer_listed_fails_closed(self) -> None:
        """A host without the timer is not production: the guard is turned off there, on
        purpose (``--no-nightly-guard``), never by a missing unit."""
        assert "cannot read" in pipeline_conflict(NOW, margin=self.MARGIN, run=_systemctl())


class TestBienniums:
    def test_a_canonical_label_passes(self) -> None:
        assert biennium_label("2025-26") == "2025-26"
        assert biennium_label("1999-00") == "1999-00"

    @pytest.mark.parametrize("label", ["2025-2026", "2024-25", "2025-27", "25-26", "2025_26"])
    def test_a_label_that_is_no_biennium_is_refused(self, label) -> None:
        # #649 CR 10: the walk to --last never met a non-canonical label and looped forever.
        with pytest.raises(argparse.ArgumentTypeError):
            biennium_label(label)

    def test_the_cli_refuses_a_bad_last_before_running(self, capsys) -> None:
        with pytest.raises(SystemExit) as exit_:
            raw_backfill.main(["--last", "2025-2026", "--no-nightly-guard"])
        assert exit_.value.code == 2
        assert "2025-2026" in capsys.readouterr().err

    def test_the_default_end_is_the_last_biennium_before_the_filing_one(self) -> None:
        assert raw_backfill.default_last(date(2026, 12, 3)) == "2023-24"
        assert raw_backfill.default_last(date(2026, 12, 7)) == "2025-26"


async def _run(store, client, bienniums, guard=None, every=1000):
    return await run_backfill(
        store,
        client,
        bienniums,
        guard=guard,
        every=every,
        parse_roster=parse_roster,
        parse_reported=json.loads,
    )


class TestRunBackfill:
    async def test_walks_every_biennium_and_reports_calls_and_completion(self, tmp_path) -> None:
        store = seeded_store(tmp_path, bienniums=("2023-24", "2025-26"))
        client = FakeActions()
        counters = await _run(store, client, ["2023-24", "2025-26"])
        assert [b["biennium"] for b in counters["bienniums"]] == ["2023-24", "2025-26"]
        assert counters["calls"] == len(client.calls) == 10
        assert counters["complete"] is True
        assert counters["paused"] is None
        assert counters["seconds"] >= 0

    async def test_a_guard_that_objects_at_the_start_asks_nothing(self, tmp_path) -> None:
        client = FakeActions()
        counters = await _run(seeded_store(tmp_path), client, ["2025-26"], guard=lambda: "busy")
        assert client.calls == []
        assert counters["paused"] == "busy"
        assert counters["complete"] is False

    async def test_a_pause_mid_biennium_keeps_its_counters(self, tmp_path) -> None:
        answers = iter([None, None, "the nightly starts at 08:02Z"])
        store = seeded_store(tmp_path)
        counters = await _run(
            store, FakeActions(), ["2025-26"], guard=lambda: next(answers), every=2
        )
        assert counters["paused"] == "the nightly starts at 08:02Z"
        assert counters["complete"] is False
        assert counters["calls"] == 4

    async def test_an_incomplete_biennium_leaves_the_run_incomplete(self, tmp_path) -> None:
        store = seeded_store(tmp_path)
        counters = await _run(store, FakeActions(fail_bills={5002}), ["2025-26"])
        assert counters["complete"] is False
        assert counters["paused"] is None


class TestJob:
    def _ctx(self, tmp_path, **args) -> JobContext:
        namespace = argparse.Namespace(
            root=str(tmp_path),
            first="2025-26",
            last="2025-26",
            no_nightly_guard=True,
            margin_minutes=20,
        )
        for key, value in args.items():
            setattr(namespace, key, value)
        return JobContext(
            name=raw_backfill.JOB_SLUG,
            args=namespace,
            session=None,
            session_factory=None,
            dry_run=False,
        )

    async def test_a_second_backfill_is_refused_while_one_holds_the_lock(self, tmp_path) -> None:
        store = RawStore(tmp_path, WSL_SOURCE_SLUG)
        store.source_dir.mkdir(parents=True)
        with exclusive_lock(store.source_dir / LOCK_NAME) as held:
            assert held
            result = await raw_backfill._backfill_job(self._ctx(tmp_path))
        assert result.outcome == "failed"
        assert result.counters["refused"] == "another backfill holds the lock"

    async def test_a_first_after_the_last_is_refused_not_raised(self, tmp_path) -> None:
        # #649 CR 17: an operator's reversed range reads as a refusal, not a traceback.
        result = await raw_backfill._backfill_job(
            self._ctx(tmp_path, first="2025-26", last="2023-24")
        )
        assert result.outcome == "failed"
        assert result.counters["refused"] == "--first 2025-26 is after --last 2023-24"

    async def test_outcomes(self, tmp_path, monkeypatch) -> None:
        async def fake(store, client, bienniums, *, guard, every):
            return {"complete": complete, "paused": paused, "bienniums": bienniums}

        monkeypatch.setattr(raw_backfill, "run_backfill", fake)
        for complete, paused, outcome in (
            (True, None, "ok"),
            (False, "busy", "ok"),
            (False, None, "degraded"),
        ):
            result = await raw_backfill._backfill_job(self._ctx(tmp_path))
            assert result.outcome == outcome, (complete, paused)

    async def test_the_guard_is_on_unless_turned_off(self, tmp_path, monkeypatch) -> None:
        seen = {}

        async def fake(store, client, bienniums, *, guard, every):
            seen["guard"] = guard
            return {"complete": True, "paused": None}

        monkeypatch.setattr(raw_backfill, "run_backfill", fake)
        await raw_backfill._backfill_job(self._ctx(tmp_path, no_nightly_guard=False))
        assert callable(seen["guard"])
        await raw_backfill._backfill_job(self._ctx(tmp_path))
        assert seen["guard"] is None
