"""Committee officer spans (#650): staged CAS officer-bienniums → observed tenure spans."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE,
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_VICE_CHAIR,
)
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_common.legislative_calendar import WA_TERMS
from usa_wa_pipeline.conformed.officers import (
    REFUSAL_COMMITTEE_NOT_LISTED,
    REFUSAL_MEMBER_NOT_LISTED,
    REFUSAL_NOT_A_MEMBER,
    REFUSAL_SIGHTING_OUTSIDE_TENURE,
    REFUSAL_TITLE_UNRECOGNIZED,
    OfficerReport,
    build_officer_spans,
)

PAST = "2023-24"
CURRENT = "2025-26"


def _officer(**over: Any) -> dict[str, Any]:
    row = {
        "biennium": PAST,
        "committee_id": "902",
        "committee_agency": "House",
        "committee_name": "Judiciary",
        "member_id": "100",
        "name": "Lantz",
        "position": "Chair",
        "officer_kind": KIND_COMMITTEE_CHAIR,
        "qualifier": None,
        "qualifier_slug": None,
        "refusal": None,
        "first_sighted": date(2023, 1, 20),
        "last_sighted": date(2024, 2, 10),
        "signatures": 12,
        "last_resource_id": "committee-exec-actions:2023-24:1200",
        "source": "usa_wa_legislature",
        "resource_id": "committee-exec-actions:2023-24:1001",
    }
    row.update(over)
    return row


def _membership(
    member: str = "100",
    committee: str = "902",
    start: str = PAST,
    end: str = PAST,
    *,
    valid_from: date | None = None,
    valid_to: date | None | str = "term",
    **over: Any,
) -> TenureSpan:
    to = WA_TERMS.end(end) if valid_to == "term" else valid_to
    return TenureSpan(
        member_id=member,
        kind=KIND_COMMITTEE,
        discriminator=committee,
        start_biennium=start,
        end_biennium=end,
        valid_from=valid_from or WA_TERMS.start(start),
        valid_to=to,
        is_active=to is None,
        terms=WA_TERMS,
        **over,
    )


def _build(rows, memberships, *, current=CURRENT, sponsors=None, committees=None):
    report = OfficerReport()
    bienniums = {r["biennium"] for r in rows}
    spans = build_officer_spans(
        rows,
        sponsors=sponsors
        if sponsors is not None
        else [{"biennium": b, "member_id": r["member_id"]} for r in rows for b in bienniums],
        committees=committees
        if committees is not None
        else [{"biennium": b, "committee_id": r["committee_id"]} for r in rows for b in bienniums],
        memberships=memberships,
        current_biennium=current,
        report=report,
    )
    return spans, report


def test_a_past_officer_biennium_is_one_observed_span_narrowed_by_its_sightings() -> None:
    [span], report = _build(
        [_officer()], [_membership(start="2021-22", end=CURRENT, valid_to=None)]
    )
    assert (span.member_id, span.kind, span.discriminator) == ("100", KIND_COMMITTEE_CHAIR, "902")
    assert span.start_biennium == span.end_biennium == PAST
    assert (span.valid_from, span.valid_to) == (WA_TERMS.start(PAST), WA_TERMS.end(PAST))
    assert (span.start_basis, span.end_basis) == ("observed", "observed")
    assert not span.is_active
    # the sightings are evidence inside the term, never its edges
    assert span.valid_from_latest == date(2023, 1, 20)
    assert span.valid_to_earliest == date(2024, 2, 10)
    assert report.counters()["bienniums"][PAST] == {"staged": 1, "built": 1, "refused": {}}


def test_the_current_biennium_is_open_while_the_membership_is() -> None:
    row = _officer(biennium=CURRENT, first_sighted=date(2025, 1, 20), last_sighted=date(2026, 2, 1))
    [span], _ = _build([row], [_membership(start=CURRENT, end=CURRENT, valid_to=None)])
    assert span.valid_to is None and span.is_active and span.end_basis == "open"
    assert span.valid_from_latest == date(2025, 1, 20)


def test_a_qualified_title_keys_its_qualifier_into_the_discriminator() -> None:
    row = _officer(
        officer_kind=KIND_COMMITTEE_VICE_CHAIR,
        position="Vice Chair, Operating",
        qualifier="Operating",
        qualifier_slug="operating",
        committee_id="4024",
    )
    [span], _ = _build([row], [_membership(committee="4024")])
    assert (span.kind, span.discriminator) == (KIND_COMMITTEE_VICE_CHAIR, "4024-operating")


def test_the_span_ends_with_the_membership() -> None:
    """A chair who leaves mid-term (a death, a resignation, a chamber move) stops being one
    when the membership ends — never published active to the term's end."""
    left = date(2024, 3, 15)
    [span], _ = _build(
        [_officer(last_sighted=date(2024, 2, 10))],
        [_membership(valid_to=left, end_basis="dated")],
    )
    assert (span.valid_to, span.end_basis) == (left, "derived")
    assert span.valid_to_earliest == date(2024, 2, 10)


def test_the_span_starts_with_a_mid_term_membership() -> None:
    joined = date(2023, 6, 1)
    [span], _ = _build(
        [_officer(first_sighted=date(2023, 7, 1))],
        [_membership(valid_from=joined, start_basis="dated")],
    )
    assert (span.valid_from, span.start_basis) == (joined, "derived")
    assert span.valid_from_latest == date(2023, 7, 1)


def test_a_current_officer_whose_membership_closed_is_not_active() -> None:
    row = _officer(biennium=CURRENT, first_sighted=date(2025, 1, 20), last_sighted=date(2025, 3, 1))
    left = date(2025, 6, 30)
    [span], _ = _build([row], [_membership(start=CURRENT, end=CURRENT, valid_to=left)])
    assert (span.valid_to, span.end_basis, span.is_active) == (left, "derived", False)


def test_each_biennium_is_its_own_span_never_merged() -> None:
    rows = [
        _officer(),
        _officer(
            biennium=CURRENT,
            first_sighted=date(2025, 2, 1),
            last_sighted=date(2025, 3, 1),
        ),
    ]
    spans, _ = _build(rows, [_membership(start="2021-22", end=CURRENT, valid_to=None)])
    assert [s.start_biennium for s in spans] == [PAST, CURRENT]


def test_an_undated_officer_row_narrows_nothing() -> None:
    [span], _ = _build([_officer(first_sighted=None, last_sighted=None)], [_membership()])
    assert span.valid_from_latest == WA_TERMS.end(PAST)


def _refused(rows, memberships, **kw):
    spans, report = _build(rows, memberships, **kw)
    assert spans == []
    [refusal] = report.refusals
    return refusal


def test_an_unrecognized_title_is_refused_by_name() -> None:
    refusal = _refused(
        [_officer(officer_kind=None, position="Co-Chair", refusal="title_unrecognized")],
        [_membership()],
    )
    assert refusal == {
        "biennium": PAST,
        "committee_id": "902",
        "member_id": "100",
        "name": "Lantz",
        "position": "Co-Chair",
        "reason": REFUSAL_TITLE_UNRECOGNIZED,
    }


def test_a_member_no_sponsor_roster_lists_is_refused() -> None:
    """#469's rule: a committee title is a legislator's (the Lt. Governor chairs Rules)."""
    refusal = _refused([_officer()], [_membership()], sponsors=[])
    assert refusal["reason"] == REFUSAL_MEMBER_NOT_LISTED


def test_a_committee_the_biennium_roster_omits_is_refused() -> None:
    """Its org would be unregistered — a gated `unregistered_orgs` — so it is refused here."""
    refusal = _refused([_officer()], [_membership()], committees=[])
    assert refusal["reason"] == REFUSAL_COMMITTEE_NOT_LISTED


def test_an_officer_with_no_membership_on_the_committee_is_refused() -> None:
    refusal = _refused([_officer()], [_membership(committee="903")])
    assert refusal["reason"] == REFUSAL_NOT_A_MEMBER


def test_a_sighting_outside_the_membership_is_refused_not_moved() -> None:
    refusal = _refused(
        [_officer(last_sighted=date(2024, 5, 1))],
        [_membership(valid_to=date(2024, 3, 15), end_basis="dated")],
    )
    assert refusal["reason"] == REFUSAL_SIGHTING_OUTSIDE_TENURE


def test_two_memberships_in_a_biennium_take_the_one_holding_the_sightings() -> None:
    first = _membership(valid_to=date(2023, 6, 30), end_basis="dated")
    second = _membership(valid_from=date(2024, 1, 15), start_basis="dated")
    [span], _ = _build(
        [_officer(first_sighted=date(2024, 2, 1), last_sighted=date(2024, 3, 1))], [first, second]
    )
    assert span.valid_from == date(2024, 1, 15)


def test_a_future_biennium_builds_nothing_and_is_not_a_refusal() -> None:
    spans, report = _build([_officer(biennium="2027-28")], [_membership()])
    assert spans == [] and report.refusals == []


def test_the_report_gives_each_bienniums_join_rate() -> None:
    rows = [
        _officer(),
        _officer(member_id="200", name="Moeller", officer_kind=KIND_COMMITTEE_VICE_CHAIR),
    ]
    _, report = _build(rows, [_membership()])
    counters = report.counters()
    assert counters["bienniums"][PAST] == {
        "staged": 2,
        "built": 1,
        "refused": {REFUSAL_NOT_A_MEMBER: 1},
    }
    assert counters["join_rate"][PAST] == pytest.approx(0.5)
    assert counters["refused"] == 1
    assert counters["refusals"] == report.refusals


def test_the_report_names_at_most_a_sample_and_counts_every_refusal() -> None:
    """CR 2: a new upstream title refuses every row it signs — the nightly line names a
    sample, and the per-reason counts and the total stay whole."""
    report = OfficerReport()
    for member in range(30):
        report.staged[PAST] += 1
        report.refuse(_officer(member_id=str(member)), REFUSAL_TITLE_UNRECOGNIZED)
    counters = report.counters(sample=20)
    assert counters["refused"] == 30
    assert counters["bienniums"][PAST]["refused"] == {REFUSAL_TITLE_UNRECOGNIZED: 30}
    assert len(counters["refusals"]) == 20
    assert report.counters()["refusals"] == report.refusals


def test_a_sighting_before_the_term_inside_a_pre_term_membership_is_refused() -> None:
    """CR 7: the membership may open before the term (a pre-term January seating, #282), but
    the officer span is clamped to the term, so a sighting before it is refused by name."""
    early = WA_TERMS.start(PAST) - timedelta(days=5)
    refusal = _refused(
        [_officer(first_sighted=early + timedelta(days=1))],
        [_membership(valid_from=early, start_basis="dated")],
    )
    assert refusal["reason"] == REFUSAL_SIGHTING_OUTSIDE_TENURE


def test_an_acting_chair_holds_the_chair_acting() -> None:
    [span], _ = _build([_officer(membership_type="acting")], [_membership()])
    assert (span.kind, span.membership_type) == (KIND_COMMITTEE_CHAIR, "acting")


def test_a_row_without_a_membership_type_is_a_principal() -> None:
    [span], _ = _build([_officer(membership_type=None)], [_membership()])
    assert span.membership_type == "principal"


def test_a_title_that_is_no_officer_is_excluded_not_refused() -> None:
    """A budget cabinet is no officer by decision: counted apart, so the refusals and the
    join rate keep meaning 'a title the build could not place'."""
    spans, report = _build(
        [
            _officer(
                officer_kind=None, position="Capital Budget Cabinet", refusal="not_an_officer"
            ),
            _officer(member_id="200"),
        ],
        [_membership(), _membership(member="200")],
    )
    assert [s.member_id for s in spans] == ["200"]
    counters = report.counters()
    assert report.refusals == []
    assert counters["bienniums"][PAST] == {"staged": 1, "built": 1, "refused": {}}
    assert counters["excluded"] == {PAST: {"not_an_officer": 1}}
    assert counters["join_rate"][PAST] == 1.0
