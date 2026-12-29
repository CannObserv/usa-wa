"""What the text harvest asks for (#748, spec § The harvest, step 2): the list compared with
what the store holds. Pure: no store, no network."""

from datetime import UTC, datetime, timedelta

import pytest
from bill_text_fakes import document, served_at

from usa_wa_adapter_legislature.bill_text.plan import (
    ASK_CHANGED,
    ASK_LAGGING,
    ASK_NEW,
    ATTEMPT_ABSENT,
    ATTEMPT_CUT_SHORT,
    ATTEMPT_ERR,
    ATTEMPT_NOT_MODIFIED,
    ATTEMPT_OK,
    Attempt,
    ListedDocument,
    ask_for,
    http_date,
    is_failing,
    is_settled_absent,
    plan,
    reached,
)

NOW = datetime(2027, 1, 20, 8, 45, tzinfo=UTC)
A = datetime(2026, 12, 8, 11, 39, 13, 580000)
B = datetime(2027, 1, 12, 16, 6, 28, 223000)


def _doc(modified=B, **over) -> ListedDocument:
    return ListedDocument.from_row(document(modified=modified, **over), list_fetched_at="t")


def _attempt(
    kind, listed, served=None, *, at=NOW - timedelta(days=1), url=None, vouched=True
) -> Attempt:
    return Attempt(
        fetched_at=at,
        kind=kind,
        listed=listed,
        served=http_date(served) if served else None,
        sha256="s" if kind == ATTEMPT_OK else None,
        url=url or _doc().url,
        vouched=vouched,
    )


def test_a_document_never_captured_is_asked_for_whole() -> None:
    ask = ask_for(_doc(), [], NOW)
    assert (ask.kind, ask.if_modified_since) == (ASK_NEW, None)


def test_a_failed_document_is_asked_on_three_more_runs_then_weekly() -> None:
    failed = _attempt(ATTEMPT_ERR, B)
    assert ask_for(_doc(), [failed] * 3, NOW).kind == ASK_NEW
    assert is_failing(_doc(), [failed])
    assert ask_for(_doc(), [failed] * 4, NOW) is None
    assert ask_for(_doc(), [failed] * 4, NOW + timedelta(days=6)).kind == ASK_NEW


def test_a_failure_counts_only_on_a_day_the_server_answered_something() -> None:
    failed = _attempt(ATTEMPT_ERR, B)
    day = failed.fetched_at.date()
    assert ask_for(_doc(), [failed] * 4, NOW, up_days={day}) is None
    assert ask_for(_doc(), [failed] * 4, NOW, up_days=set()).kind == ASK_NEW


def test_a_fetch_cut_short_by_the_cap_is_no_failure() -> None:
    cut = _attempt(ATTEMPT_CUT_SHORT, B)
    assert ask_for(_doc(), [cut] * 9, NOW).kind == ASK_NEW
    assert not is_failing(_doc(), [cut])
    assert is_failing(_doc(), [_attempt(ATTEMPT_ERR, B), cut])


def test_404s_no_held_file_vouched_for_settle_on_a_seventh_day() -> None:
    days = [
        _attempt(ATTEMPT_ABSENT, B, at=NOW - timedelta(days=n), vouched=False) for n in range(7)
    ]
    assert not is_settled_absent(_doc(), days[:6])
    assert not is_settled_absent(_doc(), days[:1] * 9), "nine on one day are one"
    assert is_settled_absent(_doc(), days)


def test_a_new_list_date_or_an_answer_ends_a_run_of_failures() -> None:
    assert ask_for(_doc(), [_attempt(ATTEMPT_ERR, A)] * 9, NOW).kind == ASK_NEW
    answered = [*[_attempt(ATTEMPT_ERR, B)] * 9, _attempt(ATTEMPT_OK, B, served_at(B))]
    assert not is_failing(_doc(), answered)


def test_a_captured_document_whose_list_date_stands_needs_nothing() -> None:
    assert ask_for(_doc(), [_attempt(ATTEMPT_OK, B, served_at(B))], NOW) is None


def test_a_text_whose_file_is_gone_is_asked_for_whole() -> None:
    """The repair for a damaged file: move it out of the store, and the next run fetches it."""
    held = _attempt(ATTEMPT_OK, B, served_at(B))
    ask = ask_for(_doc(), [held], NOW, missing={"s"})
    assert (ask.kind, ask.if_modified_since) == (ASK_NEW, None)
    assert ask_for(_doc(), [held], NOW, missing={"another"}) is None
    failed = _attempt(ATTEMPT_ERR, B)
    assert ask_for(_doc(), [held, *[failed] * 4], NOW, missing={"s"}) is None, "weekly, as ever"


def test_a_document_listed_with_no_date_is_captured_once() -> None:
    doc = _doc(modified=None)
    assert ask_for(doc, [], NOW).kind == ASK_NEW
    assert ask_for(doc, [_attempt(ATTEMPT_OK, None, served_at(A))], NOW) is None


def test_a_moved_list_date_asks_by_the_held_copys_date() -> None:
    held = _attempt(ATTEMPT_OK, A, served_at(A))
    ask = ask_for(_doc(), [held], NOW)
    assert (ask.kind, ask.if_modified_since) == (ASK_CHANGED, held.served)


def test_a_file_listed_as_older_than_its_copy_is_asked_for_whole() -> None:
    """Put back: by the copy's newer date the server would call it unchanged (#762)."""
    held = _attempt(ATTEMPT_OK, B, served_at(B))
    assert ask_for(_doc(modified=A), [held], NOW).if_modified_since is None
    same_minute = B.replace(second=1)
    assert ask_for(_doc(modified=same_minute), [held], NOW).if_modified_since == held.served


def test_a_file_that_gained_a_title_is_asked_for_whole() -> None:
    """Its old file's date says nothing about a new file (audit, finding 2)."""
    held = _attempt(ATTEMPT_OK, A, served_at(A), url="https://lawfilesext.leg.wa.gov/old.htm")
    ask = ask_for(_doc(), [held], NOW)
    assert (ask.kind, ask.if_modified_since) == (ASK_CHANGED, None)


def test_a_304_on_a_copy_already_as_new_as_the_list_settles_the_date() -> None:
    """The file was rewritten after the older list was read, so the held copy is the new one."""
    tries = [
        _attempt(ATTEMPT_OK, A, served_at(B), at=NOW - timedelta(days=2)),
        _attempt(ATTEMPT_NOT_MODIFIED, B, served_at(B)),
    ]
    assert ask_for(_doc(), tries, NOW) is None


@pytest.mark.parametrize("kind", [ATTEMPT_OK, ATTEMPT_NOT_MODIFIED])
def test_a_server_behind_its_list_is_asked_on_three_more_runs_then_weekly(kind) -> None:
    held = _attempt(ATTEMPT_OK, A, served_at(A), at=NOW - timedelta(days=30))
    tries = [held]
    for night in range(4):
        ask = ask_for(_doc(), tries, NOW + timedelta(days=night))
        assert ask is not None, f"night {night}"
        assert ask.kind == (ASK_CHANGED if night == 0 else ASK_LAGGING)
        assert ask.if_modified_since == held.served
        tries.append(_attempt(kind, B, served_at(A), at=NOW + timedelta(days=night)))
    last = NOW + timedelta(days=3)
    assert ask_for(_doc(), tries, last + timedelta(days=1)) is None
    assert ask_for(_doc(), tries, last + timedelta(days=6)) is None
    # A timer's jitter must not push the weekly look to the eighth day.
    assert ask_for(_doc(), tries, last + timedelta(days=7, minutes=-10)).kind == ASK_LAGGING


def test_a_lagging_server_that_catches_up_is_done() -> None:
    tries = [
        _attempt(ATTEMPT_OK, A, served_at(A), at=NOW - timedelta(days=3)),
        _attempt(ATTEMPT_NOT_MODIFIED, B, served_at(A), at=NOW - timedelta(days=2)),
        _attempt(ATTEMPT_OK, B, served_at(B)),
    ]
    assert ask_for(_doc(), tries, NOW) is None


def test_a_failure_isnt_one_of_the_lagging_tries() -> None:
    tries = [
        _attempt(ATTEMPT_OK, A, served_at(A)),
        *[_attempt(ATTEMPT_ERR, B)] * 3,
    ]
    assert ask_for(_doc(), tries, NOW).kind == ASK_CHANGED


def test_a_second_404_settles_a_document_until_its_list_date_moves() -> None:
    once = [_attempt(ATTEMPT_ABSENT, B)]
    assert ask_for(_doc(), once, NOW).kind == ASK_NEW
    assert not is_settled_absent(_doc(), once)
    twice = once * 2
    assert ask_for(_doc(), twice, NOW) is None
    assert is_settled_absent(_doc(), twice)
    moved = _doc(modified=B + timedelta(days=1))
    assert ask_for(moved, twice, NOW).kind == ASK_NEW


def test_a_text_whose_file_is_gone_from_the_server_too_settles() -> None:
    held, absent = _attempt(ATTEMPT_OK, B, served_at(B)), _attempt(ATTEMPT_ABSENT, B)
    assert ask_for(_doc(), [held, absent], NOW, missing={"s"}).kind == ASK_NEW
    assert ask_for(_doc(), [held, absent, absent], NOW, missing={"s"}) is None
    assert is_settled_absent(_doc(), [held, absent, absent])
    # 404s from before the server had it say nothing about now.
    assert ask_for(_doc(), [absent, absent, held], NOW, missing={"s"}).kind == ASK_NEW


def test_a_held_document_that_leaves_the_server_settles_too() -> None:
    held = _attempt(ATTEMPT_OK, A, served_at(A))
    assert ask_for(_doc(), [held, _attempt(ATTEMPT_ABSENT, B)], NOW).kind == ASK_CHANGED
    assert ask_for(_doc(), [held, *[_attempt(ATTEMPT_ABSENT, B)] * 2], NOW) is None


def test_the_least_urgent_come_last() -> None:
    """Never captured first, then changed, then a lagging server's; newest list date first."""
    new_old, new_new = _doc(modified=A, name="1"), _doc(modified=B, name="2")
    changed, lagging, undated = _doc(name="3"), _doc(name="4"), _doc(modified=None, name="5")
    held = _attempt(ATTEMPT_OK, A, served_at(A))
    attempts = {
        changed.resource_id: [held],
        lagging.resource_id: [held, _attempt(ATTEMPT_NOT_MODIFIED, B, served_at(A))],
    }
    asks = plan([lagging, changed, undated, new_old, new_new], attempts, NOW)
    assert [a.document.name for a in asks] == ["2", "1", "5", "3", "4"]


def test_a_document_listed_with_no_url_is_not_asked() -> None:
    assert ask_for(_doc(HtmUrl=None), [], NOW) is None


class TestReached:
    def test_to_the_minute(self) -> None:
        """WSL keeps the fraction a second the server's header drops."""
        assert reached(B, http_date(served_at(B)))
        assert not reached(B, http_date(served_at(B) - timedelta(minutes=1)))
        assert reached(B, http_date(served_at(B) + timedelta(days=900)))

    def test_summer_time(self) -> None:
        listed = datetime(2025, 5, 6, 14, 35, 34, 137000)
        assert reached(listed, "Tue, 06 May 2025 21:35:34 GMT")
        assert not reached(listed, "Tue, 06 May 2025 20:35:34 GMT")

    def test_the_repeated_autumn_hour_reads_as_the_earlier(self) -> None:
        """01:30 happens twice; reading it late would call a caught-up server lagging."""
        assert reached(datetime(2026, 11, 1, 1, 30), "Sun, 01 Nov 2026 08:30:00 GMT")

    def test_no_list_date_is_nothing_to_reach(self) -> None:
        assert reached(None, http_date(served_at(A)))

    def test_no_or_unreadable_served_date_has_reached_nothing(self) -> None:
        assert not reached(B, None)
        assert not reached(B, "yesterday")
