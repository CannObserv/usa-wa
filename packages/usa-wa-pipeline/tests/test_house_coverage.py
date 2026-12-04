"""The House coverage checks (#591): what a ballot backfill may never take from the record.

"No published House span is lost" is read in days, not ``span_key``s. A backfill re-keys a
tenure whenever it finds the tenure started earlier, so a span-key diff reports every
deepening as a loss. These pin the two pure checks the acceptance test runs over the
published set: the days each holder held each seat, and the member-bienniums no House
tenure overlaps.
"""

from datetime import date

from usa_wa_pipeline.house_coverage import lost_house_days, unpositioned_member_bienniums

SEAT = "chamber-house:ld-3-position-2"


def _row(member_id: str, valid_from: date, valid_to: date | None, **over) -> dict:
    row = {
        "member_id": member_id,
        "source": "usa_wa_legislature",
        "role_key": SEAT,
        "span_kind": "chamber-house",
        "valid_from": valid_from,
        "valid_to": valid_to,
    }
    row.update(over)
    return row


def _sponsor(member_id: str, biennium: str, district: str | None = "3", **over) -> dict:
    row = {
        "member_id": member_id,
        "biennium": biennium,
        "agency": "House",
        "last_name": f"Member{member_id}",
        "district": district,
    }
    row.update(over)
    return row


def test_a_rekeyed_tenure_holding_the_same_days_loses_nothing() -> None:
    """Ormsby's shape: the backfill moves the key a biennium later and keeps every day."""
    published = [_row("9207", date(2003, 9, 30), None, span_start_biennium="2003-04")]
    rebuilt = [_row("9207", date(2003, 9, 30), None, span_start_biennium="2005-06")]
    assert lost_house_days(published, rebuilt) == []


def test_a_deepened_tenure_loses_nothing() -> None:
    published = [_row("1", date(2003, 1, 13), date(2009, 1, 11))]
    rebuilt = [_row("1", date(1991, 1, 14), date(2009, 1, 11))]
    assert lost_house_days(published, rebuilt) == []


def test_a_later_start_loses_the_days_before_it() -> None:
    published = [_row("1", date(2003, 1, 13), date(2009, 1, 11))]
    rebuilt = [_row("1", date(2003, 9, 30), date(2009, 1, 11))]
    [(row, first)] = lost_house_days(published, rebuilt)
    assert (row["member_id"], first) == ("1", date(2003, 1, 13))


def test_an_earlier_end_loses_the_day_after_it() -> None:
    published = [_row("1", date(2003, 1, 13), None)]
    rebuilt = [_row("1", date(2003, 1, 13), date(2007, 11, 1))]
    [(_, first)] = lost_house_days(published, rebuilt)
    assert first == date(2007, 11, 2)


def test_a_vanished_tenure_is_lost_from_its_first_day() -> None:
    published = [_row("1", date(2003, 1, 13), date(2005, 1, 9))]
    [(_, first)] = lost_house_days(published, [])
    assert first == date(2003, 1, 13)


def test_two_rebuilt_tenures_that_meet_hold_the_days_between_them() -> None:
    """A tenure split at a handoff (one ends the day the next opens, or the day before)
    still holds every day of the published one."""
    published = [_row("1", date(2003, 1, 13), date(2011, 1, 9))]
    rebuilt = [
        _row("1", date(2003, 1, 13), date(2005, 1, 9)),
        _row("1", date(2005, 1, 10), date(2007, 1, 7)),
        _row("1", date(2007, 1, 7), date(2011, 1, 9)),
    ]
    assert lost_house_days(published, rebuilt) == []


def test_a_gap_between_rebuilt_tenures_is_lost() -> None:
    published = [_row("1", date(2003, 1, 13), date(2011, 1, 9))]
    rebuilt = [
        _row("1", date(2003, 1, 13), date(2005, 1, 9)),
        _row("1", date(2007, 1, 8), date(2011, 1, 9)),
    ]
    [(_, first)] = lost_house_days(published, rebuilt)
    assert first == date(2005, 1, 10)


def test_days_held_in_another_seat_do_not_count() -> None:
    published = [_row("1", date(2003, 1, 13), date(2005, 1, 9))]
    rebuilt = [
        _row("1", date(2003, 1, 13), date(2005, 1, 9), role_key="chamber-house:ld-3-position-1")
    ]
    assert len(lost_house_days(published, rebuilt)) == 1


def test_days_held_by_the_same_id_in_another_identity_space_do_not_count() -> None:
    published = [_row("1", date(2003, 1, 13), date(2005, 1, 9))]
    rebuilt = [_row("1", date(2003, 1, 13), date(2005, 1, 9), source="usa_wa_legislature_roster")]
    assert len(lost_house_days(published, rebuilt)) == 1


def test_only_house_tenures_are_checked() -> None:
    published = [_row("1", date(2003, 1, 13), None, span_kind="party", role_key="party:d")]
    assert lost_house_days(published, []) == []


def test_a_member_biennium_no_house_tenure_overlaps_is_unpositioned() -> None:
    sponsors = [_sponsor("1", "2001-02"), _sponsor("1", "2003-04")]
    rows = [_row("1", date(2003, 1, 13), None)]
    assert unpositioned_member_bienniums(rows, sponsors, through="2007-08") == {
        ("1", "2001-02"): "Member1 (LD 3)"
    }


def test_a_mid_biennium_seating_positions_its_biennium() -> None:
    """Orcutt's shape: seated 2002-01-04, keyed 2003-04 — 2001-02 is held by date."""
    sponsors = [_sponsor("7635", "2001-02")]
    rows = [_row("7635", date(2002, 1, 4), None, span_start_biennium="2003-04")]
    assert unpositioned_member_bienniums(rows, sponsors, through="2007-08") == {}


def test_a_tenure_ending_before_the_term_opens_positions_nothing_in_it() -> None:
    """Lovick's shape: re-elected, departed 2007-01-05, three days before the 2007-08 term."""
    sponsors = [_sponsor("3476", "2007-08", district="44")]
    rows = [_row("3476", date(1999, 1, 11), date(2007, 1, 5))]
    assert unpositioned_member_bienniums(rows, sponsors, through="2007-08") == {
        ("3476", "2007-08"): "Member3476 (LD 44)"
    }


def test_a_tenure_ending_on_the_terms_first_day_positions_nothing_in_it() -> None:
    """valid_to is a handoff day: the successor may open on it."""
    sponsors = [_sponsor("1", "2007-08")]
    rows = [_row("1", date(2005, 1, 10), date(2007, 1, 8))]
    assert ("1", "2007-08") in unpositioned_member_bienniums(rows, sponsors, through="2007-08")


def test_bienniums_after_through_senators_and_districtless_rows_are_not_counted() -> None:
    sponsors = [
        _sponsor("1", "2009-10"),
        _sponsor("2", "2001-02", agency="Senate"),
        _sponsor("3", "2001-02", district=None),
    ]
    assert unpositioned_member_bienniums([], sponsors, through="2007-08") == {}


def test_only_a_house_tenure_positions_a_member() -> None:
    sponsors = [_sponsor("1", "2001-02")]
    rows = [_row("1", date(2001, 1, 8), None, span_kind="party", role_key="party:d")]
    assert ("1", "2001-02") in unpositioned_member_bienniums(rows, sponsors, through="2007-08")


def test_an_earlier_tenure_in_the_same_seat_holds_none_of_a_later_ones_days() -> None:
    """A return to the seat: the first tenure ends before the published one opens."""
    published = [_row("1", date(2009, 1, 12), date(2011, 1, 9))]
    rebuilt = [_row("1", date(2003, 1, 13), date(2005, 1, 9))]
    [(_, first)] = lost_house_days(published, rebuilt)
    assert first == date(2009, 1, 12)
