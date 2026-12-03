"""Unit tests for the merged-span tenure builder (#78, the Phase B core).

Pure function over per-member biennium observations → merged `valid_from..valid_to`
spans. Crafted sequences cover: single term, multi-term contiguous (one span), dormancy
gap (two spans), party/seat change (new span), chamber move (two overlapping spans), the
open current-biennium end, and rollover closing a span.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from clearinghouse_domain_legislative.tenure_spans import (
    Observation,
    TenureSpan,
    build_tenure_spans,
)
from clearinghouse_domain_legislative.terms import CALENDAR_YEAR

CURRENT = "2025-26"


def _obs(member_id, kind, disc, *bienniums):
    return [Observation(member_id, kind, disc, b) for b in bienniums]


def _spans(observations, current=CURRENT):
    return build_tenure_spans(observations, current_biennium=current)


def test_single_current_term_is_open_and_active():
    (span,) = _spans(_obs("100", "chamber-senate", "5", "2025-26"))
    assert span.start_biennium == "2025-26" and span.end_biennium == "2025-26"
    assert span.valid_from == date(2025, 1, 1)
    assert span.valid_to is None and span.is_active is True
    assert span.source_id == "100:chamber-senate:5:2025-26"


def test_single_past_term_is_closed():
    (span,) = _spans(_obs("100", "chamber-senate", "5", "2021-22"))
    assert span.valid_from == date(2021, 1, 1)
    assert span.valid_to == date(2022, 12, 31) and span.is_active is False


def test_contiguous_terms_merge_into_one_span():
    span_list = _spans(_obs("100", "chamber-senate", "5", "2021-22", "2023-24", "2025-26"))
    assert len(span_list) == 1
    span = span_list[0]
    assert span.start_biennium == "2021-22" and span.end_biennium == "2025-26"
    assert span.valid_from == date(2021, 1, 1)
    assert span.valid_to is None and span.is_active is True  # reaches current → open
    assert span.source_id == "100:chamber-senate:5:2021-22"  # keyed on tenure start


def test_dormancy_gap_splits_into_two_spans():
    # Served 2017-18, out for 2019-20, back 2021-22 → two spans (a gap breaks tenure).
    span_list = sorted(
        _spans(_obs("100", "chamber-senate", "5", "2017-18", "2021-22")),
        key=lambda s: s.start_biennium,
    )
    assert [s.start_biennium for s in span_list] == ["2017-18", "2021-22"]
    assert span_list[0].valid_to == date(2018, 12, 31) and span_list[0].is_active is False
    assert span_list[1].valid_to == date(2022, 12, 31) and span_list[1].is_active is False


def test_a_return_inside_contiguous_biennia_opens_a_second_span():
    """usa-wa#517: a member who left and came back within adjacent biennia (Malstrom,
    LD-27: 1933-36, then elected Nov. 8, 1938 after Brown's death) has no biennium gap
    to split on. A source that can see the return flags it, and the run breaks there:
    the first tenure keeps its key, the return gets its own."""
    obs = _obs("m", "chamber-senate", "27", "1933-34", "1935-36", "1939-40") + [
        Observation("m", "chamber-senate", "27", "1937-38", opens_tenure=True)
    ]
    head, tail = sorted(_spans(obs), key=lambda s: s.start_biennium)
    assert (head.start_biennium, head.end_biennium) == ("1933-34", "1935-36")
    assert head.valid_to == date(1936, 12, 31)
    assert (tail.start_biennium, tail.end_biennium) == ("1937-38", "1939-40")
    assert tail.valid_from == date(1937, 1, 1)
    assert tail.source_id == "m:chamber-senate:27:1937-38"


def test_the_break_wins_over_an_unflagged_duplicate_of_its_biennium():
    """Observations are a set per biennium; the flag is too, so a second, unflagged
    observation of the return biennium cannot quietly re-merge the two tenures."""
    obs = _obs("m", "chamber-senate", "9", "1913-14", "1915-16", "1917-18") + [
        Observation("m", "chamber-senate", "9", "1917-18", opens_tenure=True)
    ]
    assert [s.start_biennium for s in sorted(_spans(obs), key=lambda s: s.start_biennium)] == [
        "1913-14",
        "1917-18",
    ]


def test_a_break_on_a_run_head_changes_nothing():
    """A flag where a run starts anyway — the first biennium, or after a gap — is
    the same tenure the builder would have opened."""
    flagged = [Observation("m", "chamber-senate", "5", "2017-18", opens_tenure=True)]
    plain = _obs("m", "chamber-senate", "5", "2021-22")
    gap = [Observation("m", "chamber-senate", "5", "2021-22", opens_tenure=True)]
    assert _spans(flagged + plain) == _spans(_obs("m", "chamber-senate", "5", "2017-18") + gap)
    assert len(_spans(flagged + plain)) == 2


def test_a_break_is_scoped_to_its_own_tenure_key():
    """The flag is per (member, kind, discriminator): a seat return never splits the
    member's party run, which merges across gaps anyway (#289)."""
    obs = _obs("m", "party", "democratic", "1933-34", "1935-36", "1937-38") + [
        Observation("m", "chamber-senate", "27", "1937-38", opens_tenure=True)
    ]
    (party,) = [s for s in _spans(obs) if s.kind == "party"]
    assert (party.start_biennium, party.end_biennium) == ("1933-34", "1937-38")


def test_empty_observations_yield_no_spans():
    assert build_tenure_spans([], current_biennium=CURRENT) == []


def test_gap_then_current_run_closes_past_and_opens_present():
    # Left after 2019-20, out for 2021-22, returned 2023-24 and still serving: a closed
    # past span + an open current span for one member.
    span_list = sorted(
        _spans(_obs("100", "chamber-senate", "5", "2019-20", "2023-24", "2025-26")),
        key=lambda s: s.start_biennium,
    )
    assert [s.start_biennium for s in span_list] == ["2019-20", "2023-24"]
    past, present = span_list
    assert past.end_biennium == "2019-20"
    assert past.valid_to == date(2020, 12, 31) and past.is_active is False
    assert present.end_biennium == "2025-26"
    assert present.valid_to is None and present.is_active is True


def test_party_switch_is_two_spans():
    # Same kind (party), different discriminator (D then R) → distinct tenures.
    obs = _obs("100", "party", "democratic", "2021-22") + _obs(
        "100", "party", "republican", "2023-24"
    )
    span_list = sorted(_spans(obs), key=lambda s: s.discriminator)
    assert [s.discriminator for s in span_list] == ["democratic", "republican"]
    assert span_list[0].valid_to == date(2022, 12, 31)  # D tenure closed
    assert span_list[1].discriminator == "republican"


def test_chamber_move_yields_two_spans_touching_the_move_biennium():
    # House through 2023-24, Senate from 2023-24 (mid-biennium mover): distinct kinds, both
    # valid in 2023-24.
    obs = _obs("100", "chamber-house", "5:Position 1", "2021-22", "2023-24") + _obs(
        "100", "chamber-senate", "5", "2023-24", "2025-26"
    )
    by_kind = {s.kind: s for s in _spans(obs)}
    assert by_kind["chamber-house"].end_biennium == "2023-24"
    assert by_kind["chamber-house"].valid_to == date(2024, 12, 31)  # left the House
    # A colon-bearing discriminator (LD:Position) rides source_id verbatim — opaque upsert
    # key, never parsed back (the embedded colons are intentional, not a delimiter clash).
    assert by_kind["chamber-house"].source_id == "100:chamber-house:5:Position 1:2021-22"
    assert by_kind["chamber-senate"].start_biennium == "2023-24"
    assert by_kind["chamber-senate"].is_active is True  # still in the Senate


def test_distinct_members_and_kinds_are_separate_spans():
    obs = (
        _obs("100", "party", "democratic", "2025-26")
        + _obs("100", "chamber-senate", "5", "2025-26")
        + _obs("200", "party", "republican", "2025-26")
    )
    spans = _spans(obs)
    assert len(spans) == 3
    assert {(s.member_id, s.kind) for s in spans} == {
        ("100", "party"),
        ("100", "chamber-senate"),
        ("200", "party"),
    }


def test_duplicate_observations_collapse():
    # The same (member, kind, disc, biennium) observed twice must not double-count.
    obs = _obs("100", "chamber-senate", "5", "2025-26") * 2
    assert len(_spans(obs)) == 1


def test_output_is_deterministically_ordered():
    obs = _obs("200", "party", "republican", "2025-26") + _obs(
        "100", "chamber-senate", "5", "2025-26"
    )
    a = _spans(obs)
    b = _spans(list(reversed(obs)))
    assert a == b  # order-independent, stable output
    assert all(isinstance(s, TenureSpan) for s in a)


class _SecondMondayTerms:
    """A jurisdiction's term calendar (#598): terms start on a stated day, not Jan 1."""

    _STARTS = {
        "2021-22": date(2021, 1, 11),
        "2023-24": date(2023, 1, 9),
        "2025-26": date(2025, 1, 13),
        "2027-28": date(2027, 1, 11),
    }

    def start(self, label):
        return self._STARTS[label]

    def end(self, label):
        start = int(label[:4]) + 2
        return self._STARTS[f"{start}-{(start + 1) % 100:02d}"] - timedelta(days=1)

    def biennium_on(self, day):
        return max((b for b, s in self._STARTS.items() if s <= day), key=lambda b: b)


def test_observed_edges_follow_the_term_calendar_it_is_given():
    """#598: the engine is jurisdiction-agnostic, so the term calendar is a parameter. An
    observed start is the term's first day and an observed end its last day."""
    terms = _SecondMondayTerms()
    (span,) = build_tenure_spans(
        _obs("100", "chamber-senate", "5", "2021-22", "2023-24"),
        current_biennium=CURRENT,
        terms=terms,
    )
    assert span.valid_from == date(2021, 1, 11)
    assert span.valid_to == date(2025, 1, 12)
    assert span.valid_from_latest == date(2023, 1, 8)  # the start biennium's last day
    assert span.valid_to_earliest == date(2023, 1, 9)  # the end biennium's first day


def test_the_term_calendar_survives_replace_and_stays_out_of_equality():
    """Spans carry their calendar, so a writer that moves an edge (``replace``) keeps the
    bounds right, and two spans equal on every fact stay equal whatever calendar built them."""
    terms = _SecondMondayTerms()
    (span,) = build_tenure_spans(
        _obs("100", "chamber-senate", "5", "2023-24"), current_biennium=CURRENT, terms=terms
    )
    moved = replace(span, end_biennium="2025-26", valid_to=date(2027, 1, 10))
    assert moved.valid_to_earliest == date(2025, 1, 13)
    plain = replace(span, terms=CALENDAR_YEAR)
    assert plain == span


def test_the_default_calendar_is_the_calendar_year():
    (span,) = _spans(_obs("100", "chamber-senate", "5", "2021-22"))
    assert span.terms is CALENDAR_YEAR
    assert (span.valid_from, span.valid_to) == (date(2021, 1, 1), date(2022, 12, 31))


# ---- sightings (usa-wa#650) ---------------------------------------------------------
# A dated sighting inside a span — a committee report its holder signed — narrows the
# interval without moving an edge: the true start is no later than the first sighting,
# the true end no earlier than the last.


def _officer(**kw):
    base = dict(
        member_id="100",
        kind="committee-chair",
        discriminator="902",
        start_biennium="2003-04",
        end_biennium="2003-04",
        valid_from=date(2003, 1, 1),
        valid_to=date(2004, 12, 31),
        is_active=False,
    )
    return TenureSpan(**{**base, **kw})


def test_a_first_sighting_bounds_an_observed_start_from_above():
    span = _officer(first_sighted=date(2003, 1, 17))
    assert span.start_basis == "observed"
    assert span.valid_from == date(2003, 1, 1)
    assert span.valid_from_latest == date(2003, 1, 17)


def test_a_last_sighting_bounds_an_observed_end_from_below():
    span = _officer(last_sighted=date(2004, 3, 2))
    assert span.end_basis == "observed"
    assert span.valid_to_earliest == date(2004, 3, 2)


def test_a_sighting_never_widens_the_interval():
    """The biennium rule already bounds a start in its first biennium; a sighting later
    than that bound tells us nothing narrower, so the rule's bound stands."""
    late = _officer(
        end_biennium="2005-06", valid_to=date(2006, 12, 31), first_sighted=date(2005, 3, 1)
    )
    assert late.valid_from_latest == date(2004, 12, 31)
    early = _officer(
        end_biennium="2005-06", valid_to=date(2006, 12, 31), last_sighted=date(2003, 6, 1)
    )
    assert early.valid_to_earliest == date(2005, 1, 1)


def test_a_sighting_narrows_a_derived_edge_too():
    span = _officer(
        valid_from=date(2003, 5, 1),
        start_basis="derived",
        valid_to=date(2004, 2, 1),
        end_basis="derived",
        first_sighted=date(2003, 5, 9),
        last_sighted=date(2004, 1, 20),
    )
    assert span.valid_from_latest == date(2003, 5, 9)
    assert span.valid_to_earliest == date(2004, 1, 20)


def test_an_open_span_keeps_its_first_sighting_and_reports_no_end():
    span = _officer(valid_to=None, is_active=True, first_sighted=date(2003, 2, 1))
    assert span.valid_from_latest == date(2003, 2, 1)
    assert span.valid_to_earliest is None


def test_a_sighting_outside_the_span_is_refused():
    with pytest.raises(ValueError, match="sighting"):
        _officer(first_sighted=date(2002, 12, 31))
    with pytest.raises(ValueError, match="sighting"):
        _officer(last_sighted=date(2005, 1, 1))
    with pytest.raises(ValueError, match="sighting"):
        _officer(first_sighted=date(2004, 6, 1), last_sighted=date(2004, 5, 1))


def test_an_edge_moved_past_a_sighting_is_refused():
    """A writer that moves an edge past a sighting must restate it, or the write fails."""
    span = _officer(first_sighted=date(2003, 1, 17))
    with pytest.raises(ValueError, match="sighting"):
        replace(span, valid_from=date(2003, 2, 1), start_basis="derived")


def test_sightings_leave_the_identity_alone():
    assert _officer(first_sighted=date(2003, 1, 17)).source_id == _officer().source_id
