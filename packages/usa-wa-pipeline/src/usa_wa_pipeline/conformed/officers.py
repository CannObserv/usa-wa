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
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from clearinghouse_domain_legislative.boundary_basis import BASIS_DERIVED, BASIS_OBSERVED
from clearinghouse_domain_legislative.membership_types import MEMBERSHIP_PRINCIPAL
from clearinghouse_domain_legislative.span_kinds import KIND_COMMITTEE, OFFICER_KINDS
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from clearinghouse_domain_legislative.terms import parse_biennium
from usa_wa_adapter_legislature.role_keys import committee_officer_span_discriminator
from usa_wa_common.legislative_calendar import WA_TERMS

REFUSAL_TITLE_UNRECOGNIZED = "title_unrecognized"
REFUSAL_MEMBER_NOT_LISTED = "member_not_listed"
REFUSAL_COMMITTEE_NOT_LISTED = "committee_not_listed"
REFUSAL_NOT_A_MEMBER = "not_a_member"
REFUSAL_SIGHTING_OUTSIDE_TENURE = "sighting_outside_tenure"
#: Not a refusal: a title staged as deliberately no officer (a budget cabinet; owner,
#: 2026-12-03). Counted apart, so refusals and the join rate keep their meaning.
EXCLUDED_NOT_AN_OFFICER = "not_an_officer"


@dataclass
class OfficerReport:
    """What the build did with each staged officer row: per biennium, how many were staged,
    built and refused (by reason), and every refusal by name."""

    staged: Counter = field(default_factory=Counter)
    built: Counter = field(default_factory=Counter)
    refused: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    refusals: list[dict[str, Any]] = field(default_factory=list)
    excluded: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))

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
        }


def _text(value: Any) -> str | None:
    """A staged cell as text; pandas' NaN and None both read as absent."""
    if value is None or (isinstance(value, float) and value != value):
        return None
    return str(value)


def _day(value: Any) -> date | None:
    """A staged DATE as a ``date``: a dbt frame hands a Timestamp, NaT for a null."""
    if value is None or _text(value) is None or str(value) == "NaT":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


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


def _officer_span(
    row: dict[str, Any], edges: tuple[date, str, date | None, str | None]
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
        membership_type=_text(row.get("membership_type")) or MEMBERSHIP_PRINCIPAL,
    )


def build_officer_spans(
    rows: Iterable[dict[str, Any]],
    *,
    sponsors: Iterable[dict[str, Any]],
    committees: Iterable[dict[str, Any]],
    memberships: Iterable[TenureSpan],
    current_biennium: str,
    report: OfficerReport | None = None,
) -> list[TenureSpan]:
    """Every officer span the staged rows evidence, ordered like the other families.

    ``memberships`` are the build's own ``committee`` spans, after every overlay (only the
    ``committee`` kind is read). ``report`` (a caller that reports passes one) receives the
    per-biennium counts and every refusal."""
    report = report if report is not None else OfficerReport()
    listed_members = {(_text(r.get("biennium")), _text(r.get("member_id"))) for r in sponsors}
    listed_committees = {
        (_text(r.get("biennium")), _text(r.get("committee_id"))) for r in committees
    }
    by_seat: dict[tuple[str, str], list[TenureSpan]] = defaultdict(list)
    for span in memberships:
        if span.kind == KIND_COMMITTEE:
            by_seat[(span.member_id, span.discriminator)].append(span)
    ceiling = _start_year(current_biennium)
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
        member, committee = _text(row.get("member_id")), _text(row.get("committee_id"))
        if _text(row.get("refusal")) or _text(row.get("officer_kind")) not in OFFICER_KINDS:
            report.refuse(row, REFUSAL_TITLE_UNRECOGNIZED)
            continue
        if (biennium, member) not in listed_members:
            report.refuse(row, REFUSAL_MEMBER_NOT_LISTED)
            continue
        if (biennium, committee) not in listed_committees or not (committee or "").isdigit():
            report.refuse(row, REFUSAL_COMMITTEE_NOT_LISTED)
            continue
        candidates = [
            m
            for m in by_seat.get((member or "", committee or ""), [])
            if m.start_biennium <= biennium <= m.end_biennium
        ]
        if not candidates:
            report.refuse(row, REFUSAL_NOT_A_MEMBER)
            continue
        membership = _membership_for(
            candidates, _day(row.get("first_sighted")), _day(row.get("last_sighted"))
        )
        if membership is None:
            report.refuse(row, REFUSAL_SIGHTING_OUTSIDE_TENURE)
            continue
        edges = _edges(biennium, membership, current_biennium=current_biennium)
        if not all(
            _within(_day(row.get(column)), edges[0], edges[2])
            for column in ("first_sighted", "last_sighted")
        ):
            # inside the membership but outside the term it is clamped to (a pre-term
            # January seating, #282): refused rather than moved. Any other failure to
            # build the span is a bug, and raises.
            report.refuse(row, REFUSAL_SIGHTING_OUTSIDE_TENURE)
            continue
        report.built[biennium] += 1
        spans.append(_officer_span(row, edges))
    spans.sort(key=lambda s: (s.member_id, s.kind, s.discriminator, s.start_biennium))
    return spans
