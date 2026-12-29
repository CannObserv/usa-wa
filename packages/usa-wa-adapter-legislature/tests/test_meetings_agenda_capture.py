"""The hourly agenda capture (#67): which agendas are asked, when, and what is kept."""

from __future__ import annotations

import json
import pickle
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from clearinghouse_core.job import JobContext
from clearinghouse_core.rawstore import RawStore, research_resource_id
from usa_wa_adapter_legislature.committee_actions.raw_backfill import LOCK_NAME, exclusive_lock
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.meetings import agenda_capture, agendas
from usa_wa_adapter_legislature.meetings.agenda_capture import (
    ASKS_PER_RUN,
    NEAR,
    UNCHANGED_KEY,
    Asks,
    alert_due,
    capture,
    is_due,
    read_asks,
    upcoming_window,
)
from usa_wa_adapter_legislature.meetings.agendas import (
    meeting_start,
    wait_until_clear,
    wsl_busy,
)
from usa_wa_adapter_legislature.resources import (
    meeting_items_resource_id,
    upcoming_meetings_resource_id,
)
from usa_wa_common.legislative_calendar import filing_biennium_on

#: 2027-02-10 20:35Z, a Wednesday in session, 12:35 Pacific.
NOW = datetime(2027, 2, 10, 20, 35, tzinfo=UTC)
#: 2027-06-09, long after the regular session.
JUNE = datetime(2027, 6, 9, 20, 35, tzinfo=UTC)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
LIST = upcoming_meetings_resource_id("2027-28")
FULL = "committee-meetings:2026-12-07:2028-12-03"


class Killed(BaseException):
    """What an ``except Exception`` lets past."""


def rid(agenda_id: int) -> str:
    return meeting_items_resource_id(agenda_id)


def wire_date(moment: datetime) -> datetime:
    """An aware instant as WSL serves it: naive, on the Pacific clock."""
    return moment.astimezone(agenda_capture.SITE_TZ).replace(tzinfo=None)


#: Marks the fake's own list wires, so a test's nightly wire (``b"full"``) isn't read as one.
LISTED = b"listed:"


def parse_list(wire):
    """The fake's list wire as WSL's records; any other wire lists nothing."""
    if not wire.startswith(LISTED):
        return []
    return [
        {"AgendaId": agenda_id, "Date": wire_date(start), "RevisedDate": revised}
        for agenda_id, (start, revised) in pickle.loads(wire[len(LISTED) :]).items()
    ]


class FakeWSL:
    """Lists ``meetings`` (agenda id → start) and answers each agenda with ``items[id]``."""

    def __init__(self, meetings, items=None, *, fail=(), list_fails=False, unparsed=()) -> None:
        self.meetings = dict(meetings)
        self.items = dict(items or {})
        self.fail = set(fail)
        self.list_fails = list_fails
        self.unparsed = set(unparsed)
        self.revised: dict[int, datetime] = {}
        self.windows: list[tuple[datetime, datetime]] = []
        self.asked: list[int] = []
        self.last_wire: bytes | None = None

    async def fetch_committee_meetings(self, begin, end):
        self.last_wire = None
        self.windows.append((begin, end))
        if self.list_fails:
            raise TimeoutError("WSL")
        listed = {
            agenda_id: (start, self.revised.get(agenda_id))
            for agenda_id, start in sorted(self.meetings.items())
        }
        self.last_wire = LISTED + pickle.dumps(listed)
        records = parse_list(self.last_wire)
        return SimpleNamespace(wire=self.last_wire, records=records, content_type="text/xml")

    async def fetch_committee_meeting_items(self, agenda_id):
        self.last_wire = None
        self.asked.append(agenda_id)
        if agenda_id in self.fail:
            raise TimeoutError("WSL")
        body = self.items.get(agenda_id, "none")
        self.last_wire = f"<GetCommitteeMeetingItemsResponse>{body}</>".encode()
        if agenda_id in self.unparsed:
            raise ValueError("an element the vendored binding does not know")
        return SimpleNamespace(wire=self.last_wire, records=[], content_type="text/xml")


@pytest.fixture
def store(tmp_path) -> RawStore:
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    store.source_dir.mkdir(parents=True)
    return store


async def run(store, wsl, now=NOW, **kwargs):
    kwargs.setdefault("parse_meetings", parse_list)
    return await capture(store, wsl, now=now, **kwargs)


def entries(store, resource_id):
    return [
        entry
        for path in store.manifest_paths()
        for entry in store.read_manifest(path)["entries"]
        if entry["resource_id"] == resource_id
    ]


class TestWhenAnAgendaIsAsked:
    def test_hourly_within_the_near_term_window_all_year(self) -> None:
        """No session test: a special session is called on short notice, and nothing we hold
        would say so."""
        for now in (NOW, JUNE):
            start = now + 12 * DAY
            assert is_due(start, now - HOUR, now)
            assert not is_due(start, now - timedelta(minutes=20), now)

    def test_the_window_reaches_the_sunday_after_next_from_a_wednesday(self) -> None:
        """WSL posts on Wednesday afternoon or evening, through the Sunday of the next week."""
        wednesday_noon = datetime(2027, 2, 10, 20, tzinfo=UTC)
        sunday_night = datetime(2027, 2, 22, 7, 59, tzinfo=UTC)
        assert sunday_night - wednesday_noon <= NEAR

    def test_every_eight_hours_further_out(self) -> None:
        far = NOW + 13 * DAY
        assert not is_due(far, NOW - 7 * HOUR, NOW)
        assert is_due(far, NOW - 8 * HOUR, NOW)

    def test_at_once_when_its_listing_moved_however_far_out(self) -> None:
        far = NOW + 90 * DAY
        assert is_due(far, NOW - HOUR, NOW, flagged=True)

    def test_a_few_minutes_of_timer_jitter_do_not_cost_an_hour(self) -> None:
        short = timedelta(minutes=3)
        assert is_due(NOW, NOW - HOUR + short, NOW)
        assert is_due(NOW + 13 * DAY, NOW - 8 * HOUR + short, NOW)

    def test_still_hourly_for_a_day_after_the_meeting(self) -> None:
        start = NOW - 27 * HOUR
        assert is_due(start, NOW - HOUR, NOW)

    def test_one_last_ask_once_it_is_closed_and_then_never_again(self) -> None:
        """Closed is 28 hours past the start: a day past the end of a four-hour meeting."""
        start = NOW - 28 * HOUR
        assert is_due(start, NOW - timedelta(minutes=5), NOW)
        assert not is_due(start, NOW, NOW + HOUR)
        assert not is_due(start, NOW, NOW + DAY, flagged=True)

    def test_the_last_ask_survives_a_two_day_outage(self) -> None:
        start = NOW - 60 * HOUR
        assert is_due(start, NOW - 50 * HOUR, NOW)

    def test_a_long_closed_meeting_with_an_answer_is_left_alone(self) -> None:
        """Its last ask is past what :func:`read_asks` reads back: only its last *change* is
        known, which must not look like an unasked agenda every hour."""
        start = NOW - 20 * DAY
        assert not is_due(start, NOW - 30 * DAY, NOW)

    def test_a_meeting_never_asked_is_due_however_old(self) -> None:
        assert is_due(NOW - 90 * DAY, None, NOW)


class TestMeetingStart:
    def test_wsl_serves_the_pacific_clock_without_an_offset(self) -> None:
        assert meeting_start(datetime(2027, 1, 11, 8)) == datetime(2027, 1, 11, 16, tzinfo=UTC)
        assert meeting_start(datetime(2027, 7, 1, 8)) == datetime(2027, 7, 1, 15, tzinfo=UTC)

    def test_midnight_is_a_day_with_no_stated_time_so_it_closes_from_the_days_end(self) -> None:
        assert meeting_start(datetime(2027, 1, 11)) == datetime(2027, 1, 12, 8, tzinfo=UTC)

    def test_wsls_null_date_is_none(self) -> None:
        assert meeting_start(datetime(1, 1, 1)) is None
        assert meeting_start(None) is None


async def test_a_first_run_keeps_the_list_and_every_agenda(store) -> None:
    wsl = FakeWSL({1: NOW + DAY, 2: NOW - 3 * HOUR}, {1: "a", 2: "b"})
    counters = await run(store, wsl)
    assert wsl.asked == [2, 1]  # nearest first
    assert counters["new"] == 2 and counters["errors"] == 0
    assert store.read_object(store.latest()[rid(1)]["sha256"]).count(b"a</>") == 1
    [listed] = entries(store, LIST)
    assert "begin=2027-02-08&end=2028-02-10" in listed["url"]


async def test_the_list_covers_every_future_meeting_in_one_call(store) -> None:
    assert upcoming_window(NOW) == (
        datetime(2027, 2, 8),
        datetime(2028, 2, 10, 23, 59, 59),
    )


async def test_an_unchanged_answer_is_an_id_on_the_list_not_an_entry(store) -> None:
    wsl = FakeWSL({1: NOW + DAY}, {1: "a"})
    await run(store, wsl)
    counters = await run(store, wsl, NOW + HOUR)
    assert counters["unchanged"] == 1
    assert len(entries(store, rid(1))) == 1
    assert entries(store, LIST)[-1][UNCHANGED_KEY] == [1]


async def test_every_change_is_kept_including_a_change_back(store) -> None:
    wsl = FakeWSL({1: NOW + DAY}, {1: "a"})
    for hour, body in enumerate(["a", "b", "a"]):
        wsl.items[1] = body
        counters = await run(store, wsl, NOW + hour * HOUR)
    assert counters["changed"] == 1
    kept = [store.read_object(e["sha256"]) for e in entries(store, rid(1))]
    assert [wire.split(b">")[1][:1] for wire in kept] == [b"a", b"b", b"a"]
    assert store.latest()[rid(1)]["sha256"] == entries(store, rid(1))[0]["sha256"]


async def test_a_special_session_is_hourly_too(store) -> None:
    wsl = FakeWSL({1: JUNE + 3 * DAY}, {1: "a"})
    for hour in range(3):
        await run(store, wsl, JUNE + hour * HOUR)
    assert wsl.asked == [1, 1, 1]


async def test_a_far_meeting_is_asked_every_eight_hours(store) -> None:
    wsl = FakeWSL({9: NOW + 40 * DAY})
    for hour in range(9):
        await run(store, wsl, NOW + hour * HOUR)
    assert wsl.asked == [9, 9] and len(wsl.windows) == 9


class TestTheListFlagsAnAgenda:
    """One list call an hour covers every future meeting, so a far agenda whose listing moved
    is asked at once, not up to eight hours later."""

    FAR = NOW + 40 * DAY

    async def test_a_revised_listing(self, store) -> None:
        wsl = FakeWSL({8: self.FAR, 9: self.FAR}, {9: "a"})
        await run(store, wsl)
        wsl.revised[9], wsl.items[9] = NOW, "b"
        counters = await run(store, wsl, NOW + HOUR)
        assert wsl.asked == [8, 9, 9]
        assert counters["flagged"] == 1 and counters["changed_unflagged"] == 0

    async def test_a_meeting_taken_off_the_list_gets_a_last_ask(self, store) -> None:
        """The nightly may never have listed it: posted and withdrawn within one day."""
        wsl = FakeWSL({9: self.FAR})
        await run(store, wsl)
        del wsl.meetings[9]
        for hour in (1, 2):
            await run(store, wsl, NOW + hour * HOUR)
        assert wsl.asked == [9, 9]

    async def test_a_meeting_that_aged_off_the_list_is_not_asked(self, store) -> None:
        wsl = FakeWSL({9: NOW - 28 * HOUR})
        await run(store, wsl)
        del wsl.meetings[9]
        await run(store, wsl, NOW + HOUR)
        assert wsl.asked == [9]

    async def test_a_flagged_ask_that_failed_is_tried_again_next_hour(self, store) -> None:
        wsl = FakeWSL({9: self.FAR})
        await run(store, wsl)
        wsl.revised[9], wsl.fail = NOW, {9}
        await run(store, wsl, NOW + HOUR)
        wsl.fail = set()
        await run(store, wsl, NOW + 2 * HOUR)
        await run(store, wsl, NOW + 3 * HOUR)
        assert wsl.asked == [9, 9, 9]

    async def test_a_change_its_listing_did_not_show_is_counted(self, store) -> None:
        """What decides whether the listing can one day spare the near-term asks."""
        wsl = FakeWSL({1: NOW + DAY}, {1: "a"})
        await run(store, wsl)
        wsl.items[1] = "b"
        counters = await run(store, wsl, NOW + HOUR)
        assert counters["changed"] == 1 and counters["changed_unflagged"] == 1

    async def test_an_unreadable_last_list_flags_nothing(self, store) -> None:
        wsl = FakeWSL({9: self.FAR})
        await run(store, wsl)

        def broken(wire):
            raise ValueError("neither binding reads it")

        wsl.revised[9] = NOW
        counters = await run(store, wsl, NOW + HOUR, parse_meetings=broken)
        assert counters["flagged"] == 0 and wsl.asked == [9]


async def test_the_hourly_list_overrides_the_nightlys_time(store) -> None:
    seed = store.open_run()
    seed.record(FULL, b"full", url="u", fetched_at=NOW - 12 * HOUR)
    seed.close()
    wsl = FakeWSL({9: NOW + DAY})
    parse = lambda wire: [{"AgendaId": 9, "Date": wire_date(NOW + 40 * DAY)}]  # noqa: E731
    await run(store, wsl, parse_meetings=parse)
    await run(store, wsl, NOW + HOUR, parse_meetings=parse)
    assert wsl.asked == [9, 9]


async def test_the_audits_recordings_are_adopted_not_asked_again(store) -> None:
    """39 of the 41 agendas the audit fetched are closed: their answers are final."""
    seed = store.open_run()
    recorded = datetime(2026, 12, 28, 21, 29, tzinfo=UTC)
    for agenda_id in (34145, 34329):
        seed.record(
            research_resource_id(67, f"items_{agenda_id}"),
            f"<{agenda_id}>".encode(),
            url="https://wsl",
            fetched_at=recorded,
        )
    seed.close()
    now = datetime(2027, 1, 5, 20, 35, tzinfo=UTC)
    wsl = FakeWSL(
        {34145: datetime(2026, 12, 15, 18, tzinfo=UTC), 34329: now + 2 * DAY}, {34329: "new"}
    )
    counters = await run(store, wsl, now)
    assert counters["adopted"] == 2
    assert wsl.asked == [34329]  # still open, so asked too
    assert [e["fetched_at"][:10] for e in entries(store, rid(34145))] == ["2026-12-28"]
    assert len(entries(store, rid(34329))) == 2


async def test_an_answer_the_binding_rejects_is_still_kept(store) -> None:
    """WSL adding a field must not blind the capture: the wire is the record."""
    wsl = FakeWSL({1: NOW + DAY}, {1: "a"}, unparsed=[1])
    counters = await run(store, wsl)
    assert counters["new"] == 1 and counters["errors"] == 0
    assert entries(store, rid(1))[0]["status"] == "ok"


class TestFailures:
    async def test_a_failed_ask_is_recorded_and_asked_again_next_hour(self, store) -> None:
        wsl = FakeWSL({1: NOW + DAY, 2: NOW + 2 * DAY}, fail=[1])
        counters = await run(store, wsl)
        assert counters["errors"] == 1 and wsl.asked == [1, 2]
        assert entries(store, rid(1))[0]["status"] == "err"
        await run(store, wsl, NOW + timedelta(minutes=5))
        assert wsl.asked == [1, 2, 1]

    async def test_three_failures_in_a_row_stop_the_run(self, store) -> None:
        """An outage costs four requests an hour, not one per agenda at 30 s each."""
        meetings = {i: NOW + i * HOUR for i in range(1, 20)}
        wsl = FakeWSL(meetings, fail=meetings)
        counters = await run(store, wsl)
        assert len(wsl.asked) == 3 and counters["stopped"]

    async def test_a_dead_list_leaves_the_nightlys_to_work_from(self, store) -> None:
        seed = store.open_run()
        seed.record(FULL, b"full", url="u", fetched_at=NOW - 12 * HOUR)
        seed.close()
        wsl = FakeWSL({}, list_fails=True)
        counters = await run(
            store,
            wsl,
            parse_meetings=lambda wire: [{"AgendaId": 9, "Date": wire_date(NOW + DAY)}],
        )
        assert wsl.asked == [9] and counters["errors"] == 1
        assert entries(store, LIST)[0]["status"] == "err"

    async def test_an_unreadable_nightly_list_leaves_the_hourly_one_to_work_from(
        self, store
    ) -> None:
        seed = store.open_run()
        seed.record(FULL, b"full", url="u", fetched_at=NOW - 12 * HOUR)
        seed.close()

        def broken(wire):
            raise ValueError("neither binding reads it")

        wsl = FakeWSL({1: NOW + DAY})
        counters = await run(store, wsl, parse_meetings=broken)
        assert wsl.asked == [1] and counters["nightly_list"] == "unreadable"

    async def test_past_the_cap_the_nearest_meetings_win_and_the_rest_are_counted(
        self, store
    ) -> None:
        wsl = FakeWSL({i: NOW + i * HOUR for i in range(1, 6)})
        counters = await run(store, wsl, cap=3)
        assert wsl.asked == [1, 2, 3] and counters["over_cap"] == 2
        assert ASKS_PER_RUN == 300

    async def test_a_dated_meeting_beside_an_undated_one(self, store) -> None:
        wsl = FakeWSL({1: NOW + DAY})
        parse = lambda wire: [{"AgendaId": 5, "Date": datetime(1, 1, 1)}]  # noqa: E731
        seed = store.open_run()
        seed.record(FULL, b"full", url="u", fetched_at=NOW)
        seed.close()
        counters = await run(store, wsl, parse_meetings=parse)
        assert counters["undated"] == 1 and wsl.asked == [1]

    async def test_a_crash_still_leaves_what_was_fetched(self, store) -> None:
        wsl = FakeWSL({1: NOW + DAY, 2: NOW + 2 * DAY})
        answer = wsl.fetch_committee_meeting_items

        async def dies(agenda_id):
            if agenda_id == 2:
                raise Killed
            return await answer(agenda_id)

        wsl.fetch_committee_meeting_items = dies
        with pytest.raises(Killed):
            await run(store, wsl)
        assert rid(1) in store.latest() and LIST in store.latest()


async def test_an_agenda_left_past_the_cap_for_three_hours_alerts(store) -> None:
    wsl = FakeWSL({1: NOW + HOUR * 30, 2: NOW + HOUR * 40})
    await run(store, wsl)
    alerts = [(await run(store, wsl, NOW + h * HOUR, cap=1))["alert"] for h in range(1, 5)]
    assert alerts == [[], [], [rid(2)], []]


class TestAlerts:
    """One email when an outage reaches three hours, then one a day: not one an hour."""

    def test_the_hours_that_alert(self) -> None:
        alerts = [h for h in range(60) if alert_due(h * HOUR)]
        assert alerts == [3, 27, 51]

    def test_jitter_skips_no_alert(self) -> None:
        assert alert_due(3 * HOUR - timedelta(minutes=1))
        assert not alert_due(4 * HOUR + timedelta(minutes=1))

    async def test_a_failure_alerts_from_when_it_began(self, store) -> None:
        wsl = FakeWSL({1: NOW + DAY}, fail=[1])
        alerts = [(await run(store, wsl, NOW + h * HOUR))["alert"] for h in range(6)]
        assert alerts == [[], [], [], [rid(1)], [], []]

    async def test_a_good_answer_resets_the_clock(self, store) -> None:
        wsl = FakeWSL({1: NOW + DAY}, fail=[1])
        for hour in range(2):
            await run(store, wsl, NOW + hour * HOUR)
        wsl.fail = set()
        await run(store, wsl, NOW + 2 * HOUR)
        wsl.fail = {1}
        assert (await run(store, wsl, NOW + 3 * HOUR))["alert"] == []


def test_read_asks_reads_only_recent_manifests(store) -> None:
    old = store.open_run("20270101T000000-aaaaaa")
    old.record(LIST, b"l", url="u", fetched_at=NOW - 40 * DAY, extra={UNCHANGED_KEY: [7]})
    old.close()
    recent = store.open_run("20270210T193500-bbbbbb")
    recent.record(LIST, b"l", url="u", fetched_at=NOW - HOUR, extra={UNCHANGED_KEY: [8]})
    recent.record(rid(9), b"x", url="u", fetched_at=NOW - HOUR)
    recent.close()
    asks = read_asks(store, NOW - 10 * DAY)
    assert asks == Asks(
        answered={LIST: NOW - HOUR, rid(8): NOW - HOUR, rid(9): NOW - HOUR}, failing={}
    )


def _context(args) -> JobContext:
    return JobContext(
        name=agenda_capture.JOB_SLUG,
        args=args,
        session=None,
        session_factory=None,
        dry_run=False,
    )


class TestWaiting:
    """It never runs beside another WSL job; it waits, because a skipped hour is lost."""

    async def test_it_waits_for_the_nightly_and_the_lock(self, store) -> None:
        reasons = iter(["the nightly is running", None, None])
        slept: list[float] = []

        async def sleep(seconds):
            slept.append(seconds)

        assert await wait_until_clear(lambda: next(reasons), limit=600, sleep=sleep) is None
        assert len(slept) == 1

    async def test_it_gives_up_and_says_why(self) -> None:
        async def sleep(seconds):
            pass

        reason = await wait_until_clear(lambda: "busy", limit=90, sleep=sleep, every=30)
        assert reason == "busy"

    def test_the_nightly_is_waited_for_and_the_lock_only_then(self, store, monkeypatch) -> None:
        margins = []

        def conflict(now, *, margin):
            margins.append(margin)
            return "the nightly is activating"

        monkeypatch.setattr(agendas, "pipeline_conflict", conflict)
        lock = store.source_dir / LOCK_NAME
        assert wsl_busy(lock, HOUR) == "the nightly is activating" and margins == [HOUR]
        assert wsl_busy(lock, None) is None

    @pytest.mark.parametrize(("hours", "outcome"), [(1, "ok"), (3, "degraded"), (4, "ok")])
    async def test_a_guard_that_never_clears_is_mailed_like_an_outage(
        self, store, monkeypatch, hours, outcome
    ) -> None:
        monkeypatch.setattr(agenda_capture, "wsl_busy", lambda *_: "cannot read the schedule")
        now = datetime.now(UTC)
        list_id = upcoming_meetings_resource_id(
            filing_biennium_on(now.astimezone(agenda_capture.SITE_TZ).date())
        )
        seed = store.open_run()
        seed.record(list_id, b"l", url="u", fetched_at=now - hours * HOUR)
        seed.close()
        args = SimpleNamespace(root=str(store.root), wait_minutes=0.0, no_nightly_guard=False)
        result = await agenda_capture._capture_job(_context(args))
        assert result.outcome == outcome
        assert result.counters["paused"] == "cannot read the schedule"

    async def test_a_held_lock_pauses_the_job_without_a_request(self, store, monkeypatch) -> None:
        seed = store.open_run()
        seed.record(FULL, b"full", url="u")
        seed.close()
        wsl = FakeWSL({1: NOW + DAY})
        monkeypatch.setattr(agenda_capture, "meetings_client", lambda: wsl)
        args = SimpleNamespace(root=str(store.root), wait_minutes=0.0, no_nightly_guard=True)
        with exclusive_lock(store.source_dir / LOCK_NAME):
            result = await agenda_capture._capture_job(_context(args))
        assert "lock" in result.counters["paused"] and not wsl.asked and not wsl.windows


async def test_the_manifest_is_small(store) -> None:
    """A session is about 150,000 asks: an entry each would double the store's manifests."""
    wsl = FakeWSL({i: NOW + i * HOUR for i in range(1, 101)})
    await run(store, wsl)
    await run(store, wsl, NOW + HOUR)
    [last] = [p for p in store.manifest_paths()][-1:]
    assert len(json.loads(last.read_text())["entries"]) == 1
