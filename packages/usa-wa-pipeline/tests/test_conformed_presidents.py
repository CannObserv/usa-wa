"""The President of the Senate (#479): the members PDF's table → spans, and the Rules chair
the President holds ex officio."""

from __future__ import annotations

from datetime import date

import pytest

from clearinghouse_domain_legislative.boundary_basis import (
    BASIS_DATED,
    BASIS_OBSERVED,
    BASIS_OPEN,
)
from clearinghouse_domain_legislative.membership_types import (
    MEMBERSHIP_ACTING,
    MEMBERSHIP_EX_OFFICIO,
    MEMBERSHIP_PRINCIPAL,
)
from usa_wa_common.legislative_calendar import WA_TERMS
from usa_wa_pipeline.conformed import printed_names
from usa_wa_pipeline.conformed.presidents import (
    PRESIDENT_EDGES,
    PRESIDENT_HOLDERS,
    PresidentReport,
    build_ex_officio_chair_spans,
    build_president_spans,
    president_wires,
    presiding_wires,
)

WSL = "usa_wa_legislature"
ROSTER = "usa_wa_legislature_roster"
WIRE = {"source": ROSTER, "resource_id": "legroster:2025-06-05"}


def officer(year, name, title="Lt. Governor", order=1, annotation=None):
    return {
        "revision": "2025-06-05",
        "year": year,
        "order": order,
        "name": name,
        "title": title,
        "residence": "Somewhere, King County",
        "annotation": annotation,
        **WIRE,
    }


HAY = "Hay named governor upon the death of Governor Cosgrave in March 1909"
RUTH = "Elected President in 1909 to succeed President Hay"
HART = "Resigned; named governor upon the death of Governor Lister in February 1919"
CARLYON = (
    "Appointed Acting President February 2, 1919; Elected President of the Senate March 20, 1920"
)


def spans_of(families):
    return {
        (source, s.member_id, s.start_biennium): s for source, ss in families.items() for s in ss
    }


def test_a_lieutenant_governor_holds_the_office_ex_officio_for_the_biennium():
    families = build_president_spans(
        [officer(1957, "John A. Cherberg")], current_biennium="2025-26"
    )
    [span] = families[ROSTER]
    assert (span.member_id, span.kind, span.discriminator) == (
        "johnacherberg:1957",
        "president",
        "usa_wa_senate",
    )
    assert (span.start_biennium, span.end_biennium) == ("1957-58", "1957-58")
    assert (span.valid_from, span.valid_to) == (WA_TERMS.start("1957-58"), WA_TERMS.end("1957-58"))
    assert (span.start_basis, span.end_basis) == (BASIS_OBSERVED, BASIS_OBSERVED)
    assert span.membership_type == MEMBERSHIP_EX_OFFICIO
    assert not span.is_active
    assert families[WSL] == []


def test_the_current_biennium_stays_open_and_a_wsl_member_is_keyed_by_id():
    families = build_president_spans(
        [officer(2023, "Denny Heck"), officer(2025, "Denny Heck")], current_biennium="2025-26"
    )
    closed, current = sorted(families[WSL], key=lambda s: s.start_biennium)
    assert (closed.member_id, closed.valid_to) == ("31656", WA_TERMS.end("2023-24"))
    assert (current.member_id, current.valid_to, current.end_basis) == ("31656", None, BASIS_OPEN)
    assert current.is_active


def test_a_session_after_the_current_biennium_builds_nothing():
    families = build_president_spans([officer(2027, "Denny Heck")], current_biennium="2025-26")
    assert families == {WSL: [], ROSTER: []}


def test_the_1909_succession_is_dated_to_the_month_the_table_prints():
    families = spans_of(
        build_president_spans(
            [
                officer(1909, "M. E. Hay", annotation=HAY),
                officer(1909, "A.S. Ruth", title=None, order=2, annotation=RUTH),
            ],
            current_biennium="2025-26",
        )
    )
    hay = families[(ROSTER, "mehay:1909", "1909-10")]
    ruth = families[(ROSTER, "asruth:1901", "1909-10")]
    assert (hay.valid_from, hay.start_basis) == (date(1909, 1, 1), BASIS_OBSERVED)
    assert (hay.valid_to, hay.end_basis, hay.valid_to_earliest) == (
        date(1909, 3, 31),
        BASIS_DATED,
        date(1909, 3, 1),
    )
    assert (ruth.valid_from, ruth.start_basis, ruth.valid_from_latest) == (
        date(1909, 3, 1),
        BASIS_DATED,
        date(1909, 3, 31),
    )
    assert (ruth.valid_to, ruth.end_basis) == (date(1910, 12, 31), BASIS_OBSERVED)
    assert (hay.membership_type, ruth.membership_type) == (
        MEMBERSHIP_EX_OFFICIO,
        MEMBERSHIP_PRINCIPAL,
    )


def test_the_1919_acting_president_starts_on_his_day():
    families = spans_of(
        build_president_spans(
            [
                officer(1919, "Louis F. Hart", annotation=HART),
                officer(1919, "P. H. Carlyon", title=None, order=2, annotation=CARLYON),
            ],
            current_biennium="2025-26",
        )
    )
    hart = families[(ROSTER, "louisfhart:1913", "1919-20")]
    carlyon = families[(ROSTER, "philliphcarlyon:1907", "1919-20")]
    assert (hart.valid_to, hart.valid_to_earliest) == (date(1919, 2, 28), date(1919, 2, 1))
    assert (carlyon.valid_from, carlyon.valid_from_latest, carlyon.start_basis) == (
        date(1919, 2, 2),
        date(1919, 2, 2),
        BASIS_DATED,
    )
    assert carlyon.membership_type == MEMBERSHIP_ACTING


def test_the_senate_s_own_president_holds_by_its_title():
    """Smith, elected President in 1903 (no Lt. Governor), and Paulhamus, the 1911 Pro Tem
    the table prints as President."""
    families = spans_of(
        build_president_spans(
            [
                officer(1903, "Dr. John James Smith", title="President"),
                officer(1911, "W. H. Paulhamus", title="President Pro Tem"),
            ],
            current_biennium="2025-26",
        )
    )
    assert families[(ROSTER, "johnjamessmith:1899", "1903-04")].membership_type == (
        MEMBERSHIP_PRINCIPAL
    )
    assert families[(ROSTER, "whpaulhamus:1907", "1911-12")].membership_type == (MEMBERSHIP_ACTING)


def test_an_uncurated_holder_fails_the_build():
    """A new holder is identified by hand, with the evidence, never by a guessed name."""
    with pytest.raises(ValueError, match="Jane Q. Public"):
        build_president_spans([officer(2027, "Jane Q. Public")], current_biennium="2027-28")


def test_an_unknown_title_fails_the_build():
    with pytest.raises(ValueError, match="Governor"):
        build_president_spans(
            [officer(1957, "John A. Cherberg", title="Governor")], current_biennium="2025-26"
        )


def test_a_curated_edge_whose_clause_is_gone_fails_the_build():
    """Each dated edge names the clause it reads: a reprinted annotation re-adjudicates it."""
    with pytest.raises(ValueError, match="1909"):
        build_president_spans(
            [
                officer(1909, "M. E. Hay", annotation="Resigned"),
                officer(1909, "A.S. Ruth", None, 2),
            ],
            current_biennium="2025-26",
        )


def test_the_curated_holders_are_the_twenty_one_the_table_prints():
    assert len(PRESIDENT_HOLDERS) == 21
    sources = {holder.source for holder in PRESIDENT_HOLDERS.values()}
    assert sources == {WSL, ROSTER}
    assert {h.member_id for h in PRESIDENT_HOLDERS.values() if h.source == WSL} == {
        "321",
        "17216",
        "31656",
    }
    assert set(PRESIDENT_EDGES) == {
        (1909, "M. E. Hay"),
        (1909, "A.S. Ruth"),
        (1919, "Louis F. Hart"),
        (1919, "P. H. Carlyon"),
    }


def test_the_report_counts_what_was_built():
    report = PresidentReport()
    build_president_spans(
        [officer(2023, "Denny Heck"), officer(2027, "Denny Heck")],
        current_biennium="2025-26",
        report=report,
    )
    assert report.counters() == {"rows": 2, "built": 1, "future": 1}


# ---- the ex-officio Rules chair --------------------------------------------------------


def listing(biennium, edition, *, refusal=None):
    return {
        "edition": edition,
        "biennium": biennium,
        "chamber": "Senate",
        "committee_name": "Rules",
        "printed_name": "Lt. Gov. Owen",
        "surname": "Owen",
        "initials": None,
        "position": "Chair",
        "officer_kind": "committee-chair",
        "refusal": refusal,
        "source": "usa_wa_legislature_directory",
        "resource_id": f"legdir:{edition}",
    }


def journal(biennium):
    return {
        "journal": "sj_25_001",
        "biennium": biennium,
        "chamber": "Senate",
        "committee_name": "Rules",
        "surname": "Heck",
        "officer_kind": "committee-chair",
        "source": "usa_wa_legislature_journal",
        "resource_id": "legjournal:sj_25_001:abc",
    }


def committee(biennium, committee_id="209", name="Rules"):
    return {"biennium": biennium, "agency": "Senate", "committee_id": committee_id, "name": name}


def test_the_president_chairs_rules_ex_officio_where_a_listing_prints_it():
    presidents = build_president_spans(
        [officer(1991, "Joel M. Pritchard"), officer(2025, "Denny Heck")],
        current_biennium="2025-26",
    )
    chairs = build_ex_officio_chair_spans(
        [listing("1991-92", "1992-telephone-directory"), listing("2025-26", "2025-26-cad")],
        [journal("2025-26")],
        presidents=presidents,
        committees=[committee("1991-92"), committee("2025-26")],
    )
    [pritchard] = chairs[ROSTER]
    [heck] = chairs[WSL]
    assert (pritchard.member_id, pritchard.kind, pritchard.discriminator) == (
        "joelmpritchard:1959",
        "committee-chair",
        "209",
    )
    assert pritchard.membership_type == MEMBERSHIP_EX_OFFICIO
    assert (pritchard.valid_from, pritchard.valid_to) == (
        WA_TERMS.start("1991-92"),
        WA_TERMS.end("1991-92"),
    )
    assert (heck.member_id, heck.start_biennium, heck.valid_to) == ("31656", "2025-26", None)


def test_no_listing_no_chair_and_no_president_no_chair():
    """2025-26 has a President and no listing: no chair. 2023-24 has a listing and no
    President span (a session the table hasn't reached): no chair either, and counted."""
    presidents = build_president_spans([officer(2025, "Denny Heck")], current_biennium="2025-26")
    report = PresidentReport()
    chairs = build_ex_officio_chair_spans(
        [listing("2023-24", "2023-telephone-directory")],
        [],
        presidents=presidents,
        committees=[committee("2023-24"), committee("2025-26")],
        report=report,
    )
    assert chairs == {WSL: [], ROSTER: []}
    assert report.counters()["chair_no_president"] == 1


def test_a_staged_refusal_still_prints_the_chair():
    """``entry_unreadable`` (2003, 2004) is the staging's word on the entry's shape; the
    edition still prints the Lt. Governor as chair, which is all this reads."""
    presidents = build_president_spans([officer(2003, "Brad Owen")], current_biennium="2025-26")
    chairs = build_ex_officio_chair_spans(
        [listing("2003-04", "2003-telephone-directory", refusal="entry_unreadable")],
        [],
        presidents=presidents,
        committees=[committee("2003-04")],
    )
    assert [s.member_id for s in chairs[WSL]] == ["321"]


def test_the_presiding_wires_are_every_edition_and_journal_that_prints_the_chair():
    wires = presiding_wires(
        [
            listing("2025-26", "2025-26-cad"),
            {**listing("2025-26", "x"), "committee_name": "Ways & Means"},
        ],
        [journal("2025-26")],
        committees=[committee("2025-26"), committee("2025-26", "5", "Ways & Means")],
    )
    assert wires == {
        ("209", "2025-26"): {
            ("usa_wa_legislature_directory", "legdir:2025-26-cad"),
            ("usa_wa_legislature_journal", "legjournal:sj_25_001:abc"),
        }
    }


def test_a_curated_edge_whose_row_is_gone_fails_the_build():
    """CR 1: a curated holder the table no longer prints (a parse that lost a line) stops the
    build, rather than publishing the session with one President fewer."""
    with pytest.raises(ValueError, match="A.S. Ruth"):
        build_president_spans(
            [officer(1909, "M. E. Hay", annotation=HAY)], current_biennium="2025-26"
        )


def test_a_biennium_with_two_presidents_gives_each_the_chair_on_his_own_edges():
    """CR 2: the chair follows the office through a mid-biennium succession."""
    presidents = build_president_spans(
        [
            officer(1909, "M. E. Hay", annotation=HAY),
            officer(1909, "A.S. Ruth", title=None, order=2, annotation=RUTH),
        ],
        current_biennium="2025-26",
    )
    report = PresidentReport()
    chairs = build_ex_officio_chair_spans(
        [listing("1909-10", "1909-journal")],
        [],
        presidents=presidents,
        committees=[committee("1909-10")],
        report=report,
    )
    assert sorted((s.member_id, s.valid_from, s.valid_to) for s in chairs[ROSTER]) == [
        ("asruth:1901", date(1909, 3, 1), date(1910, 12, 31)),
        ("mehay:1909", date(1909, 1, 1), date(1909, 3, 31)),
    ]
    assert report.counters()["chairs"] == 2
    assert "chair_no_president" not in report.counters()


def test_a_row_with_no_wire_is_refused_not_skipped():
    """CR 9: as ``citations._wire`` (#313): a lost provenance column is a plumbing bug, and
    skipping the row would surface only later, as an uncited span."""
    with pytest.raises(ValueError, match="source/resource_id"):
        presiding_wires(
            [{**listing("2025-26", "2025-26-cad"), "resource_id": None}],
            [],
            committees=[committee("2025-26")],
        )
    with pytest.raises(ValueError, match="source/resource_id"):
        president_wires([{**officer(2025, "Denny Heck"), "source": None}])


def test_only_a_senate_presiding_chair_is_the_president_s(monkeypatch):
    """CR 11: were the House's presiding chair ever curated (the Speaker's), its rows would
    not hand the President of the Senate a House committee."""
    monkeypatch.setattr(
        printed_names,
        "PRESIDING_OFFICER_CHAIRS",
        printed_names.PRESIDING_OFFICER_CHAIRS | {("House", "rules")},
    )
    house = {**listing("2025-26", "2025-26-cad"), "chamber": "House"}
    wires = presiding_wires(
        [house],
        [],
        committees=[{**committee("2025-26", "300"), "agency": "House"}],
    )
    assert wires == {}


# ---- a day-one Journal's presiding President (#695) -------------------------------------

JOURNAL_SOURCE = "usa_wa_legislature_journal"


def presided(biennium="2027-28", name="Denny Heck", title="Lieutenant Governor", day=None):
    day = day or WA_TERMS.start(biennium)
    yy = biennium[2:4]
    return {
        "journal": f"sj_{yy}_001",
        "chamber": "Senate",
        "biennium": biennium,
        "presided_on": day,
        "printed_name": name,
        "title": title,
        "signed_name": name.upper(),
        "refusal": None,
        "source": JOURNAL_SOURCE,
        "resource_id": f"legjournal:sj_{yy}_001:abc",
    }


def test_a_biennium_the_table_does_not_print_opens_on_its_day_one_journal():
    """#695 H1: 2027-28 before the edition that prints 2027 — the Journal's day, dated."""
    report = PresidentReport()
    families = build_president_spans(
        [officer(2025, "Denny Heck")],
        presiding=[presided("2027-28")],
        current_biennium="2027-28",
        report=report,
    )
    by = spans_of(families)
    span = by[(WSL, "31656", "2027-28")]
    assert (span.kind, span.discriminator, span.membership_type) == (
        "president",
        "usa_wa_senate",
        MEMBERSHIP_EX_OFFICIO,
    )
    assert (span.valid_from, span.start_basis) == (date(2027, 1, 11), BASIS_DATED)
    assert (span.valid_to, span.end_basis, span.is_active) == (None, BASIS_OPEN, True)
    # the table's 2025-26 closes at its term's end, as it did before
    closed = by[(WSL, "31656", "2025-26")]
    assert (closed.valid_to, closed.end_basis) == (WA_TERMS.end("2025-26"), BASIS_OBSERVED)
    assert report.counters()["journal_built"] == 1


def test_a_journal_span_closes_at_its_term_s_end_once_the_biennium_is_past():
    families = build_president_spans(
        [], presiding=[presided("2027-28")], current_biennium="2029-30"
    )
    [span] = families[WSL]
    assert (span.valid_to, span.end_basis) == (WA_TERMS.end("2027-28"), BASIS_OBSERVED)


def test_a_biennium_the_table_prints_is_the_table_s_alone():
    """H1: the edition that prints the session takes over; the Journal gives way, counted."""
    report = PresidentReport()
    families = build_president_spans(
        [officer(2025, "Denny Heck"), officer(2027, "Denny Heck")],
        presiding=[presided("2025-26"), presided("2027-28")],
        current_biennium="2027-28",
        report=report,
    )
    spans = sorted(families[WSL], key=lambda s: s.start_biennium)
    assert [(s.start_biennium, s.start_basis) for s in spans] == [
        ("2025-26", BASIS_OBSERVED),
        ("2027-28", BASIS_OBSERVED),
    ]
    assert report.counters()["journal_gave_way"] == 2
    assert "journal_built" not in report.counters()


def test_a_journal_president_the_table_s_session_does_not_print_fails_the_build():
    """Never a silent pick between two sources that disagree."""
    with pytest.raises(ValueError, match="Cyrus Habib"):
        build_president_spans(
            [officer(2025, "Denny Heck")],
            presiding=[presided("2025-26", name="Cyrus Habib")],
            current_biennium="2025-26",
        )


def test_a_refused_reading_builds_nothing():
    refused = {**presided("2027-28"), "refusal": "no_opening", "printed_name": None}
    families = build_president_spans([], presiding=[refused], current_biennium="2027-28")
    assert families == {WSL: [], ROSTER: []}


def test_a_journal_after_the_current_biennium_builds_nothing():
    report = PresidentReport()
    families = build_president_spans(
        [], presiding=[presided("2029-30")], current_biennium="2027-28", report=report
    )
    assert families == {WSL: [], ROSTER: []}
    assert report.counters()["future"] == 1


def test_a_journal_holder_is_curated_exact_or_the_build_fails():
    with pytest.raises(ValueError, match="PRESIDENT_HOLDERS"):
        build_president_spans(
            [], presiding=[presided("2027-28", name="Jane Roe")], current_biennium="2027-28"
        )


def test_a_journal_title_no_membership_is_curated_for_fails_the_build():
    with pytest.raises(ValueError, match="Governor-Elect"):
        build_president_spans(
            [], presiding=[presided("2027-28", title="Governor-Elect")], current_biennium="2027-28"
        )


def test_two_journal_presidents_in_one_biennium_fail_the_build():
    with pytest.raises(ValueError, match="2027-28"):
        build_president_spans(
            [],
            presiding=[presided("2027-28"), {**presided("2027-28"), "printed_name": "Cyrus Habib"}],
            current_biennium="2027-28",
        )


def test_the_journal_s_president_chairs_rules_on_its_own_edges():
    """#479's chair build reads the Journal span as any other: 2027-28's Rules chair."""
    presidents = build_president_spans(
        [], presiding=[presided("2027-28")], current_biennium="2027-28"
    )
    chairs = build_ex_officio_chair_spans(
        [],
        [journal("2027-28")],
        presidents=presidents,
        committees=[committee("2027-28")],
    )
    [chair] = chairs[WSL]
    assert (chair.kind, chair.discriminator, chair.membership_type) == (
        "committee-chair",
        "209",
        MEMBERSHIP_EX_OFFICIO,
    )
    assert (chair.valid_from, chair.start_basis, chair.valid_to) == (
        date(2027, 1, 11),
        BASIS_DATED,
        None,
    )


def test_a_journal_span_cites_its_journal_and_gives_the_table_s_way():
    wires = president_wires(
        [officer(2025, "Denny Heck")],
        presiding=[presided("2025-26"), presided("2027-28")],
    )
    assert wires[(WSL, "31656", "2027-28")] == {(JOURNAL_SOURCE, "legjournal:sj_27_001:abc")}
    # the table's biennium cites the table alone (H1)
    assert wires[(WSL, "31656", "2025-26")] == {(ROSTER, "legroster:2025-06-05")}


def test_the_guard_compares_holders_not_printed_forms(monkeypatch):
    """CR 1: one person printed two ways by the two sources is no disagreement."""
    monkeypatch.setitem(PRESIDENT_HOLDERS, "Dennis Heck", PRESIDENT_HOLDERS["Denny Heck"])
    report = PresidentReport()
    build_president_spans(
        [officer(2025, "Denny Heck")],
        presiding=[presided("2025-26", name="Dennis Heck")],
        current_biennium="2025-26",
        report=report,
    )
    assert report.counters()["journal_gave_way"] == 1
