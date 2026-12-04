"""Committee officer spans (#650): staged CAS officer-bienniums → observed tenure spans."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE,
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_VICE_CHAIR,
    KIND_PARTY,
)
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_common.legislative_calendar import WA_TERMS
from usa_wa_pipeline.conformed.officers import (
    REFUSAL_ADOPTION_OUTSIDE_TENURE,
    REFUSAL_COMMITTEE_NOT_LISTED,
    REFUSAL_MEMBER_NOT_LISTED,
    REFUSAL_MEMBERSHIPS_AMBIGUOUS,
    REFUSAL_NOT_A_MEMBER,
    REFUSAL_NOT_SERVING,
    REFUSAL_QUALIFIER_UNMATCHED,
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


def _build(
    rows, memberships, *, current=CURRENT, sponsors=None, committees=None, adopted=(), listed=()
):
    report = OfficerReport()
    named = [*rows, *adopted, *listed]
    bienniums = {r["biennium"] for r in named}
    spans = build_officer_spans(
        rows,
        sponsors=sponsors
        if sponsors is not None
        else [{"biennium": b, "member_id": r["member_id"]} for r in named for b in bienniums],
        committees=committees
        if committees is not None
        else [{"biennium": b, "committee_id": r["committee_id"]} for r in named for b in bienniums],
        memberships=memberships,
        current_biennium=current,
        adopted=adopted,
        listed=listed,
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


# ---- adopted officers (#675): a day-one Journal's adoption and the CAS sightings of one
# role, holder and biennium are ONE tenure -------------------------------------------------

DAY_ONE = WA_TERMS.start(CURRENT)
JOURNAL = "hj_25_001"


def _adoption(**over: Any) -> dict[str, Any]:
    """A joined adoption (``conformed.adopted``): the Journal's row with its WSL ids."""
    row = {
        "biennium": CURRENT,
        "committee_id": "902",
        "committee_agency": "House",
        "committee_name": "Judiciary",
        "member_id": "100",
        "name": "Lantz",
        "position": "Chair",
        "officer_kind": KIND_COMMITTEE_CHAIR,
        "qualifier": None,
        "qualifier_slug": None,
        "membership_type": "principal",
        "adopted_on": DAY_ONE,
        "journal": JOURNAL,
        "source": "usa_wa_legislature_journal",
        "resource_id": "legjournal:hj_25_001:8c6b86077669",
    }
    row.update(over)
    return row


def _sighted(**over: Any) -> dict[str, Any]:
    """A CAS officer row in the current biennium, on the adoption's key."""
    return _officer(
        **{
            "biennium": CURRENT,
            "first_sighted": date(2025, 1, 22),
            "last_sighted": date(2026, 2, 25),
            **over,
        }
    )


def _open(member: str = "100", **over: Any) -> TenureSpan:
    return _membership(member, start=CURRENT, end=CURRENT, valid_to=None, **over)


def _adopted_counts(report: OfficerReport) -> dict[str, Any]:
    return report.counters()["adopted"]["journals"][JOURNAL]


def test_an_adoption_and_its_sightings_are_one_tenure_dated_from_the_adoption() -> None:
    """Case 1, both sources: one span, never two (`assignments_key`). The Journal dates the
    start; the sightings keep narrowing the end."""
    [span], report = _build([_sighted()], [_open()], adopted=[_adoption()])
    assert (span.valid_from, span.start_basis) == (DAY_ONE, "dated")
    assert span.valid_from_latest == DAY_ONE
    assert (span.valid_to, span.end_basis, span.is_active) == (None, "open", True)
    assert (span.first_sighted, span.last_sighted) == (date(2025, 1, 22), date(2026, 2, 25))
    assert report.counters()["bienniums"][CURRENT] == {"staged": 1, "built": 1, "refused": {}}
    counts = _adopted_counts(report)
    assert (counts["dated"], counts["journal_only"], counts["kept_observed"]) == (1, 0, 0)


def test_a_closed_adopted_tenure_keeps_its_last_sighting() -> None:
    """Once the biennium is past, the end is the term's, no earlier than the last report."""
    [span], _ = _build([_sighted()], [_open()], adopted=[_adoption()], current="2027-28")
    assert (span.valid_from, span.start_basis) == (DAY_ONE, "dated")
    assert (span.valid_to, span.end_basis) == (WA_TERMS.end(CURRENT), "observed")
    assert span.valid_to_earliest == date(2026, 2, 25)


def test_an_officer_only_the_journal_names_is_a_dated_tenure() -> None:
    """Case 2, Journal only: Rules reports no bills, so CAS never sees its officers."""
    [span], report = _build([], [_open()], adopted=[_adoption()])
    assert (span.member_id, span.kind, span.discriminator) == ("100", KIND_COMMITTEE_CHAIR, "902")
    assert (span.start_biennium, span.end_biennium) == (CURRENT, CURRENT)
    assert (span.valid_from, span.start_basis, span.valid_from_latest) == (
        DAY_ONE,
        "dated",
        DAY_ONE,
    )
    assert (span.valid_to, span.end_basis, span.is_active) == (None, "open", True)
    assert (span.first_sighted, span.last_sighted) == (None, None)
    # not a CAS officer-biennium: 650a's join rate keeps its meaning
    assert report.counters()["staged"] == 0
    counts = _adopted_counts(report)
    assert (counts["dated"], counts["journal_only"]) == (1, 1)


def test_a_journal_only_tenure_ends_with_the_membership() -> None:
    """Alvarado, House Capital Budget vice chair: adopted on day one, then left for the
    Senate. The title ends when the House membership does, derived."""
    left = date(2025, 1, 21)
    membership = _membership(start=PAST, end=CURRENT, valid_to=left, end_basis="derived")
    [span], _ = _build([], [membership], adopted=[_adoption()])
    assert (span.valid_from, span.start_basis) == (DAY_ONE, "dated")
    assert (span.valid_to, span.end_basis, span.is_active) == (left, "derived", False)
    assert span.valid_to_earliest == DAY_ONE


def test_an_officer_only_cas_sees_stays_observed() -> None:
    """Case 3, CAS only (Stanford's Vice Chair, Operating; the 2026 appointments): the
    Journal names someone else, and this tenure is what it was."""
    other = _adoption(member_id="200", name="Moeller")
    spans, report = _build([_sighted()], [_open(), _open("200")], adopted=[other])
    by_member = {s.member_id: s for s in spans}
    assert (by_member["100"].valid_from, by_member["100"].start_basis) == (DAY_ONE, "observed")
    assert by_member["100"].valid_from_latest == date(2025, 1, 22)
    assert by_member["200"].start_basis == "dated"


def test_a_mid_session_change_is_two_tenures_on_one_role() -> None:
    """Case 4: the Journal adopts one holder, and CAS later sees another under the title
    (Volz, then Barnard). Two holders of one role overlap; neither is moved or closed."""
    successor = _sighted(
        member_id="200", name="Barnard", first_sighted=date(2025, 1, 28), signatures=39
    )
    adopted = _sighted(first_sighted=date(2025, 1, 21), last_sighted=date(2025, 1, 21))
    spans, _ = _build(
        [adopted, successor], [_open(), _open("200")], adopted=[_adoption(name="Volz")]
    )
    assert [(s.member_id, s.kind, s.discriminator, s.start_basis) for s in spans] == [
        ("100", KIND_COMMITTEE_CHAIR, "902", "dated"),
        ("200", KIND_COMMITTEE_CHAIR, "902", "observed"),
    ]
    assert all(s.is_active for s in spans)
    assert len({s.source_id for s in spans}) == 2


def test_a_qualified_adoption_meets_cas_on_the_folded_qualifier() -> None:
    over = {
        "officer_kind": KIND_COMMITTEE_VICE_CHAIR,
        "qualifier_slug": "k-12",
        "committee_id": "4024",
    }
    [span], _ = _build(
        [_sighted(position="Vice Chair, K-12", qualifier="K-12", **over)],
        [_open(committee="4024")],
        adopted=[_adoption(position="Vice Chair, K-12", qualifier="K-12", **over)],
    )
    assert (span.discriminator, span.start_basis) == ("4024-k-12", "dated")


def test_a_sighting_before_the_adoption_keeps_the_start_observed() -> None:
    """The holder signed under the title before the list that adopts them (a later issue's
    list): the adoption was not the start, so it dates nothing. Counted, never moved."""
    later = date(2025, 2, 3)
    [span], report = _build([_sighted()], [_open()], adopted=[_adoption(adopted_on=later)])
    assert (span.valid_from, span.start_basis) == (DAY_ONE, "observed")
    assert span.valid_from_latest == date(2025, 1, 22)
    counts = _adopted_counts(report)
    assert (counts["dated"], counts["kept_observed"], counts["refused"]) == (0, 1, {})


def test_an_adoption_outside_the_membership_is_refused_and_the_sightings_still_build() -> None:
    joined = date(2025, 1, 20)
    membership = _open(valid_from=joined, start_basis="dated")
    [span], report = _build([_sighted()], [membership], adopted=[_adoption()])
    assert (span.valid_from, span.start_basis) == (joined, "derived")
    assert _adopted_counts(report)["refused"] == {REFUSAL_ADOPTION_OUTSIDE_TENURE: 1}
    [refusal] = report.adoption.refusals
    assert (refusal["journal"], refusal["printed_name"], refusal["reason"]) == (
        JOURNAL,
        "Lantz",
        REFUSAL_ADOPTION_OUTSIDE_TENURE,
    )


def test_a_journal_only_adoption_outside_the_membership_builds_nothing() -> None:
    membership = _open(valid_from=date(2025, 1, 20), start_basis="dated")
    spans, report = _build([], [membership], adopted=[_adoption()])
    assert spans == []
    assert _adopted_counts(report)["refused"] == {REFUSAL_ADOPTION_OUTSIDE_TENURE: 1}


def test_a_journal_only_officer_with_no_membership_is_refused_by_name() -> None:
    spans, report = _build([], [_open(committee="903")], adopted=[_adoption()])
    assert spans == [] and report.refusals == []
    assert _adopted_counts(report)["refused"] == {REFUSAL_NOT_A_MEMBER: 1}


def test_an_adoption_whose_sightings_are_refused_is_refused_with_them() -> None:
    """One claim, one outcome: the adoption never builds a second span beside a refusal."""
    spans, report = _build([_sighted()], [_open(committee="903")], adopted=[_adoption()])
    assert spans == []
    assert [r["reason"] for r in report.refusals] == [REFUSAL_NOT_A_MEMBER]
    assert _adopted_counts(report)["refused"] == {REFUSAL_NOT_A_MEMBER: 1}


def test_an_adoption_after_the_current_biennium_builds_nothing() -> None:
    future = _adoption(biennium="2027-28", adopted_on=WA_TERMS.start("2027-28"))
    spans, report = _build([], [_open()], adopted=[future])
    assert spans == [] and report.adoption.refusals == []


def test_two_adoptions_of_one_tenure_date_it_from_the_earlier() -> None:
    """A later issue reprinting the list adopts no one twice."""
    later = _adoption(adopted_on=date(2025, 2, 3), journal="hj_25_020")
    [span], report = _build([], [_open()], adopted=[later, _adoption()])
    assert span.valid_from == DAY_ONE
    assert report.counters()["adopted"]["dated"] == 1


def test_an_adopted_principal_who_signed_acting_holds_the_title() -> None:
    """650a's rule: acting only where every source says so."""
    [span], _ = _build([_sighted(membership_type="acting")], [_open()], adopted=[_adoption()])
    assert span.membership_type == "principal"
    [span], _ = _build(
        [_sighted(membership_type="acting")],
        [_open()],
        adopted=[_adoption(membership_type="acting")],
    )
    assert span.membership_type == "acting"


def test_the_officer_report_carries_the_adoptions() -> None:
    _, report = _build([_sighted()], [_open()], adopted=[_adoption()])
    counters = report.counters(sample=5)
    assert counters["adopted"]["dated"] == 1
    assert counters["adopted"]["refusals"] == []


# --- #678: the directories' listings ------------------------------------------------------

EDITION = "2023-telephone-directory-committee-assignments"
EARLY = "1995-96"


def _listing(**over: Any) -> dict[str, Any]:
    """A joined listing (``conformed.listed``): the edition's row with its WSL ids."""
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
        "membership_type": "principal",
        "edition": EDITION,
        "source": "usa_wa_legislature_directory",
        "resource_id": "legdir:2023-telephone-directory-committee-assignments:aaaaaaaaaaaa",
    }
    row.update(over)
    return row


def _party(member: str = "100", start: str = EARLY, end: str = EARLY, **over: Any) -> TenureSpan:
    to = over.pop("valid_to", WA_TERMS.end(end))
    return TenureSpan(
        member_id=member,
        kind=KIND_PARTY,
        discriminator=over.pop("discriminator", "democratic"),
        start_biennium=start,
        end_biennium=end,
        valid_from=over.pop("valid_from", WA_TERMS.start(start)),
        valid_to=to,
        is_active=to is None,
        terms=WA_TERMS,
        **over,
    )


def _listed_counts(report: OfficerReport, edition: str = EDITION) -> dict[str, Any]:
    return report.counters()["listed"]["editions"][edition]


def test_a_listing_confirms_the_tenure_its_sightings_build_and_moves_nothing() -> None:
    """A directory says who held a title in its biennium, never since when: the sighted span
    is what it was, and the listing is counted, confirmed."""
    alone, _ = _build([_officer()], [_membership()])
    [span], report = _build([_officer()], [_membership()], listed=[_listing()])
    assert [span] == alone
    counts = _listed_counts(report)
    assert (counts["confirmed"], counts["listed_only"]) == (1, 0)
    assert report.counters()["bienniums"][PAST] == {"staged": 1, "built": 1, "refused": {}}


def test_a_listing_confirms_the_tenure_an_adoption_builds() -> None:
    listing = _listing(biennium=CURRENT)
    alone, _ = _build([], [_open()], adopted=[_adoption()])
    spans, report = _build([], [_open()], adopted=[_adoption()], listed=[listing])
    assert spans == alone
    assert _listed_counts(report)["confirmed"] == 1


def test_an_officer_only_a_directory_lists_holds_the_term_clamped_to_the_membership() -> None:
    """Rules reports no bills, and no Journal before 2025 is read: the edition is the only
    witness. Observed at the term's edges, and nothing sighted."""
    [span], report = _build([], [_membership()], listed=[_listing()])
    assert (span.member_id, span.kind, span.discriminator) == ("100", KIND_COMMITTEE_CHAIR, "902")
    assert (span.valid_from, span.start_basis) == (WA_TERMS.start(PAST), "observed")
    assert (span.valid_to, span.end_basis) == (WA_TERMS.end(PAST), "observed")
    assert (span.first_sighted, span.last_sighted) == (None, None)
    assert report.counters()["staged"] == 0  # no CAS row: 650a's join rate keeps its meaning
    assert _listed_counts(report)["listed_only"] == 1


def test_a_listed_only_tenure_ends_with_the_membership() -> None:
    left = date(2023, 6, 30)
    [span], _ = _build([], [_membership(valid_to=left, end_basis="derived")], listed=[_listing()])
    assert (span.valid_to, span.end_basis) == (left, "derived")


def test_a_listed_officer_with_no_membership_where_the_biennium_has_some_is_refused() -> None:
    spans, report = _build([], [_membership(committee="903")], listed=[_listing()])
    assert spans == []
    assert _listed_counts(report)["refused"] == {REFUSAL_NOT_A_MEMBER: 1}


def test_two_memberships_and_no_day_to_choose_one_is_refused() -> None:
    """A listing has no day: of two memberships on the committee that biennium, it cannot
    say which held the title."""
    first = _membership(valid_to=date(2023, 3, 1))
    second = _membership(valid_from=date(2023, 9, 1))
    spans, report = _build([], [first, second], listed=[_listing()])
    assert spans == []
    assert _listed_counts(report)["refused"] == {REFUSAL_MEMBERSHIPS_AMBIGUOUS: 1}


def test_where_no_membership_is_archived_a_listing_holds_the_members_service() -> None:
    """1991-92 → 1997-98: WSL archives no committee membership, so the clamp is the
    member's own service that biennium (the union of the party spans), derived where it
    starts or ends inside the term (Locke left the House 1994-01-03)."""
    early = _listing(biennium=EARLY)
    [span], report = _build([], [_membership(), _party()], listed=[early])
    assert (span.valid_from, span.start_basis) == (WA_TERMS.start(EARLY), "observed")
    assert (span.valid_to, span.end_basis) == (WA_TERMS.end(EARLY), "observed")
    assert _listed_counts(report)["listed_only"] == 1
    left = date(1995, 6, 30)
    [span], _ = _build([], [_party(valid_to=left)], listed=[early])
    assert (span.valid_to, span.end_basis) == (left, "derived")


def test_a_party_switch_is_one_unbroken_service() -> None:
    switched = date(1995, 6, 30)
    parties = [
        _party(valid_to=switched),
        _party(valid_from=switched + timedelta(days=1), discriminator="republican"),
    ]
    [span], _ = _build([], parties, listed=[_listing(biennium=EARLY)])
    assert (span.valid_from, span.valid_to) == (WA_TERMS.start(EARLY), WA_TERMS.end(EARLY))


def test_where_no_membership_is_archived_a_listing_with_no_service_is_refused() -> None:
    spans, report = _build([], [_party(member="200")], listed=[_listing(biennium=EARLY)])
    assert spans == []
    assert _listed_counts(report)["refused"] == {REFUSAL_NOT_SERVING: 1}


def test_a_listing_whose_sightings_are_refused_is_refused_with_them() -> None:
    spans, report = _build([_officer()], [_membership(committee="903")], listed=[_listing()])
    assert spans == []
    assert _listed_counts(report)["refused"] == {REFUSAL_NOT_A_MEMBER: 1}


def test_two_editions_listing_one_tenure_build_it_once() -> None:
    later = _listing(edition="2024-telephone-directory", resource_id="legdir:2024:bbbbbbbbbbbb")
    spans, report = _build([], [_membership()], listed=[_listing(), later])
    assert len(spans) == 1
    assert _listed_counts(report)["listed_only"] == 1
    assert _listed_counts(report, "2024-telephone-directory")["listed_only"] == 1


def test_two_editions_listing_two_holders_build_two_overlapping_tenures() -> None:
    """Nothing dates the handover between editions, so neither tenure is closed (#675)."""
    successor = _listing(member_id="200", edition="2024-telephone-directory")
    spans, _ = _build([], [_membership(), _membership("200")], listed=[_listing(), successor])
    assert sorted(s.member_id for s in spans) == ["100", "200"]
    assert {(s.valid_from, s.valid_to) for s in spans} == {
        (WA_TERMS.start(PAST), WA_TERMS.end(PAST))
    }


def test_a_listing_after_the_current_biennium_builds_nothing() -> None:
    future = _listing(biennium="2027-28")
    spans, report = _build([], [_open()], listed=[future])
    assert spans == [] and report.listing.refusals == []


def test_a_listing_beside_its_holders_tenure_under_another_qualifier_builds_nothing() -> None:
    """2017 Senate prints Rolfes ``Asst. Ranking Minority Member, Operating``; CAS sees her
    sign ``…, Operating Budget``. One title respelled is never a second role: the listing
    is refused, and the sighted tenure is what it was."""
    sighted = _officer(qualifier="Operating Budget", qualifier_slug="operating-budget")
    respelled = _listing(qualifier="Operating", qualifier_slug="operating")
    alone, _ = _build([sighted], [_membership()])
    spans, report = _build([sighted], [_membership()], listed=[respelled])
    assert spans == alone
    assert _listed_counts(report)["refused"] == {REFUSAL_QUALIFIER_UNMATCHED: 1}


def test_two_editions_respelling_a_title_neither_sighted_build_both() -> None:
    """2001 House prints Co-Chair (tied), 2002 Chair: two titles nothing else witnesses, each
    the edition's own."""
    co = _listing(qualifier="Co", qualifier_slug="co")
    chair = _listing(edition="2024-telephone-directory")
    spans, _ = _build([], [_membership()], listed=[co, chair])
    assert sorted(s.discriminator for s in spans) == ["902", "902-co"]
