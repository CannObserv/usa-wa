"""Committee officer spans (#650): CAS sightings → observed officer tenures, one per biennium.

``stg_wsl_committee_officers`` folds every ``CommitteeActionService`` signature under a title
into one row per (biennium, committee, member, title). This builds one span from each, in the
WSL family, on a ``committee-chair`` / ``committee-vice-chair`` / ``committee-ranking-member``
/ ``committee-assistant-ranking-member`` role of the committee org.

**Observed, never dated** (#650: sightings are observations, never effective dates). The
edges are the biennium's term (``observed``), and the sightings narrow the published interval
without moving an edge: the true start is no later than the first sighting, the true end no
earlier than the last (``TenureSpan.first_sighted`` / ``last_sighted``). An officer who signs
no report is never seen; a gap is never stitched.

**One span per biennium, never merged.** Officers are re-adopted each term, and merging
consecutive bienniums would stitch across one in which nobody saw the title held.

**Clamped to the membership.** The span lives inside the member's ``committee`` span on the
same committee that biennium, so a departure (an operator ``departed``) or a chamber move
(#490) that ends the membership ends the title with it, on a ``derived`` edge. Without that a
chair who died in office would publish active to the term's end.

**Joined by id, never by name:** the member by WSL ``MemberId``, the committee by its WSL
``Id``. Every row that builds nothing is refused and named (:class:`OfficerReport`):

- ``title_unrecognized`` — staging read no title in the ``Position`` (never guessed);
- ``member_not_listed`` — no sponsor row that biennium: not a legislator (#469's rule;
  the Lt. Governor chairs Senate Rules, which signs no reports, #644);
- ``committee_not_listed`` — the biennium's committee roster omits the id, so its org would
  be unregistered (``unregistered_orgs`` is gated at zero);
- ``not_a_member`` — no membership span on that committee that biennium;
- ``sighting_outside_tenure`` — a sighting outside every such membership span: moving it
  would invent a date, so the row is refused.

A biennium after the current one builds nothing and is not a refusal (#135's guard), and
neither is a title staged as deliberately no officer (``not_an_officer``, a budget cabinet):
it is counted apart, under ``excluded``. An ``Acting Chair`` holds the chair with
``membership_type`` ``acting``.

**An adoption and its sightings are one tenure** (#675). A chamber adopts its committees on
a session's first day and its Journal prints the list (``conformed.adopted`` joins the names
to ids). An adoption and a CAS row meet on (biennium, committee, member, kind, qualifier),
the key the span is published under, so the two are never two rows:

- **both** — one span. The adoption **dates the start** (``dated``, exact); the sightings
  keep narrowing the end, which is what it was;
- **Journal only** (Rules reports no bills, so CAS never sees its officers) — one span, from
  the adoption day (``dated``) to the term's or the membership's end, as a CAS-only span
  ends. Nothing sights it;
- **CAS only** (an officer named after day one) — unchanged, ``observed``;
- **a mid-session change** — the adopted holder and the successor CAS sees are two holders of
  one role, and their spans overlap: nothing dates the handover, so neither is closed.

An adoption never moves evidence. One that a sighting precedes dates nothing and the start
stays ``observed`` (``kept_observed``); one outside the tenure the sightings fix, or outside
every membership, is refused (``adoption_outside_tenure``) while the sighted span builds as
before; and where the CAS row is refused, the adoption is refused with it, for its reason.
Of several adoptions of one tenure the earliest stands. Adoptions are counted and refused in
:attr:`OfficerReport.adoption`, per Journal; ``staged`` / ``built`` / ``join_rate`` keep
counting CAS rows only.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from clearinghouse_domain_legislative.boundary_basis import (
    BASIS_DATED,
    BASIS_DERIVED,
    BASIS_OBSERVED,
)
from clearinghouse_domain_legislative.membership_types import (
    MEMBERSHIP_ACTING,
    MEMBERSHIP_PRINCIPAL,
)
from clearinghouse_domain_legislative.span_kinds import KIND_COMMITTEE, OFFICER_KINDS
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from clearinghouse_domain_legislative.terms import parse_biennium
from usa_wa_adapter_legislature.role_keys import committee_officer_span_discriminator
from usa_wa_common.legislative_calendar import WA_TERMS
from usa_wa_pipeline.conformed.adopted import AdoptionReport
from usa_wa_pipeline.conformed.cells import day as _day
from usa_wa_pipeline.conformed.cells import text as _text

REFUSAL_TITLE_UNRECOGNIZED = "title_unrecognized"
REFUSAL_MEMBER_NOT_LISTED = "member_not_listed"
REFUSAL_COMMITTEE_NOT_LISTED = "committee_not_listed"
REFUSAL_NOT_A_MEMBER = "not_a_member"
REFUSAL_SIGHTING_OUTSIDE_TENURE = "sighting_outside_tenure"
#: An adoption only (#675): its day lies outside the tenure it would date.
REFUSAL_ADOPTION_OUTSIDE_TENURE = "adoption_outside_tenure"
#: Not a refusal: a title staged as deliberately no officer (a budget cabinet; owner,
#: 2026-12-03). Counted apart, so refusals and the join rate keep their meaning.
EXCLUDED_NOT_AN_OFFICER = "not_an_officer"


@dataclass
class OfficerReport:
    """What the build did with each staged officer row: per biennium, how many were staged,
    built and refused (by reason), and every refusal by name. ``adoption`` is the same for
    the day-one Journals' adoptions (#675), per Journal."""

    staged: Counter = field(default_factory=Counter)
    built: Counter = field(default_factory=Counter)
    refused: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    refusals: list[dict[str, Any]] = field(default_factory=list)
    excluded: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    adoption: AdoptionReport = field(default_factory=AdoptionReport)

    def refuse(self, row: dict[str, Any], reason: str) -> None:
        biennium = str(row["biennium"])
        self.refused[biennium][reason] += 1
        self.refusals.append(
            {
                "biennium": biennium,
                "committee_id": _text(row.get("committee_id")),
                "member_id": _text(row.get("member_id")),
                "name": _text(row.get("name")),
                "position": _text(row.get("position")),
                "reason": reason,
            }
        )

    def counters(self, *, sample: int | None = None) -> dict[str, Any]:
        """The report as plain data: per-biennium counts and join rate, and the refusals —
        the first ``sample`` of them when a nightly log line must stay bounded (the counts
        always cover every one)."""
        bienniums = sorted(self.staged)
        return {
            "staged": sum(self.staged.values()),
            "built": sum(self.built.values()),
            "refused": len(self.refusals),
            "bienniums": {
                b: {
                    "staged": self.staged[b],
                    "built": self.built[b],
                    "refused": dict(sorted(self.refused[b].items())),
                }
                for b in bienniums
            },
            "join_rate": {b: round(self.built[b] / self.staged[b], 4) for b in bienniums},
            "excluded": {b: dict(sorted(c.items())) for b, c in sorted(self.excluded.items())},
            "refusals": self.refusals if sample is None else self.refusals[:sample],
            "adopted": self.adoption.counters(sample=sample),
        }


def _start_year(biennium: str) -> int | None:
    try:
        return parse_biennium(biennium)[0]
    except ValueError:
        return None


def _membership_for(
    candidates: list[TenureSpan], first: date | None, last: date | None
) -> TenureSpan | None:
    """The one membership span holding every sighting; ``None`` if none or several do."""
    holding = [
        m
        for m in candidates
        if all(
            m.valid_from <= seen and (m.valid_to is None or seen <= m.valid_to)
            for seen in (first, last)
            if seen is not None
        )
    ]
    return holding[0] if len(holding) == 1 else None


def _edges(
    biennium: str, membership: TenureSpan, *, current_biennium: str
) -> tuple[date, str, date | None, str | None]:
    """``(valid_from, start_basis, valid_to, end_basis)``: the term, clamped to the membership
    (``derived`` where the membership starts or ends inside it); open only in the current
    biennium while the membership is."""
    term_start, term_end = WA_TERMS.start(biennium), WA_TERMS.end(biennium)
    if membership.valid_from > term_start:
        valid_from, start_basis = membership.valid_from, BASIS_DERIVED
    else:
        valid_from, start_basis = term_start, BASIS_OBSERVED
    if membership.valid_to is not None and membership.valid_to < term_end:
        return valid_from, start_basis, membership.valid_to, BASIS_DERIVED
    if biennium == current_biennium and membership.valid_to is None:
        return valid_from, start_basis, None, None
    return valid_from, start_basis, term_end, BASIS_OBSERVED


def _within(day: date | None, start: date, end: date | None) -> bool:
    return day is None or (start <= day and (end is None or day <= end))


Edges = tuple[date, str, date | None, str | None]
#: What an adoption and a CAS row meet on: the key the span is published under.
TenureKey = tuple[str, str | None, str | None, str | None, str | None]


def _officer_span(
    row: dict[str, Any], edges: Edges, *, membership_type: str | None = None
) -> TenureSpan:
    valid_from, start_basis, valid_to, end_basis = edges
    biennium = str(row["biennium"])
    return TenureSpan(
        member_id=str(row["member_id"]),
        kind=str(row["officer_kind"]),
        discriminator=committee_officer_span_discriminator(
            str(row["committee_id"]), _text(row.get("qualifier_slug"))
        ),
        start_biennium=biennium,
        end_biennium=biennium,
        valid_from=valid_from,
        valid_to=valid_to,
        is_active=valid_to is None,
        start_basis=start_basis,
        end_basis=end_basis,
        terms=WA_TERMS,
        first_sighted=_day(row.get("first_sighted")),
        last_sighted=_day(row.get("last_sighted")),
        # an Acting Chair holds the chair acting (#650); every other title as a principal
        membership_type=membership_type
        or _text(row.get("membership_type"))
        or MEMBERSHIP_PRINCIPAL,
    )


def tenure_key(row: dict[str, Any]) -> TenureKey:
    """What a CAS officer row and a joined adoption meet on (#675)."""
    return (
        str(row["biennium"]),
        _text(row.get("committee_id")),
        _text(row.get("member_id")),
        _text(row.get("officer_kind")),
        _text(row.get("qualifier_slug")),
    )


@dataclass(frozen=True)
class _Rosters:
    """What a claimed officer is checked against: the biennium's members and committees,
    and the build's own committee memberships."""

    members: frozenset[tuple[str | None, str | None]]
    committees: frozenset[tuple[str | None, str | None]]
    by_seat: dict[tuple[str, str], list[TenureSpan]]
    current_biennium: str

    def memberships(self, row: dict[str, Any]) -> tuple[list[TenureSpan], str | None]:
        """``(the member's spans on the committee that biennium, refusal)``: a refusal, or
        at least one span."""
        biennium = str(row["biennium"])
        member, committee = _text(row.get("member_id")), _text(row.get("committee_id"))
        if (biennium, member) not in self.members:
            return [], REFUSAL_MEMBER_NOT_LISTED
        if (biennium, committee) not in self.committees or not (committee or "").isdigit():
            return [], REFUSAL_COMMITTEE_NOT_LISTED
        candidates = [
            m
            for m in self.by_seat.get((member or "", committee or ""), [])
            if m.start_biennium <= biennium <= m.end_biennium
        ]
        return candidates, None if candidates else REFUSAL_NOT_A_MEMBER

    def edges(
        self, row: dict[str, Any], first: date | None, last: date | None, *, outside: str
    ) -> tuple[Edges | None, str | None]:
        """``(edges, refusal)`` for a claim evidenced on ``first`` and ``last``: the term,
        clamped to the one membership holding both. ``outside`` is the refusal for evidence
        no tenure holds."""
        biennium = str(row["biennium"])
        candidates, refusal = self.memberships(row)
        if refusal is not None:
            return None, refusal
        membership = _membership_for(candidates, first, last)
        if membership is None:
            return None, outside
        edges = _edges(biennium, membership, current_biennium=self.current_biennium)
        if not (_within(first, edges[0], edges[2]) and _within(last, edges[0], edges[2])):
            # inside the membership but outside the term it is clamped to (a pre-term
            # January seating, #282): refused rather than moved. Any other failure to
            # build the span is a bug, and raises.
            return None, outside
        return edges, None


def _earliest_adoptions(
    adopted: Iterable[dict[str, Any]], ceiling: int | None
) -> dict[TenureKey, dict[str, Any]]:
    """Each tenure's earliest adoption, in first-seen order; none after the current
    biennium (#135's guard). A later issue reprinting the list adopts no one twice."""
    earliest: dict[TenureKey, dict[str, Any]] = {}
    for row in adopted:
        start, day = _start_year(str(row["biennium"])), _day(row.get("adopted_on"))
        if start is None or ceiling is None or start > ceiling or day is None:
            continue
        key = tenure_key(row)
        if key not in earliest or day < _day(earliest[key]["adopted_on"]):
            earliest[key] = row
    return earliest


def _dated(edges: Edges, day: date) -> Edges:
    """The edges with the start dated to the adoption day."""
    return (day, BASIS_DATED, edges[2], edges[3])


def _sighted_and_adopted(
    row: dict[str, Any], adoption: dict[str, Any], edges: Edges, report: AdoptionReport
) -> TenureSpan:
    """The one tenure a CAS row and its adoption evidence (#675). The adoption dates the
    start unless it lies outside the tenure (refused) or a sighting precedes it (counted)."""
    journal, day = str(adoption["journal"]), _day(adoption["adopted_on"])
    first = _day(row.get("first_sighted"))
    if day is None or not _within(day, edges[0], edges[2]):
        report.refuse(adoption, REFUSAL_ADOPTION_OUTSIDE_TENURE)
        return _officer_span(row, edges)
    if first is not None and first < day:
        report.kept_observed[journal] += 1
    else:
        report.dated[journal] += 1
        edges = _dated(edges, day)
    # acting only where every source says so: an adopted principal holds the title
    both_acting = {_text(r.get("membership_type")) for r in (row, adoption)} == {MEMBERSHIP_ACTING}
    return _officer_span(
        row, edges, membership_type=MEMBERSHIP_ACTING if both_acting else MEMBERSHIP_PRINCIPAL
    )


def _adopted_only(
    adoption: dict[str, Any], rosters: _Rosters, report: AdoptionReport
) -> TenureSpan | None:
    """The tenure of an officer only a Journal names (#675): dated from the adoption, ending
    as a sighted one does. ``None``, refused and named, where no membership holds the day."""
    journal, day = str(adoption["journal"]), _day(adoption["adopted_on"])
    edges, refusal = rosters.edges(adoption, day, day, outside=REFUSAL_ADOPTION_OUTSIDE_TENURE)
    if edges is None or day is None:
        report.refuse(adoption, refusal or REFUSAL_ADOPTION_OUTSIDE_TENURE)
        return None
    report.dated[journal] += 1
    report.journal_only[journal] += 1
    return _officer_span(adoption, _dated(edges, day))


def build_officer_spans(
    rows: Iterable[dict[str, Any]],
    *,
    sponsors: Iterable[dict[str, Any]],
    committees: Iterable[dict[str, Any]],
    memberships: Iterable[TenureSpan],
    current_biennium: str,
    adopted: Iterable[dict[str, Any]] = (),
    report: OfficerReport | None = None,
) -> list[TenureSpan]:
    """Every officer span the staged rows evidence, ordered like the other families.

    ``memberships`` are the build's own ``committee`` spans, after every overlay (only the
    ``committee`` kind is read). ``adopted`` are the day-one Journals' adoptions, joined to
    ids (``conformed.adopted.adopt_officers``, #675). ``report`` (a caller that reports
    passes one) receives the per-biennium counts and every refusal."""
    report = report if report is not None else OfficerReport()
    by_seat: dict[tuple[str, str], list[TenureSpan]] = defaultdict(list)
    for span in memberships:
        if span.kind == KIND_COMMITTEE:
            by_seat[(span.member_id, span.discriminator)].append(span)
    rosters = _Rosters(
        members=frozenset((_text(r.get("biennium")), _text(r.get("member_id"))) for r in sponsors),
        committees=frozenset(
            (_text(r.get("biennium")), _text(r.get("committee_id"))) for r in committees
        ),
        by_seat=by_seat,
        current_biennium=current_biennium,
    )
    ceiling = _start_year(current_biennium)
    adoptions = _earliest_adoptions(adopted, ceiling)
    sighted: set[TenureKey] = set()
    spans: list[TenureSpan] = []
    for row in rows:
        biennium = str(row["biennium"])
        start = _start_year(biennium)
        if start is None or ceiling is None or start > ceiling:
            continue
        if _text(row.get("refusal")) == EXCLUDED_NOT_AN_OFFICER:
            report.excluded[biennium][EXCLUDED_NOT_AN_OFFICER] += 1
            continue
        report.staged[biennium] += 1
        if _text(row.get("refusal")) or _text(row.get("officer_kind")) not in OFFICER_KINDS:
            report.refuse(row, REFUSAL_TITLE_UNRECOGNIZED)
            continue
        adoption = adoptions.get(tenure_key(row))
        sighted.add(tenure_key(row))
        edges, refusal = rosters.edges(
            row,
            _day(row.get("first_sighted")),
            _day(row.get("last_sighted")),
            outside=REFUSAL_SIGHTING_OUTSIDE_TENURE,
        )
        if edges is None:
            report.refuse(row, refusal or REFUSAL_SIGHTING_OUTSIDE_TENURE)
            if adoption is not None:
                # one claim, one outcome: never a second span beside a refusal
                report.adoption.refuse(adoption, refusal or REFUSAL_SIGHTING_OUTSIDE_TENURE)
            continue
        report.built[biennium] += 1
        if adoption is None:
            spans.append(_officer_span(row, edges))
        else:
            spans.append(_sighted_and_adopted(row, adoption, edges, report.adoption))
    for key, adoption in adoptions.items():
        if key not in sighted:
            span = _adopted_only(adoption, rosters, report.adoption)
            if span is not None:
                spans.append(span)
    spans.sort(key=lambda s: (s.member_id, s.kind, s.discriminator, s.start_biennium))
    return spans
