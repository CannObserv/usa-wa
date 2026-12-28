"""The committee-meetings backfill one-shot (#797): a request budget that outlives a rerun, a
scratch store first, and a landing that asks WSL nothing."""

from datetime import datetime
from types import SimpleNamespace

import pytest
from zeep.exceptions import TransportError
from zeep.transports import Transport

from clearinghouse_core.job import JobContext
from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.committee_actions.raw_backfill import LOCK_NAME, exclusive_lock
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.meetings import raw_backfill
from usa_wa_adapter_legislature.meetings.raw_backfill import (
    MEETINGS_FLOOR,
    MEETINGS_LAST,
    REQUEST_BUDGET,
    backfill_windows,
    fetch_windows,
    land_windows,
)
from usa_wa_adapter_legislature.meetings.windows import meetings_resource_id

ALL = backfill_windows(MEETINGS_FLOOR, MEETINGS_LAST)
TWO = backfill_windows("2019-20", "2021-22")
IDS = [meetings_resource_id(*window) for window in TWO]


class FakeMeetings:
    """Answers each window with its own bytes; ``fail`` names begin years that raise."""

    def __init__(self, *, fail=(), wire=None, records=({"AgendaId": 1},)) -> None:
        self.calls: list[tuple[datetime, datetime]] = []
        self.fail = set(fail)
        self.wire = wire
        self.records = list(records)
        self.last_wire: bytes | None = None

    async def fetch_committee_meetings(self, begin, end):
        self.calls.append((begin, end))
        if begin.year in self.fail:
            raise TimeoutError("WSL")
        wire = f"<m>{begin.year}</m>".encode() if self.wire is None else self.wire
        return SimpleNamespace(wire=wire, records=self.records, content_type="text/xml")


@pytest.fixture
def stores(tmp_path):
    """(scratch, live): the live one holds a window of its own, as production's does."""
    live = RawStore(tmp_path / "live", WSL_SOURCE_SLUG)
    run = live.open_run()
    run.record("committee-meetings:2023-01-01:2024-12-31", b"<m>held</m>", url="u")
    run.close()
    return RawStore(tmp_path / "scratch", WSL_SOURCE_SLUG), live


async def _fetch(stores, client, windows=TWO, **kwargs):
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    kwargs.setdefault("guard", None)
    counters = await fetch_windows(*stores, client, windows, pause=7.0, sleep=sleep, **kwargs)
    return counters, slept


class TestWindows:
    def test_the_default_is_the_twelve_calendar_bienniums_wsl_has_and_we_do_not(self) -> None:
        ids = [meetings_resource_id(*window) for window in ALL]
        assert len(ids) == REQUEST_BUDGET == 12
        assert ids[0] == "committee-meetings:1999-01-01:2000-12-31"
        assert ids[-1] == "committee-meetings:2021-01-01:2022-12-31"

    def test_they_meet_each_other_and_the_held_2023_window_with_no_gap(self) -> None:
        """Calendar years, not filing windows: 2021-22's filing window ends 2022-12-04, and
        the held window opens 2023-01-01, so December 2022 would stay missing."""
        begins = [begin for begin, _ in ALL[1:]] + [datetime(2023, 1, 1)]
        assert all((b - end).total_seconds() == 1 for (_, end), b in zip(ALL, begins, strict=True))

    @pytest.mark.parametrize("argv", [["--first", "1997-98"], ["--last", "2023-24"]])
    def test_a_biennium_outside_the_backfill_is_refused(self, argv, tmp_path, capsys) -> None:
        with pytest.raises(SystemExit) as exit_:
            raw_backfill.main(["--fetch-to", str(tmp_path), *argv])
        assert exit_.value.code == 2
        assert argv[1] in capsys.readouterr().err


class TestFetch:
    async def test_lands_each_window_once_with_a_pause_between(self, stores) -> None:
        client = FakeMeetings()
        counters, slept = await _fetch(stores, client)
        assert client.calls == TWO
        assert slept == [7.0]
        assert sorted(stores[0].latest()) == IDS
        assert counters["requests"] == counters["fetched"] == 2
        assert counters["complete"] is True
        assert list(stores[1].latest()) == ["committee-meetings:2023-01-01:2024-12-31"]

    async def test_each_window_closes_its_own_manifest(self, stores) -> None:
        """A paid-for answer survives a crash on the next one."""
        await _fetch(stores, FakeMeetings())
        assert len(stores[0].manifest_paths()) == 2

    async def test_a_window_either_store_holds_is_never_asked_again(self, stores) -> None:
        run = stores[1].open_run()
        run.record(IDS[0], b"<m/>", url="u")
        run.close()
        client = FakeMeetings()
        counters, _ = await _fetch(stores, client)
        assert client.calls == TWO[1:]
        assert counters["held"] == 1
        await _fetch(stores, client)
        assert client.calls == TWO[1:]

    async def test_the_first_failure_stops_the_run(self, stores) -> None:
        """An outage costs one request of the budget, not the rest of it."""
        client = FakeMeetings(fail={2019})
        counters, _ = await _fetch(stores, client)
        assert len(client.calls) == 1
        assert (counters["errors"], counters["requests"]) == (1, 1)
        assert counters["complete"] is False

    async def test_the_budget_counts_failures_and_outlives_a_rerun(self, stores) -> None:
        await _fetch(stores, FakeMeetings(fail={2019}), budget=2)
        client = FakeMeetings()
        counters, _ = await _fetch(stores, client, budget=2)
        assert len(client.calls) == 1
        assert counters["requests"] == 2
        assert counters["over_budget"] == [IDS[1]]
        assert counters["complete"] is False

    async def test_a_landed_answer_is_not_counted_twice(self, stores) -> None:
        await _fetch(stores, FakeMeetings(), windows=TWO[:1])
        land_windows(*stores, TWO[:1])
        counters, _ = await _fetch(stores, FakeMeetings(), budget=2)
        assert counters["requests"] == 2
        assert counters["complete"] is True

    async def test_an_answer_our_parser_rejects_is_kept_and_named(self, stores) -> None:
        """The request is spent: without its bytes, only another could say what WSL sent."""
        client = FakeMeetings(fail={2019})
        client.last_wire = b"<m>odd</m>"
        counters, _ = await _fetch(stores, client)
        assert (counters["errors"], counters["requests"]) == (1, 1)
        assert stores[0].read_object(counters["rejected"]) == b"<m>odd</m>"
        assert stores[0].latest() == {}

    async def test_a_request_nobody_answered_keeps_nothing(self, stores) -> None:
        counters, _ = await _fetch(stores, FakeMeetings(fail={2019}))
        assert counters["rejected"] is None

    async def test_an_answer_with_no_bytes_is_a_failure(self, stores) -> None:
        counters, _ = await _fetch(stores, FakeMeetings(wire=b""))
        assert counters["errors"] == 1
        assert stores[0].latest() == {}

    async def test_a_window_with_no_meetings_is_kept_and_named(self, stores) -> None:
        """The probe (#64) saw meetings in every one: an empty answer needs a person."""
        counters, _ = await _fetch(stores, FakeMeetings(records=()))
        assert counters["empty"] == IDS
        assert sorted(stores[0].latest()) == IDS

    async def test_the_guard_is_asked_before_every_request(self, stores) -> None:
        answers = iter([None, "the nightly starts at 08:00Z"])
        client = FakeMeetings()
        counters, _ = await _fetch(stores, client, guard=lambda: next(answers))
        assert len(client.calls) == 1
        assert counters["paused"] == "the nightly starts at 08:00Z"
        assert list(stores[0].latest()) == IDS[:1]


class TestLand:
    async def test_copies_the_bytes_and_when_and_where_they_were_fetched(self, stores) -> None:
        scratch, live = stores
        await _fetch(stores, FakeMeetings())
        assert land_windows(scratch, live, TWO) == {"landed": 2, "held": 0}
        for resource_id in IDS:
            ours, theirs = scratch.latest()[resource_id], live.latest()[resource_id]
            assert (ours["sha256"], ours["fetched_at"]) == (theirs["sha256"], theirs["fetched_at"])
            assert live.read_object(theirs["sha256"]) == scratch.read_object(ours["sha256"])
        # By run id: two runs opened in one second sort by a random suffix.
        run_id = live.latest()[IDS[0]]["run_id"]
        [entry, _] = live.read_manifest(live.runs_dir / f"{run_id}.json")["entries"]
        assert entry["url"].endswith("CommitteeMeetingService.asmx#GetCommitteeMeetings")
        assert entry["content_type"] == "text/xml"

    async def test_landing_again_changes_nothing(self, stores) -> None:
        await _fetch(stores, FakeMeetings())
        land_windows(*stores, TWO)
        manifests = stores[1].manifest_paths()
        assert land_windows(*stores, TWO) == {"landed": 0, "held": 2}
        assert stores[1].manifest_paths() == manifests

    async def test_a_missing_window_lands_nothing(self, stores) -> None:
        """Half a backfill would publish as a hole in the record."""
        await _fetch(stores, FakeMeetings(), windows=TWO[:1])
        with pytest.raises(ValueError, match="2021-01-01"):
            land_windows(*stores, TWO)
        assert len(stores[1].latest()) == 1

    async def test_a_damaged_object_lands_nothing(self, stores) -> None:
        await _fetch(stores, FakeMeetings())
        stores[0].object_path(stores[0].latest()[IDS[1]]["sha256"]).write_bytes(b"other")
        with pytest.raises(ValueError, match="sha256"):
            land_windows(*stores, TWO)
        assert len(stores[1].latest()) == 1


def _ctx(live: RawStore, **overrides) -> JobContext:
    args = {
        "root": str(live.root),
        "fetch_to": None,
        "land_from": None,
        "first": "2019-20",
        "last": "2021-22",
        "budget": REQUEST_BUDGET,
        "pause_seconds": 0.0,
        "margin_minutes": 20.0,
        "no_nightly_guard": True,
    }
    return SimpleNamespace(args=SimpleNamespace(**{**args, **overrides}))


class TestJob:
    @pytest.fixture(autouse=True)
    def client(self, monkeypatch):
        fake = FakeMeetings()
        monkeypatch.setattr(raw_backfill, "_client", lambda: fake)
        return fake

    async def test_fetch_then_land(self, stores, client) -> None:
        scratch, live = stores
        result = await raw_backfill._backfill_job(_ctx(live, fetch_to=str(scratch.root)))
        assert result.outcome == "ok"
        result = await raw_backfill._backfill_job(_ctx(live, land_from=str(scratch.root)))
        assert (result.outcome, result.counters["landed"]) == ("ok", 2)
        assert set(IDS) <= set(live.latest())
        assert len(client.calls) == 2

    @pytest.mark.parametrize("inside", ["", "scratch"])
    async def test_fetching_into_the_live_store_is_refused(self, stores, client, inside) -> None:
        """The nightly builds whatever is archived there, so it would publish unreviewed; a
        folder inside it would read as another source to the integrity sweep."""
        live = stores[1]
        result = await raw_backfill._backfill_job(_ctx(live, fetch_to=str(live.root / inside)))
        assert result.outcome == "failed"
        assert client.calls == []

    async def test_no_live_store_is_refused(self, stores, client, tmp_path) -> None:
        """Without it neither the held windows nor the shared lock mean anything."""
        nowhere = RawStore(tmp_path / "nowhere", WSL_SOURCE_SLUG)
        result = await raw_backfill._backfill_job(_ctx(nowhere, fetch_to=str(tmp_path / "s")))
        assert result.outcome == "failed"
        assert client.calls == []

    async def test_the_lock_is_the_live_stores_wherever_the_fetch_lands(
        self, stores, client
    ) -> None:
        """The daily legislation backfill holds it there (#28): a scratch fetch beside it
        would double the rate on WSL."""
        scratch, live = stores
        with exclusive_lock(live.source_dir / LOCK_NAME) as free:
            assert free
            result = await raw_backfill._backfill_job(_ctx(live, fetch_to=str(scratch.root)))
        assert result.outcome == "failed"
        assert client.calls == []

    async def test_a_failure_degrades_and_a_pause_does_not(
        self, stores, client, monkeypatch
    ) -> None:
        scratch, live = stores
        client.fail = {2019}
        result = await raw_backfill._backfill_job(_ctx(live, fetch_to=str(scratch.root)))
        assert result.outcome == "degraded"
        monkeypatch.setattr(raw_backfill, "pipeline_conflict", lambda now, margin: "busy")
        for argv in ({"fetch_to": str(scratch.root)}, {"land_from": str(scratch.root)}):
            result = await raw_backfill._backfill_job(_ctx(live, no_nightly_guard=False, **argv))
            assert (result.outcome, result.counters["paused"]) == ("ok", "busy")

    async def test_an_incomplete_scratch_store_does_not_land(self, stores) -> None:
        scratch, live = stores
        result = await raw_backfill._backfill_job(_ctx(live, land_from=str(scratch.root)))
        assert result.outcome == "failed"
        assert "2019-01-01" in result.counters["refused"]


async def test_the_client_keeps_an_answer_it_cannot_parse(monkeypatch) -> None:
    reply = SimpleNamespace(
        content=b"<odd", status_code=200, headers={"Content-Type": "text/xml"}, encoding=None
    )
    monkeypatch.setattr(Transport, "post", lambda *_: reply)
    client = raw_backfill._client()
    with pytest.raises(TransportError):
        await client.fetch_committee_meetings(*TWO[0])
    assert client.last_wire == b"<odd"


async def test_the_client_asks_only_for_the_window(wsl_vcr) -> None:
    """Bound to the vendored WSDL (#563), so the budget counts every request WSL sees: the
    recording's own WSDL load is never replayed."""
    cassette = "committee_meeting_service_get_committee_meetings_2024-01-16.yaml"
    with wsl_vcr.use_cassette(cassette, allow_playback_repeats=False) as tape:
        fetched = await raw_backfill._client().fetch_committee_meetings(
            datetime(2024, 1, 16), datetime(2024, 1, 16, 23, 59, 59)
        )
        played = [r.method for i, r in enumerate(tape.requests) if tape.play_counts[i]]
    assert fetched.records
    assert played == ["POST"]
