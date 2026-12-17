"""The legislation backfill job (#28, D6/D7): newest first, adopting #641's recordings before
it asks WSL anything, gated on tonight's legislation harvest, inside a budget, and never beside
the nightly or another WSL backfill."""

from __future__ import annotations

import argparse
import hashlib
from datetime import UTC, date, datetime

import pytest
from legislation_fakes import JSON_PARSERS, FakeLegislation, held, store_at, version

from clearinghouse_core.job import JobContext
from clearinghouse_core.rawstore import Recording, ingest_recordings, research_resource_id
from usa_wa_adapter_legislature.committee_actions import raw_backfill as cas_backfill
from usa_wa_adapter_legislature.committee_actions.raw_backfill import exclusive_lock
from usa_wa_adapter_legislature.legislation import raw_backfill
from usa_wa_adapter_legislature.legislation.passes import LEGISLATION_FLOOR
from usa_wa_adapter_legislature.legislation.raw_backfill import (
    LOCK_NAME,
    budget_guard,
    harvest_gate,
    newest_first,
    run_backfill,
)

NOW = datetime(2026, 12, 17, 11, 0, tzinfo=UTC)


def test_the_walk_is_newest_first() -> None:
    """D7 (owner, 12-16): 2025-26 first, then down toward the floor."""
    assert newest_first("2021-22", "2025-26") == ["2025-26", "2023-24", "2021-22"]


def test_one_lock_for_every_wsl_backfill() -> None:
    """The WSL limiter is per process: the #649 and #28 backfills must never overlap."""
    assert LOCK_NAME == cas_backfill.LOCK_NAME == ".wsl-backfill.lock"


class TestGuards:
    def test_the_budget_holds_until_it_is_spent(self) -> None:
        ticks = iter([0.0, 54 * 60.0, 55 * 60.0])
        guard = budget_guard(55, clock=lambda: next(ticks))
        assert guard() is None
        assert guard() == "the 55-minute budget is spent"

    def test_the_harvest_gate_waits_for_tonights_bulk_list(self, tmp_path) -> None:
        store = store_at(tmp_path)
        assert harvest_gate(store, "2027-28", NOW) == (
            "tonight's 2027-28 legislation harvest has not landed"
        )
        held(store, {"legislation-prefiled:2027-28": []}, fetched_at=NOW.replace(hour=8))
        assert harvest_gate(store, "2027-28", NOW) is None


def _store_with_recording(tmp_path):
    store = store_at(tmp_path)
    body = b"[]"
    ingest_recordings(
        store,
        [
            Recording(
                resource_id=research_resource_id(641, "leg_by_year_2025"),
                body=body,
                url="https://wslwebservices.leg.wa.gov/LegislationService.asmx",
                fetched_at=datetime(2026, 12, 13, 22, 26, tzinfo=UTC),
                content_type="text/xml",
                expected_sha256=hashlib.sha256(body).hexdigest(),
            )
        ],
    )
    return store


async def _run(store, client, bienniums, *, guard=None, gate=None, every=1000):
    return await run_backfill(
        store, client, bienniums, guard=guard, gate=gate, every=every, parsers=JSON_PARSERS
    )


class TestRunBackfill:
    async def test_walks_each_biennium_given_and_reports_calls(self, tmp_path) -> None:
        store = store_at(tmp_path)
        client = FakeLegislation(
            by_year={1995: [version("HB 1001", 1001, "1995-96")]},
            records={("1995-96", 1001): [version("HB 1001", 1001, "1995-96")]},
        )
        counters = await _run(store, client, ["1997-98", "1995-96"])
        assert [p["biennium"] for p in counters["bienniums"]] == ["1997-98", "1995-96"]
        assert counters["complete"] is True
        assert counters["paused"] is None
        assert counters["calls"] == len(client.calls)

    async def test_adopts_before_asking_and_never_asks_what_it_adopted(self, tmp_path) -> None:
        store = _store_with_recording(tmp_path)
        client = FakeLegislation()
        counters = await _run(store, client, ["2025-26"])
        assert counters["adopted"] == 1
        assert "legislation-list:2025" in store.latest()
        assert client.asked("list") == [(2026,)]

    async def test_adopts_even_when_the_gate_holds_the_run(self, tmp_path) -> None:
        """Adoption asks WSL nothing, so a held run still lands it."""
        store = _store_with_recording(tmp_path)
        client = FakeLegislation()
        counters = await _run(store, client, ["2025-26"], gate=lambda: "not yet")
        assert counters == {**counters, "adopted": 1, "paused": "not yet", "complete": False}
        assert client.calls == []

    async def test_no_adoption_opens_no_run(self, tmp_path) -> None:
        store = store_at(tmp_path)
        await _run(store, FakeLegislation(), [], gate=lambda: "not yet")
        assert list(store.manifest_paths()) == []

    async def test_a_guard_that_objects_at_the_start_asks_nothing(self, tmp_path) -> None:
        client = FakeLegislation()
        counters = await _run(store_at(tmp_path), client, ["2025-26"], guard=lambda: "busy")
        assert counters["paused"] == "busy"
        assert client.calls == []

    async def test_a_pause_mid_biennium_keeps_its_counters(self, tmp_path) -> None:
        answers = iter([None, "the nightly starts at 08:00Z"])
        client = FakeLegislation(by_year={1995: [version("HB 1001", 1001, "1995-96")]})
        counters = await _run(
            store_at(tmp_path), client, ["1995-96"], guard=lambda: next(answers), every=1
        )
        assert counters["paused"] == "the nightly starts at 08:00Z"
        assert counters["bienniums"][0]["lists"]["fetched"] == 1
        assert counters["complete"] is False

    async def test_a_failed_fetch_leaves_the_run_incomplete(self, tmp_path) -> None:
        client = FakeLegislation(fail=(("list", 1995),))
        counters = await _run(store_at(tmp_path), client, ["1995-96"])
        assert counters["complete"] is False
        assert counters["paused"] is None


class TestJob:
    def _ctx(self, tmp_path, **args) -> JobContext:
        namespace = argparse.Namespace(
            root=str(tmp_path),
            first="2023-24",
            last="2025-26",
            budget_minutes=None,
            margin_minutes=20,
            no_nightly_guard=True,
            no_harvest_guard=True,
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

    @pytest.fixture
    def seen(self, monkeypatch):
        seen: dict = {"result": {"complete": True, "paused": None}}

        async def fake(store, client, bienniums, *, guard, gate, every):
            seen.update(bienniums=bienniums, guard=guard, gate=gate)
            return seen["result"]

        monkeypatch.setattr(raw_backfill, "run_backfill", fake)
        monkeypatch.setattr(raw_backfill, "WSLClient", lambda service: None)
        return seen

    def test_the_cli_defaults_to_the_floor(self) -> None:
        parser = argparse.ArgumentParser()
        raw_backfill._add_args(parser)
        args = parser.parse_args([])
        assert args.first == LEGISLATION_FLOOR == "1991-92"
        assert args.budget_minutes is None

    async def test_walks_newest_first(self, tmp_path, seen) -> None:
        await raw_backfill._backfill_job(self._ctx(tmp_path))
        assert seen["bienniums"] == ["2025-26", "2023-24"]

    async def test_guards_are_on_unless_turned_off(self, tmp_path, seen) -> None:
        await raw_backfill._backfill_job(self._ctx(tmp_path))
        assert seen["guard"] is None and seen["gate"] is None
        await raw_backfill._backfill_job(
            self._ctx(tmp_path, no_nightly_guard=False, no_harvest_guard=False)
        )
        assert callable(seen["guard"]) and callable(seen["gate"])

    async def test_a_budget_alone_is_a_guard(self, tmp_path, seen) -> None:
        await raw_backfill._backfill_job(self._ctx(tmp_path, budget_minutes=55))
        assert seen["guard"]() is None

    async def test_outcomes(self, tmp_path, seen) -> None:
        for complete, paused, outcome in (
            (True, None, "ok"),
            (False, "busy", "ok"),
            (False, None, "degraded"),
        ):
            seen["result"] = {"complete": complete, "paused": paused}
            result = await raw_backfill._backfill_job(self._ctx(tmp_path))
            assert result.outcome == outcome, (complete, paused)

    async def test_a_second_backfill_is_refused(self, tmp_path, seen) -> None:
        store = store_at(tmp_path)
        with exclusive_lock(store.source_dir / LOCK_NAME) as free:
            assert free
            result = await raw_backfill._backfill_job(self._ctx(tmp_path))
        assert result.outcome == "failed"
        assert result.counters["refused"] == "another WSL backfill holds the lock"

    async def test_a_first_after_the_last_is_refused(self, tmp_path, seen) -> None:
        result = await raw_backfill._backfill_job(
            self._ctx(tmp_path, first="2025-26", last="2023-24")
        )
        assert result.counters["refused"] == "--first 2025-26 is after --last 2023-24"

    async def test_the_default_last_is_the_biennium_before_the_filing_one(
        self, tmp_path, seen, monkeypatch
    ) -> None:
        monkeypatch.setattr(raw_backfill, "_site_today", lambda: date(2026, 12, 17))
        await raw_backfill._backfill_job(self._ctx(tmp_path, first="2025-26", last=None))
        assert seen["bienniums"] == ["2025-26"]
