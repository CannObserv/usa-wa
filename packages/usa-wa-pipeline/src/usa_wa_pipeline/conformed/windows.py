"""Annotation windows: the roster's month- and year-precision dates, read (#501 D6a).

``ParsedDate.window`` (#360) bounds every clause the roster dates more coarsely than a
day — "Appointed Oct. 1971", "Resigned 1919", "Elected November 1977" — and until #501
nothing read them. This pass turns each into a window on the member's seat span, after
the operator overlay and before the counterpart clip: an **observed** edge becomes
**dated**, its outer bound MOVES to the window's edge and the inner bound is the
window's other edge. Own evidence beats inference — Rasmussen's start, which the clip
used to derive onto McCutcheon's exit, is his own October 1971 instead, and the
overlap disappears (#501 correction 4).

What reads which clause (the projector's priority, ``_start_date``/``_end_date``):

- **a start**: ``roster_pdf.succession.start_clause``, the projector's own choice —
  swearing-in, else appointment, at month or year precision. A day is an operator
  event's to record (the roster backfill proposed them; #226), never a window.
- **an election opens a start at any precision** (owner, #360, 2026-10-17): a sourced
  EARLIEST start, ``[election, min(C(start), valid_to)]`` — certification and the oath
  come later, so it is never an exact edge. It only ever RAISES ``valid_from``: an
  election before the span's own floor says nothing, since the term starts at the
  convening. An election FOLLOWING a departure is the departure's reason (Cunningham,
  "Resigned; Elected to Congress"), never a start.
- **an end**: death, else resignation, at month or year precision.

An edge an operator event already dates **wins**; a date outside the window is counted
as a contradiction and logged, never moved. A ``derived`` edge is left alone. An
appointment dated before its row's term dates the span keyed at that term, one biennium
on (``_opens_after_seating``'s rule; the projector keys the row there, §5); any other
start dates the span keyed in its own biennium first. The window's row picks the rule,
because a return split from its head (#517) puts both keys on one seat. The key is
unchanged either way, so no span re-keys here.

**The pre-term January days (#607).** Under the statutory clock (#598) the days between
Jan 1 of an odd year and its term's start belong to the outgoing term, while a start dated
in them belongs to the term it precedes (#282, the overlay's ``_opens_after_seating``). A
window holding such a day — "January 1983", "Appointed 1983", an election on 1983-01-05 —
is read in both terms: each rule keys on either, and exactly one span must answer. Two (a
#517 split return holding the previous term on the same seat) is ``ambiguous``, never a
guess. Each such window whose seat holds a span is counted as ``straddling`` and logged,
so the first live one is seen; one whose seat holds none is ``unmatched`` already.

Seat spans only, Senate only: no House span starts before 2001, and party follows the
seat's attestation rather than its dates. Pre-1991 rows only — the roster's later rows
are join evidence, and that era's boundaries are operator events.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import date

from clearinghouse_core.logging import get_logger
from clearinghouse_domain_legislative.boundary_basis import (
    BASIS_DATED,
    BASIS_OBSERVED,
)
from clearinghouse_domain_legislative.span_kinds import KIND_SENATE
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from clearinghouse_domain_legislative.terms import TermCalendar, next_biennium, previous_biennium
from usa_wa_adapter_legislature.roster_pdf.normalize import RosterRecord
from usa_wa_adapter_legislature.roster_pdf.succession import (
    END_VERBS,
    parse_annotation,
    start_clause,
)

logger = get_logger(__name__)

EDGE_START = "start"
EDGE_END = "end"

_ELECTED = "elected"
_DAY = "day"


@dataclass(frozen=True)
class EdgeWindow:
    """One clause's window on one member's Senate seat edge."""

    member_id: str
    district: int
    edge: str
    window: tuple[date, date]
    election: bool
    clause: str
    #: The clause dates a day before its row's term opens, so the projector keyed the row
    #: at the term (§5): the span it starts is keyed the biennium after the window's.
    before_term: bool = False


def _first(clauses, verbs: tuple[str, ...]):
    for verb in verbs:
        for clause in clauses:
            if clause.verb == verb and clause.parsed.window is not None:
                return clause
    return None


def edge_windows(members: dict[RosterRecord, str]) -> list[EdgeWindow]:
    """Every start and end window the resolved records' annotations state."""
    out: list[EdgeWindow] = []
    for record, member in members.items():
        if record.chamber != "senate" or not record.annotation:
            continue
        clauses = parse_annotation(record.annotation)
        # the projector's own choice, so the window dates the span it keyed
        start = start_clause(clauses)
        if start is not None and (start.verb == _ELECTED or start.parsed.precision != _DAY):
            out.append(
                EdgeWindow(
                    member,
                    record.district,
                    EDGE_START,
                    start.parsed.window,
                    start.verb == _ELECTED,
                    start.text,
                    start.parsed.window[0].year < record.year,
                )
            )
        end = _first(clauses, END_VERBS)
        if end is not None and end.parsed.precision != _DAY:
            out.append(
                EdgeWindow(member, record.district, EDGE_END, end.parsed.window, False, end.text)
            )
    return out


def _on_seat(span: TenureSpan, window: EdgeWindow) -> bool:
    return (
        span.member_id == window.member_id
        and span.kind == KIND_SENATE
        and span.discriminator == str(window.district)
    )


def _start_day_terms(terms: TermCalendar, day: date) -> set[str]:
    """The term holding ``day``, and the term it precedes when ``day`` is one of the January
    days before that term opens (#282: a start dated there belongs to it). Those are the
    days in the next term's first calendar year before its start; a calendar-year term
    has none."""
    held = terms.biennium_on(day)
    following = next_biennium(held)
    return {held, following} if terms.start(following).year == day.year else {held}


def _window_terms(span: TenureSpan, window: EdgeWindow) -> set[str]:
    """The terms (``span.terms``) a start in the window could belong to: one, or two when
    it holds a pre-term day (#607) — straddling a term start, or inside the days before it
    (CR 1: a day-dated election on 1983-01-05)."""
    first, last = window.window
    return _start_day_terms(span.terms, first) | _start_day_terms(span.terms, last)


def _straddles(span: TenureSpan, window: EdgeWindow) -> bool:
    """The window holds days of two terms: the pre-term January days and the term's own."""
    return len(_window_terms(span, window)) > 1


def _starts_with(span: TenureSpan, window: EdgeWindow) -> bool:
    """The span whose start this window dates: keyed in a term the window holds."""
    return span.start_biennium in _window_terms(span, window)


def _starts_after(span: TenureSpan, window: EdgeWindow) -> bool:
    """An appointment only: the span keyed the biennium AFTER a term the window holds
    (``_opens_after_seating``)."""
    return not window.election and previous_biennium(span.start_biennium) in _window_terms(
        span, window
    )


def _ends_with(span: TenureSpan, window: EdgeWindow) -> bool:
    """The closed span whose extent holds the window."""
    first, last = window.window
    return span.valid_to is not None and span.valid_from <= last and first <= span.valid_to


def _date_start(span: TenureSpan, window: EdgeWindow, counts: Counter) -> TenureSpan:
    first, last = window.window
    if span.start_basis == BASIS_DATED:
        agrees = first <= span.valid_from if window.election else first <= span.valid_from <= last
        if not agrees:
            counts["contradicted"] += 1
            logger.info(
                "annotation_window_contradicts_event",
                extra={"member_id": span.member_id, "edge": EDGE_START, "clause": window.clause},
            )
        return span
    if span.start_basis != BASIS_OBSERVED:
        counts["not_observed"] += 1
        return span
    end = span.valid_to or date.max
    if window.election:
        if first <= span.valid_from:
            counts["election_not_later"] += 1
            return span
        last = min(span.terms.end(span.start_biennium), end)
    else:
        last = min(last, end)
    if first > end:
        counts["contradicted"] += 1
        return span
    counts[EDGE_START] += 1
    return replace(
        span,
        valid_from=first,
        start_basis=BASIS_DATED,
        start_window_end=last if last != first else None,
    )


def _date_end(span: TenureSpan, window: EdgeWindow, counts: Counter) -> TenureSpan:
    first, last = window.window
    if span.end_basis == BASIS_DATED:
        if not first <= (span.valid_to or date.max) <= last:
            counts["contradicted"] += 1
            logger.info(
                "annotation_window_contradicts_event",
                extra={"member_id": span.member_id, "edge": EDGE_END, "clause": window.clause},
            )
        return span
    if span.end_basis != BASIS_OBSERVED or span.valid_to is None:
        counts["not_observed"] += 1
        return span
    to = min(last, span.valid_to)
    earliest = max(first, span.valid_from)
    counts[EDGE_END] += 1
    return replace(
        span,
        valid_to=to,
        is_active=False,
        end_basis=BASIS_DATED,
        end_window_start=earliest if earliest != to else None,
    )


def _rules(window: EdgeWindow) -> tuple:
    """The match rules for ``window``, tried in order until one hits.

    The window's row decides, never the biennium alone: a return split from its head
    (#517) keys both on one seat, a biennium apart. A start before the row's term can
    only be the span keyed at that term (CR 12); any other start is the span keyed in
    a term the window holds (two, for a pre-term day: #607), else — the #282 fallback —
    the one after it (CR 7)."""
    if window.edge != EDGE_START:
        return (_ends_with,)
    if window.before_term:
        return (_starts_after,)
    return (_starts_with, _starts_after)


def _count_straddling(
    families: dict[str, list[TenureSpan]], window: EdgeWindow, counts: Counter
) -> None:
    """Count and log a start window holding a pre-term day (#607), read on the calendar of
    the spans on its seat — a window carries none of its own, so one whose seat holds no
    span is left to ``unmatched``. None in the corpus when #607 measured it (2026-11-29)."""
    if window.edge != EDGE_START or not any(
        _on_seat(span, window) and _straddles(span, window)
        for spans in families.values()
        for span in spans
    ):
        return
    counts["straddling"] += 1
    logger.info(
        "annotation_window_straddles_term_start",
        extra={"member_id": window.member_id, "edge": EDGE_START, "clause": window.clause},
    )


def apply_windows(
    families: dict[str, list[TenureSpan]], windows: list[EdgeWindow]
) -> tuple[dict[str, list[TenureSpan]], Counter]:
    """``families`` with every window applied to the one span it dates; order kept.

    A window matching no span, or more than one, is counted and left alone."""
    counts: Counter = Counter()
    out = {source: list(spans) for source, spans in families.items()}
    for window in windows:
        _count_straddling(out, window, counts)
        rules = _rules(window)
        hits: list[tuple[str, int]] = []
        for matches in rules:
            hits = [
                (source, i)
                for source, spans in out.items()
                for i, span in enumerate(spans)
                if _on_seat(span, window) and matches(span, window)
            ]
            if hits:
                break
        if len(hits) != 1:
            counts["unmatched" if not hits else "ambiguous"] += 1
            continue
        source, i = hits[0]
        dater = _date_start if window.edge == EDGE_START else _date_end
        out[source][i] = dater(out[source][i], window, counts)
    if counts:
        logger.info("annotation_windows_applied", extra={"counts": dict(counts)})
    return out, counts
