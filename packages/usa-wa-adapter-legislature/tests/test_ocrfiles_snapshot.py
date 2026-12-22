"""What the raw store says about one code (#761, spec § Snapshots): pure over the manifests."""

from __future__ import annotations

from datetime import UTC, date, datetime

from ocrfiles_fakes import ocr_wire

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import STATUTE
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
    Attempt,
    CodeState,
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
