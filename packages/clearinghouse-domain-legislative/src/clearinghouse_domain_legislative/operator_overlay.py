"""Operator-succession overlay (#107) — pure span-boundary correction.

The authoritative layer that runs **after** ``build_tenure_spans`` in each conformed span
builder (``usa_wa_pipeline.conformed``), applying the operator's :class:`OperatorEvent`
facts as precise sub-biennium boundaries the wire can't supply:

- ``departed`` (person-scoped) — close every open span of the member at the date, **except one
  the member re-enters** (usa-wa#267): ``build_tenure_spans`` merges contiguous biennia into a
  single span (unless the source flags the return ``opens_tenure``, usa-wa#517), so for a
  member who left and later returned that one span covers both tenures and truncating it
  discards the second. Split at the return and logged, never silent; a span on the same
  seat is never the re-entry (the builder already split that one).
- ``vacated`` (seat-scoped) — close the member's **one** named seat span at the date.
- ``seated`` (seat-scoped) — open the member's named seat span at the date (adjust the
  built span's ``valid_from`` — the span whose window holds the date, else one opening on
  the floor of the *next* biennium (usa-wa#282) — or **synthesize** the span if the wire
  built none. A *current-biennium* appointee gets an open span. A seating dated outside
  ``current_biennium`` never does, since that would mint a bogus current seat for a departed
  member (#119). The wire does not position every historical appointee, though, so such a
  seating gets a CLOSED span from its date to its term's last day (usa-wa#586), unless the
  term has not ended on ``as_of``, the member already holds a span on that seat in or
  over the term, or nothing shows the member in that term (usa-wa#628); then it is a
  logged drop).

**An event takes effect from its date, not from the build after it is entered** (usa-wa#617).
Each call passes ``as_of``, the day the build stands on, and an event not yet due
(:func:`is_due`) is set aside whole: the span stays as the wire built it, open and active, and
the event lands on the first build that reaches its day. An ending's date is the member's
last day (``valid_to`` is inclusive), so ``departed``/``vacated`` fall due the day *after*
it, as a term the wire closes does; a ``seated`` falls due *on* its date, whether it would
re-date a built span or synthesize one. A pending event is no miss, no applied departure and
no stale exemption. Closing early would break ``open ⇔ valid_to null ⇔ is_active``; applying
a seating early would publish an active tenure that has not begun. ``never_seated`` is never
deferred: it removes a listing, and its date is a term's first day.

Each builder passes ``owned_kinds`` — the span ``kind``\\s it produces — so an event for a
seat another builder owns is ignored here (a ``seated chamber-house`` event is the House
builder's, not the sponsor builder's). ``departed`` only ever touches the spans in this
builder's set, so the three builders together close a dead member's seat + party + committees.

Pure and idempotent: the nightly pipeline re-drives every builder, so the overlay re-applies on
each run and the wire can never win back a corrected span. A member with an operator event
must be **exempted from the #105 stale exclusion** upstream so their span is built for the
overlay to date — but only through their latest event biennium (see
:func:`stale_exempt_members`); a committee-stale member in a *later* biennium is a genuine
post-event ghost whose span must not be extended (the #145 CR biennium-scoping fix).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from datetime import date, timedelta

from clearinghouse_core.logging import get_logger
from clearinghouse_domain_legislative.boundary_basis import (
    BASIS_DATED,
    BASIS_DERIVED,
    BASIS_OBSERVED,
    BASIS_OPEN,
)
from clearinghouse_domain_legislative.operator_events import (
    KIND_DEPARTED,
    KIND_NEVER_SEATED,
    KIND_SEATED,
    KIND_VACATED,
)
from clearinghouse_domain_legislative.span_kinds import KIND_SENATE
from clearinghouse_domain_legislative.tenure_spans import TenureSpan, merge_party_continuity
from clearinghouse_domain_legislative.terms import (
    CALENDAR_YEAR,
    TermCalendar,
    next_biennium,
    parse_biennium,
    previous_biennium,
)

logger = get_logger(__name__)

#: How long after a member's last span end a ``departed`` that closed nothing still reads as
#: that tenure's own end (usa-wa#466). The wire closes a tenure at its term's last day, and
#: the operator dates the departure at the term's real end. On calendar-year terms that was
#: up to the next session's convening on the second Monday of January, or a successor's
#: swearing-in just after it (186: 1993-01-13, thirteen days past 1992-12-31). On statutory
#: terms (#598, from 1981) the end already sits there, and the month only absorbs a
#: swearing-in a few days late. A month holds every term end measured; member 656's
#: sixteen-month gap is a missing tenure or a misdated event, not a term end.
DEPARTED_ALREADY_CLOSED_GRACE = timedelta(days=31)


@dataclass(frozen=True)
class SuccessionEvent:
    """The overlay's pure input unit — an :class:`OperatorEvent` projected free of ORM/DB.
    ``seat_kind``/``seat_discriminator`` are set for the seat-scoped kinds, None for
    ``departed``.

    ``basis`` (usa-wa#501 D6) is the basis of every edge the event writes. An operator's
    event states its date, so it defaults to ``dated``; an event a rule IMPLIES from another
    tenure's boundary — a chamber mover's House vacate (#490) — passes ``derived``."""

    member_id: str
    kind: str
    effective_date: date
    seat_kind: str | None = None
    seat_discriminator: str | None = None
    basis: str = BASIS_DATED


def from_rows(rows: Iterable[object]) -> list[SuccessionEvent]:
    """Project :class:`OperatorEvent` ORM rows (or any object with the same attributes) into
    pure :class:`SuccessionEvent`\\s for the overlay."""
    return [
        SuccessionEvent(
            member_id=r.member_id,  # type: ignore[attr-defined]
            kind=r.kind,  # type: ignore[attr-defined]
            effective_date=r.effective_date,  # type: ignore[attr-defined]
            seat_kind=r.seat_kind,  # type: ignore[attr-defined]
            seat_discriminator=r.seat_discriminator,  # type: ignore[attr-defined]
        )
        for r in rows
    ]


def is_due(event: SuccessionEvent, as_of: date) -> bool:
    """The event takes effect in a build standing on ``as_of`` (usa-wa#617).

    ``departed``/``vacated`` date the member's last day, so they fall due the day after
    it; ``seated`` dates the first day, so it falls due on it. ``never_seated`` is always
    due: it removes a listing rather than moving a boundary."""
    if event.kind in (KIND_DEPARTED, KIND_VACATED):
        return event.effective_date < as_of
    if event.kind == KIND_SEATED:
        return event.effective_date <= as_of
    return True


def due_events(events: Iterable[SuccessionEvent], as_of: date) -> list[SuccessionEvent]:
    """``events`` less those not yet due on ``as_of`` (:func:`is_due`, usa-wa#617). A
    builder filters with this before ANY read of the events (the stale exemption, the chamber
    moves), not only before the overlay, so a pending event moves nothing anywhere."""
    return [e for e in events if is_due(e, as_of)]


def latest_event_biennium_by_member(
    events: Iterable[SuccessionEvent], *, terms: TermCalendar = CALENDAR_YEAR
) -> dict[str, str]:
    """Each member's **latest** operator-event biennium (the ``terms`` biennium of their
    maximum ``effective_date``, #598). A member with events in two biennia resolves to the
    later one — the last boundary the operator asserts for them. Build this **once** per span
    rebuild; the map is biennium-invariant, so :func:`stale_exempt_members` takes it (not
    ``events``) to avoid recomputing it per biennium.

    Pass the :func:`due_events` (usa-wa#617): the exemption exists so the overlay finds a
    span to date, and a pending event dates nothing this build. Counted, a future event
    would stretch a member's exemption to its biennium and keep a post-event ghost (#145)."""
    out: dict[str, str] = {}
    for e in events:
        # A ``never_seated`` counts too, deliberately (#598 § 1.5): its exemption keeps the
        # never-served listing BUILT, so the attestation finds its spans to remove. Skipping
        # it would let stale hygiene drop them first, and the build refuses the attestation.
        b = terms.biennium_on(e.effective_date)
        if e.member_id not in out or parse_biennium(b)[0] > parse_biennium(out[e.member_id])[0]:
            out[e.member_id] = b
    return out


def stale_exempt_members(latest_by_member: dict[str, str], biennium: str) -> set[str]:
    """The member ids exempt from a builder's #105 **stale** exclusion *in this biennium* — those
    whose latest operator event (per :func:`latest_event_biennium_by_member`) is in ``biennium``
    or later (compared by start year, #145 CR).

    The exemption exists so an operator-touched member's span is *built* for the overlay to date.
    But it must be **biennium-scoped**: a member who is committee-stale in a biennium AFTER their
    last event is a genuine post-event ghost (e.g. O'Ban, a 2013-14 chamber-mover who lost his
    Senate seat to Nobles in 2020) — exempting them there lets their cumulative-wire ghost survive
    and stretches their span past their real departure (a spurious later-biennium duplicate). The
    global exemption (all event members in every biennium) this replaces was the bug. Safe because
    stale exclusion only ever bites a **committee-absent** member — a genuinely-serving
    event-member is committee-present and never in the stale set, so narrowing the exemption only
    affects true ghosts.

    Takes the precomputed ``latest_by_member`` map (not ``events``) so a builder computes it once
    and filters per biennium."""
    floor = parse_biennium(biennium)[0]
    return {m for m, lb in latest_by_member.items() if parse_biennium(lb)[0] >= floor}


def _span_covers(span: TenureSpan, effective_date: date) -> bool:
    """The span's validity window contains ``effective_date`` (open end = unbounded)."""
    return span.valid_from <= effective_date and (
        span.valid_to is None or effective_date <= span.valid_to
    )


def _matches_seat(span: TenureSpan, event: SuccessionEvent) -> bool:
    """Seat identity **and** the event's date falling inside the span's window — so a
    seat-scoped event applies to the *tenure it dates*, not merely any open span in that seat
    (a gap-and-return member has two spans in one seat; only the covering one is the target)."""
    return (
        span.member_id == event.member_id
        and span.kind == event.seat_kind
        and span.discriminator == event.seat_discriminator
        and _span_covers(span, event.effective_date)
    )


def _opens_after_seating(span: TenureSpan, event: SuccessionEvent) -> bool:
    """The seat's span that opens on the floor of the biennium **after** the seating's
    (usa-wa#282) — the tenure a seating no window holds still starts.

    A mid-biennium appointee is absent from the sponsor roster of the biennium they were
    appointed into, so the wire first lists them at the *following* one and their span opens
    on its floor: Saldaña, seated 2016-12-12, holds ``senate-37:2017-18`` from 2017-01-01;
    Graham Hunt, seated 2014-01-18, holds ``ld-2-position-1:2015-16`` from 2015-01-01. The date
    lies before the window, so :func:`_matches_seat` cannot see it, and the event was recorded,
    provenanced and inert — the one place the asymmetry the roster succession resolver's
    ``POSITION_LOOKBACK_YEARS`` and ``SEATING_ADJACENT_BIENNIA`` handled (resolver deleted in
    #471) went unhandled here.

    Two bounds keep it to that shape. **One biennium**: a seating further back has a biennium
    between it and the span in which the member was listed nowhere. **A quantized start**: the
    span opens on its floor because the builder derived it there; a start some source already
    dated is when that tenure began, and an earlier seating did not start it.

    ``start_biennium`` is left as it is, so the span's key — and the published ``span_key``
    built on it — survives the re-date; a subscriber sees an update, not archive + create."""
    return (
        span.member_id == event.member_id
        and span.kind == event.seat_kind
        and span.discriminator == event.seat_discriminator
        and span.valid_from == span.terms.start(span.start_biennium)
        and previous_biennium(span.start_biennium) == span.terms.biennium_on(event.effective_date)
    )


def _seating_starts_tenure(span: TenureSpan, effective_date: date) -> bool:
    """A seating dates the tenure it **starts**, not any tenure it merely falls inside
    (usa-wa#272).

    :func:`_matches_seat` attaches a seat-scoped event to any span whose *window* contains the
    date, and ``build_tenure_spans`` merges contiguous biennia — so a thirteen-year tenure's
    window contains almost any date in it. A ``seated`` belonging to a successor then lands on
    the incumbent's span and re-dates its start, recording the whole tenure as its own final
    weeks (member 630: a House tenure keyed ``2003-04`` re-dated to six weeks in 2016).

    The bound is "at or after the event's biennium" rather than equality, because a span
    starting one biennium late is precisely the defect the overlay exists to correct: a
    mid-biennium appointee is absent from the sponsor roster of the biennium they were
    appointed into, so their first span opens at the *following* one (Graham Hunt, appointed
    2014-01-17, has only ``ld-2-position-1:2015-16``). Requiring containment would refuse
    exactly the events worth applying — the same asymmetry ``POSITION_LOOKBACK_YEARS`` encoded
    on the (since-deleted, #471) resolve side. Under :func:`_matches_seat` the window must also
    hold the date, so a span keyed a biennium late reaches this only once something earlier
    dated it; the floor-quantized case is :func:`_opens_after_seating`'s (usa-wa#282)."""
    return (
        parse_biennium(span.start_biennium)[0]
        >= parse_biennium(span.terms.biennium_on(effective_date))[0]
    )


def _close(span: TenureSpan, event: SuccessionEvent) -> TenureSpan:
    """Close a span at the event's date (clamped ≥ its own start), marking it inactive; the
    end takes the event's basis."""
    return replace(
        span,
        valid_to=max(event.effective_date, span.valid_from),
        is_active=False,
        end_basis=event.basis,
    )


def _synthesize(
    event: SuccessionEvent, current_biennium: str, terms: TermCalendar = CALENDAR_YEAR
) -> TenureSpan:
    """A seated event whose seat the wire built no span for — mint the open tenure from the
    seat descriptor (keyed on the current biennium, so its ``source_id`` is stable)."""
    return TenureSpan(
        member_id=event.member_id,
        kind=event.seat_kind or "",
        discriminator=event.seat_discriminator or "",
        start_biennium=current_biennium,
        end_biennium=current_biennium,
        valid_from=event.effective_date,
        valid_to=None,
        is_active=True,
        start_basis=event.basis,
        end_basis=BASIS_OPEN,
        terms=terms,
    )


def _synthesize_closed(
    event: SuccessionEvent, biennium: str, terms: TermCalendar = CALENDAR_YEAR
) -> TenureSpan:
    """A `vacated` event for a **mover** whose House seat the roster deliberately excluded (#105)
    — mint their CLOSED tenure ``[biennium-floor → effective_date]``, keyed on the event's own
    biennium so the ``source_id`` is stable (#145). This replaces the roster re-inclusion that
    perturbed the #103 elimination. Safe where the #119 *open*-synth guard is not: a closed
    historical span cannot inflate the current open-chamber count."""
    floor = terms.start(biennium)
    return TenureSpan(
        member_id=event.member_id,
        kind=event.seat_kind or "",
        discriminator=event.seat_discriminator or "",
        start_biennium=biennium,
        end_biennium=biennium,
        valid_from=floor,
        # ``terms.biennium_on`` yields a biennium whose floor ≤ the date, so this holds; the
        # ``max`` mirrors ``_close`` and guards ``valid_from ≤ valid_to`` defensively regardless.
        valid_to=max(event.effective_date, floor),
        is_active=False,
        start_basis=BASIS_OBSERVED,
        end_basis=event.basis,
        terms=terms,
    )


def _synthesize_closed_seating(event: SuccessionEvent, terms: TermCalendar) -> TenureSpan:
    """A historical ``seated`` event the wire built no span for (usa-wa#586). Mint the CLOSED
    tenure ``[effective_date → its term's last day]``, keyed on the seating's own biennium so
    the ``source_id`` is stable. This mirrors :func:`_synthesize_closed`: that one knows the
    end and floors the start, and this one knows the start and ceilings the end.

    The end is ``observed``: the seating's own term edge, a date no source states, so the
    certain interval is empty, and a later ``vacated`` or ``departed`` in the term still
    dates it. Callers check :func:`_closed_seating_refusal` first, and that is where the
    member must be attested in the term (usa-wa#628): nothing here checks it."""
    biennium = terms.biennium_on(event.effective_date)
    return TenureSpan(
        member_id=event.member_id,
        kind=event.seat_kind or "",
        discriminator=event.seat_discriminator or "",
        start_biennium=biennium,
        end_biennium=biennium,
        valid_from=event.effective_date,
        valid_to=terms.end(biennium),
        is_active=False,
        start_basis=event.basis,
        end_basis=BASIS_OBSERVED,
        terms=terms,
    )


def _closed_seating_refusal(
    spans: list[TenureSpan],
    event: SuccessionEvent,
    as_of: date,
    terms: TermCalendar,
    *,
    context: list[TenureSpan],
    attested_by_biennium: Mapping[str, AbstractSet[str]],
    stale_by_biennium: Mapping[str, AbstractSet[str]],
    attest_by_seat: bool,
) -> str | None:
    """Why a historical seating may not mint its closed tenure, or ``None`` if it may
    (usa-wa#586).

    - ``term_not_ended``: the seating's term has not ended on ``as_of``. A build pinned to a
      past biennium (``USA_WA_BIENNIUM``) reads a seating in a later, still-running term as
      historical, and a closed, inactive span for a tenure still running would be false.
    - ``same_seat_span``: the member already holds a span on this seat that overlaps the
      tenure or is keyed in its biennium. An overlap puts a second span on one seat for one
      member (member 233, LD-22, seated 1991-04-18 inside his own 1985 → 1993 span). A shared
      key collides on ``source_id`` (a span an earlier ``vacated`` closed before the date).
    - ``unattested`` (usa-wa#628): nothing shows the member in the seating's term. Neither
      a span of theirs in ``spans`` or ``context`` overlaps it, of any kind, nor does
      ``attested_by_biennium`` list them in it. A mistyped date would otherwise mint a short
      phantom tenure that no source corroborates, and the row's citation, which rests on the
      term's listing, would be empty. Checked last, so a refusal above keeps its reason.
      Two narrowings (usa-wa#633):

      - A member ``stale_by_biennium`` lists in the term is attested by nothing there (CR 2).
        Their listing is a ghost row of a wire that names members after they leave, and a
        span of theirs in the term, in ``spans`` or in ``context``, may exist only because
        the caller's exemption kept that row for the event: the seating under test.
      - Under ``attest_by_seat``, only a span on the seating's own seat attests it (CR 3).
        A committee row's citation is keyed on that (member, committee, term) membership,
        so another committee's span is no evidence for it."""
    biennium = terms.biennium_on(event.effective_date)
    ceiling = terms.end(biennium)
    if ceiling >= as_of:
        return "term_not_ended"
    for span in spans:
        if (span.member_id, span.kind, span.discriminator) != (
            event.member_id,
            event.seat_kind,
            event.seat_discriminator,
        ):
            continue
        overlaps = span.valid_from <= ceiling and (
            span.valid_to is None or event.effective_date <= span.valid_to
        )
        if overlaps or span.start_biennium == biennium:
            return "same_seat_span"
    if event.member_id in stale_by_biennium.get(biennium, ()):
        return "unattested"
    floor = terms.start(biennium)
    if event.member_id in attested_by_biennium.get(biennium, ()) or any(
        span.member_id == event.member_id
        and span.valid_from <= ceiling
        and (span.valid_to is None or floor <= span.valid_to)
        and (
            not attest_by_seat
            or (span.kind, span.discriminator) == (event.seat_kind, event.seat_discriminator)
        )
        for span in [*spans, *context]
    ):
        return None
    return "unattested"


def apply_operator_events(
    spans: list[TenureSpan],
    events: Iterable[SuccessionEvent],
    *,
    current_biennium: str,
    as_of: date,
    owned_kinds: Iterable[str],
    movers_by_biennium: dict[str, set[str]] | None = None,
    context_spans: Iterable[TenureSpan] = (),
    applied_departures: set[SuccessionEvent] | None = None,
    terms: TermCalendar = CALENDAR_YEAR,
    applied_never_seated: set[SuccessionEvent] | None = None,
    mint_closed_seatings: bool = True,
    attested_by_biennium: Mapping[str, AbstractSet[str]] | None = None,
    stale_by_biennium: Mapping[str, AbstractSet[str]] | None = None,
    attest_by_seat: bool = False,
) -> list[TenureSpan]:
    """Return ``spans`` with the operator events applied (``spans`` untouched).

    ``terms`` (#598) is the term calendar the spans were built on: a span the overlay mints
    opens on its days, and an event with no span in hand is bucketed by it. Helpers holding a
    span read ``span.terms`` instead, so the two can't disagree.

    ``owned_kinds`` scopes the seat-scoped events to the kinds this builder produces — a
    seated/vacated for a foreign seat kind is ignored (another builder owns it). ``departed``
    closes every open span already present in ``spans`` (all this builder's owned kinds).

    ``context_spans`` (usa-wa#267) are the member's spans that **another builder owns** —
    read-only: they inform the ``departed`` split's search for a return and are never modified,
    closed or returned. Without them the split is blind across the builder seam, which is how
    Liz Pike kept a 2,190-day party gap: her party span is the sponsor builder's and the House
    seat she returned to is the House builder's (``usa_wa_pipeline.conformed.house``).

    ``movers_by_biennium`` (#145) maps a biennium to the member ids the #105 mover-exclusion
    dropped from that biennium's House roster. A ``vacated`` event matching no built span
    **synthesizes** the mover's closed House tenure iff the member is a mover *that biennium* —
    the House builder passes this so a chamber-mover's House span is dated without re-including
    them in the roster (which perturbs the #103 elimination). Senate/committee builders omit it.
    The synthesis runs before any event applies (usa-wa#461), so the mover's earlier ``seated``
    dates the span it mints rather than finding nothing.

    **Party continuity is restored last** (#289, :func:`merge_party_continuity`): everything
    above is about seats, and the seat boundaries were leaking into the member's party span —
    both from `build_tenure_spans`'s dormancy split and from the `departed` split just applied.
    It runs HERE rather than in each builder because this is the one funnel every party-span
    producer already passes through (when #289 landed: the sponsor build in both tiers, and the
    roster-family build); five call sites would have been five chances for the two tiers to
    disagree, which is the shape #366 CR 12 had just finished removing elsewhere. A builder
    that owns no party spans passes none, so the pass is a no-op for it.

    ``applied_departures`` (usa-wa#466) hands the ``departed`` miss report to the caller. A
    family runs one overlay per builder, and ``departed`` is person-scoped, so an overlay that
    holds nothing for the member — the House one, for a senator — misses an event a sibling
    applied. Passed a set, the overlay adds each ``departed`` it acted on and logs its own miss
    at DEBUG; the caller reports the family's misses once with :func:`log_departure_misses`.
    Omitted, the overlay is the whole family and reports its own misses.

    ``mint_closed_seatings`` (usa-wa#586): a historical ``seated`` the wire built no span for
    mints its closed tenure (:func:`_synthesize_closed_seating`). A family whose source lists
    every seat it holds passes ``False``, and the seating stays a logged drop. The roster
    family does: an event alone names no seat its edition can cite.

    ``attested_by_biennium`` (usa-wa#628) maps a biennium to the member ids a source lists in
    it. A historical seating mints only where the member is attested in its term: by that
    listing, or by any span of theirs in ``spans`` or ``context_spans`` overlapping the term.
    The House builder passes its sponsor roster, and the #105 stale rows in it reach
    ``stale_by_biennium`` below (a cumulative wire lists members after they leave). It runs
    before the sponsor builder, so its context holds the committee spans and not the party
    span, and a seated appointee on no committee would otherwise be refused.

    ``stale_by_biennium`` (usa-wa#633) maps a biennium to the member ids whose listing in it is
    a stale row (#105), read before any exemption the caller grants for the events (#145). A
    seating in such a term is attested by nothing: the exemption the event grants may have
    built the very span that would vouch for it. ``attest_by_seat`` (usa-wa#633) narrows the
    attesting spans to the seating's own seat, for a family whose citation is keyed on it
    (the committee family).

    ``as_of`` (usa-wa#617) is the day the build stands on: an event not yet due on it
    (:func:`is_due`) is dropped before anything reads it, so it closes, opens, re-dates,
    tallies and logs nothing."""
    owned = set(owned_kinds)
    movers = movers_by_biennium or {}
    context = list(context_spans)
    attested = attested_by_biennium or {}
    stale = stale_by_biennium or {}
    # Never-seated attestations apply FIRST (#598 spec § 1.5): a term the member never served
    # is not a return a later ``departed`` may split at, nor a tenure a seating may date.
    events = due_events(events, as_of)  # read twice: the never-seated pass, then the rest
    result = _remove_never_seated(list(spans), events, terms, applied_never_seated)
    events = [e for e in events if e.kind != KIND_NEVER_SEATED]
    # Seat-scoped events apply BEFORE person-scoped ones (usa-wa#267). ``departed`` splits a
    # re-entered span at the member's return, and the return date it reads is a span's
    # ``valid_from`` — which a ``seated`` event may still be about to correct from a biennium
    # floor to the real swearing-in. Ordering by phase rather than by input makes the split
    # read settled starts: Huntley's party tenure reopens 1967-04-24, not 1967-01-01.
    ordered = sorted(events, key=lambda e: (e.kind == KIND_DEPARTED, e.effective_date))
    result.extend(_synthesize_mover_tenures(result, ordered, owned, movers, terms))
    # A member is seated ONCE per tenure. A second `seated` matching a span it has already
    # dated is a re-seating that belongs to a different tenure, or — as the #226 backfill
    # produced for Christine Rolfes — a successor's seating mis-resolved onto the incumbent.
    # Applying it would re-date a twelve-year tenure to its last day. Per SPAN, not per seat:
    # a gap-and-return member holds one seat twice and each tenure takes its own seating.
    # Keyed span -> the date a `seated` opened or re-dated it. A set would answer
    # the duplicate-seating question alone; the date is what lets the `departed`
    # sweep below tell a chamber move from a departure (usa-wa#363).
    seated_spans: dict[tuple[str, str, str, str], date] = {}
    for event in ordered:
        _warn_if_predates(result, event)
        if event.kind == KIND_DEPARTED:
            hit = False
            for i, span in enumerate(result):
                if span.member_id == event.member_id and _is_open_through(
                    span, event.effective_date
                ):
                    if _seated_at_this_instant(seated_spans, span, event.effective_date):
                        # The member did not leave; they MOVED. The roster attests
                        # both halves of a chamber move on one date (Derek Stanford:
                        # `Resigned July 1, 2019` on the House row, `Appointed July
                        # 1, 2019 to serve unexpired term` on the Senate row), and
                        # the backfill projected the resignation as a person-scoped
                        # `departed`. Closing the tenure the seating just opened
                        # yields `valid_to = max(d, d)` — a zero-length span, which
                        # is never a fact about the world, and which no gate can see
                        # because occupancy needs two distinct holders. Stanford lost
                        # 18 months of Senate tenure to it (usa-wa#363). The seat he
                        # moved OUT of still closes: that is what the event states.
                        hit = True
                        logger.info(
                            "operator_departed_spares_same_instant_seating",
                            extra={
                                "member_id": event.member_id,
                                "effective_date": event.effective_date.isoformat(),
                                "span_kind": span.kind,
                                "span_discriminator": span.discriminator,
                            },
                        )
                        continue
                    # A span the member re-enters is the merged row of TWO tenures, so
                    # closing it at the departure discards the second (usa-wa#267: Huntley
                    # resigned 1965 and was appointed to the Senate in 1967, leaving him
                    # holding a seat with no party span under it for five years). Split it:
                    # close the first tenure, reopen at the return.
                    re_entry = _re_entry_after([*result, *context], span, event.effective_date)
                    result[i] = _close(span, event)
                    hit = True
                    if re_entry is None:
                        continue
                    tail = _split_tail(span, re_entry.valid_from)
                    if tail is None:
                        # The return lands inside the departure's own biennium, so the tail
                        # would key to the same ``source_id`` and collide with it. Leave the
                        # tenure whole rather than emit a collision.
                        result[i] = span
                        logger.info(
                            "operator_departed_split_same_biennium",
                            extra={
                                "member_id": event.member_id,
                                "effective_date": event.effective_date.isoformat(),
                                "span_kind": span.kind,
                                "returns_at": re_entry.valid_from.isoformat(),
                            },
                        )
                        continue
                    result.append(tail)
                    logger.info(
                        "operator_departed_span_split_at_return",
                        extra={
                            "member_id": event.member_id,
                            "effective_date": event.effective_date.isoformat(),
                            "span_kind": span.kind,
                            "span_discriminator": span.discriminator,
                            "returns_at": re_entry.valid_from.isoformat(),
                            "returns_kind": re_entry.kind,
                            "tail_biennium": tail.start_biennium,
                        },
                    )
            if hit:
                if applied_departures is not None:
                    applied_departures.add(event)
            elif applied_departures is not None:
                # A sibling overlay may hold the member; the caller decides (usa-wa#466).
                logger.debug("operator_departed_no_open_span", extra=_departure_extra(event))
            else:
                # No open span to close in this builder — a bad member id, an inverted date,
                # or the member is already fully closed here. Never silent (CR finding 10).
                _log_departure_miss(result, event)
        elif event.kind == KIND_VACATED:
            if event.seat_kind not in owned:
                continue
            hit = False
            for i, span in enumerate(result):
                if _matches_seat(span, event):
                    result[i] = _close(span, event)
                    hit = True
            if not hit:
                # No span for the seat is open at the date — a typo/inverted event, or a
                # later vacate of a tenure an earlier one already closed (a mover's span
                # was minted up front). A logged no-op, never a bogus span.
                logger.info(
                    "operator_vacated_no_span",
                    extra={"member_id": event.member_id, "seat": event.seat_discriminator},
                )
        elif event.kind == KIND_SEATED:
            if event.seat_kind not in owned:
                continue
            hit = False
            # The span whose window holds the date; failing that, the one opening on the
            # next biennium's floor that the seating started (usa-wa#282). Never both: a
            # seating a window holds belongs to that tenure, not to a later one.
            targets = [i for i, span in enumerate(result) if _matches_seat(span, event)] or [
                i for i, span in enumerate(result) if _opens_after_seating(span, event)
            ]
            for i in targets:
                span = result[i]
                if not _seating_starts_tenure(span, event.effective_date):
                    # The event sits inside this tenure's window but years after it began,
                    # so it is a successor's seating (or a later tenure's) mis-resolved onto
                    # it (#272). Applying it would record the whole tenure as its final
                    # weeks. Not a match: a current-biennium appointee still falls through
                    # to synthesis below, which is the correct home for a seating the wire
                    # built no tenure for.
                    logger.info(
                        "operator_seated_does_not_start_tenure",
                        extra={
                            "member_id": event.member_id,
                            "seat": event.seat_discriminator,
                            "effective_date": event.effective_date.isoformat(),
                            "span_start_biennium": span.start_biennium,
                        },
                    )
                    continue
                key = (span.member_id, span.kind, span.discriminator, span.start_biennium)
                if key in seated_spans:
                    logger.info(
                        "operator_seated_tenure_already_dated",
                        extra={
                            "member_id": event.member_id,
                            "seat": event.seat_discriminator,
                            "effective_date": event.effective_date.isoformat(),
                            "span_valid_from": span.valid_from.isoformat(),
                        },
                    )
                    hit = True
                    continue
                seated_spans[key] = event.effective_date
                result[i] = replace(span, valid_from=event.effective_date, start_basis=event.basis)
                hit = True
            if not hit:
                # The wire built no tenure for this seating. A *current-biennium* appointee the
                # wire hasn't caught up on gets their OPEN tenure (#107). A seating outside
                # the current biennium never does: that would mint a bogus current open seat
                # for a long-departed member (#119). The wire does not position every
                # historical appointee, though (usa-wa#586: McGrath and Lawrence, 2004, appear
                # only as 2003-04 party and committee rows), so such a seating gets its CLOSED
                # tenure, which can never be current. Three bounds refuse that mint, and the
                # refusal is logged, never silent (:func:`_closed_seating_refusal`).
                if _in_biennium(event.effective_date, current_biennium, terms):
                    minted = _synthesize(event, current_biennium, terms)
                elif (
                    refusal := _closed_seating_refusal(
                        result,
                        event,
                        as_of,
                        terms,
                        context=context,
                        attested_by_biennium=attested,
                        stale_by_biennium=stale,
                        attest_by_seat=attest_by_seat,
                    )
                    if mint_closed_seatings
                    else "minting_disabled"
                ) is not None:
                    logger.info(
                        "operator_seated_no_span_out_of_biennium",
                        extra={
                            "member_id": event.member_id,
                            "seat": event.seat_discriminator,
                            "effective_date": event.effective_date.isoformat(),
                            "current_biennium": current_biennium,
                            "reason": refusal,
                        },
                    )
                    continue
                else:
                    minted = _synthesize_closed_seating(event, terms)
                    logger.info(
                        "operator_seated_minted_closed_tenure",
                        extra={
                            "member_id": event.member_id,
                            "seat": event.seat_discriminator,
                            "effective_date": event.effective_date.isoformat(),
                            "valid_to": str(minted.valid_to),
                        },
                    )
                result.append(minted)
                # Registered like a matched seating, so a same-instant `departed` spares it
                # too (usa-wa#363), and a second seating in the tenure does not re-date it.
                # A minted span has no wire row to rebuild it next run, so closing it here
                # loses the tenure outright.
                seated_spans[
                    (minted.member_id, minted.kind, minted.discriminator, minted.start_biennium)
                ] = event.effective_date
    return merge_party_continuity(result)


def log_departure_misses(
    events: Iterable[SuccessionEvent],
    *,
    applied: set[SuccessionEvent],
    spans: Iterable[TenureSpan],
    as_of: date,
) -> None:
    """Report each ``departed`` in ``events`` that no overlay of a family applied — once,
    classified against the family's ``spans`` (usa-wa#466).

    The counterpart of ``apply_operator_events(..., applied_departures=...)``: per overlay, a
    senator's departure is a miss in the House builder and a member with no committee seat at
    the date is one in the committee builder, which buried the family's real misses (191 lines
    for 110 departures, 88 of them structural). Other kinds are each one builder's, scoped by
    ``owned_kinds``, so their reports stay with the overlay. A departure not yet due on
    ``as_of`` is no miss (usa-wa#617): no overlay was meant to apply it."""
    family = list(spans)
    for event in due_events(events, as_of):
        if event.kind == KIND_DEPARTED and event not in applied:
            _log_departure_miss(family, event)


def _remove_never_seated(
    spans: list[TenureSpan],
    events: Iterable[SuccessionEvent],
    terms: TermCalendar,
    applied: set[SuccessionEvent] | None,
) -> list[TenureSpan]:
    """``spans`` less every tenure a ``never_seated`` attestation names (#598 spec § 1.5).

    The attestation's date is the first day of the term the member never served. The spans
    removed are the member's that start AND end in that term: a listing for it, nothing more.
    A Senate term is two bienniums, so a member with a Senate seat starting there loses spans
    ending in either. The rule reads the spans of the family being built: a family that holds
    no Senate span (the WSL committee family) removes only spans ending in the term itself.
    One that runs past it is a later listing rejoined under the same key (#289), so it stays
    (#546's outgrown-row rule). Person-scoped like ``departed``, so each builder removes its
    own and reports to the caller through ``applied``; with none, this overlay is the whole
    corpus and logs its own miss. A miss is a stale attestation, which a caller refuses
    (``conformed.spans.build_families``)."""
    events = list(events)
    for event in events:
        if event.kind != KIND_NEVER_SEATED:
            continue
        term = terms.biennium_on(event.effective_date)
        mine = [s for s in spans if s.member_id == event.member_id and s.start_biennium == term]
        # A senator's term is four years (two bienniums), and the row projects both: Couplin's
        # never-served 1921 seat runs 1921-22 → 1923-24 (#546). A House term is one.
        senate = any(s.kind == KIND_SENATE for s in mine)
        ends = {term, next_biennium(term)} if senate else {term}
        removed = [s for s in mine if s.end_biennium in ends]
        if not removed:
            if applied is None:
                logger.warning("operator_never_seated_no_span", extra=_departure_extra(event))
            continue
        spans = [s for s in spans if s not in removed]
        if applied is not None:
            applied.add(event)
        logger.info(
            "operator_never_seated_removed",
            extra={
                **_departure_extra(event),
                "term": term,
                "removed": sorted(s.source_id for s in removed),
            },
        )
    return spans


def _log_departure_miss(spans: list[TenureSpan], event: SuccessionEvent) -> None:
    """Log a ``departed`` that closed nothing: redundant if the member's tenure already
    ended at it (:func:`_already_closed`), else the overlay's miss signal (CR finding 10)."""
    if _already_closed(spans, event):
        logger.info("operator_departed_already_closed", extra=_departure_extra(event))
    else:
        logger.info("operator_departed_no_open_span", extra=_departure_extra(event))


def _already_closed(spans: list[TenureSpan], event: SuccessionEvent) -> bool:
    """The member's spans all ended on or before the date, the last of them within
    :data:`DEPARTED_ALREADY_CLOSED_GRACE` of it (usa-wa#466).

    That is a term-end departure the wire already closed at the biennium's end:
    :func:`_is_open_through` needs ``valid_to > date``, so the sweep has nothing to close and
    the event is redundant, not a miss. A span running past the date — open, or a later
    tenure (member 321, departed 1997-01-15 and holding spans from 1999) — means the event
    and the record disagree, and a member with no span at all is a bad id; both stay misses."""
    ends: list[date] = []
    for span in spans:
        if span.member_id != event.member_id:
            continue
        if span.valid_to is None or span.valid_to > event.effective_date:
            return False
        ends.append(span.valid_to)
    return bool(ends) and event.effective_date - max(ends) <= DEPARTED_ALREADY_CLOSED_GRACE


def _departure_extra(event: SuccessionEvent) -> dict[str, str]:
    """The structured fields every ``operator_departed_*`` miss line carries."""
    return {"member_id": event.member_id, "effective_date": event.effective_date.isoformat()}


def _synthesize_mover_tenures(
    spans: list[TenureSpan],
    events: list[SuccessionEvent],
    owned: set[str],
    movers: dict[str, set[str]],
    terms: TermCalendar = CALENDAR_YEAR,
) -> list[TenureSpan]:
    """The closed House tenures a #105-excluded chamber-mover's ``vacated`` events imply
    (#145) — minted BEFORE any event applies (usa-wa#461).

    Events apply in date order, so a mover's ``seated`` precedes the ``vacated`` that would
    synthesize the span it dates: it matched nothing, logged as inert, and the span kept its
    biennium floor (member 15814, seated 2011-01-05, kept 2011-01-01). Minted up front, the
    span is there for the seating to date and for the ``vacated`` itself to close.

    Gated on the per-biennium mover signal: a ``vacated`` matching no span for a member who is
    not a mover that biennium is a typo/inverted event, never a bogus span.

    **One mint per key.** Every mint for a seat in a biennium keys to the same ``source_id``,
    and a window check cannot see that: the earlier vacate's window ends before a later one's
    date, so two ``vacated`` events would publish two rows under one ``span_key``. The
    earliest (events arrive date-ordered) ends the tenure; a later one finds the span already
    closed and is the main loop's logged miss. A **built** span's key is taken too: one keyed
    in the vacate's biennium but starting after its date does not hold it, and the event
    against it is inverted — `operator_event_predates_span`'s, not a tenure to mint."""
    candidates = list(spans)
    minted: list[TenureSpan] = []
    keys = {span.source_id for span in spans}
    for event in events:
        if event.kind != KIND_VACATED or event.seat_kind not in owned:
            continue
        biennium = terms.biennium_on(event.effective_date)
        if event.member_id not in movers.get(biennium, set()):
            continue
        if any(_matches_seat(span, event) for span in candidates):
            continue
        synthesized = _synthesize_closed(event, biennium, terms)
        if synthesized.source_id in keys:
            continue
        keys.add(synthesized.source_id)
        candidates.append(synthesized)
        minted.append(synthesized)
        logger.info(
            "operator_vacated_synthesized_closed",
            extra={
                "member_id": event.member_id,
                "seat": event.seat_discriminator,
                "biennium": biennium,
                "effective_date": event.effective_date.isoformat(),
            },
        )
    return minted


def _seated_at_this_instant(
    seated_spans: dict[tuple[str, str, str, str], date], span: TenureSpan, effective_date: date
) -> bool:
    """``span`` is a tenure a ``seated`` event opened at exactly ``effective_date``.

    The exemption is same-instant on purpose. A member seated in June and departed
    in August genuinely left that seat, and the sweep must still close it; only a
    departure that coincides with the seating describes a move rather than an exit.
    """
    key = (span.member_id, span.kind, span.discriminator, span.start_biennium)
    return seated_spans.get(key) == effective_date


def _in_biennium(effective_date: date, biennium: str, terms: TermCalendar = CALENDAR_YEAR) -> bool:
    """The date falls within ``biennium``'s term (#598: ``terms``' first to last day)."""
    return terms.start(biennium) <= effective_date <= terms.end(biennium)


def _warn_if_predates(spans: list[TenureSpan], event: SuccessionEvent) -> None:
    """Log an inverted-date event (``effective_date`` before a matching span's ``valid_from``).

    Post window-matching the overlay simply *skips* such an event (it matches no covering span),
    so a malformed date would otherwise apply nothing with no signal (CR finding 10). This makes
    the inversion loud rather than silent; the CLI's member/date validation is the primary guard."""
    for span in spans:
        if span.member_id != event.member_id:
            continue
        if event.kind in (KIND_VACATED, KIND_SEATED) and (
            span.kind != event.seat_kind or span.discriminator != event.seat_discriminator
        ):
            continue
        if event.kind == KIND_SEATED and _opens_after_seating(span, event):
            continue  # predating this span is the shape the lookback applies (usa-wa#282)
        if event.effective_date < span.valid_from:
            logger.warning(
                "operator_event_predates_span",
                extra={
                    "member_id": event.member_id,
                    "kind": event.kind,
                    "effective_date": event.effective_date.isoformat(),
                    "span_valid_from": span.valid_from.isoformat(),
                },
            )
            return


def _split_tail(span: TenureSpan, return_date: date) -> TenureSpan | None:
    """The **second** tenure of a re-entered span: ``[return_date → the original end]``, keyed
    on the return's own biennium so its ``source_id`` is stable across re-drives (the shape
    :attr:`TenureSpan.source_id` already documents — "a post-gap tenure gets a new one").

    ``None`` when the return falls inside the closing span's own start biennium: the tail would
    key to the same ``source_id`` and collide with the head, so the caller leaves the tenure
    whole instead. Openness carries over — a member still serving keeps
    an open second tenure, which is what makes the sitting-senator case (Chapman) correct.

    Its start is ``derived`` (usa-wa#501 D6): the return date is another span's start, not
    a date any source states about this tenure."""
    biennium = span.terms.biennium_on(return_date)
    if biennium == span.start_biennium:
        return None
    return replace(span, start_biennium=biennium, valid_from=return_date, start_basis=BASIS_DERIVED)


def _re_entry_after(
    spans: list[TenureSpan], span: TenureSpan, effective_date: date
) -> TenureSpan | None:
    """A span of the same member that **starts after** ``effective_date`` and inside ``span``\'s
    window — the member came back, and ``span`` is the merged row covering both tenures.

    The condition is deliberately narrow (usa-wa#267). A span already running at the date is
    *not* a re-entry: that is precisely what a death or a resignation ends, so the ordinary
    ``departed`` case (Ramos, #107) is untouched. Only a span whose start post-dates the
    departure is evidence the member returned.

    Never a span on the **same** seat (usa-wa#517 CR 8): a same-seat return is already its
    own span — the builder split it — so there is nothing merged to reopen, and reading it
    as one would mint a second copy of that tail.
    """
    for other in spans:
        if other.member_id != span.member_id:
            continue
        if (other.kind, other.discriminator) == (span.kind, span.discriminator):
            continue  # itself, or a return the builder already split
        if effective_date < other.valid_from and (
            span.valid_to is None or other.valid_from <= span.valid_to
        ):
            return other
    return None


def _is_open_through(span: TenureSpan, effective_date: date) -> bool:
    """A span the ``departed`` sweep should close: it began on/before the date and is still
    open (or overstated past it)."""
    return span.valid_from <= effective_date and (
        span.valid_to is None or span.valid_to > effective_date
    )
