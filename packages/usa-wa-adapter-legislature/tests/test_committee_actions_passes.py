"""``CommitteeActionService`` Phase A (#649): reported-out lists → per-bill executive actions.

The bill list is each rostered committee's ``GetLegislationReportedOutOfCommittee``, read
over the biennium's whole window by the backfill and over a few trailing days by the nightly;
every bill a list names gets its ``GetCommitteeExecutiveActionsByBill`` wire. The roster is
the ``committees-roster:<biennium>`` wire the WSL harvest already landed, parsed offline.
"""

import json
from datetime import date

import pytest
from cas_fakes import (
    BEGIN,
    COMMITTEES,
    END,
    B,
    FakeActions,
    Wire,
    parse_roster,
    seeded_store,
)

from usa_wa_adapter_legislature.committee_actions import passes
from usa_wa_adapter_legislature.committee_actions.passes import (
    CAS_FLOOR,
    Paused,
    RunRoller,
    backfill_biennium,
    harvest_window,
    nightly_window,
    reported_window,
)
from usa_wa_adapter_legislature.resources import (
    committee_exec_actions_resource_id,
    committee_reported_resource_id,
)


async def _backfill(store, client, **kwargs):
    roller = RunRoller(
        store,
        every=kwargs.pop("every", 1000),
        guard=kwargs.pop("guard", None),
        **{k: kwargs.pop(k) for k in ("guard_seconds", "clock") if k in kwargs},
    )
    try:
        return await backfill_biennium(
            store,
            roller,
            client,
            kwargs.pop("biennium", B),
            parse_roster=parse_roster,
            parse_reported=json.loads,
            **kwargs,
        )
    finally:
        roller.close()


class TestWindows:
    def test_the_floor_is_the_measured_one(self) -> None:
        assert CAS_FLOOR == "2003-04"

    def test_a_biennium_window_runs_from_its_terms_to_its_last_december(self) -> None:
        """WSL refused 2003-01-01 and 2003-01-02 as the start of 2003-04 and took 2003-01-13,
        the term start; it took 2004-12-31 as the end (measured 2026-12-03)."""
        assert reported_window("2003-04") == (date(2003, 1, 13), date(2004, 12, 31))
        assert reported_window("2027-28") == (date(2027, 1, 11), date(2028, 12, 31))

    def test_the_nightly_window_trails_today_in_the_filing_biennium(self) -> None:
        assert nightly_window(date(2027, 2, 20), days=3) == (
            "2027-28",
            date(2027, 2, 17),
            date(2027, 2, 20),
        )

    def test_the_nightly_window_never_starts_before_the_terms(self) -> None:
        assert nightly_window(date(2027, 1, 12), days=3) == (
            "2027-28",
            date(2027, 1, 11),
            date(2027, 1, 12),
        )

    @pytest.mark.parametrize("today", [date(2026, 12, 7), date(2027, 1, 10)])
    def test_no_window_between_the_filing_flip_and_the_terms(self, today) -> None:
        """The filing biennium flips in December (#597); its committees act from the term
        start. Before it the window would cross WSL's biennium edge, so there is none."""
        assert nightly_window(today, days=3) is None

    def test_the_window_before_the_flip_is_the_old_biennium(self) -> None:
        assert nightly_window(date(2026, 12, 3), days=3) == (
            "2025-26",
            date(2026, 11, 30),
            date(2026, 12, 3),
        )


class TestBackfill:
    async def test_lands_each_list_and_each_listed_bill_once(self, tmp_path) -> None:
        store = seeded_store(tmp_path)
        client = FakeActions()
        counters = await _backfill(store, client)

        assert sorted(client.bills_asked()) == [1001, 5002, 5167]
        latest = store.latest()
        for c in COMMITTEES:
            rid = committee_reported_resource_id(
                B, BEGIN, END, str(c["Id"]), c["Agency"], c["Name"]
            )
            assert rid in latest
        for bill in (1001, 5002, 5167):
            assert committee_exec_actions_resource_id(B, bill) in latest
        assert counters["committees"] == 2
        assert counters["bills"] == 3
        assert counters["lists"]["fetched"] == 2
        assert counters["actions"]["fetched"] == 3
        assert counters["complete"] is True

    async def test_the_lists_ask_the_whole_biennium(self, tmp_path) -> None:
        client = FakeActions()
        await _backfill(seeded_store(tmp_path), client)
        windows = {(c[3], c[4]) for c in client.calls if c[0] == "list"}
        assert {(b.date(), e.date()) for b, e in windows} == {(BEGIN, END)}

    async def test_a_second_run_resumes_and_asks_nothing_landed(self, tmp_path) -> None:
        store = seeded_store(tmp_path)
        await _backfill(store, FakeActions())
        again = FakeActions()
        counters = await _backfill(store, again)

        assert again.calls == []
        assert counters["lists"]["landed_before"] == 2
        assert counters["actions"]["landed_before"] == 3
        assert counters["bills"] == 3  # read back from the stored list wires
        assert counters["complete"] is True

    async def test_a_failed_list_is_contained_and_retried_next_run(self, tmp_path) -> None:
        store = seeded_store(tmp_path)
        first = await _backfill(store, FakeActions(fail_lists={"Ways & Means"}))
        assert first["lists"]["errors"] == 1
        assert first["bills"] == 2
        assert first["complete"] is False

        retry = FakeActions()
        second = await _backfill(store, retry)
        assert [c[1] for c in retry.calls if c[0] == "list"] == ["Ways & Means"]
        assert retry.bills_asked() == [5002]  # 5167 landed from the other list's run
        assert second["complete"] is True

    async def test_a_failed_bill_is_contained_and_retried_next_run(self, tmp_path) -> None:
        store = seeded_store(tmp_path)
        first = await _backfill(store, FakeActions(fail_bills={5002}))
        assert first["actions"]["errors"] == 1
        assert first["complete"] is False
        retry = FakeActions()
        await _backfill(store, retry)
        assert retry.bills_asked() == [5002]

    async def test_a_biennium_with_no_stored_roster_fetches_nothing(self, tmp_path) -> None:
        client = FakeActions()
        counters = await _backfill(seeded_store(tmp_path), client, biennium="2023-24")
        assert client.calls == []
        assert counters["roster_missing"] == 1
        assert counters["complete"] is False

    async def test_an_unkeyed_committee_is_skipped(self, tmp_path) -> None:
        store = seeded_store(
            tmp_path, committees=[*COMMITTEES, {"Id": 3, "Agency": "", "Name": "X"}]
        )
        client = FakeActions()
        counters = await _backfill(store, client)
        assert counters["committees"] == 2
        assert counters["committees_unkeyed"] == 1


class TestRunRoller:
    async def test_chunks_close_as_they_fill(self, tmp_path) -> None:
        store = seeded_store(tmp_path)
        before = len(store.manifest_paths())
        await _backfill(store, FakeActions(), every=2)
        # 5 records: chunks of 2, 2 and the closing 1.
        assert len(store.manifest_paths()) - before == 3

    async def test_a_crash_keeps_every_closed_chunk(self, tmp_path) -> None:
        store = seeded_store(tmp_path)

        class Crashing(FakeActions):
            async def fetch_committee_executive_actions(self, biennium, bill_number):
                if bill_number == 5002:
                    raise KeyboardInterrupt  # uncontained, like a kill
                return await super().fetch_committee_executive_actions(biennium, bill_number)

        roller = RunRoller(store, every=2)
        with pytest.raises(KeyboardInterrupt):
            await backfill_biennium(
                store, roller, Crashing(), B, parse_roster=parse_roster, parse_reported=json.loads
            )
        # The two lists closed as one chunk; the open one (bill 1001) is lost, not half-kept.
        latest = store.latest()
        assert len([k for k in latest if k.startswith("committee-reported:")]) == 2
        assert [k for k in latest if k.startswith("committee-exec-actions:")] == []

    async def test_the_guard_pauses_at_a_chunk_edge(self, tmp_path) -> None:
        store = seeded_store(tmp_path)
        answers = iter([None, "the nightly starts at 08:02Z"])
        with pytest.raises(Paused, match="08:02Z"):
            await _backfill(store, FakeActions(), every=2, guard=lambda: next(answers))
        # Two chunks closed (the lists, then two bills); the pause lost nothing.
        landed = [k for k in store.latest() if k.startswith("committee-exec-actions:")]
        assert len(landed) == 2
        resumed = FakeActions()
        counters = await _backfill(store, resumed)
        assert len(resumed.bills_asked()) == 1
        assert counters["complete"] is True

    async def test_a_slow_chunk_asks_the_guard_on_the_clock(self, tmp_path) -> None:
        # #649 CR 9: the margin assumes ~0.5 s a call; a slow WSL (up to the #669 per-read
        # bound a call) would stretch one chunk past it, so between chunk edges the guard is
        # also asked every guard_seconds, and a reason closes the open chunk before the pause.
        store = seeded_store(tmp_path)
        clock = iter(range(0, 10_000, 61))  # every reading 61 s after the last
        answers = iter([None, "the nightly starts at 08:02Z"])
        with pytest.raises(Paused, match="08:02Z"):
            await _backfill(
                store,
                FakeActions(),
                every=1000,
                guard=lambda: next(answers),
                guard_seconds=60,
                clock=lambda: next(clock),
            )
        # Asked after each of the two lists; the second answer paused with both kept.
        assert len([k for k in store.latest() if k.startswith("committee-reported:")]) == 2
        resumed = FakeActions()
        counters = await _backfill(store, resumed)
        assert len(resumed.bills_asked()) == 3
        assert counters["complete"] is True

    async def test_a_fast_chunk_never_asks_the_guard_between_edges(self, tmp_path) -> None:
        store = seeded_store(tmp_path)
        asked = []
        await _backfill(
            store,
            FakeActions(),
            every=1000,
            guard=lambda: asked.append(1),
            guard_seconds=60,
            clock=lambda: 0,
        )
        assert asked == []


class TestNightlyWindow:
    TODAY = date(2026, 3, 5)

    async def _night(self, store, client, today=TODAY, days=3):
        return await harvest_window(
            store, client, today=today, days=days, parse_roster=parse_roster
        )

    async def test_lands_the_window_lists_and_every_bill_they_name(self, tmp_path) -> None:
        store = seeded_store(tmp_path)
        client = FakeActions()
        counters = await self._night(store, client)

        begin, end = date(2026, 3, 2), date(2026, 3, 5)
        latest = store.latest()
        for c in COMMITTEES:
            assert (
                committee_reported_resource_id(B, begin, end, str(c["Id"]), c["Agency"], c["Name"])
                in latest
            )
        assert sorted(client.bills_asked()) == [1001, 5002, 5167]
        assert counters["biennium"] == B
        assert counters["window"] == ["2026-03-02", "2026-03-05"]
        assert counters["bills"] == 3

    async def test_the_window_refetches_bills_already_landed(self, tmp_path) -> None:
        """A bill's later actions land on its one resource: the window asks again."""
        store = seeded_store(tmp_path)
        await self._night(store, FakeActions())
        again = FakeActions()
        counters = await self._night(store, again, today=date(2026, 3, 6))
        assert sorted(again.bills_asked()) == [1001, 5002, 5167]
        assert counters["actions"]["unchanged"] == 3

    async def test_no_window_asks_nothing(self, tmp_path) -> None:
        client = FakeActions()
        counters = await self._night(seeded_store(tmp_path), client, today=date(2026, 12, 8))
        assert client.calls == []
        assert counters["window"] is None
        assert passes.window_degraded(counters) is False

    async def test_errors_degrade_the_window(self, tmp_path) -> None:
        counters = await self._night(seeded_store(tmp_path), FakeActions(fail_bills={5002}))
        assert passes.window_degraded(counters) is True

    async def test_a_missing_roster_degrades_the_window(self, tmp_path) -> None:
        counters = await self._night(seeded_store(tmp_path, bienniums=()), FakeActions())
        assert counters["roster_missing"] == 1
        assert passes.window_degraded(counters) is True

    async def test_a_quiet_window_is_not_degraded(self, tmp_path) -> None:
        counters = await self._night(seeded_store(tmp_path), FakeActions(reported={"x": [1]}))
        assert counters["bills"] == 0
        assert passes.window_degraded(counters) is False

    async def test_a_crash_is_contained_with_the_counters_reached(self, tmp_path) -> None:
        class Broken(FakeActions):
            async def fetch_committee_executive_actions(self, biennium, bill_number):
                return Wire(wire=None)  # a broken transport contract: record_fetch raises

        store = seeded_store(tmp_path)
        counters = await self._night(store, Broken())
        assert counters["failed"] == 1
        assert counters["lists"]["fetched"] == 2
        assert passes.window_degraded(counters) is True
        # The lists already recorded still landed: the run closed on the way out.
        assert any(k.startswith("committee-reported:") for k in store.latest())
