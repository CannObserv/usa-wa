"""Projected committee officers (#676): caucus proposals → Chair-elect / Vice Chair-elect spans."""

from __future__ import annotations

import logging
from datetime import date, timedelta

import pytest

from clearinghouse_domain_legislative.boundary_basis import BASIS_DATED
from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_CHAIR_ELECT,
    KIND_COMMITTEE_VICE_CHAIR,
    KIND_COMMITTEE_VICE_CHAIR_ELECT,
)
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_common.elections import general_election_day
from usa_wa_common.legislative_calendar import WA_TERMS
from usa_wa_common.orgs import PROVISIONAL_COMMITTEES
from usa_wa_pipeline.conformed import printed_names, projected
from usa_wa_pipeline.conformed.capacity import role_period_rows
from usa_wa_pipeline.conformed.projected import (
    CAUCUS_DECISIONS,
    CaucusDecision,
    ProjectedReport,
    build_projected_spans,
)

B = "2027-28"
EVE = date(2027, 1, 10)
ELECTION = date(2026, 11, 3)

_SPONSORS = [
    # (agency, member id, first, last)
    ("House", "31534", "April", "Berg"),
    ("House", "36559", "David", "Berg"),
    ("House", "29092", "Lisa", "Callan"),
    ("House", "17279", "Monica Jurado", "Stonier"),
    ("House", "36544", "Kim", "Harless Felix"),
    ("House", "26168", "Shelley", "Kloba"),
    ("House", "15817", "Laurie", "Jinkins"),
    ("House", "11111", "Pat", "Felix"),
    ("Senate", "29090", "Claire", "Wilson"),
    ("Senate", "26000", "Jeff", "Wilson"),
    ("Senate", "18265", "June", "Robinson"),
    ("Senate", "15809", "Derek", "Stanford"),
]
SPONSORS = [
    {"biennium": B, "agency": a, "member_id": m, "first_name": f, "last_name": last}
    for a, m, f, last in _SPONSORS
]
COMMITTEES = [
    {"biennium": B, "agency": "House", "committee_id": "31643", "name": "Finance"},
    {"biennium": B, "agency": "House", "committee_id": "31641", "name": "Education"},
    {"biennium": B, "agency": "House", "committee_id": "31635", "name": "Capital Budget"},
    {"biennium": B, "agency": "House", "committee_id": "31652", "name": "Rules"},
    {"biennium": B, "agency": "House", "committee_id": "31642", "name": "Environment & Energy"},
    {"biennium": B, "agency": "Senate", "committee_id": "456", "name": "Ways & Means"},
    {"biennium": B, "agency": "Senate", "committee_id": "209", "name": "Rules"},
]

_DOC = {
    "hdc": "blog/2026/12/07/house-democrats-name-committee-leadership-for-2027-28",
    "sdc": "wp-content/uploads/2026/11/StandingCommitteeMembership2027.pdf",
}


def row(
    committee: str,
    printed: str,
    position: str = "Chair",
    *,
    seen: date = date(2026, 12, 7),
    caucus: str = "hdc",
    sha: str = "aaaaaaaaaaaa",
    **kw,
) -> dict:
    """A staged row; a slate's (``hdc``) name splits into first name and surname."""
    chamber = "House" if caucus in ("hdc", "hrc") else "Senate"
    kind = {"Chair": KIND_COMMITTEE_CHAIR, "Vice Chair": KIND_COMMITTEE_VICE_CHAIR}.get(
        position.split("/")[0]
    )
    qualifier = position.split("/")[1] if "/" in position else None
    if caucus in ("hdc", "hrc"):
        first, _, surname = printed.partition(" ")
        names = {"first_name": first, "surname": surname, "initials": None}
    else:
        surname, _, initial = printed.partition(",")
        names = {"first_name": None, "surname": surname, "initials": initial.strip(" .") or None}
    base = {
        "caucus": caucus,
        "chamber": chamber,
        "biennium": B,
        "seen_on": seen,
        "document": _DOC[caucus],
        "committee_name": committee,
        "printed_name": printed,
        "position": position,
        "officer_kind": kind,
        "qualifier": qualifier,
        "qualifier_slug": qualifier.lower().replace(" ", "-") if qualifier else None,
        "membership_type": "principal",
        "refusal": None,
        "source": f"usa_wa_caucus_{caucus}",
        "resource_id": f"coc:{B}:{seen.isoformat()}:{sha}:{_DOC[caucus]}",
        **names,
    }
    return {**base, **kw}


#: #727: the Cortes release, HDC's dated decision (captured 2026-12-08, stages no rows).
CORTES = (
    "coc:2027-28:2026-12-08:e8f820e7f6df:blog/2026/12/07/"
    "rep-cortes-elected-to-chair-new-business-economic-development-committee"
)
#: A decision a test states, HDC's 2027-28 by default.
DECIDED = CaucusDecision(date(2026, 12, 4), "usa_wa_caucus_hdc", CORTES)


def build(rows, report=None, decisions=None):
    """Spans with no curated decision unless a test states one: the window rule's tests
    stand for every caucus no source dates."""
    return build_projected_spans(
        rows,
        sponsors=SPONSORS,
        committees=COMMITTEES,
        report=report or ProjectedReport(),
        decisions=decisions or {},
    )


def decided(rows, report=None, decision: CaucusDecision = DECIDED):
    """Spans built with one curated decision, HDC 2027-28's unless a test states another."""
    return build(rows, report, decisions={("hdc", B): decision})


def one(spans, member_id: str) -> TenureSpan:
    (span,) = [s for s in spans if s.member_id == member_id]
    return span


def refusals(report: ProjectedReport) -> list[tuple[str, str]]:
    return [(r["printed_name"], r["reason"]) for r in report.refusals]


class TestTheSpan:
    def test_a_named_chair_is_a_chair_elect_from_the_election_to_the_eve_of_day_one(self):
        """The caucus vote is the start, undated: no earlier than the general election that
        seated the chamber, no later than the first printing that names it (#600's window)."""
        span = one(build([row("Finance", "April Berg")]), "31534")
        assert (span.kind, span.discriminator) == (KIND_COMMITTEE_CHAIR_ELECT, "31643")
        assert (span.start_biennium, span.end_biennium) == (B, B)
        assert (span.valid_from, span.start_basis) == (ELECTION, BASIS_DATED)
        assert ELECTION == general_election_day(2026)
        assert (span.valid_to, span.end_basis) == (EVE, BASIS_DATED)
        assert EVE == WA_TERMS.start(B) - timedelta(days=1)
        assert span.is_active is False
        assert (span.first_sighted, span.last_sighted) == (date(2026, 12, 7), date(2026, 12, 7))
        assert span.valid_from_latest == date(2026, 12, 7)

    def test_two_vice_chairs_elect_of_one_committee_hold_one_role(self):
        spans = build(
            [
                row("Finance", "April Berg", "Vice Chair"),
                row("Finance", "Lisa Callan", "Vice Chair"),
            ]
        )
        assert {(s.member_id, s.kind, s.discriminator) for s in spans} == {
            ("31534", KIND_COMMITTEE_VICE_CHAIR_ELECT, "31643"),
            ("29092", KIND_COMMITTEE_VICE_CHAIR_ELECT, "31643"),
        }

    def test_a_qualified_title_keys_its_qualifier(self):
        span = one(
            build([row("Ways & Means", "Stanford", "Vice Chair/Operating", caucus="sdc")]), "15809"
        )
        assert span.discriminator == "456-operating"

    def test_an_identical_later_copy_only_narrows_the_last_sighting(self):
        """HDC's slate: the email (seen 12-07) and the site post (12-09), the same lines."""
        rows = [
            row("Finance", "April Berg", sha="emailemail12"),
            row("Finance", "April Berg", seen=date(2026, 12, 9), sha="sitesitesite"),
        ]
        span = one(build(rows), "31534")
        assert (span.valid_from, span.valid_from_latest, span.valid_to) == (
            ELECTION,
            date(2026, 12, 7),
            EVE,
        )
        assert span.last_sighted == date(2026, 12, 9)

    def test_a_printing_before_the_election_opens_on_its_own_day(self):
        span = one(build([row("Finance", "April Berg", seen=date(2026, 10, 30))]), "31534")
        assert (span.valid_from, span.valid_from_latest) == (date(2026, 10, 30), date(2026, 10, 30))


class TestSupersession:
    """Owner, 2026-12-08: a later revision supersedes an earlier one; a projected role it drops
    ends at the later revision's seen_on. Per committee: a revision ends only the roles on the
    committees it prints, so a partial revision never ends what it does not mention."""

    def test_a_role_a_later_revision_drops_ends_within_the_window_before_it(self):
        report = ProjectedReport()
        rows = [
            row("Finance", "April Berg"),
            row("Finance", "Lisa Callan", "Vice Chair"),
            row("Finance", "April Berg", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
            row("Finance", "David Berg", "Vice Chair", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
        ]
        spans = build(rows, report)
        dropped = one(spans, "29092")
        assert (dropped.valid_to, dropped.end_basis) == (date(2026, 12, 19), BASIS_DATED)
        assert dropped.valid_to_earliest == date(2026, 12, 7)
        added = one(spans, "36559")
        assert (added.valid_from, added.valid_from_latest) == (
            date(2026, 12, 8),
            date(2026, 12, 20),
        )
        assert added.start_basis == BASIS_DATED
        kept = one(spans, "31534")
        assert (kept.valid_to, kept.last_sighted) == (EVE, date(2026, 12, 20))
        assert report.counters()["superseded"] == 1

    def test_a_revision_ends_nothing_on_a_committee_it_does_not_print(self):
        rows = [
            row("Finance", "April Berg"),
            row("Education", "David Berg", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
        ]
        assert one(build(rows), "31534").valid_to == EVE

    def test_a_role_printed_again_after_it_was_dropped_is_refused(self):
        report = ProjectedReport()
        rows = [
            row("Finance", "April Berg"),
            row("Finance", "Lisa Callan", seen=date(2026, 12, 15), sha="bbbbbbbbbbbb"),
            row("Finance", "April Berg", seen=date(2026, 12, 20), sha="cccccccccccc"),
        ]
        spans = build(rows, report)
        assert one(spans, "31534").valid_to == date(2026, 12, 14)
        assert ("April Berg", projected.REFUSAL_REPROJECTED) in refusals(report)

    def test_revisions_first_seen_on_one_day_are_one_printing(self):
        """CR 1: nothing orders two revisions of a day (the id's hash would), so a role either
        prints stands that day; neither drops what the other prints."""
        report = ProjectedReport()
        rows = [
            row("Finance", "April Berg", sha="ffffffffffff"),
            row("Finance", "Lisa Callan", "Vice Chair", sha="000000000000"),
        ]
        spans = build(rows, report)
        assert {s.member_id: s.valid_to for s in spans} == {"31534": EVE, "29092": EVE}
        assert report.counters()["superseded"] == 0

    def test_a_day_that_drops_a_role_counts_from_its_first_revision(self):
        rows = [
            row("Finance", "April Berg"),
            row("Finance", "Lisa Callan", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
            row("Finance", "Lisa Callan", seen=date(2026, 12, 20), sha="cccccccccccc"),
        ]
        dropped = one(build(rows), "31534")
        assert (dropped.valid_to, dropped.valid_to_earliest) == (
            date(2026, 12, 19),
            date(2026, 12, 7),
        )

    def test_a_printing_it_could_not_read_drops_nothing_on_that_committee(self):
        """CR 2: a row staged with a refusal is a printing unread, not a role left out."""
        report = ProjectedReport()
        rows = [
            row("Finance", "April Berg"),
            row(
                "Finance", "Lisa Callan", "Vice Chair", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"
            ),
            row(
                "Finance",
                "April Berg",
                "Chiar",
                seen=date(2026, 12, 20),
                sha="bbbbbbbbbbbb",
                officer_kind=None,
                refusal="title_unrecognized",
            ),
        ]
        assert one(build(rows, report), "31534").valid_to == EVE
        assert report.counters()["superseded"] == 0

    def test_a_revision_seen_on_or_after_day_one_projects_nothing(self):
        report = ProjectedReport()
        spans = build([row("Finance", "April Berg", seen=date(2027, 1, 11))], report)
        assert spans == []
        assert refusals(report) == [("April Berg", projected.REFUSAL_AFTER_DAY_ONE)]


class TestTheDecision:
    """#727 (power-map#1011): a caucus decision a source dates starts the span on that day;
    a curated, cited entry, never a parsed "Last Friday" (AGENTS.md: no parser keyed on an
    exact upstream string). A caucus no source dates keeps the window."""

    def test_hdc_2027_28_decided_on_2026_12_04_by_the_cortes_release(self):
        """The release is dated December 7, 2026 (a Monday): "Last Friday, the House elected
        chairs and vice-chairs for the 2027 legislative session" — 2026-12-04."""
        assert CAUCUS_DECISIONS[("hdc", B)] == DECIDED
        assert DECIDED.decided.weekday() == 4  # a Friday

    def test_a_dated_decision_starts_the_span_on_its_day(self):
        span = one(decided([row("Finance", "April Berg")]), "31534")
        assert (span.valid_from, span.valid_from_latest, span.start_basis) == (
            date(2026, 12, 4),
            date(2026, 12, 4),
            BASIS_DATED,
        )
        assert (span.valid_to, span.end_basis) == (EVE, BASIS_DATED)
        assert (span.first_sighted, span.last_sighted) == (date(2026, 12, 7), date(2026, 12, 7))

    def test_the_curated_table_is_the_default(self):
        span = one(
            build_projected_spans(
                [row("Finance", "April Berg")], sponsors=SPONSORS, committees=COMMITTEES
            ),
            "31534",
        )
        assert span.valid_from == date(2026, 12, 4)

    def test_a_later_copy_of_the_slate_keeps_the_start(self):
        """Ask 4: nightly re-publishes see one update, not churn — a later revision printing
        the same role moves only the last sighting."""
        rows = [
            row("Finance", "April Berg", sha="emailemail12"),
            row("Finance", "April Berg", seen=date(2026, 12, 9), sha="sitesitesite"),
        ]
        span = one(decided(rows), "31534")
        assert (span.valid_from, span.valid_from_latest) == (date(2026, 12, 4), date(2026, 12, 4))
        assert span.last_sighted == date(2026, 12, 9)

    def test_a_caucus_no_source_dates_keeps_the_window(self):
        """SDC's proposal prints no date: election day to the first printing, and a consumer
        that stores one date reads ``valid_from_latest``."""
        span = one(
            decided([row("Ways & Means", "Stanford", caucus="sdc", seen=date(2026, 12, 1))]),
            "15809",
        )
        assert (span.valid_from, span.valid_from_latest) == (ELECTION, date(2026, 12, 1))

    def test_a_role_added_after_the_decision_keeps_its_window(self):
        """The added-later rule survives: a role a later revision adds was decided after the
        revision that omitted it, so the earlier decision does not date it."""
        rows = [
            row("Finance", "April Berg"),
            row("Finance", "Lisa Callan", "Vice Chair"),
            row("Finance", "April Berg", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
            row("Finance", "David Berg", "Vice Chair", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
        ]
        spans = decided(rows)
        added = one(spans, "36559")
        assert (added.valid_from, added.valid_from_latest) == (
            date(2026, 12, 8),
            date(2026, 12, 20),
        )
        assert one(spans, "31534").valid_from == date(2026, 12, 4)

    def test_a_committee_first_printed_in_a_later_revision_keeps_its_window(self):
        """CR 1: the decision dates the slate the caucus first printed; a committee a later
        revision prints first (new, or renamed) may have been voted after it."""
        rows = [
            row("Finance", "April Berg"),
            row("Education", "David Berg", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
        ]
        spans = decided(rows)
        later = one(spans, "36559")
        assert (later.valid_from, later.valid_from_latest) == (ELECTION, date(2026, 12, 20))
        assert one(spans, "31534").valid_from == date(2026, 12, 4)

    def test_a_role_its_first_printing_left_unread_keeps_its_window(self):
        """CR 1: an unread first printing is no evidence the decision named the role."""
        rows = [
            row("Education", "David Berg"),
            row(
                "Finance",
                "April Berg",
                "Chiar",
                officer_kind=None,
                refusal="title_unrecognized",
            ),
            row("Finance", "April Berg", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
        ]
        span = one(decided(rows), "31534")
        assert (span.valid_from, span.valid_from_latest) == (ELECTION, date(2026, 12, 20))

    def test_the_decision_moves_no_end(self):
        """The dropped role's end window and the eve of day one stand."""
        rows = [
            row("Finance", "April Berg"),
            row("Finance", "Lisa Callan", "Vice Chair"),
            row("Finance", "April Berg", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
        ]
        spans = decided(rows)
        dropped = one(spans, "29092")
        assert (dropped.valid_from, dropped.valid_to, dropped.valid_to_earliest) == (
            date(2026, 12, 4),
            date(2026, 12, 19),
            date(2026, 12, 7),
        )
        assert one(spans, "31534").valid_to == EVE

    def test_a_decision_after_the_first_printing_dates_nothing(self):
        """A caucus prints a slate after deciding it: a curated date later than the first
        printing contradicts the printing, and the window stands."""
        late = CaucusDecision(date(2026, 12, 10), "usa_wa_caucus_hdc", CORTES)
        span = one(decided([row("Finance", "April Berg")], decision=late), "31534")
        assert (span.valid_from, span.valid_from_latest) == (ELECTION, date(2026, 12, 7))

    def test_a_decision_before_the_floor_dates_nothing(self):
        """A printing before the election opens on its own day; a decision earlier still
        does not reach back past it."""
        early = CaucusDecision(date(2026, 10, 1), "usa_wa_caucus_hdc", CORTES)
        span = one(
            decided([row("Finance", "April Berg", seen=date(2026, 10, 30))], decision=early),
            "31534",
        )
        assert (span.valid_from, span.valid_from_latest) == (date(2026, 10, 30), date(2026, 10, 30))

    def test_the_report_counts_the_spans_a_decision_dates(self):
        report = ProjectedReport()
        decided(
            [
                row("Finance", "April Berg"),
                row("Ways & Means", "Stanford", caucus="sdc", seen=date(2026, 12, 1)),
            ],
            report,
        )
        assert report.counters()["decided"] == {"hdc": 1}

    def test_a_dated_span_cites_the_decision_and_every_printing(self):
        rows = [
            row("Finance", "April Berg"),
            row("Finance", "Lisa Callan", "Vice Chair"),
            row("Finance", "April Berg", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
            row("Finance", "David Berg", "Vice Chair", seen=date(2026, 12, 20), sha="bbbbbbbbbbbb"),
        ]
        wires = projected.projected_wires(
            rows, sponsors=SPONSORS, committees=COMMITTEES, decisions={("hdc", B): DECIDED}
        )
        cortes = ("usa_wa_caucus_hdc", CORTES)
        assert wires[("31534", KIND_COMMITTEE_CHAIR_ELECT, "31643", B)] == {
            ("usa_wa_caucus_hdc", rows[0]["resource_id"]),
            ("usa_wa_caucus_hdc", rows[2]["resource_id"]),
            cortes,
        }
        assert cortes in wires[("29092", KIND_COMMITTEE_VICE_CHAIR_ELECT, "31643", B)]
        assert cortes not in wires[("36559", KIND_COMMITTEE_VICE_CHAIR_ELECT, "31643", B)]

    def test_the_role_period_opens_on_the_decision(self):
        """Ask 3: ``role_periods`` opens a projected role on its earliest start, with no code
        of its own."""
        spans = decided([row("Finance", "April Berg", "Vice Chair")])
        assignments = [
            {
                "role_key": f"committee-vice-chair-elect-role:{s.discriminator}",
                "span_kind": s.kind,
                "span_discriminator": s.discriminator,
                "valid_from": s.valid_from,
                "valid_to": s.valid_to,
            }
            for s in spans
        ]
        [period] = role_period_rows(assignments, [])
        assert (period["valid_from"], period["valid_to"]) == (date(2026, 12, 4), None)


class TestTheMember:
    def test_a_first_name_tells_two_members_of_one_surname_apart(self):
        spans = build([row("Finance", "April Berg"), row("Education", "David Berg", "Vice Chair")])
        assert {s.member_id for s in spans} == {"31534", "36559"}

    def test_a_printed_first_name_may_be_the_first_of_the_members_first_names(self, caplog):
        report = ProjectedReport()
        with caplog.at_level(logging.INFO):
            span = one(build([row("Education", "Monica Stonier")], report), "17279")
        assert span.kind == KIND_COMMITTEE_CHAIR_ELECT
        assert report.counters()["name_forms"] == {"first_name_token": 1}
        assert "projected_name_form_match" in caplog.text

    def test_a_printed_surname_may_be_a_part_of_the_members_surname(self, caplog):
        """#713's rule: Kim Harless on the slate, Kim Harless Felix on WSL; logged."""
        report = ProjectedReport()
        with caplog.at_level(logging.INFO):
            one(build([row("Environment & Energy", "Kim Harless", "Vice Chair")], report), "36544")
        assert report.counters()["name_forms"] == {"surname_part": 1}
        assert "projected_name_form_match" in caplog.text

    def test_a_part_never_lands_on_a_name_a_colleagues_whole_surname_is(self):
        """``Felix`` is Pat Felix's whole surname: no part match onto Kim Harless Felix."""
        report = ProjectedReport()
        assert build([row("Finance", "Kim Felix")], report) == []
        assert refusals(report) == [("Kim Felix", projected.REFUSAL_FIRST_NAME_UNMATCHED)]

    def test_a_first_name_spelled_otherwise_is_refused_and_named(self):
        report = ProjectedReport()
        rows = [row("Finance", "Shelley Kloba"), row("Finance", "Pat Kloba", "Vice Chair")]
        spans = build(rows, report)
        assert {s.member_id for s in spans} == {"26168"}
        assert refusals(report) == [("Pat Kloba", projected.REFUSAL_FIRST_NAME_UNMATCHED)]

    def test_a_curated_alias_joins_a_printed_name_wsl_spells_otherwise(self):
        """``Shelly Kloba`` (HDC slate, 2026-12-07) is WSL 26168 ``Shelley Kloba``."""
        assert projected.PROJECTED_NAME_ALIASES[(B, "House", "shelly kloba")] == "26168"
        report = ProjectedReport()
        span = one(build([row("Finance", "Shelly Kloba", "Vice Chair")], report), "26168")
        assert span.kind == KIND_COMMITTEE_VICE_CHAIR_ELECT
        assert report.counters()["name_forms"] == {"alias": 1}

    def test_a_table_joins_on_the_surname_and_the_printed_initial(self):
        spans = build([row("Ways & Means", "Wilson, C.", "Vice Chair/Capital", caucus="sdc")])
        assert [s.member_id for s in spans] == ["29090"]

    def test_a_shared_surname_with_no_initial_is_refused(self):
        report = ProjectedReport()
        assert build([row("Ways & Means", "Wilson", caucus="sdc")], report) == []
        assert refusals(report) == [("Wilson", projected.REFUSAL_NAME_AMBIGUOUS)]

    def test_a_name_wsl_does_not_list_is_refused(self):
        report = ProjectedReport()
        assert build([row("Finance", "Nobody Here")], report) == []
        assert refusals(report) == [("Nobody Here", projected.REFUSAL_MEMBER_NOT_LISTED)]


class TestTheCommittee:
    def test_a_committee_wsl_does_not_list_yet_is_refused_and_named(self):
        report = ProjectedReport()
        assert build([row("Space Exploration", "April Berg")], report) == []
        assert report.refusals[0]["committee_name"] == "Space Exploration"
        assert report.refusals[0]["reason"] == projected.REFUSAL_COMMITTEE_NOT_LISTED

    def test_the_senate_rules_chair_is_the_presiding_officers_and_refused(self):
        """SDC prints ``Lt. Governor | Chair``: no 2027-28 President exists before day one
        (#695), and the Lt. Governor is no senator. Named, never derived."""
        report = ProjectedReport()
        assert build([row("Rules", "Lt. Governor", caucus="sdc")], report) == []
        assert refusals(report) == [("Lt. Governor", projected.REFUSAL_PRESIDING_OFFICER)]

    def test_the_house_rules_chair_is_projected_and_the_speaker_left_to_231(self):
        span = one(build([row("Rules", "Laurie Jinkins", honorific="Speaker")]), "15817")
        assert (span.kind, span.discriminator) == (KIND_COMMITTEE_CHAIR_ELECT, "31652")


class TestTheReport:
    def test_a_staged_refusal_is_named_and_builds_nothing(self):
        report = ProjectedReport()
        rows = [row("Finance", "April Berg", "Floor Captain", refusal="title_unrecognized")]
        assert build(rows, report) == []
        assert refusals(report) == [("April Berg", "title_unrecognized")]

    def test_the_counts_name_each_caucus_and_the_caucuses_with_no_revision(self):
        report = ProjectedReport()
        build([row("Finance", "April Berg"), row("Rules", "Lt. Governor", caucus="sdc")], report)
        counters = report.counters()
        assert counters["staged"] == 2
        assert counters["built"] == 1
        assert counters["caucuses"]["hdc"] == {
            "revisions": 1,
            "staged": 1,
            "built": 1,
            "refused": {},
        }
        assert counters["caucuses"]["sdc"]["refused"] == {"presiding_officer": 1}
        assert counters["without_revision"] == {B: ["hrc", "src"]}


class TestConfirmation:
    """The body's acceptance: each projected role the day-one adopted list confirms is matched
    to its adopted role (650b), and each one it doesn't is named."""

    def _adopted(self, member: str, kind: str, discriminator: str) -> TenureSpan:
        return TenureSpan(
            member_id=member,
            kind=kind,
            discriminator=discriminator,
            start_biennium=B,
            end_biennium=B,
            valid_from=date(2027, 1, 11),
            valid_to=None,
            is_active=True,
            start_basis=BASIS_DATED,
            terms=WA_TERMS,
        )

    def test_before_day_one_every_projection_is_pending(self):
        report = ProjectedReport()
        spans = build([row("Finance", "April Berg")], report)
        projected.confirm_projections(spans, officers=[], committees=COMMITTEES, report=report)
        assert report.counters()["confirmation"] == {"pending": 1}

    def test_each_projection_is_confirmed_differently_qualified_or_named(self):
        report = ProjectedReport()
        spans = build(
            [
                row("Finance", "April Berg"),
                row("Ways & Means", "Stanford", "Vice Chair", caucus="sdc"),
                row("Ways & Means", "Robinson", caucus="sdc"),
            ],
            report,
        )
        officers = [
            self._adopted("31534", KIND_COMMITTEE_CHAIR, "31643"),
            self._adopted("15809", KIND_COMMITTEE_VICE_CHAIR, "456-operating"),
        ]
        projected.confirm_projections(
            spans, officers=officers, committees=COMMITTEES, report=report
        )
        counters = report.counters()
        assert counters["confirmation"] == {
            "confirmed": 1,
            "qualifier_differs": 1,
            "unconfirmed": 1,
        }
        assert [(u["member_id"], u["outcome"]) for u in counters["unconfirmed"]] == [
            ("15809", "qualifier_differs"),
            ("18265", "unconfirmed"),
        ]


@pytest.mark.parametrize("reason", projected.REFUSALS)
def test_every_refusal_is_a_distinct_snake_case_word(reason):
    assert reason == reason.lower() and " " not in reason


def test_each_projection_s_wires_are_every_revision_that_printed_it():
    rows = [
        row("Finance", "April Berg", sha="emailemail12"),
        row("Finance", "April Berg", seen=date(2026, 12, 9), sha="sitesitesite"),
        row("Space Exploration", "David Berg"),
    ]
    wires = projected.projected_wires(rows, sponsors=SPONSORS, committees=COMMITTEES, decisions={})
    assert wires == {
        ("31534", KIND_COMMITTEE_CHAIR_ELECT, "31643", B): {
            ("usa_wa_caucus_hdc", rows[0]["resource_id"]),
            ("usa_wa_caucus_hdc", rows[1]["resource_id"]),
        }
    }


def test_a_stub_lists_no_projected_officer():
    """#755: a slate's name joins only a named listing; a member WSL lists as a stub that
    biennium is not listed, whatever fields the row carries."""
    stubbed = [{**s, "stub": s["member_id"] == "26168"} for s in SPONSORS]
    report = ProjectedReport()
    spans = build_projected_spans(
        [row("Finance", "Shelley Kloba")],
        sponsors=stubbed,
        committees=COMMITTEES,
        report=report,
        decisions={},
    )
    assert spans == []
    assert refusals(report) == [("Shelley Kloba", projected.REFUSAL_MEMBER_NOT_LISTED)]


BED = "provisional_committee_2027_28_house_business_and_economic_development"
HLG = "provisional_committee_2027_28_senate_housing_and_local_government"
ADOPTED_BED = {
    "biennium": B,
    "agency": "House",
    "committee_id": "36600",
    "name": "Business and Economic Development",
}


class TestAProvisionalCommittee:
    """#722: a committee a caucus named and WSL has not listed, declared in
    ``PROVISIONAL_COMMITTEES``: its officers bind to the provisional org, and stay there."""

    def test_its_officers_bind_to_the_declared_org(self):
        report = ProjectedReport()
        span = one(build([row("Business & Economic Development", "April Berg")], report), "31534")
        assert (span.kind, span.discriminator) == (KIND_COMMITTEE_CHAIR_ELECT, BED)
        assert (span.valid_to, span.is_active) == (EVE, False)
        assert report.refusals == []

    def test_a_qualified_title_keeps_its_qualifier(self):
        rows = [
            row(
                "Housing & Local Government",
                "Stanford",
                "Vice Chair/Local Government",
                caucus="sdc",
            )
        ]
        span = one(build(rows), "15809")
        assert span.discriminator == f"{HLG}-local-government"

    def test_nothing_re_keys_once_wsl_lists_the_committee(self):
        rows = [row("Business & Economic Development", "April Berg")]
        after = build_projected_spans(
            rows, sponsors=SPONSORS, committees=[*COMMITTEES, ADOPTED_BED], decisions={}
        )
        assert after == build(rows)

    def test_a_declared_name_binds_in_its_own_chamber_and_biennium_only(self):
        report = ProjectedReport()
        rows = [
            row("Business & Economic Development", "Stanford", caucus="sdc"),
            row("Housing & Local Government", "April Berg"),
        ]
        assert build(rows, report) == []
        assert {r["reason"] for r in report.refusals} == {projected.REFUSAL_COMMITTEE_NOT_LISTED}

    def test_every_declared_id_is_its_own_printed_name_folded(self):
        """The id is written out, so it could drift from the name it is matched by."""
        for source_id, committee in PROVISIONAL_COMMITTEES.items():
            fold = printed_names.name_key(committee.printed_name)
            slug = f"{committee.biennium}-{committee.agency.lower()}-{fold}".replace("-", "_")
            assert source_id == f"provisional_committee_{slug}"

    def test_its_qualified_role_shows_the_caucus_s_qualifier(self):
        rows = [row("Housing & Local Government", "Stanford", "Vice Chair/Housing", caucus="sdc")]
        assert projected.projected_qualifiers(rows, committees=COMMITTEES) == {
            f"committee-vice-chair-elect-role:{HLG}:housing": ("Housing", None)
        }

    def test_its_wire_is_the_first_revision_printing_it(self):
        """The earliest day's, by id within the day; a row staging refused still prints it."""
        first = row(
            "Business & Economic Development", "April Berg", "Captain", refusal="title_unrecognized"
        )
        rows = [
            row("Business & Economic Development", "April Berg", seen=date(2026, 12, 9)),
            row("Business & Economic Development", "April Berg", sha="bbbbbbbbbbbb"),
            first,
            row("Finance", "April Berg", seen=date(2026, 12, 1)),
        ]
        assert projected.provisional_wires(rows) == {
            BED: ("usa_wa_caucus_hdc", first["resource_id"])
        }

    @pytest.mark.parametrize(
        ("listed", "outcome"),
        [([ADOPTED_BED], {"confirmed": 1}), ([], {"unconfirmed": 1})],
    )
    def test_day_one_confirms_it_through_wsl_s_committee_of_that_name(self, listed, outcome):
        report = ProjectedReport()
        spans = build([row("Business & Economic Development", "April Berg")], report)
        adopted = TestConfirmation()._adopted("31534", KIND_COMMITTEE_CHAIR, "36600")
        projected.confirm_projections(
            spans, officers=[adopted], committees=[*COMMITTEES, *listed], report=report
        )
        assert report.counters()["confirmation"] == outcome
