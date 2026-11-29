"""Annotation windows (#501 D6a): a month, a year or an election dates an observed edge."""

from dataclasses import replace
from datetime import date

from clearinghouse_domain_legislative.span_kinds import KIND_PARTY, KIND_SENATE
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_adapter_legislature.roster_pdf.normalize import RosterRecord
from usa_wa_common.legislative_calendar import WA_TERMS
from usa_wa_pipeline.conformed.spans import ROSTER_SOURCE, SOURCE
from usa_wa_pipeline.conformed.windows import EdgeWindow, apply_windows, edge_windows


def _record(annotation: str | None, *, year: int = 1971, district: int = 29) -> RosterRecord:
    return RosterRecord(
        district=district,
        chamber="senate",
        year=year,
        order=2,
        name="A. L. Rasmussen",
        party_token="D",
        annotation=annotation,
        page_number=0,
    )


def _span(member="ras:1971", *, start="1971-72", end="1971-72", frm=None, to=None, **kw):
    first = int(start[:4])
    frm = frm or date(first, 1, 1)
    to = to if to is not None else date(int(end[:4]) + 1, 12, 31)
    return TenureSpan(
        member_id=member,
        kind=kw.pop("kind", KIND_SENATE),
        discriminator=kw.pop("disc", "29"),
        start_biennium=start,
        end_biennium=end,
        valid_from=frm,
        valid_to=to,
        is_active=False,
        **kw,
    )


def _windows(annotation: str, **kw) -> list[EdgeWindow]:
    return edge_windows({_record(annotation, **kw): "ras:1971"})


# --- edge_windows: which clauses date which edge -------------------------------


def test_a_month_appointment_dates_the_start() -> None:
    (window,) = _windows("Appointed Oct. 1971")
    assert (window.edge, window.window, window.election) == (
        "start",
        (date(1971, 10, 1), date(1971, 10, 31)),
        False,
    )


def test_an_election_opens_a_start_whatever_its_precision() -> None:
    """Owner, #360, 2026-10-17: an election date is a sourced EARLIEST start."""
    (window,) = _windows("Elected November 4, 1958 to serve unexpired term", year=1957)
    assert (window.edge, window.window[0], window.election) == ("start", date(1958, 11, 4), True)


def test_a_day_dated_appointment_is_an_events_job() -> None:
    """A day is what an operator event records; a window never stands in for one."""
    assert _windows("Appointed Feb. 11, 1974 to serve 1974 Ex. S.") == []


def test_a_coarse_departure_dates_the_end() -> None:
    (window,) = _windows("Resigned July 1900", year=1899)
    assert (window.edge, window.window) == ("end", (date(1900, 7, 1), date(1900, 7, 31)))


def test_a_day_dated_departure_is_an_events_job() -> None:
    assert _windows("Deceased Aug. 9, 1971") == []


def test_a_swearing_in_outranks_an_appointment() -> None:
    (window,) = _windows("Appointed 1935; Sworn in Feb. 1935")
    assert window.window == (date(1935, 2, 1), date(1935, 2, 28))


def test_the_house_and_unannotated_rows_carry_nothing() -> None:
    house = replace(_record("Appointed Oct. 1971"), chamber="house")
    assert edge_windows({house: "m", _record(None): "m"}) == []


# --- apply_windows: which span, and what moves -----------------------------------


def _apply(spans, windows, source=ROSTER_SOURCE):
    families, counters = apply_windows({source: spans}, windows)
    return families[source], counters


def test_an_observed_start_becomes_the_dated_window() -> None:
    """Rasmussen's outer bound MOVES to the window's edge: his McCutcheon overlap
    disappears instead of downgrading to a may (#501 correction 4)."""
    (span,), counters = _apply([_span()], _windows("Appointed Oct. 1971"))
    assert (span.valid_from, span.start_basis, span.valid_from_latest) == (
        date(1971, 10, 1),
        "dated",
        date(1971, 10, 31),
    )
    assert counters["start"] == 1


def test_an_election_window_runs_to_the_biennium_ceiling() -> None:
    (span,), _ = _apply(
        [_span(start="1957-58", end="1957-58")],
        _windows("Elected November 4, 1958 to serve unexpired term", year=1957),
    )
    assert (span.valid_from, span.start_basis, span.valid_from_latest) == (
        date(1958, 11, 4),
        "dated",
        date(1958, 12, 31),
    )


def test_an_election_never_lowers_a_start() -> None:
    """An election before the span's own floor carries nothing: the term starts at the
    convening (#501 correction 5)."""
    windows = _windows("Elected November 1972", year=1971)
    (span,), counters = _apply([_span(start="1973-74", end="1973-74")], windows)
    assert span.start_basis == "observed"
    assert counters["start"] == 0


def test_an_appointment_a_biennium_early_dates_the_following_span() -> None:
    """`_opens_after_seating`'s one-biennium rule: the key is unchanged."""
    windows = _windows("Appointed Dec. 1972", year=1971)
    (span,), _ = _apply([_span(start="1973-74", end="1973-74")], windows)
    assert (span.start_biennium, span.valid_from, span.start_basis) == (
        "1973-74",
        date(1972, 12, 1),
        "dated",
    )


def test_an_event_dated_edge_wins_and_a_contradiction_is_counted() -> None:
    seated = _span(frm=date(1971, 8, 9), start_basis="dated")
    (span,), counters = _apply([seated], _windows("Appointed Oct. 1971"))
    assert span == seated
    assert counters["contradicted"] == 1


def test_an_event_inside_the_window_agrees() -> None:
    seated = _span(frm=date(1971, 10, 4), start_basis="dated")
    (span,), counters = _apply([seated], _windows("Appointed Oct. 1971"))
    assert span == seated
    assert counters["contradicted"] == 0


def test_a_derived_edge_is_left_for_the_clip_to_have_moved() -> None:
    moved = _span(frm=date(1971, 8, 9), start_basis="derived")
    (span,), _ = _apply([moved], _windows("Appointed Oct. 1971"))
    assert span == moved


def test_an_observed_end_becomes_the_dated_window() -> None:
    (span,), counters = _apply(
        [_span(start="1899-00", end="1899-00")], _windows("Resigned July 1900", year=1899)
    )
    assert (span.valid_to, span.end_basis, span.valid_to_earliest) == (
        date(1900, 7, 31),
        "dated",
        date(1900, 7, 1),
    )
    assert counters["end"] == 1


def test_only_the_seat_span_moves() -> None:
    party = _span(kind=KIND_PARTY, disc="democratic")
    (span,), _ = _apply([party], _windows("Appointed Oct. 1971"))
    assert span == party


def test_a_joined_member_is_dated_in_the_wsl_family() -> None:
    windows = edge_windows({_record("Elected Nov. 1973 to serve unexpired term"): "446"})
    (span,), _ = _apply([_span("446", start="1973-74", end="1973-74")], windows, source=SOURCE)
    assert (span.valid_from, span.start_basis) == (date(1973, 11, 1), "dated")


def test_a_window_its_own_biennium_holds_never_reaches_the_next_span() -> None:
    """CR 7 (#517): a split return puts a one-biennium head and its tail side by side
    on one seat. The head's appointment window matches it exactly; the one-biennium
    fallback is for a span keyed AFTER its seating, and must not make the tail a
    second candidate that drops the window as ambiguous."""
    windows = _windows("Appointed Oct. 1971")
    head = _span(start="1971-72", end="1971-72")
    tail = _span(start="1973-74", end="1973-74")
    (dated, untouched), counters = _apply([head, tail], windows)
    assert "ambiguous" not in counters
    assert (dated.valid_from, dated.start_basis) == (date(1971, 10, 1), "dated")
    assert untouched == tail


def test_an_appointment_before_its_term_never_dates_the_head_it_returns_from() -> None:
    """CR 12 (#517): the mirror of CR 7. "Appointed Dec. 1972" on a 1973 row dates
    the span the projector keys at that term (1973-74), never the member's split head
    keyed in the window's own biennium — the biennium alone cannot tell them apart;
    the window's row can."""
    windows = _windows("Appointed Dec. 1972", year=1973)
    head = _span(start="1971-72", end="1971-72")
    tail = _span(start="1973-74", end="1973-74")
    (untouched, dated), counters = _apply([head, tail], windows)
    assert untouched == head
    assert (dated.valid_from, dated.start_basis) == (date(1972, 12, 1), "dated")
    assert counters["start"] == 1


def test_a_window_matching_no_span_is_counted() -> None:
    _spans, counters = _apply([], _windows("Appointed Oct. 1971"))
    assert counters["unmatched"] == 1


def test_an_election_to_another_office_opens_nothing() -> None:
    """Cunningham: the congressional election is why he left the Senate."""
    assert [
        w.edge for w in _windows("Resigned; Elected to Congress, 7th District May 17, 1977")
    ] == []


# --- the pre-term January days (#607): a window straddling a term start -----------------
#
# Under the statutory clock (#598) 1983-01-01..09 belong to 1981-82's term, while a start
# dated in them belongs to 1983-84 (#282, the overlay's rule). A window holding days of
# both terms is matched against both, and exactly one span must answer.


def _wa(span: TenureSpan) -> TenureSpan:
    """``span`` on WA's statutory term calendar, its observed edges on the terms' days."""
    span = replace(span, terms=WA_TERMS)
    frm = WA_TERMS.start(span.start_biennium) if span.start_basis == "observed" else span.valid_from
    to = WA_TERMS.end(span.end_biennium) if span.end_basis == "observed" else span.valid_to
    return replace(span, valid_from=frm, valid_to=to)


def test_a_january_election_window_finds_the_term_it_precedes() -> None:
    """ "Elected January 1983" opens 1983-01-01, in 1981-82's term. Read by its first day
    alone it keys nothing (the one-biennium fallback is an appointment's), so it went
    unmatched; matched against both terms, the 1983-84 span answers. An election before
    the convening says nothing about the start, so the edge stays where the term put it."""
    windows = _windows("Elected January 1983", year=1983)
    span = _wa(_span(start="1983-84", end="1983-84"))
    (out,), counters = _apply([span], windows)
    assert "unmatched" not in counters
    assert counters["election_not_later"] == 1
    assert out == span


def test_a_january_appointment_dates_the_term_it_precedes() -> None:
    windows = _windows("Appointed January 1983", year=1983)
    (out,), counters = _apply([_wa(_span(start="1983-84", end="1983-84"))], windows)
    assert (out.start_biennium, out.valid_from, out.start_basis) == (
        "1983-84",
        date(1983, 1, 1),
        "dated",
    )
    assert counters["start"] == 1


def test_a_straddling_window_never_dates_the_previous_terms_span_on_the_seat() -> None:
    """The #517 shape: a split return holds 1981-82 on the same seat. Read by its first
    day, "Appointed January 1983" dated that head, collapsing a two-year tenure into its
    last nine days. Two terms, two candidates: the window guesses neither, and says so."""
    windows = _windows("Appointed January 1983", year=1983)
    head = _wa(_span(start="1981-82", end="1981-82"))
    tail = _wa(_span(start="1983-84", end="1983-84"))
    (first, second), counters = _apply([head, tail], windows)
    assert (first, second) == (head, tail)
    assert counters["ambiguous"] == 1
    assert counters["start"] == 0


def test_a_straddling_window_is_counted() -> None:
    """The counter that logs the first live case: every start window holding days of two
    terms, matched or not (#607 (c))."""
    windows = _windows("Appointed January 1983", year=1983) + _windows("Appointed Oct. 1971")
    _spans, counters = _apply([_wa(_span(start="1983-84", end="1983-84"))], windows)
    assert counters["straddling"] == 1


def test_a_window_inside_one_term_is_not_straddling() -> None:
    """Before the statute's 1981 floor the term IS the calendar biennium: a January window
    holds one term's days, and nothing changes for the pre-1981 corpus."""
    windows = _windows("Appointed January 1973", year=1973)
    (out,), counters = _apply([_wa(_span(start="1973-74", end="1973-74"))], windows)
    assert "straddling" not in counters
    assert (out.valid_from, out.start_basis) == (date(1973, 1, 1), "dated")


def test_a_day_in_the_pre_term_days_never_dates_the_previous_terms_span() -> None:
    """CR 1: a day-dated election inside the pre-term days — 1983-01-05, before 1983-84
    opens on the 10th — holds no second term by its ends alone, yet a start dated there
    belongs to the term it precedes (#282). Read in the outgoing term only, it raised a
    split head's start to its last five days."""
    windows = _windows("Elected January 5, 1983 to serve unexpired term", year=1983)
    head = _wa(_span(start="1981-82", end="1981-82"))
    tail = _wa(_span(start="1983-84", end="1983-84"))
    (first, second), counters = _apply([head, tail], windows)
    assert (first, second) == (head, tail)
    assert counters["ambiguous"] == 1


def test_a_day_in_the_pre_term_days_finds_the_term_it_precedes() -> None:
    windows = _windows("Elected January 5, 1983 to serve unexpired term", year=1983)
    span = _wa(_span(start="1983-84", end="1983-84"))
    (out,), counters = _apply([span], windows)
    assert "unmatched" not in counters
    assert counters["election_not_later"] == 1
    assert counters["straddling"] == 1
