"""The legislation harvest's two passes (#28): a closed biennium's resumable backfill, and the
nightly over the filing biennium with its two sponsor asks per version."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from legislation_fakes import (
    JSON_PARSERS,
    FakeLegislation,
    held,
    status,
    store_at,
    version,
)

from usa_wa_adapter_legislature.committee_actions.passes import Paused, RunRoller
from usa_wa_adapter_legislature.legislation.passes import (
    backfill_biennium,
    harvest_nightly,
    month_windows,
    nightly_landed,
    since_date,
    status_range,
)

B = "2009-10"


def _lists(biennium: str = B) -> dict[int, list[dict]]:
    """Two years' ``ByYear`` lists: 1001 in both (reintroduced), an appointment, a substitute
    and its engrossed version."""
    y1 = int(biennium[:4])
    return {
        y1: [version("HB 1001", 1001, biennium), version("SGA 9001", 9001, biennium, type_="GA")],
        y1 + 1: [
            version("HB 1001", 1001, biennium),
            version("SSB 5002", 5002, biennium, sub=1),
            version("ESSB 5002", 5002, biennium, sub=1, eng=1),
        ],
    }


def _records(biennium: str = B) -> dict[tuple[str, int], list[dict]]:
    return {
        (biennium, 1001): [version("HB 1001", 1001, biennium)],
        (biennium, 9001): [version("SGA 9001", 9001, biennium, type_="GA")],
        (biennium, 5002): [
            version("SB 5002", 5002, biennium),  # inactive original, missing from the lists
            version("SSB 5002", 5002, biennium, sub=1),
            version("ESSB 5002", 5002, biennium, sub=1, eng=1),
        ],
    }


async def _backfill(store, client, biennium=B, **roller):
    roller_ = RunRoller(store, **roller)
    try:
        return await backfill_biennium(store, roller_, client, biennium, parsers=JSON_PARSERS)
    finally:
        roller_.close()


class TestBackfillBiennium:
    async def test_a_fresh_biennium_asks_lists_status_records_then_settled_sponsors(
        self, tmp_path
    ) -> None:
        store = store_at(tmp_path)
        client = FakeLegislation(by_year=_lists(), records=_records())
        counters = await _backfill(store, client)

        assert client.asked("list") == [(2009,), (2010,)]
        # Month by month: #641's January windows took 0.4-4 s, the whole 2025-26 range 82 s,
        # against the transport's 30 s per-read bound.
        assert client.asked("status") == [(B, *w) for w in month_windows(*status_range(B))]
        assert len(client.asked("status")) == 24
        assert sorted(client.asked("legislation")) == [(B, 1001), (B, 5002), (B, 9001)]
        # The appointment and the engrossed version are never asked; the inactive original,
        # known only from its number's record, is.
        assert sorted(client.asked("sponsors")) == [(B, "HB 1001"), (B, "SB 5002"), (B, "SSB 5002")]
        assert counters["complete"] is True
        latest = store.latest()
        assert "bill-sponsors-settled:2009-10:SSB 5002" in latest
        assert not any(rid.startswith("bill-sponsors:") for rid in latest)

    async def test_below_the_status_floor_no_history_is_asked(self, tmp_path) -> None:
        """#641 Q5: before 2001-02 both status operations answer empty."""
        store = store_at(tmp_path)
        client = FakeLegislation(by_year=_lists("1995-96"), records=_records("1995-96"))
        await _backfill(store, client, "1995-96")
        assert client.asked("status") == []

    async def test_a_held_window_spares_the_months_it_covers(self, tmp_path) -> None:
        """2025-26's adopted whole range covers all 24 months; an adopted January window, one."""
        store = store_at(tmp_path)
        held(
            store,
            {
                "legislation-status:2025-26:2025-01-01:2026-12-31": [],
                "legislation-status:2009-10:2009-01-01:2009-01-31": [],
            },
        )
        whole = FakeLegislation(by_year=_lists("2025-26"), records=_records("2025-26"))
        await _backfill(store, whole, "2025-26")
        assert whole.asked("status") == []
        january = FakeLegislation(by_year=_lists(), records=_records())
        counters = await _backfill(store, january)
        assert len(january.asked("status")) == 23
        assert counters["status"]["landed_before"] == 1

    async def test_a_held_bulk_record_spares_its_numbers(self, tmp_path) -> None:
        """2023-24 and 2025-26: an adopted ``IntroducedSince`` wire holds most records, so only
        the numbers it lacks are asked (#641 Q3: 89 of 2023-24's 3,541)."""
        b = "2023-24"
        store = store_at(tmp_path)
        held(
            store,
            {
                "legislation-since:2023-01-01": [
                    version("HB 1001", 1001, b, introduced="2023-01-09"),
                    version("SSB 5002", 5002, b, sub=1, introduced="2023-02-01"),
                    version("HB 1001", 1001, "2025-26", introduced="2025-01-13"),
                ],
            },
        )
        client = FakeLegislation(by_year=_lists(b), records=_records(b))
        await _backfill(store, client, b)
        assert client.asked("legislation") == [(b, 9001)]
        assert sorted(client.asked("sponsors")) == [(b, "HB 1001"), (b, "SSB 5002")]

    async def test_a_since_wire_newer_than_the_biennium_is_not_read(self, tmp_path) -> None:
        store = store_at(tmp_path)
        held(store, {"legislation-since:2023-01-01": [version("HB 1001", 1001, B)]})
        client = FakeLegislation(by_year=_lists(), records=_records())
        await _backfill(store, client)
        assert (B, 1001) in client.asked("legislation")

    async def test_a_rerun_asks_nothing_already_held(self, tmp_path) -> None:
        store = store_at(tmp_path)
        await _backfill(store, FakeLegislation(by_year=_lists(), records=_records()))
        again = FakeLegislation(by_year=_lists(), records=_records())
        counters = await _backfill(store, again)
        assert again.calls == []
        assert counters["complete"] is True

    async def test_a_pause_loses_nothing_and_the_next_run_resumes(self, tmp_path) -> None:
        store = store_at(tmp_path)
        first = FakeLegislation(by_year=_lists(), records=_records())
        with pytest.raises(Paused) as paused:
            await _backfill(store, first, every=4, guard=lambda: "the nightly starts at 08:00Z")
        assert paused.value.counters["biennium"] == B
        second = FakeLegislation(by_year=_lists(), records=_records())
        await _backfill(store, second)
        asked = first.calls[:4] + second.calls
        assert len(asked) == len(set(asked)) == 32  # 2 lists, 24 months, 3 records, 3 sponsors

    async def test_a_failed_fetch_leaves_the_biennium_incomplete_for_a_rerun(
        self, tmp_path
    ) -> None:
        store = store_at(tmp_path)
        client = FakeLegislation(
            by_year=_lists(), records=_records(), fail=(("sponsors", "HB 1001"),)
        )
        counters = await _backfill(store, client)
        assert counters["complete"] is False
        assert counters["sponsors"]["errors"] == 1
        retry = FakeLegislation(by_year=_lists(), records=_records())
        await _backfill(store, retry)
        assert retry.asked("sponsors") == [(B, "HB 1001")]


N = "2027-28"
PRE_SESSION = date(2026, 12, 17)  # a Thursday


async def _nightly(store, client, today, **kwargs):
    return await harvest_nightly(
        store, client, biennium=N, today=today, parsers=JSON_PARSERS, **kwargs
    )


class TestHarvestNightly:
    async def test_before_the_session_the_prefile_list_is_read_and_first_asks_made(
        self, tmp_path
    ) -> None:
        store = store_at(tmp_path)
        client = FakeLegislation(
            prefiled=[version("HB 1000", 1000, N), version("SJR 8200", 8200, N, type_="JR")]
        )
        counters = await _nightly(store, client, PRE_SESSION)
        assert client.asked("types") == [()]
        assert client.asked("prefiled") == [()]
        assert client.asked("list") == []  # 2027's list does not exist before 2027
        assert client.asked("since") == [(date(2026, 12, 7),)]
        assert client.asked("status") == [(N, date(2026, 12, 11), PRE_SESSION)]
        assert sorted(client.asked("sponsors")) == [(N, "HB 1000"), (N, "SJR 8200")]
        latest = store.latest()
        assert "bill-sponsors:2027-28:HB 1000" in latest
        assert "bill-sponsors-settled:2027-28:HB 1000" not in latest
        assert counters["sponsors_first"] == 2

    async def test_a_version_is_asked_once_seen_and_once_settled_then_never(self, tmp_path) -> None:
        store = store_at(tmp_path)
        introduced = [version("HB 1001", 1001, N, introduced="2027-01-11")]
        asked = []
        for day in (date(2027, 1, 12), date(2027, 1, 13), date(2027, 1, 14)):
            client = FakeLegislation(since=introduced, by_year={2027: introduced})
            await _nightly(store, client, day)
            asked.append(client.asked("sponsors"))
        assert asked == [[(N, "HB 1001")], [(N, "HB 1001")], []]
        latest = store.latest()
        assert {"bill-sponsors:2027-28:HB 1001", "bill-sponsors-settled:2027-28:HB 1001"} <= set(
            latest
        )

    async def test_a_version_first_seen_after_its_window_is_asked_settled_only(
        self, tmp_path
    ) -> None:
        store = store_at(tmp_path)
        client = FakeLegislation(since=[version("HB 1001", 1001, N, introduced="2027-01-11")])
        counters = await _nightly(store, client, date(2027, 1, 20))
        assert client.asked("sponsors") == [(N, "HB 1001")]
        assert "bill-sponsors-settled:2027-28:HB 1001" in store.latest()
        assert "bill-sponsors:2027-28:HB 1001" not in store.latest()
        assert counters["sponsors_settled"] == 1

    async def test_a_list_only_number_is_asked_when_new_or_active(self, tmp_path) -> None:
        """Senate resolutions are missing from ``IntroducedSince`` (#641 Q1): their records come
        from ``GetLegislation``, asked when the number is new or its trailing status moved."""
        store = store_at(tmp_path)
        lists = {2027: [version("SR 8601", 8601, N), version("HB 1001", 1001, N)]}
        since = [version("HB 1001", 1001, N, introduced="2027-01-11")]
        records = {(N, 8601): [version("SR 8601", 8601, N, type_="R", introduced="2027-01-12")]}
        day = date(2027, 1, 13)
        first = FakeLegislation(by_year=lists, since=since, records=records)
        await _nightly(store, first, day)
        assert first.asked("legislation") == [(N, 8601)]
        assert (N, "SR 8601") in first.asked("sponsors")

        quiet = FakeLegislation(by_year=lists, since=since, records=records)
        await _nightly(store, quiet, date(2027, 1, 14))
        assert quiet.asked("legislation") == []

        moved = FakeLegislation(
            by_year=lists, since=since, records=records, status=[status("SR 8601", "2027-01-15")]
        )
        await _nightly(store, moved, date(2027, 1, 15))
        assert moved.asked("legislation") == [(N, 8601)]

    async def test_sunday_rereads_the_biennium_so_far_month_by_month(self, tmp_path) -> None:
        store = store_at(tmp_path)
        client = FakeLegislation()
        await _nightly(store, client, date(2027, 1, 17))  # a Sunday
        assert client.asked("status") == [
            (N, date(2026, 12, 7), date(2026, 12, 31)),
            (N, date(2027, 1, 1), date(2027, 1, 17)),
        ]

    async def test_the_nightly_cap_defers_the_rest_to_the_next_night(self, tmp_path) -> None:
        store = store_at(tmp_path)
        prefiled = [version(f"HB {n}", n, N) for n in range(1000, 1005)]
        client = FakeLegislation(prefiled=prefiled)
        counters = await _nightly(store, client, PRE_SESSION, sponsor_cap=3)
        assert len(client.asked("sponsors")) == 3
        assert counters["sponsors_deferred"] == 2
        later = FakeLegislation(prefiled=prefiled)
        await _nightly(store, later, date(2026, 12, 18), sponsor_cap=3)
        assert len(later.asked("sponsors")) == 2

    async def test_a_failure_is_contained_and_counted(self, tmp_path) -> None:
        store = store_at(tmp_path)
        client = FakeLegislation(
            prefiled=[version("HB 1000", 1000, N), version("HB 1001", 1001, N)],
            fail=(("sponsors", "HB 1000"),),
        )
        counters = await _nightly(store, client, PRE_SESSION)
        assert counters["errors"] == 1
        assert "bill-sponsors:2027-28:HB 1001" in store.latest()


def test_the_since_date_is_the_filing_window_start() -> None:
    """Introduced dates are stamped at introduction (the 2026-12-16 prefile recording), so the
    filing window's first day (2026-12-07 for 2027-28) misses nothing introduced."""
    assert since_date("2027-28") == date(2026, 12, 7)


def test_month_windows_tile_a_range_clipped_to_its_ends() -> None:
    assert month_windows(date(2026, 12, 7), date(2027, 2, 3)) == [
        (date(2026, 12, 7), date(2026, 12, 31)),
        (date(2027, 1, 1), date(2027, 1, 31)),
        (date(2027, 2, 1), date(2027, 2, 3)),
    ]


def test_the_whole_range_is_the_bienniums_two_calendar_years() -> None:
    """2025-26's adopted recording asked exactly this, so its id is the backfill's own."""
    assert status_range("2025-26") == (date(2025, 1, 1), date(2026, 12, 31))


def test_the_backfill_waits_for_tonights_bulk_wire(tmp_path) -> None:
    """In session the backfill never runs ahead of the current biennium's harvest (owner,
    12-14): it starts only once tonight's nightly landed the filing biennium's bulk list."""
    store = store_at(tmp_path)
    now = datetime(2026, 12, 17, 11, 0, tzinfo=UTC)
    assert nightly_landed(store.latest(), N, now) is False
    held(
        store,
        {"legislation-prefiled:2027-28": []},
        fetched_at=datetime(2026, 12, 17, 8, 4, tzinfo=UTC),
    )
    assert nightly_landed(store.latest(), N, now) is True
    assert nightly_landed(store.latest(), N, datetime(2026, 12, 18, 11, 0, tzinfo=UTC)) is False
