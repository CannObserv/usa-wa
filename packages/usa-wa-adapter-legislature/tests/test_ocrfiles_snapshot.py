"""What the raw store says about one code (#761, spec § Snapshots): pure over the manifests."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
import respx
from ocrfiles_fakes import HOST, NEW, FakeCode, FakeOcrServer, ocr_wire, small_rcw, small_wac

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, STATUTE
from usa_wa_adapter_legislature.ocrfiles.raw_harvest import (
    MODE_BACKFILL,
    MODE_REFRESH,
    harvest_ocrfiles_raw,
)
from usa_wa_adapter_legislature.ocrfiles.snapshot import (
    ABSENT_KEY,
    ATTEMPT_ABSENT,
    ATTEMPT_ERR,
    ATTEMPT_NOT_MODIFIED,
    ATTEMPT_OK,
    ATTEMPT_UNREADABLE,
    LISTED_MODIFIED_KEY,
    MODE_KEY,
    NOT_MODIFIED_KEY,
    UNREADABLE_KEY,
    VERDICT_ABSENT,
    VERDICT_CURRENT,
    VERDICT_FELL_BACK,
    VERDICT_LEFTOVER,
    VERDICT_NEVER_PARSED,
    VERDICT_OUTSTANDING,
    Assessment,
    Attempt,
    CodeState,
    names_chapter,
)

URL = "https://lawfilesext.leg.wa.gov/Law/LawPublishInfo/RcwPublishInfo.xml"
DIGEST = "rcw-digest:15.140"
DIGEST_URL = "https://lawfilesext.leg.wa.gov/Law/RCW/x/x.htm"


def _at(day: int, hour: int = 8) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=UTC)


def _publish(currency: str) -> bytes:
    return f"<SearchBase><CurrencyDate>{currency}</CurrencyDate></SearchBase>".encode()


def _store(tmp_path) -> RawStore:
    return RawStore(tmp_path, STATUTE.slug)


class TestAttempts:
    def test_ok_304_and_err_entries_are_attempts_and_a_ttl_skip_is_not(self, tmp_path) -> None:
        store = _store(tmp_path)
        run = store.open_run()
        run.record(
            DIGEST,
            b"<html>v1</html>",
            url=DIGEST_URL,
            fetched_at=_at(1),
            extra={"etag": '"e1"', "last_modified": "Mon", LISTED_MODIFIED_KEY: "2024-07-12T08:24"},
        )
        run.record(
            DIGEST,
            None,
            url=DIGEST_URL,
            status="skipped",
            fetched_at=_at(2),
            extra={NOT_MODIFIED_KEY: True, LISTED_MODIFIED_KEY: "2024-07-12T08:24"},
        )
        run.record(DIGEST, None, url=DIGEST_URL, status="err", fetched_at=_at(3))
        run.record(DIGEST, None, url=DIGEST_URL, status="skipped", fetched_at=_at(4))
        run.close()
        history = CodeState.load(store, STATUTE).history(DIGEST)
        assert [a.status for a in history.attempts] == [
            ATTEMPT_OK,
            ATTEMPT_NOT_MODIFIED,
            ATTEMPT_ERR,
        ]
        assert history.newest_ok.etag == '"e1"'
        assert history.newest_ok.last_modified == "Mon"
        assert history.newest_confirmation.status == ATTEMPT_NOT_MODIFIED
        assert history.confirmed_since("2026-12-02T08:00:00.000000Z")
        assert not history.confirmed_since("2026-12-02T09:00:00.000000Z")

    def test_a_404_is_absent_and_counted_since_a_time(self, tmp_path) -> None:
        """A digest the listing names but the server 404s (review finding 2) is ``absent``: no
        confirmation of a held wire. The harvest settles it on a second one (round 2)."""
        store = _store(tmp_path)
        run = store.open_run()
        run.record(DIGEST, b"<html>v1</html>", url=DIGEST_URL, fetched_at=_at(1))
        for day in (3, 5):
            run.record(
                DIGEST,
                None,
                url=DIGEST_URL,
                status="err",
                fetched_at=_at(day),
                extra={"error": "HTTPStatusError: 404", ABSENT_KEY: True},
            )
        run.record(DIGEST, None, url=DIGEST_URL, status="err", fetched_at=_at(6))  # a 500
        run.close()
        history = CodeState.load(store, STATUTE).history(DIGEST)
        assert [a.status for a in history.attempts] == [
            ATTEMPT_OK,
            ATTEMPT_ABSENT,
            ATTEMPT_ABSENT,
            ATTEMPT_ERR,
        ]
        assert history.newest_confirmation.status == ATTEMPT_OK
        assert not history.confirmed_since("2026-12-02T08:00:00.000000Z")
        assert history.absences_since("2026-12-02T08:00:00.000000Z") == 2
        assert history.absences_since("2026-12-04T08:00:00.000000Z") == 1
        assert history.absences_since("2026-12-07T08:00:00.000000Z") == 0

    def test_a_200_that_was_no_digest_is_unreadable(self, tmp_path) -> None:
        """It confirms no held wire, and the server answered: it ends a run of 404s (review
        round 8), and it counts as answered since a time (the spec's never-parsed rule)."""
        store = _store(tmp_path)
        run = store.open_run()
        absent = {"error": "HTTPStatusError: 404", ABSENT_KEY: True}
        for day, extra in ((2, absent), (3, {UNREADABLE_KEY: True}), (4, absent)):
            run.record(
                DIGEST,
                b"<html>Reserved.</html>" if UNREADABLE_KEY in extra else None,
                url=DIGEST_URL,
                status="err",
                fetched_at=_at(day),
                extra=extra,
            )
        run.close()
        history = CodeState.load(store, STATUTE).history(DIGEST)
        assert [a.status for a in history.attempts] == [
            ATTEMPT_ABSENT,
            ATTEMPT_UNREADABLE,
            ATTEMPT_ABSENT,
        ]
        assert history.newest_ok is None
        assert history.newest_confirmation is None
        assert history.absences_since("2026-12-01T08:00:00.000000Z") == 1
        assert history.unreadables_since("2026-12-03T00:00:00.000000Z") == 1
        assert history.unreadables_since("2026-12-03T09:00:00.000000Z") == 0
        assert history.unreadable_days_since("") == 1

    def test_a_later_answer_ends_an_absence(self, tmp_path) -> None:
        store = _store(tmp_path)
        run = store.open_run()
        run.record(
            DIGEST, None, url=DIGEST_URL, status="err", fetched_at=_at(1), extra={ABSENT_KEY: True}
        )
        run.record(DIGEST, b"<html>v1</html>", url=DIGEST_URL, fetched_at=_at(2))
        run.close()
        history = CodeState.load(store, STATUTE).history(DIGEST)
        assert history.absences_since("2026-11-30T08:00:00.000000Z") == 0

    def test_requests_on_a_day_count_every_answer(self, tmp_path) -> None:
        """The daily cap's ledger (review round 2): 200s, 304s, failures and 404s alike."""
        store = _store(tmp_path)
        run = store.open_run()
        run.record(DIGEST, b"v1", url=DIGEST_URL, fetched_at=_at(1))
        run.record(DIGEST, None, url=DIGEST_URL, status="err", fetched_at=_at(2, 1))
        run.record(
            DIGEST,
            None,
            url=DIGEST_URL,
            status="skipped",
            fetched_at=_at(2, 9),
            extra={NOT_MODIFIED_KEY: True},
        )
        run.record("rcw-root", b"r", url=URL, fetched_at=_at(2, 23))
        run.record(DIGEST, None, url=DIGEST_URL, status="skipped", fetched_at=_at(2, 10))  # TTL
        run.close()
        state = CodeState.load(store, STATUTE)
        assert state.requests_on("2026-12-02") == 3
        assert state.requests_on("2026-12-01") == 1

    def test_the_newest_attempt_a_mode_made(self, tmp_path) -> None:
        """Which mode asked is on each entry: the refresh reads whether the backfill runs."""
        store = _store(tmp_path)
        run = store.open_run()
        run.record(DIGEST, b"v1", url=DIGEST_URL, fetched_at=_at(1), extra={MODE_KEY: "backfill"})
        run.record(DIGEST, b"v2", url=DIGEST_URL, fetched_at=_at(3), extra={MODE_KEY: "refresh"})
        run.record("rcw-root", b"r", url=URL, fetched_at=_at(2), extra={MODE_KEY: "backfill"})
        run.close()
        state = CodeState.load(store, STATUTE)
        assert state.newest_by("backfill").startswith("2026-12-02")
        assert state.newest_by("refresh").startswith("2026-12-03")
        assert state.newest_by("other") is None

    def test_the_text_harvests_listings_are_counted_apart(self, tmp_path) -> None:
        """#762 records its chapter listings here, under a day's cap of its own: they must not
        spend the index harvest's."""
        store = _store(tmp_path)
        run = store.open_run()
        run.record(DIGEST, b"v1", url=DIGEST_URL, fetched_at=_at(1))
        run.record(
            "rcw-chapter:15.140", b"l", url=DIGEST_URL, fetched_at=_at(1), extra={"requests": 3}
        )
        run.close()
        state = CodeState.load(store, STATUTE)
        assert state.requests_on("2026-12-01") == 1
        assert state.chapter_listing_requests_on("2026-12-01") == 3

    def test_attempts_order_by_time_across_runs(self, tmp_path) -> None:
        store = _store(tmp_path)
        for day in (3, 1):  # a later run recording an earlier fetch
            run = store.open_run(run_id=f"run-{day}")
            run.record(DIGEST, f"v{day}".encode(), url=DIGEST_URL, fetched_at=_at(day))
            run.close()
        history = CodeState.load(store, STATUTE).history(DIGEST)
        assert [a.fetched_at[:10] for a in history.attempts] == ["2026-12-01", "2026-12-03"]
        assert history.newest_ok.fetched_at.startswith("2026-12-03")

    def test_an_unrecorded_resource_has_an_empty_history(self, tmp_path) -> None:
        history = CodeState.load(_store(tmp_path), STATUTE).history(DIGEST)
        assert history.attempts == []
        assert history.newest_ok is None
        assert not history.confirmed_since("2000-01-01T00:00:00.000000Z")

    def test_an_attempt_added_in_memory_is_seen_at_once(self, tmp_path) -> None:
        state = CodeState.load(_store(tmp_path), STATUTE)
        state.add(Attempt(DIGEST, "2026-12-05T08:00:00.000000Z", ATTEMPT_OK, "ab", DIGEST_URL))
        assert state.history(DIGEST).newest_ok.sha256 == "ab"

    def test_resources_of_the_other_code_are_not_read(self, tmp_path) -> None:
        store = _store(tmp_path)
        run = store.open_run()
        run.record("research:754:x", b"x", url=URL, fetched_at=_at(1))
        run.close()
        assert CodeState.load(store, STATUTE).resource_ids() == set()


class TestAnchor:
    def _probe(self, store: RawStore, day: int, body: bytes | None) -> None:
        run = store.open_run(run_id=f"probe-{day:02d}")
        if body is None:
            run.record(
                "rcw-publish",
                None,
                url=URL,
                status="skipped",
                fetched_at=_at(day),
                extra={NOT_MODIFIED_KEY: True},
            )
        else:
            run.record("rcw-publish", body, url=URL, fetched_at=_at(day))
        run.close()

    def test_no_publish_info_no_anchor(self, tmp_path) -> None:
        assert CodeState.load(_store(tmp_path), STATUTE).anchor() is None

    def test_the_anchor_is_the_first_fetch_of_the_current_bytes(self, tmp_path) -> None:
        store = _store(tmp_path)
        self._probe(store, 1, ocr_wire("rcw_publish_info"))
        self._probe(store, 2, None)  # a 304
        self._probe(store, 3, ocr_wire("rcw_publish_info"))  # the same bytes again: a 200
        anchor = CodeState.load(store, STATUTE).anchor()
        assert anchor.at.startswith("2026-12-01")
        assert anchor.info.currency_date == date(2026, 12, 9)

    def test_new_bytes_move_it_and_returning_bytes_move_it_again(self, tmp_path) -> None:
        store = _store(tmp_path)
        self._probe(store, 1, _publish("December 9, 2026"))
        self._probe(store, 5, _publish("December 20, 2026"))
        assert CodeState.load(store, STATUTE).anchor().at.startswith("2026-12-05")
        self._probe(store, 7, _publish("December 9, 2026"))
        anchor = CodeState.load(store, STATUTE).anchor()
        assert anchor.at.startswith("2026-12-07")
        assert anchor.info.currency_date == date(2026, 12, 9)

    def test_new_bytes_saying_the_same_publication_move_nothing(self, tmp_path) -> None:
        """Review round 5: the anchor follows what the wire says, so line endings or a node
        serving its own copy never send a code into a sweep."""
        store = _store(tmp_path)
        self._probe(store, 1, _publish("December 9, 2026"))
        self._probe(store, 3, _publish("December 9, 2026").replace(b"<", b"\r\n<"))
        anchor = CodeState.load(store, STATUTE).anchor()
        assert anchor.at.startswith("2026-12-01")
        assert len(CodeState.load(store, STATUTE).anchors()) == 1

    def test_an_unreadable_wire_never_anchors(self, tmp_path) -> None:
        store = _store(tmp_path)
        self._probe(store, 1, _publish("December 9, 2026"))
        self._probe(store, 2, b"<html>maintenance</html>")
        anchor = CodeState.load(store, STATUTE).anchor()
        assert anchor.at.startswith("2026-12-01")

    def test_the_anchors_are_every_publication_oldest_first(self, tmp_path) -> None:
        store = _store(tmp_path)
        self._probe(store, 1, _publish("December 9, 2026"))
        self._probe(store, 2, _publish("December 9, 2026"))
        self._probe(store, 5, _publish("December 20, 2026"))
        anchors = CodeState.load(store, STATUTE).anchors()
        assert [a.info.currency_date for a in anchors] == [date(2026, 12, 9), date(2026, 12, 20)]


# -- the assessment: what the harvest's tally and staging both read (PR B) -------------------


@pytest.fixture
def server() -> Iterator[FakeOcrServer]:
    fake = FakeOcrServer()
    with respx.mock(assert_all_called=False) as router:
        router.route(host=HOST).mock(side_effect=fake.handler)
        yield fake


def _day(days: int) -> datetime:
    return datetime.now(UTC) + timedelta(days=days)


async def _backfill(root, cap: int = 1000, **kwargs):
    return await harvest_ocrfiles_raw(root, mode=MODE_BACKFILL, max_requests=cap, **kwargs)


async def _refresh(root, cap: int = 1000, **kwargs):
    kwargs.setdefault("now", lambda: _day(12))
    return await harvest_ocrfiles_raw(root, mode=MODE_REFRESH, max_requests=cap, **kwargs)


def _state(root) -> CodeState:
    return CodeState.load(RawStore(root, STATUTE.slug), STATUTE)


def _chapter_url(server: FakeOcrServer, chapter: str) -> str:
    quoted = chapter.replace(".", "%20.%20")
    return next(u for u in server.files if f"{quoted}%20%20CHAPTER.htm" in u)


def _verdicts(assessment: Assessment) -> dict[str, str]:
    return {m.resource_id: m.verdict for m in assessment.members}


CHAPTERS = ["rcw-digest:15.14", "rcw-digest:15.140", "rcw-digest:9A.04"]


class TestAssess:
    async def test_a_finished_backfill_is_complete_and_every_member_current(
        self, tmp_path, server
    ) -> None:
        small_rcw().publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.complete
        assert assessment.outstanding == 0
        assert [t for t, _ in assessment.titles] == ["15", "9A"]
        assert [m.resource_id for m in assessment.members] == [
            "rcw-digest:15.14",
            "rcw-digest:15.140",
            "rcw-title-digest:15",
            "rcw-digest:9A.04",
            "rcw-title-digest:9A",
        ]
        assert set(_verdicts(assessment).values()) == {VERDICT_CURRENT}
        member = assessment.member("rcw-digest:15.140")
        assert member.title == "15"
        assert member.chapter == "15.140"
        assert member.wire == state.history("rcw-digest:15.140").newest_ok
        assert member.wire_anchor == assessment.anchor
        assert assessment.member("rcw-title-digest:15").chapter is None
        assert assessment.chapters == 3
        assert assessment.unparsed == []
        assert assessment.absent_held == []

    async def test_a_partial_backfill_counts_what_is_outstanding(self, tmp_path, server) -> None:
        small_rcw().publish(server)
        small_wac().publish(server)
        # The probe, root, 2 listings, 2 titles, 1
        summary = await _backfill(tmp_path, cap=7, codes=(STATUTE,))
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert not assessment.complete
        assert assessment.outstanding == summary.codes["rcw"]["outstanding"] == 2
        assert _verdicts(assessment)["rcw-digest:9A.04"] == VERDICT_OUTSTANDING
        assert assessment.member("rcw-digest:9A.04").wire is None

    async def test_no_root_listing_is_no_count(self, tmp_path, server) -> None:
        small_rcw().publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path, cap=2)  # the probes alone
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.outstanding is None
        assert not assessment.complete
        assert assessment.members == []

    async def test_a_chapter_that_fell_back_keeps_its_older_wire(self, tmp_path, server) -> None:
        """The owner's stamping (a): the wire comes from the publication that last confirmed
        it, which the row says beside the snapshot's."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        old = _state(tmp_path).anchor()
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        server.files[_chapter_url(server, "15.140")].body = b"<html>Service Unavailable</html>"
        for day in (0, 1):
            await _refresh(tmp_path, recorded_at=lambda d=day: _day(d))
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.complete
        member = assessment.member("rcw-digest:15.140")
        assert member.verdict == VERDICT_FELL_BACK
        assert member.unparsed
        assert member.wire == state.history("rcw-digest:15.140").newest_ok
        assert member.wire_anchor == old
        assert member.wire_anchor.info.currency_date == date(2026, 12, 9)
        assert assessment.anchor.info.currency_date == date(2026, 12, 20)
        assert assessment.unparsed == ["rcw-digest:15.140"]

    async def test_a_chapter_that_never_parsed_is_out_and_holds_nothing(
        self, tmp_path, server
    ) -> None:
        small_rcw().publish(server)
        small_wac().publish(server)
        server.files[_chapter_url(server, "15.140")].body = b"<html>Reserved.</html>"
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assert not state.assess(state.anchor()).complete  # one day is one answer
        await _backfill(tmp_path, recorded_at=lambda: _day(1))
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.complete
        member = assessment.member("rcw-digest:15.140")
        assert member.verdict == VERDICT_NEVER_PARSED
        assert member.wire is None
        assert member.wire_anchor is None

    async def test_a_settled_absence_is_absent(self, tmp_path, server) -> None:
        small_rcw().publish(server)
        small_wac().publish(server)
        del server.files[_chapter_url(server, "15.140")]
        await _backfill(tmp_path)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.complete
        assert assessment.member("rcw-digest:15.140").verdict == VERDICT_ABSENT
        assert assessment.member("rcw-digest:15.140").wire is None
        assert assessment.absent_held == ["rcw-digest:15.140"]

    async def _gone_at_the_next_publication(self, tmp_path, server, rcw: FakeCode) -> None:
        """15.140 held at one publication, then answered 404 twice at the next."""
        small_wac().publish(server)
        rcw.publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"

    async def test_a_404_its_title_digest_still_lists_falls_back(self, tmp_path, server) -> None:
        """The title's digest says it is current law, so a file the server lost must not take
        its sections out of the published code (#761 PR D)."""
        rcw = small_rcw()
        await self._gone_at_the_next_publication(tmp_path, server, rcw)
        old = _state(tmp_path).anchor()
        rcw.publish(server)
        del server.files[_chapter_url(server, "15.140")]
        await _refresh(tmp_path)
        state = _state(tmp_path)
        assert not state.assess(state.anchor()).complete  # one 404 could be a burst
        await _refresh(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.complete
        member = assessment.member("rcw-digest:15.140")
        assert member.verdict == VERDICT_FELL_BACK
        assert member.wire == state.history("rcw-digest:15.140").newest_ok
        assert member.wire_anchor == old
        assert not member.unparsed
        assert assessment.absent_held == ["rcw-digest:15.140"]  # the harvest still says so

    @pytest.mark.parametrize(
        "row", [("15.140", "Repealed."), ("Chapter 15.140*", "HEMP"), ("15.140", "Recodified as x")]
    )
    async def test_a_404_named_only_as_gone_or_out_of_shape_is_absent(
        self, tmp_path, server, row
    ) -> None:
        """Named, so no leftover, but not as current law: its old page must not publish."""
        rcw = small_rcw()
        await self._gone_at_the_next_publication(tmp_path, server, rcw)
        rcw.unnamed, rcw.extra_rows = {"15.140"}, {"15": [row]}
        rcw.publish(server)
        del server.files[_chapter_url(server, "15.140")]
        await _refresh(tmp_path)
        await _refresh(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.complete
        member = assessment.member("rcw-digest:15.140")
        assert (member.verdict, member.wire, member.wire_anchor) == (VERDICT_ABSENT, None, None)
        assert assessment.absent_held == ["rcw-digest:15.140"]

    @pytest.mark.parametrize("cut", ["short", "another title's", "404"])
    async def test_a_404_whose_title_digest_cannot_decide_is_absent(
        self, tmp_path, server, cut
    ) -> None:
        rcw = small_rcw()
        await self._gone_at_the_next_publication(tmp_path, server, rcw)
        rcw.publish(server)
        del server.files[_chapter_url(server, "15.140")]
        url = next(u for u in server.files if u.endswith("15%20%20%20TITLE.htm"))
        if cut == "404":
            del server.files[url]
        elif cut == "short":
            server.files[url].body = server.files[url].body.replace(b"</html>", b"")
        else:
            server.files[url].body = server.files[url].body.replace(b"Title 15 RCW", b"Title 7 RCW")
        await _refresh(tmp_path)
        await _refresh(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.complete
        assert assessment.member("rcw-digest:15.140").verdict == VERDICT_ABSENT

    async def test_a_title_digest_that_does_not_read_stays_outstanding(
        self, tmp_path, server
    ) -> None:
        small_rcw().publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("15%20%20%20TITLE.htm"))
        server.files[url].body = b"<html>Reserved.</html>"
        for day in (0, 1):
            await _backfill(tmp_path, recorded_at=lambda d=day: _day(d))
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.member("rcw-title-digest:15").verdict == VERDICT_OUTSTANDING
        assert not assessment.complete


#: The seven RCW chapters listed on 2026-12-22 that no title digest names, by title, each
#: beside two real chapters of its title.
LEFTOVERS = {
    "35": ["35.66"],
    "42": ["42.17A", "42.62"],
    "47": ["47.29"],
    "77": ["77.110"],
    "82": ["82.48A", "82.70"],
}


def _rcw_with_leftovers() -> FakeCode:
    titles = {
        title: {c: [(f"{c}.010", "Old law.")] for c in [f"{title}.04", f"{title}.08", *chapters]}
        for title, chapters in LEFTOVERS.items()
    }
    unnamed = {c for chapters in LEFTOVERS.values() for c in chapters}
    return FakeCode("RCW", "December 9, 2026", titles, unnamed=unnamed)


class TestLeftovers:
    """A chapter its title's digest doesn't name is not in the code (operator, 2026-12-22):
    the listing still shows its directory."""

    async def test_the_seven_held_are_out_of_the_snapshot_and_counted(
        self, tmp_path, server
    ) -> None:
        _rcw_with_leftovers().publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.complete
        assert assessment.leftover == [
            f"rcw-digest:{c}" for chapters in LEFTOVERS.values() for c in chapters
        ]
        assert assessment.chapters == 10
        member = assessment.member("rcw-digest:42.17A")
        assert member.verdict == VERDICT_LEFTOVER
        assert member.wire is member.wire_anchor is None
        assert state.newest_complete() is not None

    async def test_one_already_answered_404_is_neither_absent_nor_outstanding(
        self, tmp_path, server
    ) -> None:
        """35.66's store on 2026-12-22: asked, and answered 404 once, before the rule."""
        rcw = _rcw_with_leftovers()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        run = _store(tmp_path).open_run()
        run.record(
            "rcw-digest:35.66",
            None,
            url=DIGEST_URL,
            status="err",
            fetched_at=datetime.now(UTC),
            extra={ABSENT_KEY: True},
        )
        run.close()
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.member("rcw-digest:35.66").verdict == VERDICT_LEFTOVER
        assert assessment.absent_held == []
        assert assessment.complete

    async def test_an_old_page_already_held_builds_nothing(self, tmp_path, server) -> None:
        """A chapter that leaves its title's digest but keeps its directory and its page."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        rcw.currency, rcw.unnamed = "December 20, 2026", {"15.140"}
        rcw.publish(server)
        await _refresh(tmp_path)
        state = _state(tmp_path)
        assert state.history("rcw-digest:15.140").newest_ok is not None
        member = state.newest_complete().member("rcw-digest:15.140")
        assert member.verdict == VERDICT_LEFTOVER
        assert member.wire is None

    async def test_an_unread_answer_of_a_leftover_is_not_loud(self, tmp_path, server) -> None:
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        server.files[_chapter_url(server, "15.140")].body = b"<html>Gone.</html>"
        await _backfill(tmp_path)
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        run = _store(tmp_path).open_run()
        url = next(u for u in server.files if u.endswith("15%20%20%20TITLE.htm"))
        run.record(
            "rcw-title-digest:15", server.files[url].body, url=url, fetched_at=datetime.now(UTC)
        )
        run.close()
        state = _state(tmp_path)
        assert state.assess(state.anchor()).unparsed == []

    async def test_an_absent_chapter_its_title_digest_names_is_still_absent(
        self, tmp_path, server
    ) -> None:
        small_rcw().publish(server)
        small_wac().publish(server)
        del server.files[_chapter_url(server, "15.140")]
        await _backfill(tmp_path)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.absent_held == ["rcw-digest:15.140"]
        assert assessment.leftover == []

    @pytest.mark.parametrize("body", [b"<html>Reserved.</html>", None])
    async def test_a_title_digest_missing_or_unreadable_decides_nothing(
        self, tmp_path, server, body
    ) -> None:
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("15%20%20%20TITLE.htm"))
        if body is None:
            del server.files[url]
        else:
            server.files[url].body = body
        await _backfill(tmp_path)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.leftover == []
        assert assessment.member("rcw-digest:15.140").verdict == VERDICT_CURRENT

    async def test_an_older_publications_title_digest_decides_nothing(
        self, tmp_path, server
    ) -> None:
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        await _refresh(tmp_path, cap=5)  # 2 probes, root, 2 listings: no title digest yet
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.leftover == []
        assert assessment.member("rcw-digest:15.140").verdict == VERDICT_OUTSTANDING

    async def test_a_digest_naming_none_of_the_listed_chapters_decides_nothing(
        self, tmp_path, server
    ) -> None:
        """A caption alone reads as a digest: it must not empty its title."""
        rcw = small_rcw()
        rcw.unnamed = {"15.14", "15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.leftover == []
        assert assessment.chapters == 3

    async def test_a_digest_cut_short_decides_nothing(self, tmp_path, server) -> None:
        """Every digest held ends in ``</html>`` (2026-12-22): one that doesn't was cut off,
        and must not take the rest of its title out of the law."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("15%20%20%20TITLE.htm"))
        server.files[url].body = server.files[url].body.split(b"<td>15.140</td>")[0]
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assert state.assess(state.anchor()).leftover == []

    async def test_a_small_title_may_be_mostly_leftovers(self, tmp_path, server) -> None:
        rcw = small_rcw()
        rcw.titles["15"]["15.150"] = [("15.150.010", "Old.")]
        rcw.unnamed = {"15.140", "15.150"}
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assert state.assess(state.anchor()).leftover == ["rcw-digest:15.140", "rcw-digest:15.150"]

    async def test_a_chapter_listed_after_its_title_digest_was_written_is_asked(
        self, tmp_path, server
    ) -> None:
        """The server may write a new chapter before its title's digest. Each of the seven
        held is months older than its digest (2026-12-22)."""
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.modified["15.140"] = NEW
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.leftover == []
        assert assessment.member("rcw-digest:15.140").verdict == VERDICT_CURRENT

    @pytest.mark.parametrize(
        "row", [b"<tr><td>Chapter 15.140 HEMP</td></tr>", b"<tr><td>15.140<td>HEMP</tr>"]
    )
    async def test_a_chapter_in_a_row_the_parser_drops_is_named(
        self, tmp_path, server, row
    ) -> None:
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("15%20%20%20TITLE.htm"))
        body = server.files[url].body
        server.files[url].body = body.replace(b"</table>", row + b"</table>")
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assert state.assess(state.anchor()).leftover == []

    async def test_another_titles_digest_decides_nothing(self, tmp_path, server) -> None:
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("15%20%20%20TITLE.htm"))
        body = server.files[url].body
        server.files[url].body = body.replace(b"Title 15 RCW", b"Title RCW")
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assert state.assess(state.anchor()).leftover == []

    @pytest.mark.parametrize(
        ("row", "named"),
        [
            (("15.140", "Repealed."), True),  # named, though it says it left the code
            (("Chapter 15.140*", "HEMP"), True),  # a row that fits no shape, still its number
            (("15 .140", "HEMP"), True),  # the listings' padding
            (("15.14 0", "HEMP"), True),
            (("15.1401 x", "HEMP"), False),
            (("15.140A x", "HEMP"), False),
        ],
    )
    async def test_any_row_that_holds_its_number_names_it(
        self, tmp_path, server, row, named
    ) -> None:
        rcw = small_rcw()
        rcw.unnamed = {"15.140"}
        rcw.extra_rows = {"15": [row]}
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assert state.assess(state.anchor()).leftover == ([] if named else ["rcw-digest:15.140"])


def _wac() -> FakeCode:
    """A title with current chapters and one repealed, and Title 98: every chapter repealed."""
    wac = FakeCode(
        "WAC",
        "December 2, 2026",
        {
            "317": {c: [(f"{c}-010", "Purpose.")] for c in ("317-05", "317-31", "317-50")},
            "98": {c: [(f"{c}-010", "Purpose.")] for c in ("98-08", "98-11")},
        },
        issue="27-01",
        unnamed={"317-50", "98-08", "98-11"},
    )
    wac.formerly = {
        "317": ["Chapter 317-01", "Chapter 317-50"],
        "98": ["Chapter 98-08", "Chapter 98-11 WAC"],
    }
    return wac


def _title_url(server: FakeOcrServer, title: str) -> str:
    return next(u for u in server.files if u.endswith(f"WAC%20%20{title}%20%20%20TITLE.htm"))


class TestFormerlyCodified:
    """A chapter with its own heading among those "formerly codified in this title", and named
    nowhere above them, is not in the code (133 of the WAC's, 2026-12-24)."""

    async def _assess(self, tmp_path, server, wac: FakeCode, edit=None) -> Assessment:
        small_rcw().publish(server)
        wac.publish(server)
        for title, change in (edit or {}).items():
            file = server.files[_title_url(server, title)]
            file.body = change(file.body)
        await _backfill(tmp_path)
        state = CodeState.load(RawStore(tmp_path, CODE.slug), CODE)
        return state.assess(state.anchor())

    async def test_a_repealed_chapter_is_a_leftover(self, tmp_path, server) -> None:
        assessment = await self._assess(tmp_path, server, _wac())
        assert "wac-digest:317-50" in assessment.leftover
        assert assessment.member("wac-digest:317-05").verdict == VERDICT_CURRENT
        assert assessment.complete

    async def test_a_title_with_no_current_chapter_is_decided_by_its_headings(
        self, tmp_path, server
    ) -> None:
        """Titles 98, 170 and 465: the page names none of its chapters in a current list."""
        assessment = await self._assess(tmp_path, server, _wac())
        assert assessment.leftover[-2:] == ["wac-digest:98-08", "wac-digest:98-11"]
        assert assessment.chapters == 2

    async def test_its_heading_decides_though_its_directory_is_newer(
        self, tmp_path, server
    ) -> None:
        """317-50, 465-10 and six more: written within 66 minutes after their title's page."""
        wac = _wac()
        wac.modified = {"317-50": NEW, "98-08": NEW}
        assessment = await self._assess(tmp_path, server, wac)
        assert assessment.leftover == [
            "wac-digest:317-50",
            "wac-digest:98-08",
            "wac-digest:98-11",
        ]

    async def test_the_current_list_wins_over_a_heading(self, tmp_path, server) -> None:
        """162-28, 220-120 and 388-71: a number used again after its first chapter left."""
        wac = _wac()
        wac.formerly["317"].append("Chapter 317-05")
        assessment = await self._assess(tmp_path, server, wac)
        assert assessment.member("wac-digest:317-05").verdict == VERDICT_CURRENT

    @pytest.mark.parametrize(
        "row", [b"<tr><td>317-50<td>SPILLS</tr>", b"<tr><td>317-50*</td><td>SPILLS</td></tr>"]
    )
    async def test_a_row_above_that_did_not_read_wins_too(self, tmp_path, server, row) -> None:
        """Trouble in the current list stays loud."""
        edit = {"317": lambda body: body.replace(b"</table>", row + b"</table>", 1)}
        assessment = await self._assess(tmp_path, server, _wac(), edit)
        assert assessment.member("wac-digest:317-50").verdict == VERDICT_CURRENT

    async def test_a_note_that_also_names_it_does_not_keep_it(self, tmp_path, server) -> None:
        """132M-125, "Later promulgation, see chapter 132M-125 WAC", and four more."""
        note = b"<tr><td>317-01-020</td><td>Later promulgation, see chapter 317-50 WAC.</td></tr>"
        edit = {"317": lambda body: (note + b"</table>").join(body.rsplit(b"</table>", 1))}
        assessment = await self._assess(tmp_path, server, _wac(), edit)
        assert "wac-digest:317-50" in assessment.leftover

    async def test_named_there_without_its_heading_is_asked(self, tmp_path, server) -> None:
        wac = _wac()
        wac.formerly["317"] = ["Chapter 317-01"]
        note = b"<tr><td>317-01-020</td><td>See chapter 317-50 WAC.</td></tr></table>"
        edit = {"317": lambda body: note.join(body.rsplit(b"</table>", 1))}
        assessment = await self._assess(tmp_path, server, wac, edit)
        assert "wac-digest:317-50" not in assessment.leftover

    @pytest.mark.parametrize(
        "change",
        [
            lambda body: body.split(b"</table>")[-2],  # cut short, its headings read
            lambda body: body.replace(b"</html>", b""),
            lambda body: body.split(b"<div>")[0] + b"</body></html>",  # a caption alone
            lambda body: body.replace(b"Title 98 WAC", b"Title 99 WAC"),
        ],
    )
    async def test_a_page_cut_short_or_a_caption_alone_decides_nothing(
        self, tmp_path, server, change
    ) -> None:
        assessment = await self._assess(tmp_path, server, _wac(), {"98": change})
        assert not [rid for rid in assessment.leftover if rid.startswith("wac-digest:98")]

    async def test_a_page_whose_current_list_is_gone_takes_no_current_chapter_out(
        self, tmp_path, server
    ) -> None:
        """Its headings leave 317-31 out, so they aren't the whole title: 317-05, whose number
        was used before, isn't taken for repealed either."""
        wac = _wac()
        wac.formerly["317"].append("Chapter 317-05")

        def without_list(body: bytes) -> bytes:
            start = body.index(b"<table")
            return body[:start] + body[body.index(b"</table>") + len(b"</table>") :]

        assessment = await self._assess(tmp_path, server, wac, {"317": without_list})
        assert not [rid for rid in assessment.leftover if "317" in rid]
        assert assessment.member("wac-digest:317-05").verdict == VERDICT_CURRENT

    async def test_a_title_of_repealed_chapters_alone_says_what_it_holds(
        self, tmp_path, server
    ) -> None:
        """Titles 98, 170 and 465, and 49 whose directories list no chapter at all (2026-12-24):
        else the gate on published chapters takes one gone from them for lost (#761 PR D)."""
        wac = _wac()
        wac.titles["12"] = {}
        wac.formerly["12"] = ["Chapter 12-04"]
        assessment = await self._assess(tmp_path, server, wac)
        assert assessment.decided == {"12", "98", "317"}
        assert assessment.unlisted == {}
        assert not [m for m in assessment.members if m.chapter == "98-08" and m.listed_current]

    @pytest.mark.parametrize(
        ("title", "change"),
        [
            ("98", lambda body: body.replace(b"</html>", b"")),
            ("98", lambda body: body.replace(b"Chapter 98-11 WAC", b"Chapter 11")),
            (  # a row above the part that did not read
                "98",
                lambda body: body.replace(
                    b"<div>DISPO", b"<table><tr><td>98:20</td><td>Fees</td></tr></table><div>DISPO"
                ),
            ),
            ("12", lambda body: body.split(b"<div>")[0] + b"</body></html>"),  # a caption alone
        ],
    )
    async def test_one_that_leaves_a_doubt_says_nothing(
        self, tmp_path, server, title, change
    ) -> None:
        wac = _wac()
        wac.titles["12"] = {}
        wac.formerly["12"] = ["Chapter 12-04"]
        assessment = await self._assess(tmp_path, server, wac, {title: change})
        assert assessment.decided == {"12", "98", "317"} - {title}

    async def test_an_older_publications_page_decides_nothing(self, tmp_path, server) -> None:
        wac = _wac()
        await self._assess(tmp_path, server, wac)
        wac.currency, wac.issue = "December 16, 2026", "27-02"
        wac.publish(server)
        await _refresh(tmp_path, cap=5)  # 2 probes, root, 2 listings: no title digest yet
        state = CodeState.load(RawStore(tmp_path, CODE.slug), CODE)
        assert state.assess(state.anchor()).leftover == []
        assert state.known_leftovers("98") == {"98-08", "98-11"}


class TestUnlisted:
    """A chapter the title's digest lists as current and the title's listing doesn't name:
    nothing else would miss it (#761 PR D)."""

    async def test_none_where_the_two_agree(self, tmp_path, server) -> None:
        small_rcw().publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assert state.assess(state.anchor()).unlisted == {}

    async def test_a_chapter_with_no_directory_is_named_unless_retired(
        self, tmp_path, server
    ) -> None:
        rcw = small_rcw()
        rcw.extra_rows = {"15": [("15.150", "NEW"), ("15.160", "Repealed.")]}
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.unlisted == {"15": ("15.150",)}
        assert assessment.complete  # there is no file to ask for
        assert "rcw-digest:15.150" not in _verdicts(assessment)  # nor any page held

    async def test_one_whose_page_is_held_falls_back_to_it(self, tmp_path, server) -> None:
        """As a 404 would: its title says it is current law, so its sections stay."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        old = _state(tmp_path).anchor()
        rcw.currency = "December 20, 2026"
        del rcw.titles["15"]["15.140"]
        rcw.extra_rows = {"15": [("15.140", "HEMP")]}
        rcw.publish(server)
        await _refresh(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.complete
        assert assessment.unlisted == {"15": ("15.140",)}
        member = assessment.member("rcw-digest:15.140")
        assert (member.verdict, member.wire_anchor) == (VERDICT_FELL_BACK, old)
        assert member.wire == state.history("rcw-digest:15.140").newest_ok
        assert member.listed_current
        assert assessment.absent_held == assessment.unparsed == []

    @pytest.mark.parametrize("how", ["whole", "short", "a row out of shape", "no rows"])
    async def test_only_a_digest_read_in_full_says_what_its_title_holds(
        self, tmp_path, server, how
    ) -> None:
        rcw = small_rcw()
        if how == "a row out of shape":
            rcw.extra_rows = {"15": [("Chapter 15.150*", "NEW")]}
        rcw.publish(server)
        small_wac().publish(server)
        url = next(u for u in server.files if u.endswith("15%20%20%20TITLE.htm"))
        body = server.files[url].body
        if how == "short":
            server.files[url].body = body.replace(b"</html>", b"")
        elif how == "no rows":
            start, end = body.index(b"<table>") + len(b"<table>"), body.index(b"</table>")
            server.files[url].body = body[:start] + body[end:]
        await _backfill(tmp_path)
        state = _state(tmp_path)
        assessment = state.assess(state.anchor())
        assert assessment.decided == ({"15", "9A"} if how == "whole" else {"9A"})


@pytest.mark.parametrize(
    ("chapter", "text", "named"),
    [
        ("42.17A", "42.17 A Campaign disclosure", True),
        ("42.17A", "42.17a Campaign disclosure", True),
        ("314-55", "314\u201155 Licenses", True),  # a non-breaking hyphen
        ("314-55", "314\u201355 Licenses", True),
        ("314-55", "314-551 Licenses", False),
        ("42.17A", "42.17 Administration", False),
        ("55.66", "1855.66", False),
        ("42.17A", "42.17<b>A</b>&nbsp;Campaign disclosure", True),
    ],
)
def test_a_cite_that_did_not_read_still_names_its_chapter(chapter, text, named) -> None:
    assert names_chapter(f"<p>1.10</p><td>{text}".encode(), chapter) is named


class TestNewestComplete:
    async def test_the_previous_snapshot_stands_until_the_next_completes(
        self, tmp_path, server
    ) -> None:
        """Spec § Snapshots: a wire belongs to the newest publish-info wire before it, and
        the conformed models build from the newest complete snapshot."""
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        assert _state(tmp_path).newest_complete().anchor.info.currency_date == date(2026, 12, 9)
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        await _refresh(tmp_path, cap=5)  # 2 probes, root, 2 listings: the sweep unfinished
        state = _state(tmp_path)
        assert not state.assess(state.anchor()).complete
        standing = state.newest_complete()
        assert standing.anchor.info.currency_date == date(2026, 12, 9)
        assert standing.complete
        member = standing.member("rcw-digest:15.140")
        assert member.wire_anchor == standing.anchor
        await _refresh(tmp_path)
        assert _state(tmp_path).newest_complete().anchor.info.currency_date == date(2026, 12, 20)

    async def test_nothing_complete_is_none(self, tmp_path, server) -> None:
        small_rcw().publish(server)
        small_wac().publish(server)
        assert _state(tmp_path).newest_complete() is None
        await _backfill(tmp_path, cap=8)
        assert _state(tmp_path).newest_complete() is None

    async def test_until_keeps_only_what_came_before(self, tmp_path, server) -> None:
        rcw = small_rcw()
        rcw.publish(server)
        small_wac().publish(server)
        await _backfill(tmp_path)
        rcw.currency = "December 20, 2026"
        rcw.publish(server)
        await _refresh(tmp_path)
        state = _state(tmp_path)
        cut = state.anchor().at
        before = state.until(cut)
        assert all(
            a.fetched_at < cut
            for rid in before.resource_ids()
            for a in before.history(rid).attempts
        )
        assert before.anchor().info.currency_date == date(2026, 12, 9)
        assert len(state.history("rcw-root").attempts) == 2
        assert len(before.history("rcw-root").attempts) == 1
        assert state.anchor_at(cut) == state.anchor()
        assert state.anchor_at("2000-01-01T00:00:00.000000Z") is None
