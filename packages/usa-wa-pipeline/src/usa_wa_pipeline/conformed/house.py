"""The House Position seat as a stateless transform (#309 part 2, increment 3).

The conformed analog of ``usa_wa_facts_seats.house.build`` (deleted in #412 PR F):
WSL owns *who sits* (the sponsor roster — LD + party), SOS owns *which position* (the ballot's
Position 1/2), and the join produces one ``chamber-house`` span per tenure.
This is the Layer-3b composition the other two families do not need, which is
why it lives beside :mod:`~usa_wa_pipeline.conformed.spans` rather than inside
it — the same seam the package split draws.

Nothing about the inference is re-implemented. Imported UNCHANGED, because each
carries a decided question:

- ``build_house_roster`` / ``house_mover_ids`` — the #105 (a) mover exclusion, a
  House row whose stable ``Id`` also appears in a named Senate row of the same
  wire;
- ``merge_positions`` — the #123 §1 map: the even November's seating **winners**
  ∪ the odd November's special **winners**. A losing candidacy never joins it:
  the odd side since #123 (hazard b), the even side since #590, where a general
  loser appointed to the LD's other seat resolved to the seat they lost;
- ``backchain_house_observations`` — the #118 carry-back of a ballot-anchored
  Position through continuous same-LD tenure, with the #103 within-LD
  elimination it cascades into;
- ``apply_operator_events`` with ``movers_by_biennium`` — the #145 gate that
  synthesizes a chamber-mover's closed House tenure from a ``vacated`` WITHOUT
  re-including them in the roster, which would re-run the elimination and split
  the backfill.

One step is this module's own, because it needs the elimination's output:
:func:`~usa_wa_pipeline.conformed.movers.carry_mover_house_tenures` (usa-wa#490)
carries a mover's House seat into the biennium they move in — positioned by that
biennium's ballot, dated by their Senate seating. The exclusion that lets the
elimination seat their successor had left their own tenure ending at the previous
ceiling.

**What dissolves**, as in the sibling families: the emitter, every citation
path (``inferred_keys``/``special_keys``/``fetch_events``/``roster_events``),
the synthetic-anchor bootstrap and ``close_stale_spans`` (#83) all exist to
mutate a durable table. A recomputed transform expresses retraction as absence.

**``restrict_to_biennium`` dissolves too, and that is the deep build.** The
Postgres tier's daily re-drive scoped emission to the current biennium; the
backfill did not. Both were engineered to produce ONE span identity (the #100
CR depth mismatch), and a stateless rebuild is unconditionally the unrestricted
one — so the depth question cannot arise here at all.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from clearinghouse_core.logging import get_logger
from clearinghouse_domain_legislative.operator_overlay import (
    SuccessionEvent,
    apply_operator_events,
    due_events,
    from_rows,
    latest_event_biennium_by_member,
    stale_exempt_members,
)
from clearinghouse_domain_legislative.span_kinds import KIND_HOUSE
from clearinghouse_domain_legislative.tenure_spans import TenureSpan, build_tenure_spans
from usa_wa_adapter_legislature.sponsors.roster_hygiene import (
    STALE_MIN_COVERAGE_DEFAULT,
    committee_member_ids_by_biennium,
    stale_exclusions_by_biennium,
)
from usa_wa_adapter_sos.archive.house import archive_house_winners
from usa_wa_adapter_sos.results.normalize import build_house_winners
from usa_wa_common.ballot import HousePositionsByLd
from usa_wa_common.legislative_calendar import WA_TERMS
from usa_wa_facts_seats.house.backchain import (
    MAX_BACKCHAIN_HOPS_DEFAULT,
    backchain_house_observations,
)
from usa_wa_facts_seats.house.positions import biennium_election_years, merge_positions
from usa_wa_facts_seats.house.roster import build_house_roster, house_mover_ids
from usa_wa_pipeline.conformed.movers import carry_mover_house_tenures, chamber_moves
from usa_wa_pipeline.conformed.wire import committee_rosters, sponsor_wire_rows
from usa_wa_pipeline.staging.sos import ARCHIVE_HOUSE_YEARS

logger = get_logger(__name__)

#: The kind this module owns. Its spans join the WSL family's source space —
#: the seat is asserted about a WSL member id, the ballot only names it.
HOUSE_KINDS = frozenset({KIND_HOUSE})


def sos_result_wires(rows: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    """Staging SOS result rows → ``{election_year: [CSV-shaped rows]}``.

    The SOS normalizers read the archived CSV's own header keys, so this
    restores that shape the way :func:`~usa_wa_pipeline.conformed.spans._wire`
    restores the SOAP one — never re-interpreting an upstream string, only
    re-labelling it. A row whose ``election_date`` carries no year is skipped:
    the year is what keys a cohort to its ballot, and a row that cannot supply
    one cannot be attributed to an election.
    """
    out: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        year = election_year(row)
        if year is None:
            continue
        out.setdefault(year, []).append(result_wire_row(row))
    return out


def election_year(row: dict[str, Any]) -> int | None:
    """The election year a staging SOS result row belongs to, or ``None``."""
    raw = str(row.get("election_date") or "")[:4]
    return int(raw) if raw.isdigit() else None


def result_wire_row(row: dict[str, Any]) -> dict[str, Any]:
    """One staging SOS result row, relabelled with the archived CSV's header keys."""
    return {
        "Race": row.get("race"),
        "Candidate": row.get("candidate"),
        "Party": row.get("party"),
        "Votes": row.get("votes"),
    }


def house_winners_by_year(
    wires: dict[int, list[dict[str, Any]]],
) -> dict[int, HousePositionsByLd]:
    """The House winners per election year: the top-vote non-write-in candidacy of
    each ``(LD, Position)`` race, the only form in which a ballot joins the map
    (#123 for the odd specials, #590 for the even seating general).
    """
    return {year: build_house_winners(rows) for year, rows in wires.items()}


def ballot_winners_by_year(
    sos_results: list[dict[str, Any]], sos_archive: list[dict[str, Any]]
) -> dict[int, HousePositionsByLd]:
    """Both ballot producers' House winners, keyed by election year (#140).

    Raises ``ValueError`` when both carry House winners for one year: the archive ends at 2006
    and ``sos-legresults`` starts at 2008, so an overlap is a scope error upstream, and a union
    would seat whichever spelling matched first."""
    live = house_winners_by_year(sos_result_wires(sos_results))
    archive = archive_house_winners(sos_archive)
    both = sorted(year for year in live.keys() & archive.keys() if live[year] and archive[year])
    if both:
        raise ValueError(
            f"the results archive and sos-legresults both stage House winners for {both}: the "
            "two producers are selected by election year and never merged for one election"
        )
    return {**live, **archive}


def _reaches_the_archive_floor(rows_by_biennium: dict[str, Any]) -> bool:
    """Whether the corpus holds the biennium the archive's first general seats (1991-92, the
    WSL floor): the real corpus always does; a synthetic one starts where its case does."""
    return any(
        biennium_election_years(biennium)[0] == ARCHIVE_HOUSE_YEARS[0]
        for biennium in rows_by_biennium
    )


def build_house_spans(
    *,
    sponsors: list[dict[str, Any]],
    committee_members: list[dict[str, Any]],
    sos_results: list[dict[str, Any]],
    events: list[Any],
    sos_archive: list[dict[str, Any]] | None = None,
    current_biennium: str,
    as_of: date,
    stale_min_coverage: float = STALE_MIN_COVERAGE_DEFAULT,
    max_backchain_hops: int = MAX_BACKCHAIN_HOPS_DEFAULT,
    context_spans: list[TenureSpan] | None = None,
    applied_departures: set[SuccessionEvent] | None = None,
    applied_never_seated: set[SuccessionEvent] | None = None,
) -> list[TenureSpan]:
    """WSL roster × SOS ballot → ``chamber-house`` tenure spans.

    ``applied_departures`` is the family's tally (usa-wa#466), handed through to
    the overlay: a senator's departure closes nothing here, and only
    ``build_all_spans`` can tell whether a sibling overlay closed it.

    ``as_of`` (usa-wa#617): an event not yet due on it is dropped before the stale
    exemption, the chamber moves or the overlay read the events, so it moves nothing.

    Raises ``ValueError`` when a live sponsor corpus meets an **empty** ballot
    archive. That combination silently deletes the whole family, and nothing
    downstream would notice: chamber-house is ~4% of the assignments table,
    well inside the publish gate's 10% shrink threshold. Same rule as the #228
    deepening (CR 57) — an input whose absence deletes facts must refuse, not
    return empty.

    ``sos_archive`` is ``stg_sos_archive_house`` (#140). It is refused empty under a
    corpus that reaches the WSL floor (1991-92), for the same reason: Era A's House
    seats are ~7% of the table, also inside the shrink threshold.
    """
    if not sponsors:
        return []
    if not sos_results:
        raise ValueError(
            f"the House Position seat needs the SOS ballot archive: 0 result rows under a "
            f"corpus of {len(sponsors)} sponsor rows. Publishing now would drop every "
            "chamber-house span — ~4% of the table, inside the publish shrink threshold, so "
            "nothing downstream would catch it."
        )
    rows_by_biennium = sponsor_wire_rows(sponsors)
    if not sos_archive and _reaches_the_archive_floor(rows_by_biennium):
        raise ValueError(
            "the House Position seat needs the results archive for the WSL era's generals "
            f"{ARCHIVE_HOUSE_YEARS[0]}-{ARCHIVE_HOUSE_YEARS[1]}: 0 stg_sos_archive_house rows "
            "under a corpus reaching 1991-92. Publishing now would drop every Era A House seat, "
            "inside the publish shrink threshold."
        )
    winners = ballot_winners_by_year(sos_results, sos_archive or [])

    # The #105 hygiene, in the Postgres tier's own order: stale exclusion, then
    # the #145 biennium-scoped operator exemption MINUS this biennium's movers
    # (re-including a mover re-runs the #103 elimination and splits the
    # backfill — the overlay synthesizes their closed tenure instead).
    exclusions = stale_exclusions_by_biennium(
        rows_by_biennium,
        committee_member_ids_by_biennium(committee_rosters(committee_members)),
        min_coverage=stale_min_coverage,
    )
    overlay = due_events(from_rows(events), as_of)
    latest_event_biennium = latest_event_biennium_by_member(overlay, terms=WA_TERMS)
    movers_by_biennium = {
        biennium: house_mover_ids(rows) for biennium, rows in rows_by_biennium.items()
    }
    roster_by_biennium = {
        biennium: build_house_roster(
            rows,
            exclude_ids=exclusions.get(biennium, set()),
            keep_ids=stale_exempt_members(latest_event_biennium, biennium)
            - movers_by_biennium[biennium],
        )
        for biennium, rows in rows_by_biennium.items()
    }
    positions_by_biennium = {
        biennium: merge_positions(biennium, winners) for biennium in rows_by_biennium
    }

    backchain = backchain_house_observations(
        roster_by_biennium, positions_by_biennium, max_hops=max_backchain_hops
    )
    # usa-wa#490: AFTER the elimination, so the carried tenure cannot perturb it.
    observations, implied_vacates = carry_mover_house_tenures(
        list(backchain.observations),
        chamber_moves(rows_by_biennium, overlay, positions_by_biennium=positions_by_biennium),
        overlay,
    )
    # Its reader was `parity_spans` (CR 83), not the build: under `dbt build`
    # this emits nothing — no `configure_logging()` — but `registry_coverage`
    # calls the same builder under the job harness, where the record serializes
    # as JSON.
    logger.info(
        "conformed_house_cohort",
        extra={
            "bienniums": len(rows_by_biennium),
            "observations": len(backchain.observations),
            "inferred": len(backchain.inferred_keys),
            "backchained": len(backchain.backchain_keys),
            # usa-wa#590: members refused for sharing one ballot line, the only total
            # of the per-biennium summary any output carries
            "refused": sum(s["refused"] for s in backchain.coverage.values()),
        },
    )
    spans = apply_operator_events(
        build_tenure_spans(observations, current_biennium=current_biennium, terms=WA_TERMS),
        [*overlay, *implied_vacates],
        current_biennium=current_biennium,
        as_of=as_of,
        owned_kinds=set(HOUSE_KINDS),
        terms=WA_TERMS,
        movers_by_biennium=movers_by_biennium,
        context_spans=context_spans or [],
        # usa-wa#628: this builder runs before the sponsor one, so its context holds no
        # party span. The term's sponsor listing attests a historical seating instead, and
        # it is the evidence the minted row's citation rests on.
        attested_by_biennium={
            biennium: {str(row["Id"]) for row in rows if row.get("Id")}
            for biennium, rows in rows_by_biennium.items()
        },
        # A #105 stale row attests nothing: the wire is cumulative and lists members after
        # they leave (#628 CR 1). Nor does a span the #145 exemption built from that row
        # (#633 CR 2), since the event under test is what grants it. Hence the exclusions
        # from before the exemption.
        stale_by_biennium=exclusions,
        applied_departures=applied_departures,
        applied_never_seated=applied_never_seated,
    )
    return sorted(spans, key=lambda s: (s.member_id, s.kind, s.discriminator, s.start_biennium))
