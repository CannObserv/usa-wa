"""Sponsor-wire hygiene (#105) — committee-corroborated stale-row exclusion.

WSL's ``GetSponsors`` keeps fully-named rows for members who departed years ago (Kilduff left
Dec 2020, still named in every wire through 2025-26; Senn resigned Jan 2025; Nguyen resigned
Jan 2025 — a Senate instance). The wire itself carries no discriminator, but the committee
rosters do: a departed member drops off every committee roster at the departure boundary while
every sitting member (including fresh appointees) is committee-active. These tests pin the
exclusion rule and its coverage guardrail (a thin/partial committee archive must not read as
mass departure — the #44/#56 floor pattern).
"""

from __future__ import annotations

import logging

from usa_wa_adapter_legislature.sponsors.roster_hygiene import (
    STALE_MIN_COVERAGE_DEFAULT,
    committee_member_ids_by_biennium,
    seatless_exclusions,
    stale_exclusions_by_biennium,
    stale_member_ids,
)


def _member(mid, last="Rivers", agency="House"):
    return {
        "Id": mid,
        "FirstName": "Ann",
        "LastName": last,
        "District": "5",
        "Party": "D",
        "Agency": agency,
        "Name": f"Ann {last}",
    }


def _stub(mid):
    """A name-blanked departed-member stub (#81) — not a person, never counted."""
    return {"Id": mid, "FirstName": None, "LastName": None, "Agency": "House", "Name": None}


# --- committee_member_ids_by_biennium ------------------------------------------------------


def test_committee_ids_grouped_by_biennium_and_stringified():
    rosters = {
        ("2025-26", "31631"): [{"Id": 100}, {"Id": 200}],
        ("2025-26", "31632"): [{"Id": 200}, {"Id": 300}],
        ("2023-24", "31631"): [{"Id": 400}],
    }
    ids = committee_member_ids_by_biennium(rosters)
    assert ids == {"2025-26": {"100", "200", "300"}, "2023-24": {"400"}}


def test_committee_ids_skips_idless_rows():
    assert committee_member_ids_by_biennium({("2025-26", "1"): [{"Name": "x"}]}) == {
        "2025-26": set()
    }


# --- stale_member_ids ----------------------------------------------------------------------


def test_stale_member_absent_from_committees_is_excluded(caplog):
    """Named member off every committee roster (Kilduff/Senn/Nguyen) → stale; the sitting
    members (on committees) are not. Exclusion is logged for the operator audit trail."""
    members = [_member(100), _member(200, last="Kilduff"), _member(300, agency="Senate")]
    with caplog.at_level(logging.INFO):
        stale = stale_member_ids(members, {"100", "300"}, biennium="2025-26", min_coverage=0.5)
    assert stale == {"200"}
    assert any(r.message == "sponsor_stale_row_excluded" for r in caplog.records)


def test_stale_senate_member_is_excluded_too():
    """The Nguyen case: the stale-row class spans both chambers."""
    members = [_member(100, agency="Senate"), _member(200, last="Nguyen", agency="Senate")]
    assert stale_member_ids(members, {"100"}, biennium="2025-26", min_coverage=0.5) == {"200"}


def test_low_coverage_skips_exclusion_entirely(caplog):
    """Guardrail: committee cohort covering < min_coverage of the named rows (1999-00's 31/148
    archive-floor artifact; a partial harvest) → no exclusions at all, loudly."""
    members = [_member(100), _member(200), _member(300)]
    with caplog.at_level(logging.WARNING):
        stale = stale_member_ids(members, {"100"}, biennium="1999-00")
    assert stale == set()
    assert any(r.message == "stale_exclusion_skipped_low_coverage" for r in caplog.records)


def test_empty_committee_cohort_skips_exclusion():
    """Pre-1999-00 (no committee archive at all) → coverage 0 → skip, not mass exclusion."""
    assert stale_member_ids([_member(100)], set(), biennium="1997-98") == set()


def test_no_named_members_is_a_noop():
    assert stale_member_ids([_stub(100)], {"100"}, biennium="2025-26") == set()


def test_blanked_stubs_do_not_count_toward_coverage():
    """Stubs are not people: 1 named member, committee-active, plus stubs → coverage 1.0,
    no exclusion (stubs must not drag coverage under the floor)."""
    members = [_member(100), _stub(200), _stub(300)]
    assert stale_member_ids(members, {"100"}, biennium="2025-26") == set()


def test_full_coverage_boundary_is_not_skipped():
    """Coverage exactly at the floor still runs: 9 of 10 on committees (0.9 = default)."""
    members = [_member(i) for i in range(100, 110)]
    active = {str(i) for i in range(100, 109)}  # 9/10
    assert STALE_MIN_COVERAGE_DEFAULT == 0.9
    assert stale_member_ids(members, active, biennium="2025-26") == {"109"}


# --- stale_exclusions_by_biennium (the tail rule) ------------------------------------------


def test_tail_rule_rescues_archive_gap_member():
    """The Shewmake case: a sitting member missing from her House-era committee rosters (a
    WSL archive gap) but committee-present in a LATER biennium is NOT stale — a genuine
    departure is terminal. Only tail-absence excludes, so an exclusion can never punch a
    mid-tenure hole (no span splits, no superseded rows)."""
    members = {
        "2019-20": [_member(100), _member(200, last="Shewmake")],
        "2021-22": [_member(100), _member(200, last="Shewmake")],
        "2023-24": [_member(100), _member(200, last="Shewmake")],
    }
    committee_ids = {
        "2019-20": {"100"},
        "2021-22": {"100"},
        "2023-24": {"100", "200"},  # present later → the earlier absences are archive gaps
    }
    exclusions = stale_exclusions_by_biennium(members, committee_ids, min_coverage=0.5)
    assert exclusions == {"2019-20": set(), "2021-22": set(), "2023-24": set()}


def test_tail_rule_keeps_terminal_ghosts_excluded():
    """The Kilduff case: named in every wire after departure, committee-absent in the stale
    bienniums AND all later ones → excluded there; the genuinely-served bienniums keep her."""
    members = {
        "2019-20": [_member(100), _member(900, last="Kilduff")],
        "2021-22": [_member(100), _member(900, last="Kilduff")],
        "2023-24": [_member(100), _member(900, last="Kilduff")],
    }
    committee_ids = {
        "2019-20": {"100", "900"},
        "2021-22": {"100"},
        "2023-24": {"100"},
    }
    exclusions = stale_exclusions_by_biennium(members, committee_ids, min_coverage=0.5)
    assert exclusions == {"2019-20": set(), "2021-22": {"900"}, "2023-24": {"900"}}


def test_tail_rule_excludes_never_present_ghost():
    """A row whose member has NO committee presence in any biennium (Roulstone/'Marlo Braun'
    pure ghosts) is excluded wherever coverage permits."""
    members = {"2013-14": [_member(100), _member(500, last="Roulstone")]}
    exclusions = stale_exclusions_by_biennium(members, {"2013-14": {"100"}}, min_coverage=0.5)
    assert exclusions == {"2013-14": {"500"}}


def test_tail_rule_respects_per_biennium_coverage_floor():
    """A thin-coverage biennium contributes no exclusions even when the tail rule fires."""
    members = {
        "1999-00": [_member(100), _member(200), _member(300)],
        "2001-02": [_member(100), _member(200), _member(300)],
    }
    committee_ids = {"1999-00": {"100"}, "2001-02": {"100", "200"}}
    exclusions = stale_exclusions_by_biennium(members, committee_ids, min_coverage=0.6)
    assert exclusions["1999-00"] == set()  # 1/3 coverage < 0.6 → skipped
    assert exclusions["2001-02"] == {"300"}  # 2/3 ≥ 0.6, 300 never committee-present


def test_a_newcomer_in_the_newest_biennium_awaits_committees_rather_than_reading_stale(caplog):
    """#610: WSL lists a new biennium's newcomers weeks before their committee assignments
    land, so at the term flip every newcomer (Pham 35476 et al., 2027-28) read as stale. A
    ghost row is a cumulative-wire leftover of a departed member, and a member listed for
    the first time can't be one — in the newest biennium, where committees may not have
    landed yet. A returning member's absence there still excludes."""
    members = {
        "2025-26": [_member(100), _member(900, last="Kilduff")],
        "2027-28": [_member(100), _member(900, last="Kilduff"), _member(35476, last="Pham")],
    }
    committee_ids = {"2025-26": {"100"}, "2027-28": {"100"}}
    with caplog.at_level(logging.INFO):
        exclusions = stale_exclusions_by_biennium(members, committee_ids, min_coverage=0.3)
    assert exclusions == {"2025-26": {"900"}, "2027-28": {"900"}}
    [record] = [r for r in caplog.records if r.getMessage() == "stale_exclusion_first_term_awaits"]
    assert record.member_ids == ["35476"]


def test_a_first_listing_in_an_older_biennium_is_still_a_ghost():
    """The Roulstone case keeps its exclusion: once a later biennium exists, a first
    listing with no committee anywhere is a pure ghost."""
    members = {
        "2013-14": [_member(100), _member(500, last="Roulstone")],
        "2015-16": [_member(100)],
    }
    committee_ids = {"2013-14": {"100"}, "2015-16": {"100"}}
    exclusions = stale_exclusions_by_biennium(members, committee_ids, min_coverage=0.5)
    assert exclusions["2013-14"] == {"500"}


# --- seatless_exclusions (#717) ------------------------------------------------------------

#: The flip build's shape: 2027-28's committee rosters are 2025-26's carried forward, so the
#: newcomers sit on none and coverage is under the floor — the stale screen is off.
FLIP_MEMBERS = {
    "2025-26": [
        _member(100),
        _member(20753, last="Kilduff"),
        _member(31528, last="Jacobsen"),
        _member(34047, last="Torres", agency="Senate"),
        _member(200, last="Corry"),
    ],
    "2027-28": [
        _member(100),
        _member(20753, last="Kilduff"),
        _member(31528, last="Jacobsen"),
        _member(34047, last="Torres", agency="Senate"),
        _member(200, last="Corry"),
        _member(35476, last="Pham"),
        _stub(999),
    ],
}
FLIP_COMMITTEES = {"2025-26": {"100", "31528", "34047", "200"}, "2027-28": {"100", "31528"}}


def test_a_listed_member_with_no_house_seat_and_no_committee_is_excluded(caplog):
    """#717: Kilduff left in 2020 and WSL still lists her. At the flip the stale screen is
    off (coverage 0.753 < 0.9), so her listing re-opened her party span. Off every committee,
    listed before, House-listed and holding no House seat this term: the seat corroborates
    what the coverage floor no longer can."""
    with caplog.at_level(logging.INFO):
        excluded = seatless_exclusions(
            FLIP_MEMBERS,
            FLIP_COMMITTEES,
            biennium="2027-28",
            house_seated_ids={"100", "31528", "200", "35476"},
        )
    assert excluded == {"20753"}
    [record] = [r for r in caplog.records if r.getMessage() == "stale_exclusion_seatless"]
    assert (record.biennium, record.member_ids) == ("2027-28", ["20753"])
    assert record.levelname == "INFO"


def test_a_seated_house_member_off_every_committee_is_kept():
    """Corry moved districts: off the carried-forward rosters, but the ballot seats him."""
    excluded = seatless_exclusions(
        FLIP_MEMBERS, FLIP_COMMITTEES, biennium="2027-28", house_seated_ids={"200"}
    )
    assert "200" not in excluded


def test_a_senate_listing_is_never_judged_by_the_house_seat():
    """Torres and the chamber movers are Senate-listed: their row builds its own seat, so a
    missing House seat says nothing about them."""
    excluded = seatless_exclusions(
        FLIP_MEMBERS, FLIP_COMMITTEES, biennium="2027-28", house_seated_ids=set()
    )
    assert "34047" not in excluded


def test_a_first_listing_and_a_committee_member_are_kept():
    """A newcomer awaits their committees (#610), and a member a roster names (Jacobsen,
    carried forward) is no stale candidate: her operator event dates her, not this rule."""
    excluded = seatless_exclusions(
        FLIP_MEMBERS, FLIP_COMMITTEES, biennium="2027-28", house_seated_ids=set()
    )
    assert excluded == {"20753", "200"}
    assert {"35476", "31528", "999"}.isdisjoint(excluded)


def test_a_biennium_with_no_committee_data_excludes_nothing():
    """No roster at all is no evidence of absence, as for the stale screen."""
    committees = {"2025-26": FLIP_COMMITTEES["2025-26"]}
    assert (
        seatless_exclusions(FLIP_MEMBERS, committees, biennium="2027-28", house_seated_ids=set())
        == set()
    )


def test_a_lone_biennium_has_no_earlier_listing_to_judge_by():
    members = {"2027-28": FLIP_MEMBERS["2027-28"]}
    assert (
        seatless_exclusions(members, FLIP_COMMITTEES, biennium="2027-28", house_seated_ids=set())
        == set()
    )
