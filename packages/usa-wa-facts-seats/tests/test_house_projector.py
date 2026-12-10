"""Unit tests for the pure House-seat projector (#101).

The re-partition's core projection: the sitting House roster (WSL — who sits / LD / party)
joined to the SOS filing archive (the Position 1/2 qualifier) → tenure
:class:`~clearinghouse_domain_legislative.tenure_spans.Observation`s keyed on the House span
discriminator. Pure — no DB, no session. A member with no resolvable SOS position emits nothing
(OQ1: post-1965 "position unknown" is a data gap, not a position-less seat).
"""

from __future__ import annotations

from clearinghouse_domain_legislative.span_kinds import KIND_HOUSE
from clearinghouse_domain_legislative.tenure_spans import Observation
from usa_wa_common.ballot import HousePosition
from usa_wa_common.names import surname_match_set
from usa_wa_common.parties import sos_party_slug
from usa_wa_facts_seats.house.projector import build_house_seat_observations
from usa_wa_facts_seats.house.roster import build_house_roster

BIENNIUM = "2013-14"


def _sponsor(mid, ld, last, *, party="Democrat", first="Ann"):
    return {
        "Id": mid,
        "FirstName": first,
        "LastName": last,
        "District": str(ld),
        "Party": party,
        "Agency": "House",
        "Name": f"{first} {last}",
    }


def _filing(ld, position, ballot_name, *, party="(Prefers Democratic Party)"):
    return ld, HousePosition(
        qualifier=f"Position {position}",
        name_keys=frozenset(surname_match_set(ballot_name)),
        party_slug=sos_party_slug(party),
    )


def _house_positions(filings):
    """``{LD: [HousePosition]}`` — the map a ballot source's ``normalize`` yields."""
    by_ld = {}
    for ld, position in filings:
        by_ld.setdefault(ld, []).append(position)
    return by_ld


def test_member_with_sos_filing_yields_positioned_observation():
    roster = build_house_roster([_sponsor(100, 5, "Rivers")])
    filings = _house_positions([_filing(5, 1, "Ann Rivers")])

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert proj.observations == [Observation("100", KIND_HOUSE, "ld-5-position-1", BIENNIUM)]
    assert proj.summary["matched"] == 1
    assert proj.summary["missing_position"] == 0


def test_member_without_sos_position_emits_nothing():
    # Position unknown (no filing in the LD) → no seat, counted missing_position (OQ1).
    roster = build_house_roster([_sponsor(200, 9, "Jones")])
    filings = _house_positions([])  # empty SOS cohort

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert proj.observations == []
    assert proj.summary["matched"] == 0
    assert proj.summary["missing_position"] == 1


def test_two_positions_same_ld_resolve_independently():
    roster = build_house_roster([_sponsor(100, 5, "Rivers"), _sponsor(101, 5, "Chase")])
    filings = _house_positions([_filing(5, 1, "Ann Rivers"), _filing(5, 2, "Ann Chase")])

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert set(proj.observations) == {
        Observation("100", KIND_HOUSE, "ld-5-position-1", BIENNIUM),
        Observation("101", KIND_HOUSE, "ld-5-position-2", BIENNIUM),
    }
    assert proj.summary["matched"] == 2


def test_shared_surname_broken_by_party():
    # Two same-surname members in one LD, one per position; party disambiguates each.
    roster = build_house_roster(
        [
            _sponsor(100, 5, "Smith", party="Democrat"),
            _sponsor(101, 5, "Smith", party="Republican"),
        ]
    )
    filings = _house_positions(
        [
            _filing(5, 1, "Al Smith", party="(Prefers Democratic Party)"),
            _filing(5, 2, "Bo Smith", party="(Prefers Republican Party)"),
        ]
    )

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert set(proj.observations) == {
        Observation("100", KIND_HOUSE, "ld-5-position-1", BIENNIUM),
        Observation("101", KIND_HOUSE, "ld-5-position-2", BIENNIUM),
    }


def test_lone_unmatched_member_takes_the_remaining_position_by_elimination():
    """#103: the chamber seats exactly 2 members/LD, so when one seat is ballot-claimed and
    exactly one sitting member is unmatched, the remaining position is theirs by elimination.
    Covers both unmatched shapes — a mid-biennium appointee never on the ballot (Obras LD33) and
    a ballot↔roster name change (Caldier→Valdez LD26); the projector can't and needn't tell them
    apart. The inference is tracked (inferred_keys + summary), not folded into matched."""
    roster = build_house_roster([_sponsor(100, 33, "Gregerson"), _sponsor(101, 33, "Obras")])
    # The 2024 ballot: Gregerson won Pos 2; Pos 1's winner (Orwall) departed → blanked out of the
    # roster. Obras (her appointed successor) appears on no ballot line.
    filings = _house_positions([_filing(33, 2, "Mia Gregerson"), _filing(33, 1, "Tina Orwall")])

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert set(proj.observations) == {
        Observation("100", KIND_HOUSE, "ld-33-position-2", BIENNIUM),
        Observation("101", KIND_HOUSE, "ld-33-position-1", BIENNIUM),
    }
    assert proj.inferred_keys == [("101", BIENNIUM)]
    assert proj.summary["matched"] == 1
    assert proj.summary["inferred"] == 1
    assert proj.summary["missing_position"] == 0


def test_elimination_declines_when_a_named_predecessor_still_claims_the_position():
    """Historical wires keep a mid-biennium predecessor NAMED (3 sitting members in the LD), so
    both positions stay ballot-claimed — the successor is honestly unpositioned (sequential
    occupancy, e.g. LD46 2017-18 Farrell→J. Valdez). Elimination must not paper over it."""
    roster = build_house_roster(
        [_sponsor(100, 46, "Pollet"), _sponsor(101, 46, "Farrell"), _sponsor(102, 46, "Valdez")]
    )
    filings = _house_positions([_filing(46, 1, "Gerry Pollet"), _filing(46, 2, "Jessyn Farrell")])

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert proj.inferred_keys == []
    assert not any(o.member_id == "102" for o in proj.observations)
    assert proj.summary["matched"] == 2
    assert proj.summary["inferred"] == 0
    assert proj.summary["missing_position"] == 1


def test_elimination_declines_when_both_members_are_unmatched():
    """No seat is ballot-claimed (a double turnover, or a pre-2008 biennium below the SOS floor)
    → there is no single 'remaining' position to assign; both stay unpositioned."""
    roster = build_house_roster([_sponsor(100, 30, "Gregory"), _sponsor(101, 30, "Hickel")])
    filings = _house_positions([])

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert proj.observations == [] and proj.inferred_keys == []
    assert proj.summary["inferred"] == 0
    assert proj.summary["missing_position"] == 2


def test_seed_positions_seats_an_otherwise_unmatched_member():
    """#118 back-chain: a member with no ballot filing this biennium but a seeded qualifier
    (carried back from a later biennium's ballot anchor) is seated. It cites the roster, so it
    joins ``inferred_keys``, and is tracked distinctly in ``seeded_keys`` for carry-back."""
    roster = build_house_roster([_sponsor(100, 5, "Rivers")])
    filings = _house_positions([])  # pre-2008 biennium, no ballot

    proj = build_house_seat_observations(
        roster, filings, biennium=BIENNIUM, seed_positions={5: {"100": "Position 1"}}
    )

    assert proj.observations == [Observation("100", KIND_HOUSE, "ld-5-position-1", BIENNIUM)]
    assert proj.seeded_keys == [("100", BIENNIUM)]
    assert ("100", BIENNIUM) in proj.inferred_keys  # roster-cited, like elimination
    assert proj.summary["seeded"] == 1
    assert proj.summary["matched"] == 0


def test_seed_enables_within_biennium_elimination_of_the_mate():
    """A seeded seat is a claimed position for the LD, so the #103 elimination resolves the
    unmatched mate — the 1-hop within-biennium cascade (#118 Phase 1)."""
    roster = build_house_roster([_sponsor(100, 5, "Rivers"), _sponsor(101, 5, "Chase")])
    filings = _house_positions([])

    proj = build_house_seat_observations(
        roster, filings, biennium=BIENNIUM, seed_positions={5: {"100": "Position 1"}}
    )

    assert set(proj.observations) == {
        Observation("100", KIND_HOUSE, "ld-5-position-1", BIENNIUM),  # seeded
        Observation("101", KIND_HOUSE, "ld-5-position-2", BIENNIUM),  # eliminated
    }
    assert proj.seeded_keys == [("100", BIENNIUM)]
    assert proj.summary["seeded"] == 1
    assert proj.summary["inferred"] == 1  # the eliminated mate


def test_seed_ignored_when_member_not_rostered_in_that_ld():
    """A seed keyed to an LD the member does not sit in that biennium (an LD move, or a tenure
    gap) is not applied — the chain breaks naturally at the roster."""
    roster = build_house_roster([_sponsor(100, 5, "Rivers")])
    filings = _house_positions([])

    proj = build_house_seat_observations(
        roster, filings, biennium=BIENNIUM, seed_positions={9: {"100": "Position 1"}}
    )

    assert proj.observations == []
    assert proj.seeded_keys == []
    assert proj.summary["missing_position"] == 1


def test_ballot_match_wins_over_a_conflicting_seed():
    """A member resolved by their own ballot this biennium is not also seeded — ballot is the
    stronger evidence and the member is counted ``matched``, not ``seeded``."""
    roster = build_house_roster([_sponsor(100, 5, "Rivers")])
    filings = _house_positions([_filing(5, 1, "Ann Rivers")])

    proj = build_house_seat_observations(
        roster, filings, biennium=BIENNIUM, seed_positions={5: {"100": "Position 2"}}
    )

    assert proj.observations == [Observation("100", KIND_HOUSE, "ld-5-position-1", BIENNIUM)]
    assert proj.seeded_keys == []
    assert proj.summary["matched"] == 1
    assert proj.summary["seeded"] == 0


def test_two_members_on_one_candidacy_are_both_refused(caplog):
    """#590: two rostered members whose matches rest on the same ballot line cannot both hold
    it, and the line cannot say which one does. Accepting both puts two members in one seat
    for the whole biennium and the occupancy gate aborts the build, so neither is positioned:
    the refusal is counted and logged, and the members stay unmatched."""
    roster = build_house_roster(
        [
            _sponsor(100, 5, "Smith"),
            _sponsor(101, 5, "Smith", first="Bo"),
            _sponsor(102, 5, "Jones"),
        ]
    )
    filings = _house_positions([_filing(5, 1, "Al Smith"), _filing(5, 2, "Ann Jones")])

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert proj.observations == [Observation("102", KIND_HOUSE, "ld-5-position-2", BIENNIUM)]
    assert proj.matched_keys == [("102", BIENNIUM)]
    assert proj.summary["refused"] == 2
    assert proj.summary["matched"] == 1
    assert proj.summary["missing_position"] == 2
    assert "house_position_shared_candidacy" in caplog.text


def test_two_members_on_one_position_by_two_candidacies_are_a_succession():
    """#590: two members in one seat in one biennium is the ordinary succession shape, the
    seating general's winner then the special's (Grant then Nealey, 2009-10 LD16). Distinct
    ballot lines are distinct evidence, so neither is refused."""
    roster = build_house_roster(
        [
            _sponsor(100, 16, "Walsh", party="Republican"),
            _sponsor(101, 16, "Grant"),
            _sponsor(102, 16, "Nealey", party="Republican"),
        ]
    )
    filings = _house_positions(
        [
            _filing(16, 1, "Maureen Walsh", party="(Prefers Republican Party)"),
            _filing(16, 2, "Bill Grant"),
            _filing(16, 2, "Terry Nealey", party="(Prefers Republican Party)"),
        ]
    )

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert {o.member_id: o.discriminator for o in proj.observations} == {
        "100": "ld-16-position-1",
        "101": "ld-16-position-2",
        "102": "ld-16-position-2",
    }
    assert proj.summary["refused"] == 0
    assert proj.summary["matched"] == 3


def test_a_surname_wsl_lengthened_after_the_ballot_still_resolves(caplog):
    """#713: the ballot printed "Kim D. Harless"; WSL now lists "Harless Felix". With her
    the LD's only listed member, the #103 elimination cannot place her: the ballot must.
    The part match is logged (CR 2): the two sources disagree on a surname."""
    caplog.set_level("INFO")
    roster = build_house_roster([_sponsor(36544, 49, "Harless Felix", first="Kim")])
    filings = _house_positions([_filing(49, 1, "Kim D. Harless"), _filing(49, 2, "Pat Ruiz")])

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert proj.observations == [Observation("36544", KIND_HOUSE, "ld-49-position-1", BIENNIUM)]
    assert proj.summary["matched"] == 1
    assert proj.summary["missing_position"] == 0
    [record] = [r for r in caplog.records if r.getMessage() == "house_ballot_surname_part_match"]
    assert (record.member_id, record.ld, record.biennium) == ("36544", 49, BIENNIUM)
    assert record.wsl_last_name == "harlessfelix"


def test_a_whole_surname_match_logs_no_part_match(caplog):
    caplog.set_level("INFO")
    roster = build_house_roster([_sponsor(100, 5, "Rivers")])
    build_house_seat_observations(
        roster, _house_positions([_filing(5, 1, "Ann Rivers")]), biennium=BIENNIUM
    )
    assert "house_ballot_surname_part_match" not in caplog.text


def test_a_lengthened_surname_never_unseats_a_member_the_whole_surname_places():
    """#713: "Felix" is placed by her whole surname; "Harless Felix" falling back onto the
    same line would make it shared and refuse both. The fallback leaves that line alone."""
    roster = build_house_roster(
        [_sponsor(36544, 49, "Harless Felix", first="Kim"), _sponsor(101, 49, "Felix", first="Bo")]
    )
    filings = _house_positions(
        [
            _filing(49, 1, "Kim Harless", party="(Prefers Republican Party)"),
            _filing(49, 2, "Bo Felix"),
        ]
    )

    proj = build_house_seat_observations(roster, filings, biennium=BIENNIUM)

    assert set(proj.observations) == {
        Observation("36544", KIND_HOUSE, "ld-49-position-1", BIENNIUM),
        Observation("101", KIND_HOUSE, "ld-49-position-2", BIENNIUM),
    }
    assert proj.summary["matched"] == 2
