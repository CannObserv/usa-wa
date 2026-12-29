"""Tenure spans as a stateless transform (#309 part 2): staging → assignments.

The conformed analog of the Postgres-tier Phase-B builders
(``sponsors/build.py``, ``membership/build.py``, deleted in #412 PR F), with one
structural difference: **nothing here writes, so nothing here needs the DB half**.
The old builders' `close_stale_spans` sweep (#83), synthetic-anchor bootstrap and
`load_context_spans` read existed because they mutated a durable table in place;
a conformed model recomputes every span from staging on each run, so a span
the archive no longer asserts is simply absent — retraction-as-absence, which
is the #302 publication contract.

What is imported UNCHANGED, because each guard encodes a production incident:

- the pure engine — ``build_tenure_spans`` (dormancy splits, open-end
  resolution) and ``apply_operator_events`` (#267 departed-split-at-return,
  #272 seated-dates-the-tenure-it-starts, #119 open-synth gate);
- the projections — ``build_sponsor_observations`` (party + Senate seat) and
  ``build_committee_membership_observations``, so no upstream string is
  re-interpreted here;
- the hygiene — ``stale_exclusions_by_biennium`` (#105 departed-but-still-named
  ghosts, with its coverage floor and tail rule), the biennium-scoped operator
  exemption (#145) and the curated artifact denylist (#144).

One hygiene step postdates the retired tier: :func:`with_seatless_exclusions`
(usa-wa#717), which judges the current biennium's stale candidates by the House
seat where the coverage floor switched the screen off. It joins ``stale``
between the screen and the #145 exemption.

Only the plumbing is new: staging rows carry the same facts as the wire under
normalized names, so :func:`sponsor_wire_rows` / :func:`committee_rosters`
restore the shape the projectors consume, and :func:`build_all_spans` applies
the same steps in the same ORDER as ``sponsors/build.py`` did.

**Context spans (#267).** The `departed` split reads a member's return date
off spans of OTHER kinds. The old builder loaded them from Postgres because
each builder wrote separately; here every kind is built in ONE pass, so the
committee AND House spans computed in this run serve as the sponsor build's
context — same information, no cross-builder blindness, and no DB read. With
`chamber-house` landed (increment 3, :mod:`usa_wa_pipeline.conformed.house`)
the seam is complete: Liz Pike's 2,190-day party gap, the incident #267 is
named for, is exactly a member who returned only to a House seat.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import Any

from clearinghouse_core.logging import get_logger
from clearinghouse_domain_legislative.operator_events import KIND_NEVER_SEATED
from clearinghouse_domain_legislative.operator_overlay import (
    SuccessionEvent,
    apply_operator_events,
    due_events,
    from_rows,
    is_due,
    latest_event_biennium_by_member,
    log_departure_misses,
    stale_exempt_members,
)
from clearinghouse_domain_legislative.seat_clipping import Capacity, clip_seat_families
from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE,
    KIND_HOUSE,
    KIND_PARTY,
    KIND_SENATE,
)
from clearinghouse_domain_legislative.tenure_spans import (
    Observation,
    TenureSpan,
    build_tenure_spans,
)
from clearinghouse_domain_legislative.terms import parse_biennium
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.membership.projector import (
    build_committee_membership_observations,
)
from usa_wa_adapter_legislature.roster_pdf.coverage import ROSTER_SOURCE_SLUG
from usa_wa_adapter_legislature.roster_pdf.identity import (
    IDENTITY_WSL,
    ROSTER_IDENTITY_FLOOR,
    Seating,
    resolve_identities,
)
from usa_wa_adapter_legislature.roster_pdf.normalize import RosterRecord
from usa_wa_adapter_legislature.roster_pdf.oracle import (
    OracleViolation,
    unattested_spans,
    verify_pre1991,
)
from usa_wa_adapter_legislature.roster_pdf.projector import build_pre1991_observations
from usa_wa_adapter_legislature.sponsors.artifacts import with_artifact_exclusions
from usa_wa_adapter_legislature.sponsors.projector import build_sponsor_observations
from usa_wa_adapter_legislature.sponsors.roster_hygiene import (
    STALE_MIN_COVERAGE_DEFAULT,
    committee_member_ids_by_biennium,
    seatless_exclusions,
    stale_exclusions_by_biennium,
)
from usa_wa_common.legislative_calendar import WA_TERMS, term_biennium_on
from usa_wa_common.seats import district_number
from usa_wa_pipeline.conformed.adopted import adopt_officers
from usa_wa_pipeline.conformed.crosswalk import merge_map, resolve_merged
from usa_wa_pipeline.conformed.elect import build_elect_spans
from usa_wa_pipeline.conformed.house import build_house_spans
from usa_wa_pipeline.conformed.listed import list_officers
from usa_wa_pipeline.conformed.memberships import apply_memberships
from usa_wa_pipeline.conformed.movers import (
    chamber_moves,
    committee_agencies,
    date_mover_committees,
)
from usa_wa_pipeline.conformed.officers import OfficerReport, build_officer_spans
from usa_wa_pipeline.conformed.presidents import (
    build_ex_officio_chair_spans,
    build_president_spans,
)
from usa_wa_pipeline.conformed.projected import build_projected_spans, confirm_projections
from usa_wa_pipeline.conformed.roles import role_for_span
from usa_wa_pipeline.conformed.span_key import span_key
from usa_wa_pipeline.conformed.windows import apply_windows, edge_windows
from usa_wa_pipeline.conformed.wire import committee_rosters, sponsor_wire_rows
from usa_wa_pipeline.stubs import named

logger = get_logger(__name__)

#: The WSL archive: numeric member ids, 1991-.
SOURCE = WSL_SOURCE_SLUG

#: The roster-PDF source: minted `<fold>:<first-session-year>` identities,
#: pre-1991. A DISJOINT identity space sharing the same assignments table.
ROSTER_SOURCE = ROSTER_SOURCE_SLUG

#: The kinds each build step owns. `chamber-house` is delegated to
#: :mod:`usa_wa_pipeline.conformed.house` — a Layer-3b composition, not a
#: sponsor projection — but built here so it can serve as #267 context.
SPONSOR_KINDS = frozenset({KIND_PARTY, KIND_SENATE})
COMMITTEE_KINDS = frozenset({KIND_COMMITTEE})

ASSIGNMENT_SCHEMA = {
    "entity_id": "VARCHAR",
    "member_id": "VARCHAR",
    "source": "VARCHAR",
    "role_key": "VARCHAR",
    "span_kind": "VARCHAR",
    "span_discriminator": "VARCHAR",
    "span_start_biennium": "VARCHAR",
    "span_end_biennium": "VARCHAR",
    "valid_from": "DATE",
    "valid_to": "DATE",
    "is_active": "BOOLEAN",
    # The row's own name (usa-wa#370): the five structural fields above it,
    # serialized once by the producer so power-map#490's applier and this tier
    # cannot disagree about how they become one string.
    "span_key": "VARCHAR",
    # usa-wa#501 (assignments 1.8.0), appended so a positional reader keeps its
    # columns: where each boundary's date came from (#369), how precisely it is
    # known (#360 increment 2), and how the tenure holds its role (#362).
    "start_basis": "VARCHAR",
    "end_basis": "VARCHAR",
    "valid_from_latest": "DATE",
    "valid_to_earliest": "DATE",
    "membership_type": "VARCHAR",
}
ASSIGNMENT_COLUMNS = list(ASSIGNMENT_SCHEMA)


@dataclass(frozen=True)
class SpanInputs:
    """Everything the span transform reads: two staging row sets plus the
    curated operator events (the one input with no raw-store origin — human
    succession decisions, read from Postgres)."""

    sponsors: list[dict[str, Any]]
    committee_members: list[dict[str, Any]]
    events: list[Any] = field(default_factory=list)
    #: Roster-PDF member-years — the #228 deepening input (see
    #: :func:`deepening_observations`). Leaving it empty under a live sponsor
    #: corpus is refused rather than silently re-asserting the shallow
    #: 1991-start keys (CR 57): by :func:`build_all_spans` when the deepening is
    #: derived, and by :func:`roster_resolution` — the door the models and the
    #: probe actually open — when it is stated (CR 76).
    roster: list[dict[str, Any]] = field(default_factory=list)
    #: SOS legislative-results rows — the ballot that positions a House seat
    #: (#101). Refused empty under a live sponsor corpus for the same reason.
    sos_results: list[dict[str, Any]] = field(default_factory=list)
    #: #140: the results archive's House general candidacies (``stg_sos_archive_house``), the
    #: ballot for the WSL era's generals before 2008. Refused empty under a corpus reaching
    #: 1991-92, for the same reason.
    sos_archive: list[dict[str, Any]] = field(default_factory=list)
    #: #600's first evidence for a member-elect: each member's first archived WSL listing
    #: (``stg_wsl_first_seen``) and the archived election JSON (``stg_sos_election``).
    #: Empty builds no member-elect, never a guessed window.
    first_seen: list[dict[str, Any]] = field(default_factory=list)
    elections: list[dict[str, Any]] = field(default_factory=list)
    #: #650's committee officers (``stg_wsl_committee_officers``), and the committee roster
    #: (``stg_wsl_committees``) they are refused against when it omits their committee.
    #: Empty builds no officer.
    committee_officers: list[dict[str, Any]] = field(default_factory=list)
    committees: list[dict[str, Any]] = field(default_factory=list)
    #: #675's adopted officers (``stg_journal_committee_officers``): what each day-one
    #: Journal prints, names only. Joined to ids against ``sponsors`` and ``committees``
    #: inside the build, so every job that rebuilds the spans joins them alike.
    journal_officers: list[dict[str, Any]] = field(default_factory=list)
    #: #678's listed officers (``stg_directory_committee_officers``): what each telephone
    #: directory edition prints, names only, joined inside the build as the Journals are.
    directory_officers: list[dict[str, Any]] = field(default_factory=list)
    #: #479's Presidents of the Senate (``stg_roster_officers``): the members PDF's table, one
    #: row per holder per session. Empty builds no President and no ex-officio chair.
    roster_officers: list[dict[str, Any]] = field(default_factory=list)
    #: #695's presiding Presidents (``stg_journal_presiding_officers``): one per day-one
    #: Senate Journal, opening a biennium the table prints no session of (H1).
    journal_presiding: list[dict[str, Any]] = field(default_factory=list)
    #: #676's projected officers (``stg_caucus_committee_officers``): what each caucus
    #: Committee-on-Committees revision prints, names only, joined inside the build to the
    #: next biennium's listing. Empty builds no projected officer.
    caucus_officers: list[dict[str, Any]] = field(default_factory=list)


def seatings_from_sponsors(rows: list[dict[str, Any]]) -> list[Seating]:
    """Staging sponsor rows → per-YEAR seatings, the identity resolve's index.

    Ported exactly from ``roster_pdf.backfill.load_seatings`` (deleted in #412
    PR F), including its rule
    that a biennium's roster attests to BOTH of its years (a succession
    boundary is dated in one of them).
    """
    seatings: list[Seating] = []
    for row in rows:
        district = district_number(row.get("district"))
        biennium = row.get("biennium")
        if district is None or not biennium:
            continue
        start = int(str(biennium).split("-")[0])
        chamber = "senate" if row.get("agency") == "Senate" else "house"
        for year in (start, start + 1):
            seatings.append(
                Seating(
                    member_id=str(row.get("member_id")),
                    chamber=chamber,
                    district=district,
                    year=year,
                    surname=row.get("last_name") or "",
                    given_name=row.get("first_name") or "",
                )
            )
    return seatings


def roster_records(rows: list[dict[str, Any]]) -> list[RosterRecord]:
    """Staging roster rows → :class:`RosterRecord`s for the resolve step.

    ``page_number`` is reconstructed as ``0``: staging drops it as a layout
    artifact, and neither the identity resolve nor the pre-1991 projection
    reads it (verified) — only the parser that produced it did.
    """
    records: list[RosterRecord] = []
    malformed = 0
    for row in rows:
        try:
            records.append(
                RosterRecord(
                    district=int(row["district"]),
                    chamber=str(row["chamber"]),
                    year=int(row["year"]),
                    order=int(row["order"]),
                    name=str(row["name"]),
                    party_token=str(row.get("party_token") or ""),
                    annotation=row.get("annotation"),
                    page_number=0,
                )
            )
        except (KeyError, TypeError, ValueError):
            # report-don't-drop belongs to the parser; a malformed staging row
            # here is a staging bug the roster key tests catch, not a fact —
            # but it must still leave a trace, never a bare `continue` (CR 63).
            malformed += 1
    if malformed:
        logger.warning(
            "roster_records_malformed",
            extra={"malformed": malformed, "kept": len(records)},
        )
    return records


@dataclass(frozen=True)
class RosterResolution:
    """One resolve of the roster corpus, partitioned by disposition.

    The pre-1991 corpus feeds **two** span families and the resolve is the
    expensive part (~8,600 records), so it runs once and both halves come from
    the same report — resolving twice would also give the halves a chance to
    disagree about who is WSL-joined.

    - :attr:`joined` — the #228 deepening: observations for identities the
      resolve bound to a WSL member id, merged into the WSL family's build so a
      crossing member emits ONE span at its true start (the #97 collapse shape).
    - :attr:`minted` — the roster family's own: identities with no WSL
      counterpart, keyed ``<fold>:<first-session-year>`` in the roster source
      space.
    """

    joined: list[Observation]
    minted: list[Observation]
    #: Every parsed record, refused groups included — the seat-listing index the
    #: §5 truncation bound needs, and the oracle's partition denominator.
    records: list[RosterRecord]
    #: Each resolved pre-1991 record → the member id its spans carry (the WSL id for a
    #: joined identity, the roster key for a minted one): what the annotation windows
    #: (#501 D6a) read to find the span a clause dates.
    members: dict[RosterRecord, str] = field(default_factory=dict)


def roster_resolution(
    roster: list[dict[str, Any]], sponsors: list[dict[str, Any]]
) -> RosterResolution:
    """Staging rows → the resolved, oracle-checked pre-1991 projection.

    Ported from ``roster_pdf.build.build_pre1991`` steps 1–3 and
    ``roster_pdf.deepening``: same resolve, same projection, same acceptance
    oracle — but over staging rows, so no provenance-table read and no WSL
    re-pull. The oracle is imported unchanged and runs **before** anything is
    built, exactly as the Postgres tier ran it before anything was written:

    - partition exactness and person-side Senate simultaneity
      (``verify_pre1991``);
    - the party vocabulary — an edition introducing an unclassified
      abbreviation aborts rather than publishing a member with no party.

    Raises :class:`ValueError` on **either** route to an empty deepening under a
    live sponsor corpus, because this is the single door both production callers
    open (CR 76):

    - no roster rows at all (CR 57). :func:`build_all_spans` refuses this too,
      but only when ``extra_observations is None`` — and no production caller
      passes ``None``: :func:`build_families` hands it
      :attr:`RosterResolution.joined` so the ~8,600-record resolve runs once for
      two families. That guard therefore sat on a door production never opens.
    - roster rows that **none parsed** (CR 67), the upstream-rename shape.

    Both publish shallow 1991-start spans (the #97 collapse) while the row count barely moves,
    so the publish shrink gate sees nothing (and the parity probe that once ran afterward
    retired in #412 PR E). An empty *corpus* is not this case: with no sponsors there is nothing
    to deepen, which is the hermetic build.
    """
    if not roster:
        if sponsors:
            raise ValueError(
                f"the #228 deepening needs the roster tier: 0 roster rows under a corpus of "
                f"{len(sponsors)} sponsor rows, which would publish shallow 1991-start spans. "
                "Pass roster rows, or call build_all_spans with an explicit "
                "extra_observations to state the deepening."
            )
        return RosterResolution(joined=[], minted=[], records=[])
    records = roster_records(roster)
    if not records:
        raise ValueError(
            f"the #228 deepening parsed 0 records from {len(roster)} roster rows — every "
            "one malformed, so the roster staging shape changed. Publishing now would "
            "re-assert shallow 1991-start spans. (The count is carried here rather than "
            "left to the roster_records_malformed warning: under a dbt build, where this "
            "raise fires, that warning is invisible — see docs/PIPELINE.md.)"
        )
    report = resolve_identities(records, seatings=seatings_from_sponsors(sponsors))
    verify_pre1991(
        report.identities,
        [r for r in records if r.year < ROSTER_IDENTITY_FLOOR],
        refused_records=sum(len(ref.records) for ref in report.refused),
    )
    projection = build_pre1991_observations(report.identities, records)
    if projection.unrecognized_parties:
        raise OracleViolation(
            f"unrecognized party tokens: {dict(projection.unrecognized_parties)} — a new "
            "edition introduced an abbreviation nobody has classified"
        )
    joined_members = {i.wsl_member_id for i in report.identities if i.disposition == IDENTITY_WSL}
    members = {
        record: str(identity.wsl_member_id or identity.key)
        for identity in report.identities
        for record in identity.records
    }
    return RosterResolution(
        joined=[o for o in projection.observations if o.member_id in joined_members],
        minted=[o for o in projection.observations if o.member_id not in joined_members],
        records=records,
        members=members,
    )


def deepening_observations(
    roster: list[dict[str, Any]], sponsors: list[dict[str, Any]]
) -> list[Observation]:
    """The #228 deepening alone — :attr:`RosterResolution.joined`.

    Kept for callers that build only the WSL family; a build wanting both
    families should call :func:`roster_resolution` once and pass its halves.
    """
    return roster_resolution(roster, sponsors).joined


def build_roster_spans(
    resolution: RosterResolution,
    *,
    events: list[Any],
    current_biennium: str,
    as_of: date,
    context_spans: list[TenureSpan] | None = None,
    applied_never_seated: set[SuccessionEvent] | None = None,
) -> list[TenureSpan]:
    """The roster family: pre-1991 tenure for the MINTED identities.

    The conformed analog of ``roster_pdf.build.build_pre1991``'s emission half,
    minus everything that existed to mutate Postgres — minting Persons,
    retiring unasserted rows and Persons, the anchor bootstrap, the citation
    writes. A recomputed transform expresses all of that as absence.

    What is kept, because each is a guard rather than a write:

    - the **operator overlay**, scoped to this family's own members. Every
      pre-1991 span is this builder's, so the roster's 922 dated mid-term
      boundaries take effect here or nowhere (#226) — without it a resignation
      dated June 1930 leaves the span ending at its biennium floor.
    - the **unattested-span check**: the overlay can *synthesize* a span, and a
      synthesized one names a seat the edition never listed. The Postgres tier
      aborted rather than emit it citing an edition that never listed the
      member; absent citations here, it still means the build inferred a seat
      from an event, which the roster cannot attest.

    ``context_spans`` (#267) are read-only spans of OTHER kinds used to find a
    departed member's return. In the Postgres tier they came from a DB read; in
    one pass they are the WSL family built alongside. They can only match when
    a minted identity holds an other-kind span — none do today (the WSL family
    keys on numeric member ids), but `chamber-house` from the facts-seats port
    will be the first that could, so the seam is wired rather than assumed shut.
    """
    if not resolution.minted:
        return []
    members = {o.member_id for o in resolution.minted}
    # Scoped to this family's members, mirroring the adapter: matching is by
    # member_id anyway, so an unscoped overlay reads thousands of WSL-era rows
    # to apply none of them.
    scoped = [e for e in due_events(from_rows(events), as_of) if e.member_id in members]
    built = build_tenure_spans(resolution.minted, current_biennium=current_biennium, terms=WA_TERMS)
    spans = apply_operator_events(
        built,
        scoped,
        current_biennium=current_biennium,
        as_of=as_of,
        owned_kinds=set(SPONSOR_KINDS),
        terms=WA_TERMS,
        context_spans=context_spans or [],
        applied_never_seated=applied_never_seated,
        # #586: a seating the edition never listed stays a logged drop here. Minted, it
        # would trip the unattested-span check below and abort the build.
        mint_closed_seatings=False,
    )
    if unattested := unattested_spans(spans, built):
        raise OracleViolation(
            "the operator overlay synthesized a span in the roster family, which the "
            "edition never listed — it would publish a seat inferred from an event "
            f"alone: {sorted(s.source_id for s in unattested)[:5]}"
        )
    return sorted(spans, key=lambda s: (s.member_id, s.kind, s.discriminator, s.start_biennium))


def build_all_spans(
    inputs: SpanInputs,
    *,
    current_biennium: str,
    as_of: date,
    stale_min_coverage: float = STALE_MIN_COVERAGE_DEFAULT,
    extra_observations: list[Observation] | None = None,
    house_spans: list[TenureSpan] | None = None,
    roster_members: Collection[str] = frozenset(),
    applied_never_seated: set[SuccessionEvent] | None = None,
) -> list[TenureSpan]:
    """Every span this module owns, in the Postgres tier's own order.

    Committee spans build FIRST, then House, so both serve as the sponsor
    build's ``context_spans`` (#267) — see the module docstring.

    ``roster_members`` are the minted identities the roster family holds
    (usa-wa#460). Their events are :func:`build_roster_spans`' to apply, and
    no WSL-family span can match one, so every overlay here dropped them as a
    logged miss — 54 of the 90 inert seatings #282 measured. They are dropped
    before any overlay instead. Only a member another family OWNS goes: an id
    no family holds still reaches the overlays, whose miss is the signal. The
    caller states it (:func:`build_families`, from the resolve it already ran);
    a build that derives its own deepening derives no roster members, so it
    keeps the noise.

    A ``departed`` miss is reported **per family**, not per overlay (usa-wa#466):
    the event is person-scoped, so the committee overlay misses a senator who sits
    on no committee at the date and the House overlay misses every senator, while
    the sponsor overlay closed the seat and party. Each overlay adds what it
    applied to one tally, and only an event none applied is logged — as
    ``operator_departed_already_closed`` when the tenure already ended there. A
    stated ``house_spans`` ran its overlay elsewhere, so its departures reach no
    tally; one it closed reads as ``already_closed`` against the family.

    ``as_of`` (usa-wa#617) is the day the build stands on. An event not yet due on it is
    dropped once, here, before ANY read: the overlays, the #145 stale exemption and the
    #490 chamber moves all see the due events only, so a pending one moves nothing and
    is no miss. ``build_house_spans`` drops it the same way from the raw events.

    Raises ``ValueError`` when the #228 deepening would be derived from an
    **empty** roster under a non-empty sponsor corpus (CR 57). That combination
    silently re-asserts shallow 1991-start spans (the #97 collapse shape), and
    nothing downstream can catch it: the publish shrink gate compares row
    counts, which barely move when the key set shifts (and the parity probe that
    once ran after publish retired in #412 PR E). Pass ``extra_observations`` — ``[]`` included — to
    state the deepening instead of deriving it.
    """
    if roster_members:
        inputs = replace(
            inputs, events=[e for e in inputs.events if e.member_id not in roster_members]
        )
    events = due_events(from_rows(inputs.events), as_of)
    rosters = committee_rosters(inputs.committee_members)
    roster_map = sponsor_wire_rows(inputs.sponsors)
    if extra_observations is None and inputs.sponsors and not inputs.roster:
        raise ValueError(
            "the #228 deepening needs the roster tier: SpanInputs.roster is empty under a "
            f"corpus of {len(inputs.sponsors)} sponsor rows, which would publish shallow "
            "1991-start spans. Pass roster rows, or extra_observations to state the "
            "deepening explicitly."
        )
    extras = (
        list(extra_observations)
        if extra_observations is not None
        else deepening_observations(inputs.roster, inputs.sponsors)
    )

    applied_departures: set[SuccessionEvent] = set()
    committee_spans = apply_operator_events(
        build_tenure_spans(
            build_committee_membership_observations(rosters),
            current_biennium=current_biennium,
            terms=WA_TERMS,
        ),
        events,
        current_biennium=current_biennium,
        as_of=as_of,
        owned_kinds=set(COMMITTEE_KINDS),
        terms=WA_TERMS,
        # usa-wa#633 CR 3: a minted committee row is cited by that committee's roster for
        # the term, so only a span on that committee attests the seating.
        attest_by_seat=True,
        applied_departures=applied_departures,
        applied_never_seated=applied_never_seated,
    )
    # House SECOND: it needs no other family, and both it and the committee
    # spans are #267 context for the sponsor build below. `house_spans` is the
    # same deliberate seam `extra_observations` is — passing it, `[]` included,
    # STATES the family rather than deriving it from the ballot archive.
    house = (
        list(house_spans)
        if house_spans is not None
        else build_house_spans(
            sponsors=inputs.sponsors,
            committee_members=inputs.committee_members,
            sos_results=inputs.sos_results,
            sos_archive=inputs.sos_archive,
            events=inputs.events,
            current_biennium=current_biennium,
            as_of=as_of,
            stale_min_coverage=stale_min_coverage,
            context_spans=committee_spans,
            applied_departures=applied_departures,
            applied_never_seated=applied_never_seated,
        )
    )
    # usa-wa#490: WSL lists a chamber-mover on both chambers' committees for the
    # whole biennium; the move dates them, ending the House ones with the House seat.
    committee_spans = date_mover_committees(
        committee_spans,
        chamber_moves(roster_map, events),
        committee_agencies(inputs.committee_members),
        house_spans=house,
    )

    # #105 stale-row exclusion, then the #145 biennium-scoped operator
    # exemption, then the #144 artifact denylist as a hard union — the same
    # order as sponsors/build.py, where each step's rationale lived (git history
    # since #412 PR F).
    committee_ids = committee_member_ids_by_biennium(rosters)
    stale = stale_exclusions_by_biennium(roster_map, committee_ids, min_coverage=stale_min_coverage)
    stale = with_seatless_exclusions(
        stale, roster_map, committee_ids, house=house, current_biennium=current_biennium
    )
    latest_event_biennium = latest_event_biennium_by_member(events, terms=WA_TERMS)
    exclusions = {
        biennium: (ids - stale_exempt_members(latest_event_biennium, biennium))
        for biennium, ids in stale.items()
    }
    exclusions = with_artifact_exclusions(exclusions)

    observations = build_sponsor_observations(roster_map, exclusions) + extras
    sponsor_spans = apply_operator_events(
        build_tenure_spans(observations, current_biennium=current_biennium, terms=WA_TERMS),
        events,
        current_biennium=current_biennium,
        as_of=as_of,
        owned_kinds=set(SPONSOR_KINDS),
        terms=WA_TERMS,
        context_spans=[*committee_spans, *house],
        # usa-wa#633 CR 2: the exclusions before the #145 exemption. A seating the
        # exemption is granted for would otherwise attest itself through the party span
        # the exemption builds from the ghost row.
        stale_by_biennium=stale,
        applied_departures=applied_departures,
        applied_never_seated=applied_never_seated,
    )
    spans = sorted(
        [*committee_spans, *house, *sponsor_spans],
        key=lambda s: (s.member_id, s.kind, s.discriminator, s.start_biennium),
    )
    log_departure_misses(events, applied=applied_departures, spans=spans, as_of=as_of)
    return spans


def with_seatless_exclusions(
    stale: dict[str, set[str]],
    roster_map: dict[str, list[dict[str, Any]]],
    committee_ids: dict[str, set[str]],
    *,
    house: list[TenureSpan],
    current_biennium: str,
) -> dict[str, set[str]]:
    """``stale`` plus the current biennium's seatless House listings (usa-wa#717).

    At the term flip WSL's committee rosters are the outgoing ones carried forward, so the
    newcomers sit on none and coverage falls under the #105 floor: the stale screen returns
    nothing, and a long-gone member's listing (Kilduff, 2027-28) re-opened her party span with
    no seat. ``seatless_exclusions`` judges the same committee-absent candidates by the House
    seat instead of the floor; the House family is built first, from the ballot, so it is the
    second signal. The excluded rows join ``stale`` before the #145 exemption, so an
    operator-touched member keeps their row and the overlay's attestation input (#633 CR 2)
    sees them as the screen's own.

    **The current biennium only.** In history a seatless House party span is a mid-term
    appointee the ballot-built family cannot seat (ten since 1991, every one appointed), never
    a ghost, so no closed term is read. Where the floor clears, the screen already excludes
    every such row and nothing changes.
    """
    term = (WA_TERMS.start(current_biennium), WA_TERMS.end(current_biennium))
    seated = {
        s.member_id
        for s in house
        if s.kind == KIND_HOUSE
        and s.valid_from <= term[1]
        and (s.valid_to is None or s.valid_to >= term[0])
    }
    seatless = seatless_exclusions(
        roster_map, committee_ids, biennium=current_biennium, house_seated_ids=seated
    )
    screened = stale.get(current_biennium, set())
    if not seatless - screened:
        return stale
    # only what the floor let through: the screen's own exclusions are logged by the screen
    logger.info(
        "stale_exclusion_seatless",
        extra={"biennium": current_biennium, "member_ids": sorted(seatless - screened)},
    )
    return {**stale, current_biennium: screened | seatless}


def current_biennium(*, today: date | None = None) -> str:
    """The biennium whose spans stay open: ``USA_WA_BIENNIUM`` (a scoped rebuild's
    pin), else the TERM biennium of today (``legislative_calendar.term_biennium_on``).

    One rule for the ``assignments`` model and both probes that rebuild its
    spans (CR 1): the biennium decides which spans stay open, so a probe that
    read it differently would audit a build that never published. It is the term
    clock, never the filing window the harvests target (#597): legislators serve
    past the first Monday in December, and ``organizations.active`` shares this
    clock so INV1 cannot fire on a rollover.
    """
    return os.environ.get("USA_WA_BIENNIUM") or term_biennium_on(today or datetime.now(UTC).date())


def as_of_date(*, today: date | None = None) -> date:
    """The day the build stands on (usa-wa#617): an operator event not yet due on it
    (``operator_overlay.is_due``) waits for the first build that reaches its date.

    Read beside :func:`current_biennium` and from the same pin, so the model and both
    probes agree on it as on the biennium (CR 1). Unpinned it is today. Pinned with
    ``USA_WA_BIENNIUM`` it is the later of today and the pinned biennium's first term day:
    a build pinned ahead (#599's flip build, ``scripts/rollover-rehearsal.sh``, #451)
    predicts that term's first nightly, so the endings dated the day before it must be
    due in it. A pin to a past biennium never winds the events back.
    """
    today = today or datetime.now(UTC).date()
    return max(today, WA_TERMS.start(current_biennium(today=today)))


def without_future_bienniums(inputs: SpanInputs, *, current_biennium: str) -> SpanInputs:
    """``inputs`` minus every WSL row from a biennium AFTER ``current_biennium`` (#135).

    Staging stages every wire the raw store holds, and :func:`build_tenure_spans` keeps open
    only the run that reaches the current biennium. So a next-biennium sponsor wire — an early
    capture, a harvest under a stale ``USA_WA_BIENNIUM`` — would close every returning member's
    span at the NEW biennium's end and publish a newcomer's before it starts. Until the rollover
    makes it current it is not an observation. A row whose biennium does not parse is kept:
    judging it is not this guard's job.

    **Spans only.** Four other readers take every staged biennium. The WSL harvest lands the
    next biennium nightly once WSL publishes it (#599; 2027-28 from 2026-11-24), and a write-free
    build with the 2027-28 wires staged measured each of them, all accepted as recording what WSL
    states:

    - the registrar's ``load_sponsor_keys`` mints a person per staged sponsor: each newcomer
      (2027-28: one, 35476, measured 2026-11-24) gets a ``persons`` row with no assignment
      until the rollover makes the biennium current;
    - ``persons`` name survivorship: no incumbent's row changed;
    - ``organizations`` (the committee rosters): ``last_biennium`` reads the next biennium for
      every committee it lists, while ``active`` (equality with the current biennium) is
      unchanged;
    - ``citations``: persons and committees gain the next biennium's wires as attestations.
      Of the assignments only a member-elect (#600) cites one, its own biennium's sponsor
      wire: an open span carries the current biennium as its ``span_end_biennium``, so
      ``newest_biennium`` never extends it.

    The member-elect builder (``conformed.elect``) reads the inputs before this guard: the
    listing that names a member-elect IS the next biennium's.

    Logged at INFO: from the night WSL publishes until the rollover the exclusion is routine.
    The ``assignments`` model's log reaches nobody (see there); ``registry_coverage`` runs this
    same sequence under the job harness, which is where the line lands.
    """
    ceiling = parse_biennium(current_biennium)[0]
    future: Counter[str] = Counter()

    def _current_or_past(row: dict[str, Any]) -> bool:
        biennium = str(row.get("biennium"))
        try:
            start = parse_biennium(biennium)[0]
        except ValueError:
            return True
        if start > ceiling:
            future[biennium] += 1
            return False
        return True

    kept = replace(
        inputs,
        sponsors=[r for r in inputs.sponsors if _current_or_past(r)],
        committee_members=[r for r in inputs.committee_members if _current_or_past(r)],
        committee_officers=[r for r in inputs.committee_officers if _current_or_past(r)],
        journal_officers=[r for r in inputs.journal_officers if _current_or_past(r)],
        directory_officers=[r for r in inputs.directory_officers if _current_or_past(r)],
    )
    if future:
        logger.info(
            "spans_future_bienniums_excluded",
            extra={
                "current_biennium": current_biennium,
                "bienniums": sorted(future),
                "rows": sum(future.values()),
            },
        )
    return kept


def without_non_legislator_committee_rows(inputs: SpanInputs) -> SpanInputs:
    """``inputs`` minus every committee-roster row whose member is in no sponsor roster
    that biennium (#469).

    A committee seat is a legislator's, and the sponsor roster is the archive's list of
    the biennium's legislators. WSL also lists the Lt. Governor on Senate Rules — ex
    officio, as its chair — but only Brad Owen (321), only 1999-00 through 2011-12, and
    under his old senator record ("Senator Owen", LD 35), with no title field to say
    so. Those rows published a 1999–2012 "Member" span for a non-legislator: the wrong
    role over the wrong years (he held the office 1997–2017), which no later Lt.
    Governor carries. The office is #479's to model from a source that covers it.

    The test is structural — a ``(biennium, member_id)`` pair absent from the sponsor
    corpus — never a name or title string, and chamber-agnostic (a member who changed
    chambers mid-biennium is still a legislator). A biennium with NO sponsor rows is
    kept: there is nothing to judge it against, and a degraded harvest retracting every
    membership is the shrink gate's to catch.

    **Spans only**, like :func:`without_future_bienniums`: staging keeps the wire as it
    is, and ``citations`` still cites the person and the committee at it. Logged at
    INFO because the corpus carries the 321 rows every night; the member list is the
    signal a new one arrived.
    """
    sponsored = {(str(r.get("biennium")), str(r.get("member_id"))) for r in inputs.sponsors}
    judged = {biennium for biennium, _ in sponsored}
    dropped: Counter[str] = Counter()

    def _legislator(row: dict[str, Any]) -> bool:
        biennium, member = str(row.get("biennium")), str(row.get("member_id"))
        if biennium not in judged or (biennium, member) in sponsored:
            return True
        dropped[member] += 1
        return False

    kept = replace(
        inputs, committee_members=[r for r in inputs.committee_members if _legislator(r)]
    )
    if dropped:
        logger.info(
            "spans_non_legislator_committee_rows_excluded",
            extra={"members": sorted(dropped), "rows": sum(dropped.values())},
        )
    return kept


def build_families(
    inputs: SpanInputs,
    *,
    current_biennium: str,
    as_of: date,
    window_counts: Counter | None = None,
    never_seated_stale: list[SuccessionEvent] | None = None,
    elect_counts: Counter | None = None,
    officer_report: OfficerReport | None = None,
) -> dict[str, list[TenureSpan]]:
    """Both span families, keyed by source — the one sequence every caller runs.

    The ``assignments`` model, ``parity_spans`` and ``registry_coverage`` (#412
    PR B) each built this by hand. ONE resolve of the roster corpus feeds both
    families: the WSL-joined half deepens the sponsor build (#228), the minted
    half IS the roster family. Resolving twice would double the cost and let the
    halves disagree about who is WSL-joined. The roster family's
    ``context_spans`` are the WSL family's (#267): the only other-kind spans a
    minted identity could hold; the minted identities' events, in turn, are
    the roster family's alone (usa-wa#460). Rows from a biennium after the
    current one are dropped first (:func:`without_future_bienniums`, #135), so
    no span is built from one — the guard's reach ends at the spans; see there.
    So are committee rows for a member no sponsor roster lists that biennium
    (:func:`without_non_legislator_committee_rows`, #469). After every overlay and
    before the clip, the roster's annotation windows date observed edges
    (``conformed.windows``, #501 D6a), the curated substitute tenures are marked
    (``conformed.memberships``, #501 D5). A term a member never served is removed
    by the overlays' ``never_seated`` attestation (#598 spec § 1.5, which retired #546's
    curated table) — spans, never rows: the projector has already read every row as a
    #517 interlude. One set collects the attestations either family applied; one that
    neither did is stale, and a caller that refuses it passes ``never_seated_stale``.

    The member-elects (``conformed.elect``, #600) join the WSL family last. They are read
    from the inputs BEFORE the future-biennium guard, because the listing that names a
    member-elect is the next biennium's; they are dated, so no window or membership moves
    them, and outside ``SINGLE_HOLDER_KINDS``, so the clip never reads one.

    The committee officers (``conformed.officers``, #650) join the WSL family after the
    memberships are final: each officer span is clamped to its holder's ``committee`` span on
    the same committee, so a departure or a chamber move that ends the membership ends the
    title. A caller that reports passes ``officer_report`` for the refusals. The day-one
    Journals' adoptions (``conformed.adopted``, #675) are joined to ids here and folded into
    the same build, so an adoption and the sightings of one tenure are one span.

    The projected officers (``conformed.projected``, #676) are read, like the member-elects,
    BEFORE the future-biennium guard: a caucus proposal names the next biennium's committees
    and members. They join the WSL family after the officers, each matched to the officer
    role its chamber adopts once a day-one Journal is read (``confirm_projections``), and are
    dated, so no window, membership or clip moves them.

    The Presidents of the Senate (``conformed.presidents``, #479) join last, each in the
    family their person is keyed in, with the Senate Rules chair they hold ex officio in each
    biennium a directory or a day-one Journal prints it. Their sessions are the members PDF's,
    so a session after the current biennium builds nothing; their edges are the term's, or
    curated where the table dates one, so no window, membership or clip moves them. A
    biennium the table prints no session of opens on its day-one Journal's presiding
    President instead (#695), dated at the day presided.

    ``as_of`` (:func:`as_of_date`, usa-wa#617) reaches both families, each of which drops
    the events not yet due on it; those are logged here, once. The member-elects read every
    event, and a ``never_seated`` is never deferred.

    WSL's name-blanked stubs (#755) are screened first, from the sponsor listing and the
    first-seen sightings alike (:func:`usa_wa_pipeline.stubs.named`): a stub is no listing,
    so it seats no one, makes no one a legislator for #469's test and evidences no
    member-elect. Staging keeps the wire as it is.
    """
    inputs = replace(inputs, sponsors=named(inputs.sponsors), first_seen=named(inputs.first_seen))
    pending = [e for e in from_rows(inputs.events) if not is_due(e, as_of)]
    if pending:
        logger.info(
            "operator_events_pending",
            extra={
                "as_of": as_of.isoformat(),
                "events": sorted(
                    f"{e.member_id} {e.kind} {e.effective_date.isoformat()}" for e in pending
                ),
            },
        )
    elect = build_elect_spans(
        sponsors=inputs.sponsors,
        sos_results=inputs.sos_results,
        first_seen=inputs.first_seen,
        elections=inputs.elections,
        events=inputs.events,
        counts=elect_counts,
    )
    officer_report = officer_report if officer_report is not None else OfficerReport()
    projected = build_projected_spans(
        inputs.caucus_officers,
        sponsors=inputs.sponsors,
        committees=inputs.committees,
        report=officer_report.projected,
    )
    inputs = without_future_bienniums(inputs, current_biennium=current_biennium)
    inputs = without_non_legislator_committee_rows(inputs)
    resolution = roster_resolution(inputs.roster, inputs.sponsors)
    applied_never_seated: set[SuccessionEvent] = set()
    spans = build_all_spans(
        inputs,
        current_biennium=current_biennium,
        as_of=as_of,
        extra_observations=resolution.joined,
        roster_members={o.member_id for o in resolution.minted},
        applied_never_seated=applied_never_seated,
    )
    roster_spans = build_roster_spans(
        resolution,
        events=inputs.events,
        current_biennium=current_biennium,
        as_of=as_of,
        context_spans=spans,
        applied_never_seated=applied_never_seated,
    )
    # The roster's month/year/election dates, after every overlay and before the clip
    # (#501 D6a): an observed edge a clause dates becomes that window.
    families, counts = apply_windows(
        {SOURCE: spans, ROSTER_SOURCE: roster_spans}, edge_windows(resolution.members)
    )
    # A model's log reaches nobody; a caller that reports passes a Counter (CR 7).
    if window_counts is not None:
        window_counts.update(counts)
    families = apply_memberships(families)
    stale = [
        e
        for e in from_rows(inputs.events)
        if e.kind == KIND_NEVER_SEATED and e not in applied_never_seated
    ]
    for event in stale:
        logger.warning(
            "operator_never_seated_no_span",
            extra={
                "member_id": event.member_id,
                "effective_date": event.effective_date.isoformat(),
            },
        )
    if never_seated_stale is not None:
        never_seated_stale.extend(stale)
    officers = build_officer_spans(
        inputs.committee_officers,
        sponsors=inputs.sponsors,
        committees=inputs.committees,
        memberships=families[SOURCE],
        current_biennium=current_biennium,
        adopted=adopt_officers(
            inputs.journal_officers,
            sponsors=inputs.sponsors,
            committees=inputs.committees,
            report=officer_report.adoption,
        ),
        listed=list_officers(
            inputs.directory_officers,
            sponsors=inputs.sponsors,
            committees=inputs.committees,
            report=officer_report.listing,
        ),
        report=officer_report,
    )
    confirm_projections(
        projected,
        officers=officers,
        committees=inputs.committees,
        report=officer_report.projected,
    )
    families[SOURCE] = [*families[SOURCE], *elect, *officers, *projected]
    # #479: the Presidents, each in the family their person is keyed in, and the Rules chair
    # they hold ex officio where a listing prints it (the rows `list_officers` refuses).
    presidents = build_president_spans(
        inputs.roster_officers,
        presiding=inputs.journal_presiding,
        current_biennium=current_biennium,
        report=officer_report.presidents,
    )
    chairs = build_ex_officio_chair_spans(
        inputs.directory_officers,
        inputs.journal_officers,
        presidents=presidents,
        committees=inputs.committees,
        report=officer_report.presidents,
    )
    for source in (SOURCE, ROSTER_SOURCE):
        families[source] = [*families[source], *presidents[source], *chairs[source]]
    return families


def entity_index(crosswalk: list[dict[str, Any]]) -> dict[str, str]:
    """natural key → LIVE entity id, tombstones resolved to the survivor.

    An assignment must follow a merge rather than vanish with it: the member's
    keys still name a real person, now under the survivor's ULID (the merge
    tombstone is the published crosswalk's only re-point signal). Chains
    resolve transitively; a cycle cannot occur (the merge verb refuses a
    tombstoned survivor) but the shared walk is bounded anyway (CR 12).
    """
    merges = merge_map(crosswalk)
    return {row["natural_key"]: resolve_merged(merges, str(row["entity_id"])) for row in crosswalk}


def assignment_rows(
    spans_by_source: dict[str, list[TenureSpan]],
    entity_by_key: dict[str, str],
    *,
    capacity: Capacity | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Span families → counterpart-clipped, ⨝ the person crosswalk → published rows.

    The clip (#360) runs **here**, not in either builder, for two reasons. It
    needs the union: one Senate seat's two holders routinely come from different
    families, so a per-family clip is blind across the seam the handoff crosses.
    And this is the single door every publication path goes through, so the
    one-holder-per-seat invariant cannot be skipped by a caller that forgets it.
    Boundaries move; no row is ever dropped, added or reordered. The overlaps the
    rule declines — both sides dated, neither dated, a merged return tenure — are
    counted in ``seat_overlaps_unclipped``.

    That counter is deliberately **larger** than the gate's row count, and the
    two are not interchangeable. ``capacity`` (#501 D4,
    :func:`~usa_wa_pipeline.conformed.capacity.seat_capacity`) names the seats
    that lawfully hold more than one principal — the 1889 multi-member Senate —
    and the clip declines their pairs as ``multi_holder_period`` rather than
    resolving a co-senator into a succession; the counter still counts them,
    while the gate judges those seats by count. The gate is the authority on
    what is publishable; this counter is the authority on how much the rule left
    on the table.

    Keyed by source because the two families live in **disjoint identity
    spaces** and share one table: the WSL family's member ids are the archive's
    numeric ids, the roster family's are minted ``<fold>:<year>`` keys, and the
    crosswalk lookup is ``<source>:<member_id>`` for both. A row must therefore
    name the source its key belongs to, not inherit a module default.

    The span ``source_id``'s parts become real columns (#309): a consumer reads
    ``span_kind``/``span_discriminator``/``span_start_biennium`` instead of
    splitting a string — which for the roster family is not even possible from
    the left, since its member ids contain a colon (CR 58).

    A member with no registry key drops (inner join) and is counted — an
    unregistered identity must never publish a headless assignment.
    """
    rows: list[dict[str, Any]] = []
    counters = {
        "spans": sum(len(spans) for spans in spans_by_source.values()),
        "unregistered_spans": 0,
    }
    clipped, unclipped = clip_seat_families(spans_by_source, capacity=capacity)
    counters["seat_overlaps_unclipped"] = len(unclipped)
    for source, spans in clipped.items():
        for span in spans:
            entity_id = entity_by_key.get(f"{source}:{span.member_id}")
            if entity_id is None:
                counters["unregistered_spans"] += 1
                continue
            role = role_for_span(span.kind, span.discriminator)
            rows.append(
                {
                    "entity_id": entity_id,
                    "member_id": span.member_id,
                    "source": source,
                    # the slot this tenure fills, as a deterministic structural
                    # key (#309 inc 4) — no ULID mediation, joinable straight
                    # to the `roles` dimension
                    "role_key": role.role_key,
                    "span_kind": span.kind,
                    "span_discriminator": span.discriminator,
                    "span_start_biennium": span.start_biennium,
                    "span_end_biennium": span.end_biennium,
                    "valid_from": span.valid_from,
                    "valid_to": span.valid_to,
                    "is_active": span.is_active,
                    "span_key": span_key(
                        entity_id=entity_id,
                        role_key=role.role_key,
                        span_kind=span.kind,
                        span_discriminator=span.discriminator,
                        span_start_biennium=span.start_biennium,
                    ),
                    "start_basis": span.start_basis,
                    "end_basis": span.end_basis,
                    "valid_from_latest": span.valid_from_latest,
                    "valid_to_earliest": span.valid_to_earliest,
                    "membership_type": span.membership_type,
                }
            )
    counters["published"] = len(rows)
    return rows, counters
