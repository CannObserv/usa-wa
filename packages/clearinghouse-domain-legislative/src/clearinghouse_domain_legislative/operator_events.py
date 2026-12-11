"""Operator succession events (#107) — the operator-attestation overlay store.

Tenure spans are biennium-quantized, so a **mid-biennium** succession (death,
resignation, appointment) after genuine service is invisible to every wire signal:
a departed member stays named + committee-listed in the cumulative wire, so their
span stays ghost-open, and an appointee's span starts at the biennium floor rather
than the appointment date. No wire supplies the intra-biennium dates; operators know
these facts (news-first) and interject them here.

An :class:`OperatorEvent` is **event-shaped** — the operator states what happened
(``departed`` / ``vacated`` / ``seated`` on a date), and the span builders derive the
effects. Three dated kinds, split by scope so a chamber move never touches the party span,
and one term-scoped kind:

- ``departed`` (no seat) — **person-scoped** terminal end: the member stops serving
  entirely, so *every* open span (seat + party + committee) closes at the date. Death,
  full resignation, expulsion. [Ramos: Senate seat + party both end 2025-04-19]
- ``vacated`` (seat) — **seat-scoped** end: *one* named seat's span closes at the date;
  party + committees untouched. A chamber move or a single-seat resignation. [Hunt: her
  House seat ends 2025-06-03 while her party continues]
- ``seated`` (seat) — **seat-scoped** start: one named seat's span opens at the date
  (instead of the term's first day). Appointment, swearing-in. [Hunt: Senate from 2025-06-03]
- ``never_seated`` (no seat; #598 spec § 1.5) — **person- and term-scoped**: listed for a
  term and never served it. ``effective_date`` is the term's first day; the member's spans
  that start and end in it are removed before any other event applies. [Lovick: resigned
  2007-01-05, before the 2007-08 term opened]

A chamber move is thus modeled exactly as ``vacated`` (old seat) + ``seated`` (new seat)
on the same member, each applied by the builder that owns that seat kind. It is archived
under the ``usa_wa_operator`` source: each CLI write also stores the serialized event in
the raw store under its sha256 — so the integrity sweep covers operator facts.
Corrections **append** a new row and stamp the prior one's ``superseded_by_id`` —
provenance is never mutated (#54). An event with no corrected form — a boundary the
member never crossed (#468) — is **retracted** instead: ``retracted_at`` is stamped and
the row stays. A row is superseded or retracted, never both.

The overlay reads only current rows (:func:`current_clause`) on **every** build (the nightly
pipeline re-drives the conformed span builders), so the wire can never win back a corrected
span and a correction is just a new row.
"""

from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    ColumnElement,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    and_,
)
from sqlalchemy.orm import Mapped, mapped_column
from ulid import ULID as _ULID

from clearinghouse_core.db.ulid import ULID
from clearinghouse_core.models import Base, TimestampMixin
from clearinghouse_domain_legislative.span_kinds import SEAT_KINDS  # noqa: F401 (re-export)

# SCHEMA + _new_ulid are defined locally per the domain-model convention, so the module
# owns its table placement. ``registry``, not ``canonical`` (#412 Q1): operator events are
# curated human input, the same kind of state as ``registry.adjudications``, and they
# outlived the canonical tier.
SCHEMA = "registry"


def _new_ulid() -> _ULID:
    return _ULID()


#: The source slug every operator attestation is written under (its raw-store directory).
OPERATOR_SOURCE_SLUG = "usa_wa_operator"

#: Event kinds. ``departed`` (person-scoped) closes every open span for the member;
#: ``vacated`` (seat-scoped) closes one named seat; ``seated`` (seat-scoped) opens one.
KIND_DEPARTED = "departed"
KIND_VACATED = "vacated"
KIND_SEATED = "seated"
#: Person- and TERM-scoped (#598 spec § 1.5): the member was listed for a term and never
#: served it. ``effective_date`` is that term's first day. It removes the member's spans
#: that start and end in the term, before any other event applies. It replaced #546's
#: curated table when a fourth case (Lovick, 2007-08) appeared.
KIND_NEVER_SEATED = "never_seated"
KINDS = (KIND_DEPARTED, KIND_VACATED, KIND_SEATED, KIND_NEVER_SEATED)

#: The seat-scoped kinds carry a ``(seat_kind, seat_discriminator)``; ``departed`` does not.
SEAT_SCOPED_KINDS = (KIND_VACATED, KIND_SEATED)

#: The kinds that CLOSE a tenure. A correction may restate which of these a boundary
#: was — ``departed`` and ``vacated`` are two readings of one roster annotation, "the
#: member left the legislature" against "the member moved seats within it"
#: (usa-wa#363) — but never turn an ending into a beginning, which is a different
#: fact rather than a better reading of the same one. Defined here beside the kinds
#: it partitions so the store (which enforces the rule) and the operator CLI (which
#: refuses a correction that breaks it before reaching the store) read one definition
#: rather than a copy. The roster succession resolver, which reached forward only for
#: a closing, read it too until #471 deleted it. The roster backfill's
#: ``_contradicting_scopes`` (deleted in #412 PR F) was deliberately NOT a consumer: it
#: named the one pair — a ``vacated`` against a live ``departed`` — and needed those
#: specific kinds, not the set (CR 146).
ENDING_KINDS = frozenset({KIND_DEPARTED, KIND_VACATED})

# ``SEAT_KINDS`` — the valid ``seat_kind`` values a seat-scoped event may name — is the
# canonical span-kind subset owned by the builders. It is re-exported from
# :mod:`clearinghouse_domain_legislative.span_kinds` (imported above) so the domain guard
# and the Layer-3 builders share one definition and cannot drift (#114).

#: Reason sub-tags per kind (evidence classification, not behaviour — reasons within a kind
#: apply identically). ``resigned`` is valid for both a whole-legislature ``departed`` and a
#: single-seat ``vacated``; the kind disambiguates. ``defeated`` covers an appointee/incumbent
#: whose seat ends because voters did not (re-)elect them — the ensuing special or general
#: election (Grant-Herriot losing the 2009 LD16 special, usa-wa#152/#144); distinct from a
#: voluntary ``resigned`` or an intra-term chamber ``moved``. On ``departed`` (usa-wa#451) the
#: same ``defeated``, and ``retired`` (did not run), date a legislator leaving the Legislature at
#: a term's end: every span closes, where ``vacated``/``defeated`` closes only the seat — and
#: WSL's next-term listing can carry a leaver forward (Jacobsen, Conway; 2027-28).
DEPARTED_REASONS = ("died", "resigned", "expelled", "defeated", "retired")
VACATED_REASONS = ("moved", "resigned", "defeated")
SEATED_REASONS = ("appointed", "sworn_in")
#: ``resigned`` before the term opened (Lovick 2007; Mulligan 1943); ``refused`` — the
#: chamber refused the seat; ``declined`` — appointed or elected, and never took it.
NEVER_SEATED_REASONS = ("resigned", "refused", "declined")
REASONS = tuple(
    dict.fromkeys(DEPARTED_REASONS + VACATED_REASONS + SEATED_REASONS + NEVER_SEATED_REASONS)
)


def event_source_id(
    member_id: str,
    kind: str,
    effective_date: date,
    *,
    seat_kind: str | None = None,
    seat_discriminator: str | None = None,
) -> str:
    """Deterministic natural-key ``source_id`` for an event — so re-ingesting the same
    attestation is an idempotent upsert, while a corrected date is a *distinct* event
    (superseding the prior one). A seat-scoped event (``seated``/``vacated``) keys on its
    seat; a ``departed`` event (which closes everything) does not."""
    parts = [member_id, kind]
    if kind in SEAT_SCOPED_KINDS:
        parts += [seat_kind or "-", seat_discriminator or "-"]
    parts.append(effective_date.isoformat())
    return ":".join(parts)


class OperatorEvent(Base, TimestampMixin):
    """One operator-attested succession event — the overlay's input unit (#107).

    ``created_at`` (TimestampMixin) is the entry time; ``entered_by`` the operator.
    A ``departed`` row carries no seat (it closes every open span for ``member_id``);
    a ``seated`` row names one seat via ``(seat_kind, seat_discriminator)`` — the same
    ``kind``/discriminator the span builders key on (``chamber-senate`` + LD,
    ``chamber-house`` + ``ld-{n}-position-{p}``, ``committee`` + the WSL id)."""

    __tablename__ = "operator_events"
    __table_args__ = (
        UniqueConstraint("source", "source_id", name="uq_operator_events_natural_key"),
        CheckConstraint(
            f"kind IN ('{KIND_DEPARTED}', '{KIND_VACATED}', '{KIND_SEATED}',"
            f" '{KIND_NEVER_SEATED}')",
            name="ck_operator_events_kind",
        ),
        CheckConstraint(
            # A seat-scoped event (seated/vacated) names a seat; departed must not.
            f"(kind IN ('{KIND_SEATED}', '{KIND_VACATED}')"
            " AND seat_kind IS NOT NULL AND seat_discriminator IS NOT NULL)"
            f" OR (kind IN ('{KIND_DEPARTED}', '{KIND_NEVER_SEATED}')"
            " AND seat_kind IS NULL AND seat_discriminator IS NULL)",
            name="ck_operator_events_seat_shape",
        ),
        CheckConstraint(
            # Superseded or retracted, never both (#468): a superseded row's correction is
            # what stands, so retracting the prior would say nothing about it.
            "superseded_by_id IS NULL OR retracted_at IS NULL",
            name="ck_operator_events_superseded_or_retracted",
        ),
        Index("ix_operator_events_member", "member_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[_ULID] = mapped_column(ULID(), primary_key=True, default=_new_ulid)
    source: Mapped[str] = mapped_column(String(64), nullable=False, default=OPERATOR_SOURCE_SLUG)
    source_id: Mapped[str] = mapped_column(String(256), nullable=False)

    #: WSL member Id — the ``Person.source_id`` under ``usa_wa_legislature``.
    member_id: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    seat_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seat_discriminator: Mapped[str | None] = mapped_column(String(64), nullable=True)
    effective_date: Mapped[date] = mapped_column(Date, nullable=False)
    evidence_url: Mapped[str] = mapped_column(Text, nullable=False)
    entered_by: Mapped[str | None] = mapped_column(String(128), nullable=True)

    #: A correction appends a new row and stamps the prior one here. NULL here is half of
    #: "current" — readers take :func:`current_clause`, which also excludes a retraction.
    superseded_by_id: Mapped[_ULID | None] = mapped_column(
        ULID(),
        ForeignKey(f"{SCHEMA}.operator_events.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: Set when the event is withdrawn with nothing to correct it to (#468) — a boundary
    #: attributed to a member who never crossed it. The row stays; readers skip it.
    retracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def current_clause() -> ColumnElement[bool]:
    """The rows that stand: neither superseded nor retracted. The one definition the
    store's reads and the pipeline's overlay read share, so a third way out of the
    current set cannot reach one reader and not the other."""
    return and_(OperatorEvent.superseded_by_id.is_(None), OperatorEvent.retracted_at.is_(None))
