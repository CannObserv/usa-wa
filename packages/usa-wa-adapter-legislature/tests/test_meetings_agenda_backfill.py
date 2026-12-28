"""The agenda history backfill (#67): one closed biennium a night, newest first, each once."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from clearinghouse_core.job import JobContext
from clearinghouse_core.rawstore import RawStore, research_resource_id
from usa_wa_adapter_legislature.committee_actions.raw_backfill import LOCK_NAME, exclusive_lock
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.meetings import agenda_backfill
from usa_wa_adapter_legislature.meetings.agenda_backfill import backfill, held_agendas
from usa_wa_adapter_legislature.resources import meeting_items_resource_id

TODAY = date(2027, 1, 5)
ITEM = b"<GetCommitteeMeetingItemsResponse><CommitteeMeetingItem>%d</></>"
EMPTY = b"<GetCommitteeMeetingItemsResponse/>"


def wire(meetings: dict[int, str]) -> bytes:
    return repr(sorted(meetings.items())).encode()


def parse(body: bytes) -> list[dict]:
    return [
        {"AgendaId": i, "Date": datetime.fromisoformat(day)}
        for i, day in eval(body.decode())  # noqa: S307 - the test's own bytes
    ]


def scan(body: bytes) -> frozenset[int]:
    return frozenset(record["AgendaId"] for record in parse(body))


def land(store: RawStore, resource_id: str, body: bytes, at: datetime | None = None) -> None:
    run = store.open_run()
    run.record(resource_id, body, url="https://wsl", fetched_at=at)
    run.close()


class FakeWSL:
    def __init__(self, *, fail=(), empty=()) -> None:
        self.asked: list[int] = []
        self.fail = set(fail)
        self.empty = set(empty)
        self.last_wire: bytes | None = None

    async def fetch_committee_meeting_items(self, agenda_id):
        self.last_wire = None
        self.asked.append(agenda_id)
        if agenda_id in self.fail:
            raise TimeoutError("WSL")
        self.last_wire = EMPTY if agenda_id in self.empty else ITEM % agenda_id
        return SimpleNamespace(wire=self.last_wire, records=[], content_type="text/xml")


@pytest.fixture
def store(tmp_path) -> RawStore:
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    land(
        store,
        "committee-meetings:2023-01-01:2024-12-31",
        wire({31: "2023-02-01", 32: "2024-11-30", 33: "2024-12-03"}),
    )
    land(
        store,
        "committee-meetings:2025-01-01:2026-12-31",
        wire({51: "2025-01-14", 52: "2026-12-01", 71: "2026-12-08"}),
    )
    return store


async def run(store, wsl, **kwargs):
    kwargs.setdefault("guard", None)
    return await backfill(store, wsl, today=TODAY, parse_meetings=parse, scan_ids=scan, **kwargs)


def test_agendas_file_under_the_biennium_the_meetings_dataset_gives_them(store) -> None:
    """The filing window (#597), not the wire's: 2024-12-03 is 2025-26's."""
    assert held_agendas(store, parse=parse, scan=scan) == {
        "2023-24": [31, 32],
        "2025-26": [33, 51, 52],
        "2027-28": [71],
    }


def test_a_meeting_wsl_stopped_listing_is_still_asked(store) -> None:
    """Withdrawn, not gone (owner, 2026-12-26): an older wire of the window lists it."""
    land(store, "committee-meetings:2025-01-01:2026-12-31", wire({51: "2025-01-14"}))
    assert held_agendas(store, parse=parse, scan=scan)["2025-26"] == [33, 51, 52]


async def test_one_biennium_a_run_newest_first(store) -> None:
    wsl = FakeWSL()
    first = await run(store, wsl)
    assert wsl.asked == [33, 51, 52] and first["biennium"] == "2025-26"
    assert first["left"] == 0 and not first["complete"]
    second = await run(store, wsl)
    assert wsl.asked[3:] == [31, 32] and second["biennium"] == "2023-24"
    assert second["complete"]
    third = await run(store, wsl)
    assert third["complete"] and third["biennium"] is None and len(wsl.asked) == 5


async def test_the_open_biennium_is_the_captures(store) -> None:
    wsl = FakeWSL()
    for _ in range(3):
        await run(store, wsl)
    assert 71 not in wsl.asked


async def test_a_pause_resumes_where_the_store_stops(store) -> None:
    wsl = FakeWSL()
    reasons = iter([None, "the 40-minute budget is spent"])
    paused = await run(store, wsl, guard=lambda: next(reasons), every=1)
    assert paused["paused"] and wsl.asked == [33] and paused["left"] == 2
    await run(store, wsl)
    assert wsl.asked == [33, 51, 52]


async def test_a_failed_ask_is_retried_by_the_next_run_before_an_older_biennium(store) -> None:
    wsl = FakeWSL(fail=[51])
    counters = await run(store, wsl)
    assert counters["errors"] == 1 and counters["left"] == 1
    wsl.fail = set()
    await run(store, wsl)
    assert wsl.asked == [33, 51, 52, 51]


async def test_three_failures_in_a_row_stop_the_run(store) -> None:
    land(
        store,
        "committee-meetings:2025-01-01:2026-12-31",
        wire({i: "2025-02-01" for i in range(500, 520)}),
    )
    wsl = FakeWSL(fail=range(500, 520))
    counters = await run(store, wsl)
    assert counters["stopped"]
    assert wsl.asked == [33, 51, 52, 500, 501, 502]


async def test_a_biennium_with_no_items_at_all_ends_the_walk(store) -> None:
    """How far back agendas go is unknown. One empty biennium says so; asking the older ones
    would cost about 2,000 calls each to learn it again."""
    wsl = FakeWSL(empty=[33, 51, 52])
    first = await run(store, wsl)
    assert first["empty"] == 3
    assert first["complete"] and first["no_items_from"] == "2025-26"
    again = await run(store, wsl)
    assert again["complete"] and again["no_items_from"] == "2025-26" and len(wsl.asked) == 3


async def test_a_held_recording_is_adopted_not_asked(store) -> None:
    land(store, research_resource_id(67, "items_51"), ITEM % 51, datetime(2026, 12, 28, tzinfo=UTC))
    wsl = FakeWSL()
    counters = await run(store, wsl)
    assert wsl.asked == [33, 52] and counters["adopted"] == 1
    assert meeting_items_resource_id(51) in store.latest()


async def test_a_held_lock_pauses_the_job_without_a_request(store, monkeypatch) -> None:
    wsl = FakeWSL()
    monkeypatch.setattr(agenda_backfill, "meetings_client", lambda: wsl)
    args = SimpleNamespace(
        root=str(store.root),
        wait_minutes=0.0,
        budget_minutes=40.0,
        margin_minutes=20.0,
        no_nightly_guard=True,
    )
    ctx = JobContext(
        name=agenda_backfill.JOB_SLUG,
        args=args,
        session=None,
        session_factory=None,
        dry_run=False,
    )
    with exclusive_lock(store.source_dir / LOCK_NAME):
        result = await agenda_backfill._backfill_job(ctx)
    assert result.outcome == "ok" and "lock" in result.counters["paused"] and not wsl.asked
