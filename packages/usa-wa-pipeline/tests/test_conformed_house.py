"""The House Position span family as a stateless transform (#309 part 2, inc 3).

WSL owns *who sits* (the sponsor roster: LD + party); SOS owns *which position*
(the ballot's Position 1/2). The join, the #103 within-LD elimination and the
#118 back-chain are imported unchanged from `usa_wa_facts_seats.house` — these
pin the plumbing that feeds them from staging, and the guard that refuses to
publish a family whose ballot input went missing.
"""

import logging
from datetime import date

import pytest

from clearinghouse_domain_legislative.operator_overlay import SuccessionEvent
from clearinghouse_domain_legislative.span_kinds import KIND_HOUSE
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_pipeline.conformed import house as house_module
from usa_wa_pipeline.conformed.house import (
    ballot_winners_by_year,
    build_house_spans,
    house_winners_by_year,
    sos_result_wires,
)

CURRENT = "2025-26"
#: Every operator event due (usa-wa#617); the #617 cases below pass their own day.
ALL_DUE = date.max
BIENNIUM = "2009-10"


def _sponsor(member_id: str, biennium: str, district: str, last: str, **over) -> dict:
    row = {
        "biennium": biennium,
        "member_id": member_id,
        "agency": "House",
        "name": f"Rep. {last}",
        "long_name": f"Representative {last}",
        "first_name": "Pat",
        "last_name": last,
        "party": "D",
        "district": district,
    }
    row.update(over)
    return row


def _result(year: str, district: int, position: int, candidate: str, **over) -> dict:
    row = {
        "election_date": f"{year}1103",
        "race": f"Legislative District {district} - State Representative Pos. {position}",
        "candidate": candidate,
        "party": "(Prefers Democratic Party)",
        "votes": "30000",
        "percentage_of_total_votes": "60.0",
        "jurisdiction_name": "Legislative",
    }
    row.update(over)
    return row


def test_sos_result_wires_restore_the_csv_header_shape() -> None:
    """The SOS normalizers read the archived CSV's own header keys (`Race`,
    `Candidate`, `Party`, `Votes`); staging carries the same facts lowercased.
    A dropped field is a silently unpositioned member."""
    wires = sos_result_wires([_result("2008", 1, 1, "Pat Rivera")])
    assert list(wires) == [2008]
    [wire] = wires[2008]
    assert wire["Race"] == "Legislative District 1 - State Representative Pos. 1"
    assert wire["Candidate"] == "Pat Rivera"
    assert wire["Party"] == "(Prefers Democratic Party)"
    assert wire["Votes"] == "30000"


def test_a_result_row_with_no_parseable_year_is_skipped() -> None:
    """`election_date` is the only thing keying a cohort to its election year;
    a row that cannot supply one cannot be attributed to a ballot."""
    assert sos_result_wires([_result("", 1, 1, "Pat Rivera", election_date="")]) == {}


def test_only_winners_reach_the_map_in_either_november() -> None:
    """#123 filtered the odd specials to their winners (hazard b); #590 does the same for
    the even seating general. A losing candidacy is no evidence of any seat."""
    winners = house_winners_by_year(
        sos_result_wires(
            [
                _result("2008", 5, 1, "Pat Rivera"),
                _result("2008", 5, 1, "Lee Baker", votes="20000"),
                _result("2009", 5, 2, "Sam Cole"),
                _result("2009", 5, 2, "Kim Doe", votes="20000"),
            ]
        )
    )
    [seating] = winners[2008][5]
    [special] = winners[2009][5]
    assert "rivera" in seating.name_keys
    assert "cole" in special.name_keys


def test_the_ballot_position_seats_a_house_member() -> None:
    """The join's whole point: a roster row carries the LD, the ballot carries
    the Position, and the span's discriminator is the seat."""
    spans = build_house_spans(
        sponsors=[_sponsor("100", BIENNIUM, "5", "Rivera")],
        committee_members=[],
        sos_results=[_result("2008", 5, 1, "Pat Rivera")],
        events=[],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    [span] = spans
    assert span.kind == KIND_HOUSE
    assert span.member_id == "100"
    # the seat's own identity, as canonical spells it: ld-<n>-position-<p>
    assert span.discriminator == "ld-5-position-1"
    assert span.start_biennium == BIENNIUM


def test_a_departure_the_house_overlay_closes_reaches_the_family_tally() -> None:
    """usa-wa#466: `build_all_spans` reports a departure miss only when no overlay
    applied it, so the House overlay must add what it closed to the tally it is
    handed — a representative off every committee is closed here or nowhere."""
    departure = SuccessionEvent("100", "departed", date(2010, 6, 1))
    applied: set[SuccessionEvent] = set()
    [span] = build_house_spans(
        sponsors=[_sponsor("100", BIENNIUM, "5", "Rivera")],
        committee_members=[],
        sos_results=[_result("2008", 5, 1, "Pat Rivera")],
        events=[departure],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        applied_departures=applied,
    )
    assert span.valid_to == date(2010, 6, 1)
    assert applied == {departure}


def test_a_member_the_ballot_cannot_position_gets_no_seat() -> None:
    """OQ1: a positioned seat's absence is honest. A position-less
    `state_representative` is not a fact — PM rejects it and so do we."""
    spans = build_house_spans(
        sponsors=[_sponsor("100", BIENNIUM, "5", "Rivera")],
        committee_members=[],
        sos_results=[_result("2008", 9, 1, "Chris Vance")],
        events=[],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    assert spans == []


def test_a_senate_row_seats_nothing() -> None:
    spans = build_house_spans(
        sponsors=[_sponsor("100", BIENNIUM, "5", "Rivera", agency="Senate")],
        committee_members=[],
        sos_results=[_result("2008", 5, 1, "Pat Rivera")],
        events=[],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    assert spans == []


def test_a_missing_ballot_archive_is_refused() -> None:
    """The same rule as the #228 deepening (CR 57): an input whose absence
    silently deletes a whole family must refuse, not return empty. The publish
    shrink gate cannot see it — chamber-house is ~4% of the table, well inside
    the 10% threshold — so nothing downstream would notice the seats vanish.
    """
    with pytest.raises(ValueError, match="ballot"):
        build_house_spans(
            sponsors=[_sponsor("100", BIENNIUM, "5", "Rivera")],
            committee_members=[],
            sos_results=[],
            events=[],
            current_biennium=CURRENT,
            as_of=ALL_DUE,
        )


def test_an_empty_corpus_needs_no_ballot() -> None:
    """The refusal is about a ballot archive that went missing under a live
    roster, not about the hermetic build (empty raw root ⇒ no sponsors)."""
    assert (
        build_house_spans(
            sponsors=[],
            committee_members=[],
            sos_results=[],
            events=[],
            current_biennium=CURRENT,
            as_of=ALL_DUE,
        )
        == []
    )


def test_the_next_seating_ballot_positions_nobody_before_the_rollover() -> None:
    """#135: from November the SOS harvest captures the ballot that seats 2027-28, and that
    biennium has no sponsor roster until the rollover. The ballot must not reach 2025-26:
    neither re-positioning an incumbent it lists in another Position nor, via the #118
    back-chain, seating a member the 2024 ballot never positioned."""
    sponsors = [
        _sponsor("100", CURRENT, "5", "Rivera"),
        _sponsor("200", CURRENT, "9", "Vance"),
    ]
    seated_2024 = [_result("2024", 5, 1, "Pat Rivera")]
    ballot_2026 = [_result("2026", 5, 2, "Pat Rivera"), _result("2026", 9, 1, "Chris Vance")]

    def spans(results: list[dict]) -> list:
        return build_house_spans(
            sponsors=sponsors,
            committee_members=[],
            sos_results=results,
            events=[],
            current_biennium=CURRENT,
            as_of=ALL_DUE,
        )

    before = spans(seated_2024)
    assert [(s.member_id, s.discriminator) for s in before] == [("100", "ld-5-position-1")]
    assert spans(seated_2024 + ballot_2026) == before


def _robinson_ld38(events: list[SuccessionEvent], *, current: str = CURRENT) -> list:
    """LD-38 across June Robinson's 2020 move, as WSL ships it: she keeps a House row
    in 2019-20 beside her Senate row, and Wicks (appointed to her seat) is listed too."""
    return build_house_spans(
        sponsors=[
            _sponsor("18265", "2017-18", "38", "Robinson"),
            _sponsor("2", "2017-18", "38", "Sells"),
            _sponsor("18265", "2019-20", "38", "Robinson"),
            _sponsor("18265", "2019-20", "38", "Robinson", agency="Senate"),
            _sponsor("2", "2019-20", "38", "Sells"),
            _sponsor("17373", "2019-20", "38", "Wicks"),
        ],
        committee_members=[],
        sos_results=[
            _result("2016", 38, 1, "Pat Robinson"),
            _result("2016", 38, 2, "Pat Sells"),
            _result("2018", 38, 1, "Pat Robinson"),
            _result("2018", 38, 2, "Pat Sells"),
        ],
        events=events,
        current_biennium=current,
        as_of=ALL_DUE,
    )


ROBINSON_TO_SENATE = SuccessionEvent("18265", "seated", date(2020, 5, 13), "chamber-senate", "38")
WICKS_SEATED = SuccessionEvent("17373", "seated", date(2020, 5, 13), KIND_HOUSE, "ld-38-position-1")


def test_a_movers_house_tenure_runs_to_the_senate_seating() -> None:
    """usa-wa#490: the mover exclusion drops her 2019-20 House row so the elimination
    seats Wicks — and nothing carried her own tenure into 2019-20, so it ended
    2018-12-31. It continues, as ONE span under its original key, to the seating."""
    spans = _robinson_ld38([ROBINSON_TO_SENATE, WICKS_SEATED])
    by_member = {s.member_id: s for s in spans}
    robinson = by_member["18265"]
    assert (robinson.discriminator, robinson.start_biennium) == ("ld-38-position-1", "2017-18")
    assert robinson.valid_to == date(2020, 5, 13)
    assert robinson.is_active is False
    assert [s.member_id for s in spans].count("18265") == 1
    wicks = by_member["17373"]
    assert (wicks.discriminator, wicks.valid_from) == ("ld-38-position-1", date(2020, 5, 13))


def test_a_move_in_the_current_biennium_closes_the_open_house_tenure() -> None:
    """Alvarado's shape: the carried tenure reaches the current biennium, so it would
    publish OPEN — a sitting senator still holding her House seat — without the
    implied vacate closing it."""
    [robinson, *_] = [
        s for s in _robinson_ld38([ROBINSON_TO_SENATE], current="2019-20") if s.member_id == "18265"
    ]
    assert robinson.valid_to == date(2020, 5, 13)
    assert robinson.is_active is False


def test_an_undated_mover_keeps_the_prior_shape() -> None:
    """No Senate seating, no move date: her tenure ends where the wire last placed her."""
    [robinson] = [s for s in _robinson_ld38([]) if s.member_id == "18265"]
    assert robinson.valid_to == date(2019, 1, 13)  # 2017-18's statutory last day (#598)


def test_a_2003_04_mover_takes_the_seat_their_successor_was_appointed_to() -> None:
    """usa-wa#492: 2003-04 is the first biennium with House Positions and no 2002 ballot
    is staged, so Cheryl Pflug had no seat to carry and published NO House span. Jay
    Rodne's appointment to LD-5 Pos. 1 names the seat Pflug left; the tenure runs from
    the floor to the Senate seating."""
    spans = build_house_spans(
        sponsors=[
            _sponsor("3479", "2003-04", "5", "Pflug"),
            _sponsor("3479", "2003-04", "5", "Pflug", agency="Senate"),
            _sponsor("5160", "2003-04", "5", "Anderson"),
            _sponsor("9710", "2003-04", "5", "Rodne"),
        ],
        committee_members=[],
        sos_results=[_result("2008", 5, 1, "Pat Rodne")],
        events=[
            SuccessionEvent("3479", "seated", date(2004, 1, 5), "chamber-senate", "5"),
            SuccessionEvent("9710", "seated", date(2004, 1, 20), KIND_HOUSE, "ld-5-position-1"),
        ],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    by_member = {s.member_id: s for s in spans}
    pflug = by_member["3479"]
    assert (pflug.discriminator, pflug.start_biennium) == ("ld-5-position-1", "2003-04")
    # #598: the 2003-04 term opened on its second Monday in January, 2003-01-13.
    assert (pflug.valid_from, pflug.valid_to) == (date(2003, 1, 13), date(2004, 1, 5))
    assert pflug.is_active is False


def test_no_read_of_the_events_sees_a_pending_one(monkeypatch) -> None:
    """usa-wa#617: the stale exemption and the chamber moves read the events before the
    overlay does. A pending event must reach neither: it would stretch an exemption (#145)
    or date a mover's House end ahead of the move."""
    seen: dict[str, list] = {}

    def _spy(name, real):
        def _wrapped(*args, **kwargs):
            events = list(args[1] if name == "chamber_moves" else args[0])
            seen[name] = events
            args = (args[0], events, *args[2:]) if name == "chamber_moves" else (events, *args[1:])
            return real(*args, **kwargs)

        return _wrapped

    for name in ("latest_event_biennium_by_member", "chamber_moves"):
        monkeypatch.setattr(house_module, name, _spy(name, getattr(house_module, name)))
    pending = SuccessionEvent("100", "departed", date(2026, 12, 5))
    [span] = build_house_spans(
        sponsors=[_sponsor("100", CURRENT, "5", "Rivera")],
        committee_members=[],
        sos_results=[_result("2024", 5, 1, "Pat Rivera")],
        events=[pending],
        current_biennium=CURRENT,
        as_of=date(2026, 11, 29),
    )
    assert seen == {"latest_event_biennium_by_member": [], "chamber_moves": []}
    assert (span.valid_to, span.is_active) == (None, True)


#: The SOS spelling of a Republican candidacy's party (usa-wa#590 cases).
_GOP = "(Prefers Republican Party)"


def _seats(spans: list) -> dict[str, str]:
    return {span.member_id: span.discriminator for span in spans}


def test_a_general_loser_seated_in_the_other_seat_takes_neither_position() -> None:
    """usa-wa#590, the Thomas shape (1993-94 LD31, #585): a party's losing candidate for
    Position 1 is appointed to the LD's Position 2 mid-biennium. The losing candidacy is
    no evidence of the seat they hold. Read as evidence, it puts them in the winner's seat,
    and the occupancy gate then aborts the build. Three rostered members is the #103
    elimination's declined case, so the honest result is no seat, not a guessed one."""
    spans = build_house_spans(
        sponsors=[
            _sponsor("100", BIENNIUM, "31", "Hart"),
            _sponsor("200", BIENNIUM, "31", "Vance", party="R"),
            _sponsor("300", BIENNIUM, "31", "Thomas", party="R"),
        ],
        committee_members=[],
        sos_results=[
            _result("2008", 31, 1, "Pat Hart"),
            _result("2008", 31, 1, "Les Thomas", party=_GOP, votes="20000"),
            _result("2008", 31, 2, "Chris Vance", party=_GOP),
        ],
        events=[],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    assert _seats(spans) == {"100": "ld-31-position-1", "200": "ld-31-position-2"}


def test_a_general_loser_who_wins_the_special_for_that_seat_keeps_it() -> None:
    """usa-wa#590, the Nealey shape (2009-10 LD16): he lost Position 2 to Grant, Grant
    died, and Nealey won the 2009 special for the same seat. The special's winner row
    positions him; the 2008 losing row is not needed, so dropping losers leaves him
    seated beside his predecessor."""
    spans = build_house_spans(
        sponsors=[
            _sponsor("100", BIENNIUM, "16", "Walsh", party="R"),
            _sponsor("200", BIENNIUM, "16", "Grant"),
            _sponsor("300", BIENNIUM, "16", "Nealey", party="R"),
        ],
        committee_members=[],
        sos_results=[
            _result("2008", 16, 1, "Maureen Walsh", party=_GOP),
            _result("2008", 16, 2, "Bill Grant"),
            _result("2008", 16, 2, "Terry Nealey", party=_GOP, votes="20000"),
            _result("2009", 16, 2, "Terry Nealey", party=_GOP),
            _result("2009", 16, 2, "Pat Cole", votes="20000"),
        ],
        events=[],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    assert _seats(spans) == {
        "100": "ld-16-position-1",
        "200": "ld-16-position-2",
        "300": "ld-16-position-2",
    }


def test_the_cohort_record_counts_the_refused_members(caplog) -> None:
    """usa-wa#590 CR 1: a refusal is counted where a reader can see it. Two members whose
    matches rest on one ballot line are refused in the projector; the family's one record
    carries the total, since the per-biennium summary reaches no output."""
    with caplog.at_level(logging.INFO, logger=house_module.__name__):
        build_house_spans(
            sponsors=[
                _sponsor("100", BIENNIUM, "5", "Smith"),
                _sponsor("200", BIENNIUM, "5", "Smith", first_name="Bo"),
            ],
            committee_members=[],
            sos_results=[_result("2008", 5, 1, "Al Smith")],
            events=[],
            current_biennium=CURRENT,
            as_of=ALL_DUE,
        )
    [record] = [r for r in caplog.records if r.getMessage() == "conformed_house_cohort"]
    assert record.refused == 2


#: McGrath's shape (usa-wa#586): a 2004 appointee the ballot never positioned.
_MCGRATH = SuccessionEvent("9951", "seated", date(2004, 5, 18), KIND_HOUSE, "ld-8-position-2")


def _mcgrath_spans(listed_in: str) -> list:
    return build_house_spans(
        sponsors=[_sponsor("9951", listed_in, "8", "McGrath")],
        committee_members=[],
        sos_results=[_result("2008", 9, 1, "Chris Vance")],
        events=[_MCGRATH],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )


def test_a_sponsor_listed_appointee_on_no_committee_mints_their_seating() -> None:
    """usa-wa#628: the House builder's context is the committee spans only, so it cannot
    see the member's party span. The term's sponsor listing attests the seating instead.
    That listing is the evidence the minted row's citation (`sponsors:2003-04`) rests on."""
    [span] = _mcgrath_spans("2003-04")
    assert span.source_id == "9951:chamber-house:ld-8-position-2:2003-04"
    # WA's 2003-04 term ran to 2005-01-09 (#598).
    assert (span.valid_from, span.valid_to) == (date(2004, 5, 18), date(2005, 1, 9))


def test_an_appointee_listed_in_no_term_of_the_seating_mints_nothing(caplog) -> None:
    """A listing in another term attests nothing about this one: no row, and the logged
    refusal says why."""
    with caplog.at_level(logging.INFO):
        assert _mcgrath_spans("2005-06") == []
    [refusal] = [
        r for r in caplog.records if r.getMessage() == "operator_seated_no_span_out_of_biennium"
    ]
    assert refusal.reason == "unattested"


def test_a_stale_listing_does_not_attest_a_seating(caplog) -> None:
    """usa-wa#628 CR 1: the WSL sponsor wire is cumulative, so a member who left in 2002
    is still listed in 2003-04, on no committee then or later (the #105 ghost). That row
    is no evidence they sat in 2003-04, so a seating mistyped into the term mints nothing.
    The exclusion read is the one before the #145 exemption: the exemption is granted by
    the event, which cannot be its own evidence."""
    with caplog.at_level(logging.INFO):
        spans = build_house_spans(
            sponsors=[
                _sponsor("9951", "2001-02", "8", "McGrath"),
                _sponsor("9951", "2003-04", "8", "McGrath"),
                _sponsor("100", "2003-04", "8", "Rivera"),
            ],
            committee_members=[
                {"biennium": "2001-02", "committee_id": "c1", "member_id": "9951"},
                {"biennium": "2003-04", "committee_id": "c1", "member_id": "100"},
            ],
            sos_results=[_result("2008", 9, 1, "Chris Vance")],
            events=[_MCGRATH],
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            stale_min_coverage=0.5,
        )
    assert spans == []
    [refusal] = [
        r for r in caplog.records if r.getMessage() == "operator_seated_no_span_out_of_biennium"
    ]
    assert refusal.reason == "unattested"


def test_a_stale_ghosts_own_house_span_does_not_attest_another_seat(caplog) -> None:
    """usa-wa#633 CR 2, House side: 9951 sat in `ld-8-position-1` through 2001-02 and is
    still listed in 2003-04, on no committee then or later (the #105 ghost). A seating
    mistyped onto `position-2` in 2003-04 grants the #145 exemption, which keeps the stale
    row and stretches the ghost's own `position-1` span across the term. CR 1 already
    refused the listing as evidence. The span the exemption built is no evidence either."""
    with caplog.at_level(logging.INFO):
        spans = build_house_spans(
            sponsors=[
                _sponsor("9951", "2001-02", "8", "McGrath"),
                _sponsor("9951", "2003-04", "8", "McGrath"),
                _sponsor("100", "2001-02", "8", "Rivera"),
                _sponsor("100", "2003-04", "8", "Rivera"),
            ],
            committee_members=[
                {"biennium": "2001-02", "committee_id": "c1", "member_id": "9951"},
                {"biennium": "2001-02", "committee_id": "c1", "member_id": "100"},
                {"biennium": "2003-04", "committee_id": "c1", "member_id": "100"},
            ],
            sos_results=[
                _result("2000", 8, 1, "Pat McGrath"),
                _result("2000", 8, 2, "Pat Rivera"),
                _result("2002", 8, 2, "Pat Rivera"),
            ],
            events=[_MCGRATH],
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            stale_min_coverage=0.5,
        )
    assert "9951:chamber-house:ld-8-position-2:2003-04" not in {s.source_id for s in spans}
    [refusal] = [
        r for r in caplog.records if r.getMessage() == "operator_seated_no_span_out_of_biennium"
    ]
    assert refusal.reason == "unattested"


#: usa-wa#591's five mid-biennium successions, two shapes: a seating in the biennium's
#: first year (Ormsby, LD 3 Pos. 2, 2003) and one in its second (Liias, LD 21 Pos. 2,
#: January 2008). Each predecessor won the general that seated the biennium; each
#: successor won the seat at the next general. Before #140, no pre-2008 ballot is staged,
#: so the successor was seated by the #118 back-chain alone.
_SUCCESSIONS = {
    "first-year": {
        "ld": 3,
        "bienniums": ("2001-02", "2003-04", "2005-06"),
        "predecessor": ("1381", "Gombosky", ("2000", "2002"), date(2003, 8, 10)),
        "successor": ("9207", "Ormsby", "2004", date(2003, 9, 30)),
    },
    "second-year": {
        "ld": 21,
        "bienniums": ("2005-06", "2007-08", "2009-10"),
        "predecessor": ("7240", "Sullivan", ("2004", "2006"), date(2008, 1, 5)),
        "successor": ("13546", "Liias", "2008", date(2008, 1, 7)),
    },
}


def _succession_spans(shape: str, *, predecessor_ballots: bool) -> dict[str, TenureSpan]:
    case = _SUCCESSIONS[shape]
    ld, (before, during, after) = case["ld"], case["bienniums"]
    pred_id, pred_last, pred_years, departed = case["predecessor"]
    succ_id, succ_last, succ_year, seated = case["successor"]
    results = [_result(succ_year, ld, 2, f"Pat {succ_last}")]
    results += [_result(succ_year, ld, 1, "Pat Partner")]
    if predecessor_ballots:
        for year in pred_years:
            results += [
                _result(year, ld, 2, f"Pat {pred_last}"),
                _result(year, ld, 1, "Pat Partner"),
            ]
    spans = build_house_spans(
        sponsors=[
            _sponsor(pred_id, before, str(ld), pred_last),
            _sponsor("1", before, str(ld), "Partner"),
            _sponsor(pred_id, during, str(ld), pred_last),
            _sponsor(succ_id, during, str(ld), succ_last),
            _sponsor("1", during, str(ld), "Partner"),
            _sponsor(succ_id, after, str(ld), succ_last),
            _sponsor("1", after, str(ld), "Partner"),
        ],
        committee_members=[],
        sos_results=results,
        events=[
            SuccessionEvent(pred_id, "departed", departed),
            SuccessionEvent(succ_id, "seated", seated, KIND_HOUSE, f"ld-{ld}-position-2"),
        ],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    return {s.member_id: s for s in spans}


@pytest.mark.parametrize("shape", sorted(_SUCCESSIONS))
def test_a_successor_keeps_the_seat_once_the_predecessors_ballot_is_staged(shape: str) -> None:
    """usa-wa#591: the predecessor's ballot claims the seat for the biennium, so the
    back-chain seed is refused. The successor's own next-general ballot builds their
    tenure from the following biennium's floor, and the #282 lookback re-dates it to
    the seating. Every day is still held, and the dates and bases are kept. Only the
    key moves a biennium later."""
    case = _SUCCESSIONS[shape]
    succ_id, _, _, seated = case["successor"]
    before = _succession_spans(shape, predecessor_ballots=False)[succ_id]
    after = _succession_spans(shape, predecessor_ballots=True)[succ_id]
    assert after.discriminator == before.discriminator == f"ld-{case['ld']}-position-2"
    assert (after.valid_from, after.valid_to) == (before.valid_from, before.valid_to)
    assert (after.start_basis, after.end_basis) == (before.start_basis, before.end_basis)
    assert after.valid_from == seated
    assert (before.start_biennium, after.start_biennium) == case["bienniums"][1:]


@pytest.mark.parametrize("shape", sorted(_SUCCESSIONS))
def test_the_predecessors_tenure_ends_on_their_departure_before_the_seating(shape: str) -> None:
    """The predecessor's `departed` event closes their tenure, dated. That date comes
    before the successor's seating, so the two tenures do not overlap."""
    case = _SUCCESSIONS[shape]
    pred_id, _, _, departed = case["predecessor"]
    succ_id, _, _, seated = case["successor"]
    spans = _succession_spans(shape, predecessor_ballots=True)
    predecessor = spans[pred_id]
    assert predecessor.discriminator == spans[succ_id].discriminator
    assert predecessor.valid_to == departed < seated
    assert predecessor.end_basis == "dated"


# --- #140: the results archive, the third producer -------------------------------------


def _archive(year: int, district: int, position: int, candidate: str, votes: int = 30000) -> dict:
    """A ``stg_sos_archive_house`` row: one candidacy of an archive general."""
    return {
        "election_year": year,
        "ld": district,
        "position": str(position),
        "candidate": candidate,
        "party": "Democratic",
        "votes": votes,
        "source": "usa_wa_sos_results_archive",
        "resource_id": "sos-results-archive:workbook",
    }


#: A live ballot for an LD none of these cases seats: the live input is never empty.
_LIVE = [_result("2008", 49, 1, "Somebody Else")]


def _era_a(sponsors: list[dict], archive: list[dict]) -> list:
    return build_house_spans(
        sponsors=sponsors,
        committee_members=[],
        sos_results=_LIVE,
        sos_archive=archive,
        events=[],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )


def test_the_archive_positions_an_era_a_member() -> None:
    """Era A (#140): the 1990 general seats 1991-92, which no live ballot reaches."""
    [span] = _era_a(
        [_sponsor("226", "1991-92", "49", "King")], [_archive(1990, 49, 2, "Joseph E. King")]
    )
    assert (span.member_id, span.discriminator, span.start_biennium) == (
        "226",
        "ld-49-position-2",
        "1991-92",
    )


def test_an_archive_loser_positions_nobody() -> None:
    """#585 Recommendation 2: the archive's map holds winners only."""
    spans = _era_a(
        [_sponsor("1370", "1991-92", "31", "Thomas")],
        [_archive(1990, 31, 1, "Winner One", 20000), _archive(1990, 31, 1, "Les Thomas", 15000)],
    )
    assert spans == []


def test_the_curated_alias_reaches_the_seat() -> None:
    """1998 LD 18 Position 2 spells Pennington ``Penninton``; WSL spells it right."""
    spans = _era_a(
        [
            _sponsor("1", "1991-92", "1", "Floor"),
            _sponsor("3264", "1999-00", "18", "Pennington"),
        ],
        [_archive(1990, 1, 1, "Pat Floor"), _archive(1998, 18, 2, "John Penninton")],
    )
    assert {(s.member_id, s.discriminator) for s in spans} >= {("3264", "ld-18-position-2")}


def test_both_producers_are_read_by_election_year() -> None:
    by_year = ballot_winners_by_year(
        [_result("2008", 5, 1, "Pat Rivera")], [_archive(2006, 5, 1, "Pat Rivera")]
    )
    assert sorted(by_year) == [2006, 2008]


def test_an_election_both_producers_stage_is_refused() -> None:
    """The archive ends at 2006 and ``sos-legresults`` starts at 2008: the two are never
    merged for one election, so a year both stage is a scope error, not a union."""
    with pytest.raises(ValueError, match="2006"):
        ballot_winners_by_year(
            [_result("2006", 5, 1, "Pat Rivera")], [_archive(2006, 5, 1, "Pat Rivera")]
        )


def test_a_corpus_reaching_the_wsl_floor_refuses_an_empty_archive() -> None:
    """The CR 57 rule: an empty archive would delete Era A, ~7% of the table, inside the
    publish shrink gate. The real corpus reaches 1991-92; a synthetic one need not."""
    with pytest.raises(ValueError, match="archive"):
        _era_a([_sponsor("226", "1991-92", "49", "King")], [])


def test_a_corpus_above_the_wsl_floor_needs_no_archive() -> None:
    [span] = build_house_spans(
        sponsors=[_sponsor("100", BIENNIUM, "5", "Rivera")],
        committee_members=[],
        sos_results=[_result("2008", 5, 1, "Pat Rivera")],
        events=[],
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    assert span.discriminator == "ld-5-position-1"
