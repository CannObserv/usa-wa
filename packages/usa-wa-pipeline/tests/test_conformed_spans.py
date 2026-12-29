"""Conformed tenure spans as a stateless transform (#309 part 2).

The span engine and every guard it carries are imported UNCHANGED from the
domain and the adapter (each encodes a prod incident — #267/#272/#119/#145,
the #105 roster hygiene, the #144 artifact denylist). What is new here is only
the plumbing: staging rows → the projectors' wire shape, and the same
orchestration ORDER the Postgres-tier builders use. These tests pin that
plumbing and the order, not the engine's own behavior.
"""

from collections import Counter
from dataclasses import replace
from datetime import date

import pytest

from clearinghouse_domain_legislative.operator_overlay import SuccessionEvent
from clearinghouse_domain_legislative.seat_clipping import CapacityPeriod
from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE,
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_CHAIR_ELECT,
    KIND_HOUSE,
    KIND_PARTY,
    KIND_PRESIDENT,
    KIND_SENATE,
)
from clearinghouse_domain_legislative.tenure_spans import Observation, TenureSpan
from usa_wa_common.legislative_calendar import WA_TERMS, term_biennium_on
from usa_wa_pipeline.conformed import spans as spans_module
from usa_wa_pipeline.conformed.adopted import REFUSAL_PRESIDING_OFFICER
from usa_wa_pipeline.conformed.officers import REFUSAL_MEMBER_NOT_LISTED, OfficerReport
from usa_wa_pipeline.conformed.span_key import span_key
from usa_wa_pipeline.conformed.spans import (
    ROSTER_SOURCE,
    SOURCE,
    OracleViolation,
    RosterResolution,
    SpanInputs,
    as_of_date,
    assignment_rows,
    build_all_spans,
    build_families,
    build_roster_spans,
    current_biennium,
    entity_index,
    roster_records,
    roster_resolution,
    without_future_bienniums,
)
from usa_wa_pipeline.conformed.wire import committee_rosters, sponsor_wire_rows

BIENNIUM = "2023-24"
CURRENT = "2025-26"
#: Every operator event due (usa-wa#617); the #617 cases below pass their own day.
ALL_DUE = date.max

#: Every test below builds a corpus with no roster tier and no ballot
#: archive, so each states both families explicitly (CR 57): an EMPTY input is
#: the one thing the builder refuses to guess at, because guessing publishes
#: silently-wrong spans. `usa_wa_pipeline.conformed.house` has its own tests.
NO_DEEPENING: list = []
NO_HOUSE: list = []


def _sponsor(member_id: str, biennium: str, **over) -> dict:
    row = {
        "biennium": biennium,
        "member_id": member_id,
        "agency": "Senate",
        "name": "Dana Whitfield",
        "long_name": "Senator Whitfield",
        "first_name": "Dana",
        "last_name": "Whitfield",
        "party": "D",
        "district": "14",
    }
    row.update(over)
    return row


def _committee_member(member_id: str, biennium: str, committee_id: str = "500", **over) -> dict:
    row = {
        "biennium": biennium,
        "committee_id": committee_id,
        "committee_agency": "Senate",
        "committee_name": "Ways & Means",
        "member_id": member_id,
        "name": "Dana Whitfield",
        "long_name": "Senator Whitfield",
        "first_name": "Dana",
        "last_name": "Whitfield",
        "agency": "Senate",
        "party": "D",
        "district": "14",
    }
    row.update(over)
    return row


def test_sponsor_wire_rows_restores_the_projector_shape() -> None:
    """The projectors consume WSL wire dicts; staging carries the same facts
    under normalized names. The adapter must be exact — a dropped field is a
    silently missing observation."""
    wires = sponsor_wire_rows([_sponsor("100", BIENNIUM)])
    assert list(wires) == [BIENNIUM]
    [wire] = wires[BIENNIUM]
    assert wire["Id"] == "100"
    assert wire["FirstName"] == "Dana"
    assert wire["LastName"] == "Whitfield"
    assert wire["Party"] == "D"
    assert wire["Agency"] == "Senate"
    assert wire["District"] == "14"


def test_committee_rosters_key_on_biennium_and_committee() -> None:
    rosters = committee_rosters(
        [
            _committee_member("100", BIENNIUM, committee_id="500"),
            _committee_member("101", BIENNIUM, committee_id="500"),
            _committee_member("100", BIENNIUM, committee_id="600"),
        ]
    )
    assert set(rosters) == {(BIENNIUM, "500"), (BIENNIUM, "600")}
    assert [w["Id"] for w in rosters[(BIENNIUM, "500")]] == ["100", "101"]


def test_name_blanked_stub_yields_no_observation() -> None:
    """`is_person` screens the name-blanked stubs GetSponsors returns for a
    superseded tenure — reachable only because staging now carries the names."""
    inputs = SpanInputs(
        sponsors=[_sponsor("100", CURRENT, first_name="", last_name="")],
        committee_members=[],
        events=[],
    )
    assert (
        build_all_spans(
            inputs,
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            extra_observations=NO_DEEPENING,
            house_spans=NO_HOUSE,
        )
        == []
    )


def test_party_and_senate_spans_merge_contiguous_bienniums() -> None:
    inputs = SpanInputs(
        sponsors=[_sponsor("100", "2021-22"), _sponsor("100", "2023-24"), _sponsor("100", CURRENT)],
        committee_members=[],
        events=[],
    )
    spans = build_all_spans(
        inputs,
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        extra_observations=NO_DEEPENING,
        house_spans=NO_HOUSE,
    )
    by_kind = {s.kind: s for s in spans}
    assert set(by_kind) == {KIND_PARTY, KIND_SENATE}
    party = by_kind[KIND_PARTY]
    assert party.start_biennium == "2021-22"
    assert party.valid_from == date(2021, 1, 11)  # #598: the term's first day
    assert party.valid_to is None and party.is_active  # reaches the current biennium
    assert by_kind[KIND_SENATE].discriminator == "14"


def test_committee_spans_key_on_committee_id() -> None:
    inputs = SpanInputs(
        sponsors=[],
        committee_members=[
            _committee_member("100", "2021-22"),
            _committee_member("100", "2023-24"),
        ],
        events=[],
    )
    [span] = build_all_spans(
        inputs,
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        extra_observations=NO_DEEPENING,
        house_spans=NO_HOUSE,
    )
    assert span.kind == KIND_COMMITTEE
    assert span.discriminator == "500"
    assert span.start_biennium == "2021-22"
    assert span.valid_to == date(2025, 1, 12)  # closed at its term's last day (#598)
    assert not span.is_active


def test_independent_party_emits_no_party_span() -> None:
    """canonicalize_party folds independent/blank to None — the major-party-only
    rule the projector enforces."""
    inputs = SpanInputs(
        sponsors=[_sponsor("100", CURRENT, party="I", agency="House")],
        committee_members=[],
        events=[],
    )
    assert (
        build_all_spans(
            inputs,
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            extra_observations=NO_DEEPENING,
            house_spans=NO_HOUSE,
        )
        == []
    )


def test_house_row_emits_no_senate_seat_span() -> None:
    """House chamber tenure needs the PDC ballot Position (#79) — the sponsor
    projection deliberately emits a seat observation for Senate rows only."""
    inputs = SpanInputs(
        sponsors=[_sponsor("100", CURRENT, agency="House")],
        committee_members=[],
        events=[],
    )
    kinds = {
        s.kind
        for s in build_all_spans(
            inputs,
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            extra_observations=NO_DEEPENING,
            house_spans=NO_HOUSE,
        )
    }
    assert kinds == {KIND_PARTY}


def test_assignment_rows_join_the_crosswalk_and_count_drops() -> None:
    """Unregistered members drop cleanly (inner join) and are counted — the
    acceptance criterion in #309."""
    inputs = SpanInputs(
        sponsors=[_sponsor("100", CURRENT), _sponsor("999", CURRENT)],
        committee_members=[],
        events=[],
    )
    spans = build_all_spans(
        inputs,
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        extra_observations=NO_DEEPENING,
        house_spans=NO_HOUSE,
    )
    rows, counters = assignment_rows({SOURCE: spans}, {f"{SOURCE}:100": "01ENTITY"})
    assert {r["member_id"] for r in rows} == {"100"}
    assert all(r["entity_id"] == "01ENTITY" for r in rows)
    assert counters["unregistered_spans"] == 2  # 999's party + senate spans
    [party] = [r for r in rows if r["span_kind"] == KIND_PARTY]
    assert party["span_start_biennium"] == CURRENT
    assert party["span_discriminator"] == "democratic"
    assert party["is_active"] is True
    assert party["valid_to"] is None
    assert party["source"] == "usa_wa_legislature"


def test_entity_index_follows_merge_tombstones() -> None:
    """An assignment must follow a merge, not vanish with it: a key on a
    tombstoned entity resolves to the survivor (chains included)."""
    crosswalk = [
        {"natural_key": "usa_wa_legislature:1", "entity_id": "A", "merged_into": "B"},
        {"natural_key": "usa_wa_legislature:2", "entity_id": "B", "merged_into": "C"},
        {"natural_key": "usa_wa_legislature:3", "entity_id": "C", "merged_into": None},
    ]
    index = entity_index(crosswalk)
    assert index["usa_wa_legislature:1"] == "C"
    assert index["usa_wa_legislature:2"] == "C"
    assert index["usa_wa_legislature:3"] == "C"


def test_deepening_derived_from_an_empty_roster_is_refused() -> None:
    """CR 57: an empty roster tier silently re-asserts SHALLOW 1991-start spans.

    The #228 deepening is a standing input, not an optional enrichment: without
    it a member crossing the archive floor emits a 1991-start span abutting a
    roster-sourced twin (the #97 collapse). The publish shrink gate cannot see
    it — the key set changes while the row count barely moves — and the parity
    probe runs after publish. So the builder refuses rather than guessing.
    """
    inputs = SpanInputs(
        sponsors=[_sponsor("100", CURRENT)], committee_members=[], events=[], roster=[]
    )
    with pytest.raises(ValueError, match="roster"):
        build_all_spans(inputs, current_biennium=CURRENT, as_of=ALL_DUE)


def test_an_empty_roster_is_refused_at_the_resolve_the_models_call() -> None:
    """CR 76: the CR-57 refusal lived on a door production never opens.

    `build_all_spans` raises only when `extra_observations is None`, but BOTH
    callers then — the `assignments` model and `parity_spans` — passed
    `roster_resolution(...).joined` so the ~8,600-record resolve runs once for
    two families. `roster_resolution` returned an empty resolution for an empty
    roster without complaint, so the exact combination CR 57 refuses reached a
    silent shallow publish through the only path that runs in production.

    The refusal therefore belongs on the resolve, which is the single door.
    """
    with pytest.raises(ValueError, match="roster"):
        roster_resolution([], [_sponsor("100", CURRENT)])


def test_the_models_call_shape_refuses_an_empty_roster() -> None:
    """The same defect stated end-to-end, in the shape the binder actually uses
    — resolve, then hand both halves to the builders. Pinning the call shape and
    not just the callee keeps a future refactor from re-opening the door by
    moving the resolve rather than by removing the guard."""
    sponsors = [_sponsor("100", CURRENT)]
    with pytest.raises(ValueError, match="roster"):
        resolution = roster_resolution([], sponsors)
        build_all_spans(
            SpanInputs(sponsors=sponsors, committee_members=[], roster=[], sos_results=[]),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            extra_observations=resolution.joined,
            house_spans=NO_HOUSE,
        )


def test_an_empty_corpus_resolves_to_nothing_without_complaint() -> None:
    """The complement of CR 76: with no sponsors there is nothing to deepen, so
    the hermetic build (`USA_WA_PIPELINE_HERMETIC=1`, empty raw root) must still
    resolve to an empty partition rather than raise."""
    assert roster_resolution([], []) == RosterResolution(joined=[], minted=[], records=[])


def test_an_empty_corpus_needs_no_roster() -> None:
    """The refusal is about a roster that went missing under a live corpus, not
    about the hermetic build (empty raw root ⇒ no sponsors ⇒ nothing to deepen)."""
    assert (
        build_all_spans(
            SpanInputs(sponsors=[], committee_members=[]), current_biennium=CURRENT, as_of=ALL_DUE
        )
        == []
    )


def test_explicit_extras_are_always_honored() -> None:
    """`extra_observations` is the deliberate seam: passing it — even empty —
    states the deepening rather than deriving it."""
    inputs = SpanInputs(sponsors=[_sponsor("100", CURRENT)], committee_members=[], roster=[])
    spans = build_all_spans(
        inputs,
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        extra_observations=NO_DEEPENING,
        house_spans=NO_HOUSE,
    )
    assert {s.kind for s in spans} == {KIND_PARTY, KIND_SENATE}


def test_malformed_roster_rows_are_counted_not_silently_dropped(caplog) -> None:
    """CR 63: report-don't-drop. A staging regression that mangles roster rows
    must leave a trace, not vanish into a bare `continue`."""
    good = {
        "district": "5",
        "chamber": "house",
        "year": "1975",
        "order": "1",
        "name": "Jordan Smith",
        "party_token": "R",
        "annotation": None,
    }
    records = roster_records([good, {**good, "year": "not-a-year"}, {"district": "5"}])
    assert len(records) == 1
    assert "roster_records_malformed" in caplog.text


def test_a_roster_that_parses_to_nothing_is_refused(caplog) -> None:
    """CR 67: the round-4 refusal read the RAW rows, but `deepening_observations`
    returns [] on its own when no row survives parsing — so a roster tier that
    is present but entirely malformed reached the same silent shallow publish
    the guard exists to prevent. A staging rename is the plausible trigger,
    which is the scenario the guard was written for.
    """
    mangled = [
        {
            "district": "5",
            "chamber": "house",
            "year": "1975",
            "seat_order": 1,  # `order` renamed upstream
            "name": "Jordan Smith",
            "party_token": "R",
            "annotation": None,
        }
    ]
    inputs = SpanInputs(sponsors=[_sponsor("100", CURRENT)], committee_members=[], roster=mangled)
    with pytest.raises(ValueError, match="parsed"):
        build_all_spans(inputs, current_biennium=CURRENT, as_of=ALL_DUE)


def test_a_roster_that_parses_is_not_refused() -> None:
    """The complement: a roster that yields records builds, deepening derived."""
    good = {
        "district": "5",
        "chamber": "house",
        "year": "1975",
        "order": "1",
        "name": "Jordan Smith",
        "party_token": "R",
        "annotation": None,
    }
    inputs = SpanInputs(sponsors=[_sponsor("100", CURRENT)], committee_members=[], roster=[good])
    spans = build_all_spans(inputs, current_biennium=CURRENT, as_of=ALL_DUE, house_spans=NO_HOUSE)
    assert {s.kind for s in spans} == {
        KIND_PARTY,
        KIND_SENATE,
    }


def _roster(name: str, year: int, district: int = 5, chamber: str = "house", **over) -> dict:
    row = {
        "district": str(district),
        "chamber": chamber,
        "year": str(year),
        "order": "1",
        "name": name,
        "party_token": "R",
        "annotation": None,
    }
    row.update(over)
    return row


def test_roster_resolution_partitions_joined_from_minted() -> None:
    """One resolve, two families (#309 part 2 increment 2). The pre-1991 corpus
    splits by disposition: WSL-JOINED identities feed the #228 deepening of the
    WSL family, MINTED ones are the roster family's own spans. Resolving twice
    would be both wasteful and a chance for the halves to disagree.
    """
    resolution = roster_resolution(
        [_roster("Wilbur Cranston", 1925), _roster("Wilbur Cranston", 1927)],
        [_sponsor("100", CURRENT)],
    )
    assert resolution.minted, "a pre-1991 stranger to the sponsor corpus mints"
    assert not resolution.joined
    assert {o.member_id for o in resolution.minted} == {"wilburcranston:1925"}


def test_roster_spans_key_on_the_minted_identity() -> None:
    """The roster family's member_id is `<fold>:<first-session-year>` — which is
    why an assignment source_id carries FIVE colon segments there (CR 58)."""
    resolution = roster_resolution(
        [_roster("Wilbur Cranston", 1925), _roster("Wilbur Cranston", 1927)], []
    )
    spans = build_roster_spans(resolution, events=[], current_biennium=CURRENT, as_of=ALL_DUE)
    assert spans
    for span in spans:
        assert span.member_id == "wilburcranston:1925"
        assert span.kind in {KIND_PARTY, KIND_SENATE}
        assert not span.is_active, "every pre-1991 span is closed"
        assert len(span.source_id.split(":")) == 5


def test_build_families_runs_one_resolve_for_both_families() -> None:
    """The sequence the `assignments` model and `registry_coverage` share (#412 PR B;
    `parity_spans` too, until PR E): one roster resolve, its joined half deepening the WSL
    family and its minted half the roster family, keyed by source."""
    roster = [_roster("Wilbur Cranston", 1925), _roster("Wilbur Cranston", 1927)]
    families = build_families(
        SpanInputs(sponsors=[], committee_members=[], roster=roster),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    resolution = roster_resolution(roster, [])
    assert families == {
        SOURCE: build_all_spans(
            SpanInputs(sponsors=[], committee_members=[], roster=roster),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            extra_observations=resolution.joined,
        ),
        ROSTER_SOURCE: build_roster_spans(
            resolution, events=[], current_biennium=CURRENT, as_of=ALL_DUE
        ),
    }
    assert families[ROSTER_SOURCE], "the minted half must reach the roster family"


#: Inert-event lines the WSL-family overlays log for a member they hold nothing for.
_MISS_LINES = {"operator_seated_no_span_out_of_biennium", "operator_departed_no_open_span"}


def test_a_roster_family_event_logs_nothing_from_the_wsl_family(caplog) -> None:
    """usa-wa#460: a minted roster member's events are the roster family's, which
    applies them. The WSL overlays (committee, House, sponsor) can never match one,
    and logging each miss buried the real inert seatings #282 is measured on — 54
    of 90 were roster members whose span the roster builder had dated."""
    roster = [
        _roster("Wilbur Cranston", 1925, district=30, chamber="senate"),
        _roster("Wilbur Cranston", 1927, district=30, chamber="senate"),
    ]
    events = [
        SuccessionEvent("wilburcranston:1925", "seated", date(1925, 3, 2), KIND_SENATE, "30"),
        SuccessionEvent("wilburcranston:1925", "departed", date(1928, 6, 1)),
    ]
    with caplog.at_level("INFO"):
        families = build_families(
            SpanInputs(sponsors=[], committee_members=[], roster=roster, events=events),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
        )
    assert not _MISS_LINES & set(caplog.messages)
    seat = next(s for s in families[ROSTER_SOURCE] if s.kind == KIND_SENATE)
    assert (seat.valid_from, seat.valid_to) == (date(1925, 3, 2), date(1928, 6, 1))


def test_a_roster_seating_on_an_unlisted_seat_stays_a_logged_drop(caplog) -> None:
    """usa-wa#586 mints a closed tenure for a historical seating the WSL wire never
    positioned. The roster family must not: its edition lists every seat it holds, so a
    minted one would cite an edition that never named the member there, and the
    unattested-span check would abort the build. The seating stays the logged drop it was."""
    roster = [
        _roster("Wilbur Cranston", 1925, district=30, chamber="senate"),
        _roster("Wilbur Cranston", 1927, district=30, chamber="senate"),
    ]
    events = [
        SuccessionEvent("wilburcranston:1925", "seated", date(1926, 3, 2), KIND_SENATE, "31"),
    ]
    with caplog.at_level("INFO"):
        families = build_families(
            SpanInputs(sponsors=[], committee_members=[], roster=roster, events=events),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
        )
    assert {s.discriminator for s in families[ROSTER_SOURCE] if s.kind == KIND_SENATE} == {"30"}
    [drop] = [r for r in caplog.records if r.message == "operator_seated_no_span_out_of_biennium"]
    assert drop.reason == "minting_disabled"


def _senate(families, member: str) -> list[TenureSpan]:
    return sorted(
        (s for s in families[ROSTER_SOURCE] if s.member_id == member and s.kind == KIND_SENATE),
        key=lambda s: s.valid_from,
    )


def test_a_resignation_no_longer_erases_the_members_return() -> None:
    """usa-wa#517, Keiron Reardon, LD-39: "Resigned Feb. 19, 1944", Mulligan appointed
    and never served, Reardon listed again for 1945. Merged, the departure closed the
    one row covering both terms, and 1945-48 published no holder at all. Split, the
    departure closes the first tenure and the return stands; the #267 split then finds
    it, so his party span reaches 1948 again."""
    roster = [
        _roster(
            "Keiron Reardon",
            1943,
            district=39,
            chamber="senate",
            annotation="Resigned Feb. 19, 1944",
        ),
        _roster(
            "William Mulligan",
            1943,
            district=39,
            chamber="senate",
            order="2",
            annotation="Appointed Feb. 28, 1944 to serve Ex. Session. Did not serve",
        ),
        _roster("Keiron Reardon", 1945, district=39, chamber="senate"),
        _roster("Next Holder", 1949, district=39, chamber="senate"),
    ]
    events = [SuccessionEvent("keironreardon:1943", "departed", date(1944, 2, 19))]
    families = build_families(
        SpanInputs(sponsors=[], committee_members=[], roster=roster, events=events),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    head, tail = _senate(families, "keironreardon:1943")
    assert (head.start_biennium, head.valid_to) == ("1943-44", date(1944, 2, 19))
    assert (tail.start_biennium, tail.valid_from, tail.valid_to) == (
        "1945-46",
        date(1945, 1, 1),
        date(1948, 12, 31),
    )
    (party,) = [
        s
        for s in families[ROSTER_SOURCE]
        if s.member_id == "keironreardon:1943" and s.kind == KIND_PARTY
    ]
    assert (party.valid_from, party.valid_to) == (date(1943, 1, 1), date(1948, 12, 31))


def _reardon_and_mulligan() -> list[dict]:
    return [
        _roster(
            "Keiron W. Reardon",
            1943,
            district=39,
            chamber="senate",
            annotation="Resigned Feb. 19, 1944",
        ),
        _roster(
            "William P. Mulligan",
            1943,
            district=39,
            chamber="senate",
            order="2",
            party_token="D",
            annotation=(
                "Appointed Feb. 28, 1944 to serve Ex. Session. Did not serve, seat left vacant"
            ),
        ),
        _roster("Keiron W. Reardon", 1945, district=39, chamber="senate"),
        _roster("Next Holder", 1949, district=39, chamber="senate"),
    ]


#: #598 spec § 1.5: the operator attestation that replaced #546's curated entry.
MULLIGAN_NEVER_SEATED = SuccessionEvent("williampmulligan:1943", "never_seated", date(1943, 1, 1))


def test_a_holder_who_never_sat_publishes_no_span() -> None:
    """usa-wa#546: Mulligan never sat, attested ``never_seated`` (#598 § 1.5), so
    neither his seat nor his party span is built."""
    families = build_families(
        SpanInputs(
            sponsors=[],
            committee_members=[],
            roster=_reardon_and_mulligan(),
            events=[MULLIGAN_NEVER_SEATED],
        ),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    assert not [s for s in families[ROSTER_SOURCE] if s.member_id == "williampmulligan:1943"]


def test_a_never_seated_row_still_splits_the_return() -> None:
    """usa-wa#546's hazard: the spans go, never the row. Mulligan's row is the only
    interlude between Reardon's terms, so dropping it before projection would re-merge
    them and his departure would erase 1945-48 again (#517)."""
    events = [
        SuccessionEvent("keironwreardon:1943", "departed", date(1944, 2, 19)),
        MULLIGAN_NEVER_SEATED,
    ]
    families = build_families(
        SpanInputs(
            sponsors=[], committee_members=[], roster=_reardon_and_mulligan(), events=events
        ),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    head, tail = _senate(families, "keironwreardon:1943")
    assert (head.start_biennium, head.valid_to) == ("1943-44", date(1944, 2, 19))
    assert (tail.start_biennium, tail.valid_from, tail.valid_to) == (
        "1945-46",
        date(1945, 1, 1),
        date(1948, 12, 31),
    )


def test_a_never_seated_attestation_matching_no_span_is_reported() -> None:
    """The ``assignments`` model refuses a stale attestation; ``build_families`` hands it
    the list, as it hands ``registry_coverage`` the window counts. Stale means NO family
    applied it, so a WSL family missing a roster key is no miss."""
    couplin = SuccessionEvent("cacouplin:1921", "never_seated", date(1921, 1, 1))
    stale: list = []
    build_families(
        SpanInputs(
            sponsors=[],
            committee_members=[],
            roster=_reardon_and_mulligan(),
            events=[MULLIGAN_NEVER_SEATED, couplin],
        ),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        never_seated_stale=stale,
    )
    assert stale == [couplin]


def test_a_return_takes_its_own_election_window_and_clears_the_seat() -> None:
    """usa-wa#517, Kathryn Malstrom, LD-27: one row 1933-44 wrapped Harry Brown's 1937
    tenure. Split, the return is keyed 1937-38 and "Elected Nov. 8, 1938" — unmatched
    while no span was keyed there — dates it (#501 D6a): Brown's death and her
    election never meet, and the seat needs no clip."""
    roster = [
        _roster("Kathryn Malstrom", 1933, district=27, chamber="senate", party_token="D"),
        _roster(
            "Harry Brown",
            1937,
            district=27,
            chamber="senate",
            party_token="D",
            annotation="Deceased November 7, 1937",
        ),
        _roster(
            "Kathryn Malstrom",
            1937,
            district=27,
            chamber="senate",
            order="2",
            party_token="D",
            annotation="Elected Nov. 8, 1938 to serve unexpired term",
        ),
        _roster("Kathryn Malstrom", 1941, district=27, chamber="senate", party_token="D"),
        _roster("Next Holder", 1945, district=27, chamber="senate"),
    ]
    events = [SuccessionEvent("harrybrown:1937", "departed", date(1937, 11, 7))]
    families = build_families(
        SpanInputs(sponsors=[], committee_members=[], roster=roster, events=events),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    head, tail = _senate(families, "kathrynmalstrom:1933")
    assert (head.start_biennium, head.valid_to) == ("1933-34", date(1936, 12, 31))
    assert (tail.start_biennium, tail.valid_from, tail.start_basis) == (
        "1937-38",
        date(1938, 11, 8),
        "dated",
    )
    assert tail.valid_from_latest == date(1938, 12, 31)
    entities = {f"{ROSTER_SOURCE}:{s.member_id}": s.member_id for s in families[ROSTER_SOURCE]}
    _rows, counters = assignment_rows(families, entities)
    assert counters["seat_overlaps_unclipped"] == 0


def test_an_event_no_family_owns_still_logs_its_miss(caplog) -> None:
    """The scoping drops only a member another family holds: a typo'd id belongs to
    no family, so its miss is still the WSL family's to report."""
    with caplog.at_level("INFO"):
        build_families(
            SpanInputs(
                sponsors=[],
                committee_members=[],
                roster=[_roster("Wilbur Cranston", 1925)],
                events=[SuccessionEvent("99999", "departed", date(2020, 6, 1))],
            ),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
        )
    assert "operator_departed_no_open_span" in caplog.messages


def test_the_house_overlay_receives_only_wsl_family_events(monkeypatch) -> None:
    """usa-wa#460 names three overlays; the House one runs inside `build_house_spans`,
    which an empty sponsor corpus returns from before reading its events. Record what
    it is handed instead, so the scoping cannot slip below that call unnoticed."""
    handed: list = []

    def _house(**kwargs):
        handed.extend(kwargs["events"])
        return []

    monkeypatch.setattr("usa_wa_pipeline.conformed.spans.build_house_spans", _house)
    roster_event = SuccessionEvent("wilburcranston:1925", "departed", date(1928, 6, 1))
    wsl_event = SuccessionEvent("100", "departed", date(2024, 6, 1))
    build_all_spans(
        SpanInputs(sponsors=[], committee_members=[], events=[roster_event, wsl_event]),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        extra_observations=NO_DEEPENING,
        roster_members={"wilburcranston:1925"},
    )
    assert handed == [wsl_event]


def _departure_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("operator_departed") and r.levelname == "INFO"
    ]


def test_a_senators_departure_logs_no_miss_from_the_overlays_holding_nothing(caplog) -> None:
    """usa-wa#466: the sponsor overlay closes a senator's seat and party; the
    committee overlay holds nothing for them at the date. A miss is the family's
    to report, not each overlay's — 88 of 110 departures were this noise."""
    events = [SuccessionEvent("100", "departed", date(2025, 4, 19))]
    with caplog.at_level("INFO"):
        spans = build_all_spans(
            SpanInputs(
                sponsors=[_sponsor("100", BIENNIUM), _sponsor("100", CURRENT)],
                committee_members=[],
                events=events,
            ),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            extra_observations=NO_DEEPENING,
            house_spans=NO_HOUSE,
        )
    assert {s.valid_to for s in spans} == {date(2025, 4, 19)}
    assert _departure_lines(caplog) == []


def test_a_term_end_departure_logs_already_closed_once(caplog) -> None:
    """usa-wa#466: dated just after the term end the wire already closed the tenure at,
    the event is redundant — one `already_closed` for the family, not a miss per overlay.
    Since #598 that end is the statutory one: 2023-24 ends 2025-01-12."""
    events = [SuccessionEvent("100", "departed", date(2025, 1, 20))]
    with caplog.at_level("INFO"):
        build_all_spans(
            SpanInputs(sponsors=[_sponsor("100", BIENNIUM)], committee_members=[], events=events),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            extra_observations=NO_DEEPENING,
            house_spans=NO_HOUSE,
        )
    assert _departure_lines(caplog) == ["operator_departed_already_closed"]


def test_a_departure_before_the_statutory_term_end_closes_the_tenure(caplog) -> None:
    """#598 (spec § 1.3): 2025-01-04 was 'just after' a Dec 31 end; it is INSIDE the
    2023-24 term, which runs to 2025-01-12. So it closes the tenure, dated, and is applied,
    not logged as already closed."""
    events = [SuccessionEvent("100", "departed", date(2025, 1, 4))]
    with caplog.at_level("INFO"):
        spans = build_all_spans(
            SpanInputs(sponsors=[_sponsor("100", BIENNIUM)], committee_members=[], events=events),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            extra_observations=NO_DEEPENING,
            house_spans=NO_HOUSE,
        )
    assert {(s.valid_to, s.end_basis) for s in spans} == {(date(2025, 1, 4), "dated")}
    assert _departure_lines(caplog) == []


def test_the_house_overlay_reports_its_departures_to_the_family(monkeypatch, caplog) -> None:
    """The House overlay runs inside `build_house_spans`; a departure only it closes
    (a representative with no committee span at the date) must reach the family's
    tally, or the family logs a miss for an event that was applied."""
    rep_event = SuccessionEvent("200", "departed", date(2025, 4, 19))

    def _house(**kwargs):
        kwargs["applied_departures"].add(rep_event)
        return []

    monkeypatch.setattr("usa_wa_pipeline.conformed.spans.build_house_spans", _house)
    with caplog.at_level("INFO"):
        build_all_spans(
            SpanInputs(sponsors=[], committee_members=[], events=[rep_event]),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            extra_observations=NO_DEEPENING,
        )
    assert _departure_lines(caplog) == []


def test_senate_roster_rows_emit_a_seat_span() -> None:
    resolution = roster_resolution(
        [_roster("Wilbur Cranston", 1925, district=30, chamber="senate")], []
    )
    spans = build_roster_spans(resolution, events=[], current_biennium=CURRENT, as_of=ALL_DUE)
    by_kind = {s.kind: s for s in spans}
    assert set(by_kind) == {KIND_PARTY, KIND_SENATE}
    assert by_kind[KIND_SENATE].discriminator == "30"


def test_an_unknown_party_token_is_refused() -> None:
    """The projector's party vocabulary is an oracle, not a best effort: a new
    edition introducing an unclassified abbreviation must abort rather than
    publish a member with no party."""
    with pytest.raises(OracleViolation, match="party"):
        roster_resolution([_roster("Wilbur Cranston", 1925, party_token="ZZZ")], [])


def test_assignment_rows_tag_each_family_with_its_own_source() -> None:
    """Both families land in one `assignments` table, so each row must name the
    source its natural key belongs to — the crosswalk lookup is
    `<source>:<member_id>` and the two spaces are disjoint."""
    wsl = build_all_spans(
        SpanInputs(sponsors=[_sponsor("100", CURRENT)], committee_members=[]),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        extra_observations=NO_DEEPENING,
        house_spans=NO_HOUSE,
    )
    resolution = roster_resolution([_roster("Wilbur Cranston", 1925)], [])
    roster_spans = build_roster_spans(
        resolution, events=[], current_biennium=CURRENT, as_of=ALL_DUE
    )
    rows, counters = assignment_rows(
        {SOURCE: wsl, ROSTER_SOURCE: roster_spans},
        {
            f"{SOURCE}:100": "01WSLENTITY",
            f"{ROSTER_SOURCE}:wilburcranston:1925": "01ROSTERENTITY",
        },
    )
    by_source = {r["source"] for r in rows}
    assert by_source == {SOURCE, ROSTER_SOURCE}
    assert {r["entity_id"] for r in rows if r["source"] == ROSTER_SOURCE} == {"01ROSTERENTITY"}
    assert counters["unregistered_spans"] == 0
    assert counters["published"] == len(rows) == len(wsl) + len(roster_spans)


def _seat_span(member, *, start, end, frm, to, source_kind=KIND_SENATE, end_basis=None):
    return TenureSpan(
        member_id=member,
        kind=source_kind,
        discriminator="4",
        start_biennium=start,
        end_biennium=end,
        valid_from=frm,
        valid_to=to,
        is_active=False,
        end_basis=end_basis,
    )


def test_assignment_rows_clip_a_dated_handoff_across_the_family_seam() -> None:
    """#360: the two holders of one seat routinely come from different families —
    a WSL-joined incumbent and a minted pre-1991 successor. Clipping per family
    would be blind across exactly the seam the handoff crosses."""
    incumbent = _seat_span(
        "100",
        start="1897-98",
        end="1897-98",
        frm=date(1897, 1, 1),
        to=date(1897, 8, 25),
        end_basis="dated",
    )
    successor = _seat_span(
        "crow:1897", start="1897-98", end="1903-04", frm=date(1897, 1, 1), to=date(1904, 12, 31)
    )
    rows, counters = assignment_rows(
        {SOURCE: [incumbent], ROSTER_SOURCE: [successor]},
        {f"{SOURCE}:100": "01A", f"{ROSTER_SOURCE}:crow:1897": "01B"},
    )
    by_entity = {r["entity_id"]: r for r in rows}
    assert by_entity["01B"]["valid_from"] == date(1897, 8, 25)
    assert by_entity["01A"]["valid_to"] == date(1897, 8, 25)
    assert counters["seat_overlaps_unclipped"] == 0


def test_assignment_rows_count_the_overlaps_the_rule_declines() -> None:
    """Neither side dated: nothing to clip to, so the pair stands and is counted
    rather than resolved by guessing which biennium edge to believe."""
    a = _seat_span(
        "100", start="1895-96", end="1901-02", frm=date(1895, 1, 1), to=date(1902, 12, 31)
    )
    b = _seat_span(
        "101", start="1899-00", end="1901-02", frm=date(1899, 1, 1), to=date(1902, 12, 31)
    )
    rows, counters = assignment_rows(
        {SOURCE: [a, b]}, {f"{SOURCE}:100": "01A", f"{SOURCE}:101": "01B"}
    )
    assert {r["valid_from"] for r in rows} == {date(1895, 1, 1), date(1899, 1, 1)}
    assert counters["seat_overlaps_unclipped"] == 1


def test_assignment_rows_do_not_drop_or_reorder_spans_when_clipping() -> None:
    """The clip corrects boundaries only — a published row must never disappear
    because two tenures overlapped."""
    a = _seat_span(
        "100", start="1897-98", end="1897-98", frm=date(1897, 1, 1), to=date(1897, 8, 25)
    )
    b = _seat_span(
        "101", start="1897-98", end="1903-04", frm=date(1897, 1, 1), to=date(1904, 12, 31)
    )
    rows, counters = assignment_rows(
        {SOURCE: [a, b]}, {f"{SOURCE}:100": "01A", f"{SOURCE}:101": "01B"}
    )
    assert [r["member_id"] for r in rows] == ["100", "101"]
    assert counters["spans"] == 2
    assert counters["published"] == 2


def test_every_assignment_row_carries_its_structural_key() -> None:
    """usa-wa#370 / power-map#490: the row names itself.

    A published assignment has no identifier of its own — #302 gave assignments
    deterministic structural keys and no registry. PM's applier measures
    retraction-as-absence in the dataset's key space, so it needs that tuple as one
    producer-serialized string rather than re-deriving it from its own rows, whose
    dates are not the producer's (the duplicate audit deepened hundreds of starts).
    """
    inputs = SpanInputs(sponsors=[_sponsor("100", CURRENT)], committee_members=[], events=[])
    spans = build_all_spans(
        inputs,
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        extra_observations=NO_DEEPENING,
        house_spans=NO_HOUSE,
    )
    rows, _ = assignment_rows({SOURCE: spans}, {f"{SOURCE}:100": "01ENTITY"})

    assert rows
    for row in rows:
        assert row["span_key"] == span_key(
            entity_id=row["entity_id"],
            role_key=row["role_key"],
            span_kind=row["span_kind"],
            span_discriminator=row["span_discriminator"],
            span_start_biennium=row["span_start_biennium"],
        )
    # unique across the set, which is what makes it usable as an identity
    assert len({r["span_key"] for r in rows}) == len(rows)


def test_current_biennium_honours_the_pin(monkeypatch) -> None:
    """One rule for the model and both probes (CR 1): the probe must rebuild the
    spans the model built, and the biennium decides which of them stay open."""
    monkeypatch.setenv("USA_WA_BIENNIUM", "2019-20")
    assert current_biennium() == "2019-20"


def test_current_biennium_is_the_term_clock_not_the_filing_window(monkeypatch) -> None:
    """#597 (owner, 2026-11-24): spans, memberships and committee ``active`` follow the
    legislators' TERM. The harvests turn to 2027-28 on 2026-12-07 (the filing window), but
    the 2025-26 legislators serve on, so their spans stay open. INV1 needs ``active`` and
    membership openness on one clock."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    assert current_biennium(today=date(2026, 12, 7)) == "2025-26"
    assert current_biennium(today=date(2026, 12, 7)) == term_biennium_on(date(2026, 12, 7))


def test_current_biennium_defaults_to_today(monkeypatch) -> None:
    """#598: the term flips on the second Monday in January (RCW 44.04.021), not Jan 1."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    assert current_biennium(today=date(2027, 1, 11)) == "2027-28"
    assert current_biennium(today=date(2027, 1, 10)) == "2025-26"
    assert current_biennium(today=date(2027, 1, 1)) == "2025-26"


def _archive_ballot() -> dict:
    """One results-archive row (#140) — the House family refuses a corpus reaching 1991-92
    without one."""
    return {
        "election_year": 1990,
        "ld": 49,
        "position": "1",
        "candidate": "Somebody Else",
        "party": "Democratic",
        "votes": 30000,
    }


def _ballot(district: int = 14) -> dict:
    """One SOS result row — the House family refuses a live sponsor corpus without one."""
    return {
        "election_date": "20241105",
        "race": f"Legislative District {district} - State Representative Pos. 1",
        "candidate": "Pat Rivera",
        "party": "(Prefers Democratic Party)",
        "votes": "30000",
        "percentage_of_total_votes": "60.0",
        "jurisdiction_name": "Legislative",
    }


def _inputs(*bienniums: str, newcomer_in: str | None = None) -> SpanInputs:
    sponsors = [_sponsor("1", b) for b in bienniums]
    members = [_committee_member("1", b) for b in bienniums]
    if newcomer_in:
        # their own seat and name: a leak must read as a newcomer's span, not a doubled LD-14
        sponsors.append(
            _sponsor(
                "2",
                newcomer_in,
                name="Sam Cole",
                long_name="Senator Cole",
                first_name="Sam",
                last_name="Cole",
                district="15",
            )
        )
    return SpanInputs(
        sponsors=sponsors,
        committee_members=members,
        roster=[_roster("Wilbur Cranston", 1925)],
        sos_results=[_ballot()],
    )


def test_a_wire_from_after_the_current_biennium_changes_nothing(caplog) -> None:
    """#135: staging stages every ``sponsors:``/``committee-members-hist:`` wire the raw
    store holds, and nothing kept a NEXT-biennium wire (an early capture, a harvest under a
    stale pin) out of the spans. Its rows extended every returning member's run past the
    current biennium, which closes it — ``is_active=False``, ``valid_to`` 2028-12-31 — and
    published a newcomer's spans before they started. Until the rollover makes it current
    it is not an observation, so the build is the one it would be without it."""
    before = build_families(_inputs(BIENNIUM, CURRENT), current_biennium=CURRENT, as_of=ALL_DUE)
    with caplog.at_level("INFO"):
        after = build_families(
            _inputs(BIENNIUM, CURRENT, "2027-28", newcomer_in="2027-28"),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
        )
    assert after == before
    assert any(s.is_active for s in before[SOURCE]), "the fixture must hold a live span"
    [record] = [r for r in caplog.records if r.getMessage() == "spans_future_bienniums_excluded"]
    assert record.bienniums == ["2027-28"]
    assert record.rows == 3
    # #599: the WSL harvest lands the next biennium nightly once it publishes, so the
    # exclusion is routine from then until the rollover — counted, not a warning.
    assert record.levelname == "INFO"


def test_the_next_biennium_s_winner_is_a_member_elect_and_nothing_else_moves() -> None:
    """#600: the next biennium's wire is no observation until the rollover (#135), but a
    winner it lists is a member-elect now. The elect family reads the inputs BEFORE that
    guard, joins the WSL family, and leaves every other span as it was."""
    plain = _inputs(BIENNIUM, CURRENT, "2027-28", newcomer_in="2027-28")
    ballot = {
        **_ballot(),
        "election_date": "20261103",
        "race": "Legislative District 15 - State Senator",
        "candidate": "Sam Cole",
    }
    elect_inputs = replace(
        plain,
        sos_results=[*plain.sos_results, ballot],
        first_seen=[
            {"biennium": "2027-28", "member_id": "2", "first_seen_at": "2026-11-25T08:03:42Z"}
        ],
    )
    counts: Counter = Counter()
    before = build_families(plain, current_biennium=CURRENT, as_of=ALL_DUE)
    after = build_families(
        elect_inputs, current_biennium=CURRENT, as_of=ALL_DUE, elect_counts=counts
    )
    [elect] = [s for s in after[SOURCE] if s.kind == "chamber-senate-elect"]
    assert (elect.member_id, elect.discriminator, elect.start_biennium) == ("2", "15", "2027-28")
    assert (elect.valid_from, elect.valid_to) == (date(2026, 11, 3), date(2027, 1, 10))
    assert [s for s in after[SOURCE] if s.kind != "chamber-senate-elect"] == before[SOURCE]
    assert after[ROSTER_SOURCE] == before[ROSTER_SOURCE]
    assert counts["built"] == 1


def test_the_rollover_closes_every_span_until_the_new_roster_lands() -> None:
    """#135's Jan 1 prediction, pinned: 2027-28 current with no 2027-28 wire yet. Every
    member's spans close at the old biennium's last day and none stays active — the state
    `assignments_chamber_vacancy` warns on, not a mass deletion (the rows remain)."""
    spans = build_families(_inputs(BIENNIUM, CURRENT), current_biennium="2027-28", as_of=ALL_DUE)[
        SOURCE
    ]
    assert spans
    assert not any(s.is_active for s in spans)
    assert {s.valid_to for s in spans} == {date(2027, 1, 10)}  # 2025-26's last day (#598)


def _ex_officio_inputs(
    *, events: list | None = None, rules_in: tuple[str, ...] = (BIENNIUM, CURRENT)
) -> SpanInputs:
    """#469's shape: member 1 is a senator through 2021-22, then leaves the Legislature;
    the committee wire lists them on Rules in ``rules_in`` (WSL's ex-officio Lt. Governor
    rows, under the old senator record) while member 3 holds the sponsor roster."""
    sponsors = [_sponsor("1", "2021-22")] + [
        _sponsor(
            "3",
            b,
            name="Sam Cole",
            long_name="Senator Cole",
            first_name="Sam",
            last_name="Cole",
            district="15",
        )
        for b in ("2021-22", BIENNIUM, CURRENT)
    ]
    members = [_committee_member("1", "2021-22")] + [
        _committee_member("1", b, committee_id="209", committee_name="Rules") for b in rules_in
    ]
    return SpanInputs(
        sponsors=sponsors,
        committee_members=members,
        events=events or [],
        roster=[_roster("Wilbur Cranston", 1925)],
        sos_results=[_ballot()],
    )


def test_a_committee_row_for_a_non_legislator_builds_no_span(caplog) -> None:
    """#469: a committee-roster row whose member is in NO sponsor roster that biennium is
    not a legislator's membership. WSL lists Brad Owen (321) on Senate Rules 1999–2012 as
    Lt. Governor, ex officio, and those rows published a 1999–2012 "Member" span. The build
    is the one it would be without them, and the drop is logged with who it was."""
    inputs = _ex_officio_inputs()
    rows = inputs.committee_members
    without = replace(inputs, committee_members=[r for r in rows if r["committee_id"] != "209"])
    with caplog.at_level("INFO"):
        families = build_families(inputs, current_biennium=CURRENT, as_of=ALL_DUE)
    assert families == build_families(without, current_biennium=CURRENT, as_of=ALL_DUE)
    assert not [s for s in families[SOURCE] if (s.kind, s.discriminator) == (KIND_COMMITTEE, "209")]
    [record] = [
        r
        for r in caplog.records
        if r.getMessage() == "spans_non_legislator_committee_rows_excluded"
    ]
    assert record.members == ["1"]
    assert record.rows == 2


def _wsl_stub(member_id: str, biennium: str) -> dict:
    """WSL's name-blanked stub (#755) as staging flags it: a real id, nothing else."""
    return _sponsor(
        member_id,
        biennium,
        name=" ",
        long_name="Senator ",
        first_name=None,
        last_name=None,
        party=None,
        district=None,
        stub=True,
    )


def test_a_stub_does_not_make_its_member_a_legislator_that_biennium() -> None:
    """#755: #469's test is a ``(biennium, member_id)`` pair in the sponsor corpus, and a stub
    carries the pair. WSL rolling the departed member 1 into later listings as a stub must
    not keep the Rules rows #469 drops: the build is the one without the stubs."""
    inputs = _ex_officio_inputs()
    stubbed = replace(
        inputs, sponsors=inputs.sponsors + [_wsl_stub("1", b) for b in (BIENNIUM, CURRENT)]
    )
    families = build_families(stubbed, current_biennium=CURRENT, as_of=ALL_DUE)
    assert families == build_families(inputs, current_biennium=CURRENT, as_of=ALL_DUE)


def test_a_listing_flagged_stub_builds_no_span() -> None:
    """The flag is the rule (#755), never the blank district that happens to keep a stub off
    a seat: a flagged row with a whole listing's fields still builds nothing."""
    inputs = _ex_officio_inputs(rules_in=())
    flagged = _sponsor("9", BIENNIUM, district="20", stub=True)
    families = build_families(
        replace(inputs, sponsors=inputs.sponsors + [flagged]),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    assert families == build_families(inputs, current_biennium=CURRENT, as_of=ALL_DUE)


def test_a_departure_after_leaving_the_legislature_logs_already_closed(monkeypatch, caplog) -> None:
    """#469's symptom: 321 departed 1997-01-15, a term end, and the ex-officio rows gave
    him a committee span from 1999 — AFTER the event, so the family logged
    `operator_departed_no_open_span` for a tenure the wire had already closed. Same gap
    here (seat ends 2022-12-31, event 2023-01-15, Rules from 2025-26): without the guard
    it is the miss prod logged; with it, the term end it is."""
    events = [SuccessionEvent("1", "departed", date(2023, 1, 15))]
    inputs = _ex_officio_inputs(events=events, rules_in=(CURRENT,))
    with monkeypatch.context() as unguarded, caplog.at_level("INFO"):
        unguarded.setattr(
            "usa_wa_pipeline.conformed.spans.without_non_legislator_committee_rows",
            lambda i: i,
        )
        build_families(inputs, current_biennium=CURRENT, as_of=ALL_DUE)
    assert _departure_lines(caplog) == ["operator_departed_no_open_span"]
    caplog.clear()
    with caplog.at_level("INFO"):
        build_families(inputs, current_biennium=CURRENT, as_of=ALL_DUE)
    assert _departure_lines(caplog) == ["operator_departed_already_closed"]


def test_a_biennium_with_no_sponsor_roster_keeps_its_committee_rows() -> None:
    """The guard judges membership only where a sponsor roster exists to judge against:
    a biennium with none (a degraded harvest) keeps its committee rows rather than
    retracting every membership in it — the shrink gate's to catch, not this guard's."""
    inputs = _ex_officio_inputs()
    inputs = replace(inputs, sponsors=[r for r in inputs.sponsors if r["biennium"] != CURRENT])
    spans = build_families(inputs, current_biennium=CURRENT, as_of=ALL_DUE)[SOURCE]
    [rules] = [s for s in spans if s.kind == KIND_COMMITTEE and s.discriminator == "209"]
    assert rules.start_biennium == CURRENT


def test_a_chamber_movers_committees_follow_the_move() -> None:
    """usa-wa#490: WSL lists a mid-biennium mover on the committees of both chambers
    for the whole biennium, so June Robinson's House committees ran to 2020-12-31
    after her 2020-05-13 Senate appointment. The move dates both sides."""
    house_row = {"agency": "House", "name": "June Robinson", "last_name": "Robinson"}
    inputs = SpanInputs(
        sponsors=[
            _sponsor("18265", "2019-20", **house_row),
            _sponsor("18265", "2019-20", last_name="Robinson"),
        ],
        committee_members=[
            _committee_member("18265", "2019-20", committee_id="12167", committee_agency="House"),
            _committee_member("18265", "2019-20", committee_id="500", committee_agency="Senate"),
        ],
        events=[SuccessionEvent("18265", "seated", date(2020, 5, 13), KIND_SENATE, "14")],
    )
    spans = build_all_spans(
        inputs,
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        extra_observations=NO_DEEPENING,
        house_spans=NO_HOUSE,
    )
    committees = {s.discriminator: s for s in spans if s.kind == KIND_COMMITTEE}
    assert committees["12167"].valid_to == date(2020, 5, 13)
    assert committees["500"].valid_from == date(2020, 5, 13)


# usa-wa#501: the five new columns, the capacity the clip reads, the curated memberships.


def test_assignment_rows_publish_basis_interval_and_membership() -> None:
    span = replace(
        _seat_span(
            "100", start="1971-72", end="1973-74", frm=date(1971, 10, 4), to=date(1974, 12, 31)
        ),
        start_basis="dated",
    )
    (row,), _ = assignment_rows({SOURCE: [span]}, {f"{SOURCE}:100": "01A"})
    assert list(row)[-6:] == [
        "span_key",
        "start_basis",
        "end_basis",
        "valid_from_latest",
        "valid_to_earliest",
        "membership_type",
    ]
    assert (row["start_basis"], row["end_basis"]) == ("dated", "observed")
    assert (row["valid_from_latest"], row["valid_to_earliest"]) == (
        date(1971, 10, 4),
        date(1973, 1, 1),
    )
    assert row["membership_type"] == "principal"


def test_assignment_rows_pass_capacity_to_the_clip() -> None:
    """The 1889 shape (#501 D4): with capacity stated, a dated co-holder is no successor."""
    from_floor = _seat_span(
        "a", start="1889-90", end="1889-90", frm=date(1889, 1, 1), to=date(1890, 12, 31)
    )
    dated = _seat_span(
        "b", start="1889-90", end="1889-90", frm=date(1889, 3, 1), to=date(1890, 12, 31)
    )
    dated = replace(dated, start_basis="dated")
    keys = {f"{SOURCE}:a": "01A", f"{SOURCE}:b": "01B"}
    capacity = {(KIND_SENATE, "4"): (CapacityPeriod(date(1889, 1, 1), date(1890, 12, 31), 2),)}
    rows, counters = assignment_rows({SOURCE: [from_floor, dated]}, keys, capacity=capacity)
    assert {r["valid_to"] for r in rows} == {date(1890, 12, 31)}
    assert counters["seat_overlaps_unclipped"] == 1
    clipped, _ = assignment_rows({SOURCE: [from_floor, dated]}, keys)
    assert date(1889, 3, 1) in {r["valid_to"] for r in clipped}


def test_build_families_applies_the_curated_memberships() -> None:
    """Every caller — `assignments`, `registry_coverage` — sees the same spans (#501 D5)."""
    sponsors = [_sponsor("232", "1991-92", district="22")]
    families = build_families(
        SpanInputs(
            sponsors=sponsors,
            committee_members=[],
            roster=[_roster("Wilbur Cranston", 1925)],
            sos_results=[_ballot()],
            sos_archive=[_archive_ballot()],
        ),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    seat = next(s for s in families[SOURCE] if s.member_id == "232" and s.kind == KIND_SENATE)
    assert seat.membership_type == "substitute"


def test_build_families_reads_the_annotation_windows() -> None:
    """#501 D6a, after the overlay and before the clip: a month-dated appointment dates
    the minted senator's observed start."""
    roster = [
        _roster(
            "Wilbur Cranston",
            1925,
            district=30,
            chamber="senate",
            annotation="Appointed Oct. 1925",
        ),
        _roster("Wilbur Cranston", 1927, district=30, chamber="senate"),
    ]
    families = build_families(
        SpanInputs(sponsors=[], committee_members=[], roster=roster),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    seat = next(s for s in families[ROSTER_SOURCE] if s.kind == KIND_SENATE)
    assert (seat.valid_from, seat.start_basis, seat.valid_from_latest) == (
        date(1925, 10, 1),
        "dated",
        date(1925, 10, 31),
    )


def test_build_families_hands_the_window_counts_to_its_caller() -> None:
    """CR 7: a dbt model's log reaches nobody, so the counts leave by an out-parameter
    for `registry_coverage` to report (the `applied_departures` idiom)."""
    roster = [
        _roster(
            "Wilbur Cranston", 1925, district=30, chamber="senate", annotation="Appointed Oct. 1925"
        ),
        _roster("Wilbur Cranston", 1927, district=30, chamber="senate"),
    ]
    counts: Counter = Counter()
    build_families(
        SpanInputs(sponsors=[], committee_members=[], roster=roster),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        window_counts=counts,
    )
    assert counts["start"] == 1


# usa-wa#617 — the day the build stands on, and the events it sets aside as not yet due.


def test_as_of_is_today_unpinned(monkeypatch) -> None:
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    assert as_of_date(today=date(2026, 11, 29)) == date(2026, 11, 29)
    assert as_of_date(today=date(2027, 1, 10)) == date(2027, 1, 10)


def test_as_of_follows_a_pin_to_the_next_term(monkeypatch) -> None:
    """#599's flip build pins 2027-28 to predict the 01-11 nightly, so it stands on that
    term's first day: an ending dated 2027-01-10 is due in it, as it is on 01-11 itself."""
    monkeypatch.setenv("USA_WA_BIENNIUM", "2027-28")
    assert as_of_date(today=date(2026, 11, 29)) == date(2027, 1, 11)
    assert as_of_date(today=date(2027, 2, 1)) == date(2027, 2, 1)


#: What ``scripts/rollover-rehearsal.sh`` builds in December: the 2027-28 pin, read on 12-11.
REHEARSED_FLIP = ("2027-28", date(2027, 1, 11))


def test_the_rehearsal_pin_stands_where_the_flip_nightly_does(monkeypatch) -> None:
    """#451: the rehearsal sets the clock through the pin alone. A December build pinned to
    2027-28 reads what the unpinned 2027-01-11 nightly reads, and not what the 01-10 nightly
    reads — the term flip is the line between them."""
    monkeypatch.setenv("USA_WA_BIENNIUM", "2027-28")
    today = date(2026, 12, 11)
    assert (current_biennium(today=today), as_of_date(today=today)) == REHEARSED_FLIP

    monkeypatch.delenv("USA_WA_BIENNIUM")
    flip, eve = date(2027, 1, 11), date(2027, 1, 10)
    assert (current_biennium(today=flip), as_of_date(today=flip)) == REHEARSED_FLIP
    assert (current_biennium(today=eve), as_of_date(today=eve)) == ("2025-26", eve)


def test_as_of_never_runs_behind_today_under_a_pin(monkeypatch) -> None:
    """A pin to a past biennium (a scoped rebuild) does not wind the events back."""
    monkeypatch.setenv("USA_WA_BIENNIUM", "2019-20")
    assert as_of_date(today=date(2026, 11, 29)) == date(2026, 11, 29)


def _pending_departure_build(as_of: date) -> list[TenureSpan]:
    return build_all_spans(
        SpanInputs(
            sponsors=[_sponsor("100", BIENNIUM), _sponsor("100", CURRENT)],
            committee_members=[],
            events=[SuccessionEvent("100", "departed", date(2026, 12, 5))],
        ),
        current_biennium=CURRENT,
        as_of=as_of,
        extra_observations=NO_DEEPENING,
        house_spans=NO_HOUSE,
    )


def test_a_pending_departure_moves_no_span_and_logs_no_miss(caplog) -> None:
    with caplog.at_level("INFO"):
        spans = _pending_departure_build(date(2026, 11, 29))
    assert spans and all(s.is_active and s.valid_to is None for s in spans)
    assert _departure_lines(caplog) == []
    assert {s.valid_to for s in _pending_departure_build(date(2026, 12, 6))} == {date(2026, 12, 5)}


def test_no_read_of_the_events_sees_a_pending_one(monkeypatch) -> None:
    """The stale exemption and the chamber moves read the events before any overlay does:
    a pending one must not stretch a member's exemption (#145) or date a move."""
    seen: list = []
    real = spans_module.latest_event_biennium_by_member

    def _spy(events, **kwargs):
        events = list(events)
        seen.append(events)
        return real(events, **kwargs)

    monkeypatch.setattr(spans_module, "latest_event_biennium_by_member", _spy)
    moves: list = []
    real_moves = spans_module.chamber_moves
    monkeypatch.setattr(
        spans_module,
        "chamber_moves",
        lambda rows, events, **kw: moves.append(list(events)) or real_moves(rows, events, **kw),
    )
    _pending_departure_build(date(2026, 11, 29))
    assert seen == [[]]
    assert moves == [[]]


def test_build_families_hands_as_of_to_both_families(monkeypatch) -> None:
    handed: dict = {}

    def _capture(name, real):
        def _wrapped(*args, **kwargs):
            handed[name] = kwargs["as_of"]
            return real(*args, **kwargs)

        return _wrapped

    for name in ("build_all_spans", "build_roster_spans"):
        monkeypatch.setattr(spans_module, name, _capture(name, getattr(spans_module, name)))
    build_families(_inputs(BIENNIUM, CURRENT), current_biennium=CURRENT, as_of=date(2026, 11, 29))
    assert handed == {
        "build_all_spans": date(2026, 11, 29),
        "build_roster_spans": date(2026, 11, 29),
    }


def test_build_families_logs_the_pending_events_once(caplog) -> None:
    """CR 1: a pending event is set aside, never silent — the one line an operator reads
    (in `registry_coverage`'s journal) to see that an entered event is waiting."""
    events = [
        SuccessionEvent("1", "departed", date(2026, 12, 5)),
        SuccessionEvent("1", "vacated", date(2025, 6, 1), "chamber-senate", "14"),
    ]
    with caplog.at_level("INFO"):
        build_families(
            replace(_inputs(BIENNIUM, CURRENT), events=events),
            current_biennium=CURRENT,
            as_of=date(2026, 11, 29),
        )
    [record] = [r for r in caplog.records if r.getMessage() == "operator_events_pending"]
    assert record.levelname == "INFO"
    assert record.as_of == "2026-11-29"
    assert record.events == ["1 departed 2026-12-05"]


def _refusals(caplog) -> list[str]:
    return [
        r.reason for r in caplog.records if r.message == "operator_seated_no_span_out_of_biennium"
    ]


def _historical_seating(sponsors, committee_members, event, caplog, **kwargs) -> list[TenureSpan]:
    with caplog.at_level("INFO"):
        return build_all_spans(
            SpanInputs(sponsors=sponsors, committee_members=committee_members, events=[event]),
            current_biennium=CURRENT,
            as_of=ALL_DUE,
            house_spans=NO_HOUSE,
            stale_min_coverage=0.5,
            **{"extra_observations": NO_DEEPENING, **kwargs},
        )


def test_a_stale_ghosts_post_departure_senate_seating_attests_nothing(caplog) -> None:
    """usa-wa#633 CR 2: senator 100 sat through 2019-20 and is still listed in 2021-22,
    on no committee then or later (the #105 ghost). A seating mistyped into 2021-22 is the
    member's latest event, so the #145 exemption keeps that stale row and builds a party
    span across the term. That span existed only for the event under test, so it cannot
    attest the seating: nothing mints."""
    spans = _historical_seating(
        [_sponsor("100", "2019-20"), _sponsor("100", "2021-22"), _sponsor("101", "2021-22")],
        [_committee_member("100", "2019-20"), _committee_member("101", "2021-22")],
        SuccessionEvent("100", "seated", date(2022, 3, 1), KIND_SENATE, "15"),
        caplog,
    )
    assert [s.source_id for s in spans if s.kind == KIND_SENATE and s.discriminator == "15"] == []
    assert _refusals(caplog) == ["unattested"]


def test_a_committee_seating_is_not_attested_by_another_committees_span(caplog) -> None:
    """usa-wa#633 CR 3: 100 sat on committee 500 in 2021-22, and a seating names committee
    600 in that term. The minted row's citation is keyed on (100, 600, 2021-22), which no
    roster lists, so the committee-500 span is no evidence: nothing mints."""
    spans = _historical_seating(
        [_sponsor("100", "2021-22"), _sponsor("100", CURRENT)],
        [_committee_member("100", "2021-22"), _committee_member("100", CURRENT)],
        SuccessionEvent("100", "seated", date(2022, 3, 1), KIND_COMMITTEE, "600"),
        caplog,
    )
    assert {s.discriminator for s in spans if s.kind == KIND_COMMITTEE} == {"500"}
    assert _refusals(caplog) == ["unattested"]


def test_a_pre_wsl_senate_seating_is_attested_by_the_deepened_party_span(caplog) -> None:
    """usa-wa#633 regression pin: no WSL listing exists before 1991-92, so a pre-1991
    Senate seating the roster never positioned is attested only through the #228
    roster-deepened party span. No stale set reaches that far back, so it still mints."""
    spans = _historical_seating(
        [_sponsor("100", CURRENT)],
        [_committee_member("100", CURRENT)],
        SuccessionEvent("100", "seated", date(1988, 3, 1), KIND_SENATE, "15"),
        caplog,
        extra_observations=[Observation("100", KIND_PARTY, "republican", "1987-88")],
    )
    assert "100:chamber-senate:15:1987-88" in {s.source_id for s in spans}
    assert _refusals(caplog) == []


# ---- committee officers (#650) -------------------------------------------------------


def _chair(member_id: str, biennium: str, committee_id: str = "500", **over) -> dict:
    row = {
        "biennium": biennium,
        "committee_id": committee_id,
        "member_id": member_id,
        "name": "Whitfield",
        "position": "Chair",
        "officer_kind": KIND_COMMITTEE_CHAIR,
        "qualifier": None,
        "qualifier_slug": None,
        "refusal": None,
        "first_sighted": None,
        "last_sighted": None,
        "signatures": 1,
        "source": SOURCE,
        "resource_id": f"committee-exec-actions:{biennium}:1",
        "last_resource_id": f"committee-exec-actions:{biennium}:1",
    }
    row.update(over)
    return row


def _officer_inputs(*officers: dict, committees_in=(BIENNIUM, CURRENT)) -> SpanInputs:
    return replace(
        _inputs(BIENNIUM, CURRENT),
        committee_officers=list(officers),
        committees=[{"biennium": b, "committee_id": "500"} for b in committees_in],
    )


def test_the_officer_family_joins_the_wsl_family() -> None:
    families = build_families(
        _officer_inputs(_chair("1", BIENNIUM), _chair("1", CURRENT)),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    chairs = [s for s in families[SOURCE] if s.kind == KIND_COMMITTEE_CHAIR]
    assert [(s.member_id, s.discriminator, s.start_biennium) for s in chairs] == [
        ("1", "500", BIENNIUM),
        ("1", "500", CURRENT),
    ]
    assert [s.is_active for s in chairs] == [False, True]


def test_an_officer_row_from_after_the_current_biennium_builds_nothing() -> None:
    report = OfficerReport()
    families = build_families(
        _officer_inputs(_chair("1", "2027-28")),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    assert not [s for s in families[SOURCE] if s.kind == KIND_COMMITTEE_CHAIR]
    assert report.refusals == [] and not report.staged


def test_the_officer_report_names_each_refusal() -> None:
    report = OfficerReport()
    build_families(
        _officer_inputs(_chair("1", CURRENT), _chair("9", CURRENT)),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    assert [(r["member_id"], r["reason"]) for r in report.refusals] == [
        ("9", REFUSAL_MEMBER_NOT_LISTED)
    ]
    assert report.counters()["join_rate"][CURRENT] == 0.5


def test_no_officer_rows_build_no_officers() -> None:
    families = build_families(_inputs(BIENNIUM, CURRENT), current_biennium=CURRENT, as_of=ALL_DUE)
    assert not [s for s in families[SOURCE] if s.kind == KIND_COMMITTEE_CHAIR]


# ---- adopted officers (#675) ---------------------------------------------------------


def _adoption(**over) -> dict:
    """A staged day-one adoption (``stg_journal_committee_officers``): names, never ids."""
    row = {
        "journal": "sj_25_001",
        "chamber": "Senate",
        "biennium": CURRENT,
        "adopted_on": WA_TERMS.start(CURRENT),
        "committee_name": "Ways & Means",
        "committee_size": 23,
        "printed_name": "Whitfield",
        "surname": "Whitfield",
        "initials": None,
        "position": "Chair",
        "officer_kind": KIND_COMMITTEE_CHAIR,
        "qualifier": None,
        "qualifier_slug": None,
        "refusal": None,
        "membership_type": "principal",
        "revisions": 1,
        "latest_issue": True,
        "source": "usa_wa_legislature_journal",
        "resource_id": "legjournal:sj_25_001:d7e025565c75",
    }
    row.update(over)
    return row


def _adopted_inputs(*adopted: dict, officers=(), committee_name="Ways & Means") -> SpanInputs:
    return replace(
        _inputs(BIENNIUM, CURRENT),
        committee_officers=list(officers),
        journal_officers=list(adopted),
        committees=[
            {"biennium": b, "committee_id": "500", "agency": "Senate", "name": committee_name}
            for b in (BIENNIUM, CURRENT)
        ],
    )


def _chairs(families) -> list[TenureSpan]:
    return [s for s in families[SOURCE] if s.kind == KIND_COMMITTEE_CHAIR]


def test_an_adoption_and_its_sightings_are_one_span_never_two() -> None:
    """The Journal's name and the CAS signature's id reach one tenure, dated from the
    adoption: ``assignments_key`` never sees two rows."""
    sighted = _chair("1", CURRENT, first_sighted=date(2025, 1, 22), last_sighted=date(2025, 3, 1))
    report = OfficerReport()
    families = build_families(
        _adopted_inputs(_adoption(), officers=[sighted]),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    [chair] = _chairs(families)
    assert (chair.member_id, chair.discriminator, chair.start_biennium) == ("1", "500", CURRENT)
    assert (chair.valid_from, chair.start_basis) == (WA_TERMS.start(CURRENT), "dated")
    assert chair.first_sighted == date(2025, 1, 22)
    # the published key (`assignments_key`): one row per tenure
    keys = [s.source_id for s in families[SOURCE]]
    assert len(keys) == len(set(keys))
    adopted = report.counters()["adopted"]["journals"]["sj_25_001"]
    assert (adopted["staged"], adopted["joined"], adopted["dated"]) == (1, 1, 1)
    assert adopted["journal_only"] == 0


def test_an_officer_only_the_journal_names_joins_the_wsl_family() -> None:
    families = build_families(_adopted_inputs(_adoption()), current_biennium=CURRENT, as_of=ALL_DUE)
    [chair] = _chairs(families)
    assert (chair.member_id, chair.start_basis, chair.is_active) == ("1", "dated", True)
    assert (chair.first_sighted, chair.last_sighted) == (None, None)


def test_the_presiding_officer_is_never_a_senator() -> None:
    """The Lt. Governor chairs Senate Rules and is no senator (#479, #644). The Journal
    prints the surname alone, so a senator of that name must never take the chair."""
    report = OfficerReport()
    families = build_families(
        _adopted_inputs(_adoption(committee_name="Rules"), committee_name="Rules"),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    assert _chairs(families) == []
    assert [(r["printed_name"], r["reason"]) for r in report.adoption.refusals] == [
        ("Whitfield", REFUSAL_PRESIDING_OFFICER)
    ]


def test_an_adoption_from_after_the_current_biennium_builds_nothing() -> None:
    """#135's guard: 2027's Journals, archived before the flip, wait for it."""
    report = OfficerReport()
    future = _adoption(biennium="2027-28", adopted_on=WA_TERMS.start("2027-28"))
    families = build_families(
        _adopted_inputs(future),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    assert _chairs(families) == []
    assert not report.adoption.staged and report.adoption.refusals == []


# ---- listed officers (#678) ----------------------------------------------------------

_EDITION = "2025-26-committee-assignment-telephone-directory"


def _listing(**over) -> dict:
    """A staged directory listing (``stg_directory_committee_officers``): names, never ids."""
    row = {
        "edition": _EDITION,
        "chamber": "Senate",
        "printed_year": 2025,
        "biennium": CURRENT,
        "committee_name": "Ways & Means",
        "committee_size": 23,
        "printed_name": "Whitfield",
        "surname": "Whitfield",
        "initials": None,
        "position": "Chair",
        "officer_kind": KIND_COMMITTEE_CHAIR,
        "qualifier": None,
        "qualifier_slug": None,
        "refusal": None,
        "membership_type": "principal",
        "unplaced_line": None,
        "source": "usa_wa_legislature_directory",
        "resource_id": "legdir:2025-26-committee-assignment-telephone-directory:0123456789ab",
    }
    row.update(over)
    return row


def _listed_inputs(*listed: dict, officers=(), committee_name="Ways & Means") -> SpanInputs:
    return replace(
        _adopted_inputs(officers=officers, committee_name=committee_name),
        directory_officers=list(listed),
    )


def test_a_listing_and_its_sightings_are_one_span_the_listing_moving_nothing() -> None:
    sighted = _chair("1", CURRENT, first_sighted=date(2025, 1, 22), last_sighted=date(2025, 3, 1))
    alone = build_families(
        _listed_inputs(officers=[sighted]), current_biennium=CURRENT, as_of=ALL_DUE
    )
    report = OfficerReport()
    families = build_families(
        _listed_inputs(_listing(), officers=[sighted]),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    assert _chairs(families) == _chairs(alone)
    listed = report.counters()["listed"]["editions"][_EDITION]
    assert (listed["staged"], listed["joined"], listed["confirmed"]) == (1, 1, 1)


def test_an_officer_only_a_directory_lists_joins_the_wsl_family() -> None:
    families = build_families(_listed_inputs(_listing()), current_biennium=CURRENT, as_of=ALL_DUE)
    [chair] = _chairs(families)
    assert (chair.member_id, chair.discriminator, chair.start_basis) == ("1", "500", "observed")
    assert (chair.first_sighted, chair.last_sighted) == (None, None)


def test_a_listed_presiding_officer_is_never_a_senator() -> None:
    report = OfficerReport()
    families = build_families(
        _listed_inputs(_listing(committee_name="Rules"), committee_name="Rules"),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    assert _chairs(families) == []
    assert [r["reason"] for r in report.listing.refusals] == [REFUSAL_PRESIDING_OFFICER]


def test_a_listing_from_after_the_current_biennium_builds_nothing() -> None:
    report = OfficerReport()
    families = build_families(
        _listed_inputs(_listing(biennium="2027-28")),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    assert _chairs(families) == []
    assert not report.listing.staged and report.listing.refusals == []


def _president(year: int, name: str) -> dict:
    return {
        "revision": "2025-06-05",
        "year": year,
        "order": 1,
        "name": name,
        "title": "Lt. Governor",
        "residence": None,
        "annotation": None,
        "source": ROSTER_SOURCE,
        "resource_id": "legroster:2025-06-05",
    }


def test_the_presidents_join_the_family_their_holder_is_keyed_in() -> None:
    """#479: a legislator President joins the person they already are, in either family; a
    President who never sat joins the roster family under the key registered for them."""
    families = build_families(
        replace(
            _inputs(BIENNIUM, CURRENT),
            roster_officers=[_president(1957, "John A. Cherberg"), _president(2025, "Denny Heck")],
        ),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )
    presidents = {
        (source, s.member_id, s.start_biennium, s.is_active)
        for source, spans in families.items()
        for s in spans
        if s.kind == KIND_PRESIDENT
    }
    assert presidents == {
        (ROSTER_SOURCE, "johnacherberg:1957", "1957-58", False),
        (SOURCE, "31656", CURRENT, True),
    }


def test_the_president_chairs_rules_where_a_directory_prints_it() -> None:
    """#479: the presiding-officer chair rows #678 refuses as members are the President's
    ex-officio chair, on the President's family; the refusal still counts."""
    report = OfficerReport()
    families = build_families(
        replace(
            _inputs(BIENNIUM, CURRENT),
            roster_officers=[_president(2025, "Denny Heck")],
            committees=[
                {"biennium": CURRENT, "committee_id": "209", "name": "Rules", "agency": "Senate"}
            ],
            directory_officers=[
                {
                    "edition": "2025-26-cad",
                    "biennium": CURRENT,
                    "chamber": "Senate",
                    "committee_name": "Rules",
                    "printed_name": "Heck",
                    "surname": "Heck",
                    "initials": None,
                    "position": "Chair",
                    "officer_kind": "committee-chair",
                    "qualifier": None,
                    "qualifier_slug": None,
                    "membership_type": None,
                    "refusal": None,
                    "source": "usa_wa_legislature_directory",
                    "resource_id": "legdir:2025-26-cad",
                }
            ],
        ),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    chairs = [
        s for s in families[SOURCE] if (s.kind, s.discriminator) == (KIND_COMMITTEE_CHAIR, "209")
    ]
    assert [(s.member_id, s.membership_type, s.is_active) for s in chairs] == [
        ("31656", "ex_officio", True)
    ]
    assert report.counters()["listed"]["refused"] == 1
    assert report.counters()["presidents"] == {"built": 1, "chairs": 1, "rows": 1}


def _presided(biennium: str) -> dict:
    return {
        "journal": f"sj_{biennium[2:4]}_001",
        "chamber": "Senate",
        "biennium": biennium,
        "presided_on": WA_TERMS.start(biennium),
        "printed_name": "Denny Heck",
        "title": "Lieutenant Governor",
        "signed_name": "DENNY HECK",
        "refusal": None,
        "source": "usa_wa_legislature_journal",
        "resource_id": f"legjournal:sj_{biennium[2:4]}_001:abc",
    }


def test_a_day_one_journal_opens_the_president_the_table_has_not_printed() -> None:
    """#695 H1: the current biennium's President, from its day-one Journal, before the
    members PDF prints the session; the table's own biennium stays the table's."""
    report = OfficerReport()
    families = build_families(
        replace(
            _inputs(BIENNIUM, CURRENT),
            roster_officers=[_president(2023, "Denny Heck")],
            journal_presiding=[_presided(CURRENT)],
        ),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    presidents = {
        (s.start_biennium, s.start_basis, s.is_active)
        for s in families[SOURCE]
        if s.kind == KIND_PRESIDENT
    }
    assert presidents == {("2023-24", "observed", False), (CURRENT, "dated", True)}
    assert report.counters()["presidents"]["journal_built"] == 1


# ---- projected officers (#676) -------------------------------------------------------


def _proposal(**over) -> dict:
    """A staged caucus proposal row (``stg_caucus_committee_officers``): names, never ids."""
    row = {
        "caucus": "sdc",
        "chamber": "Senate",
        "biennium": "2027-28",
        "seen_on": date(2026, 12, 1),
        "document": "wp-content/uploads/2026/11/StandingCommitteeMembership2027.pdf",
        "committee_name": "Ways & Means",
        "printed_name": "Whitfield",
        "first_name": None,
        "surname": "Whitfield",
        "initials": None,
        "position": "Chair",
        "officer_kind": KIND_COMMITTEE_CHAIR,
        "qualifier": None,
        "qualifier_slug": None,
        "membership_type": "principal",
        "refusal": None,
        "source": "usa_wa_caucus_sdc",
        "resource_id": "coc:2027-28:2026-12-01:39866ab3cefc:wp-content/x.pdf",
    }
    row.update(over)
    return row


def _projected_inputs(*proposals: dict) -> SpanInputs:
    """The next biennium listed (sponsors and committees), as #600's member-elects need."""
    return replace(
        _inputs(BIENNIUM, CURRENT, "2027-28"),
        committees=[
            {
                "biennium": "2027-28",
                "agency": "Senate",
                "committee_id": "500",
                "name": "Ways & Means",
            }
        ],
        caucus_officers=list(proposals),
    )


def test_a_projected_officer_joins_the_wsl_family_from_the_next_biennium_s_listing() -> None:
    """Read before the future-biennium guard, as the member-elects are: the proposal names
    the next biennium's committees and members."""
    report = OfficerReport()
    families = build_families(
        _projected_inputs(_proposal()),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        officer_report=report,
    )
    projected = [s for s in families[SOURCE] if s.kind == KIND_COMMITTEE_CHAIR_ELECT]
    assert [(s.member_id, s.discriminator, s.start_biennium) for s in projected] == [
        ("1", "500", "2027-28")
    ]
    assert report.projected.counters()["built"] == 1
    assert report.projected.counters()["confirmation"] == {"pending": 1}
    assert report.counters()["projected"]["built"] == 1


def test_a_provisional_committee_s_officer_is_confirmed_through_wsl_s_roster() -> None:
    """#722: the span build hands the confirmation WSL's committees, so an officer projected
    on the provisional org meets the one the chamber adopts on WSL's."""
    provisional = "provisional_committee_2027_28_senate_housing_and_local_government"
    inputs = replace(
        _inputs("2027-28"),
        committees=[
            {
                "biennium": "2027-28",
                "agency": "Senate",
                "committee_id": "500",
                "name": "Housing & Local Government",
            }
        ],
        caucus_officers=[_proposal(committee_name="Housing & Local Government")],
        journal_officers=[
            _adoption(
                journal="sj_27_001",
                biennium="2027-28",
                adopted_on=WA_TERMS.start("2027-28"),
                committee_name="Housing & Local Government",
            )
        ],
    )
    report = OfficerReport()
    families = build_families(
        inputs, current_biennium="2027-28", as_of=ALL_DUE, officer_report=report
    )
    chairs = {(s.kind, s.discriminator) for s in families[SOURCE] if "chair" in s.kind}
    assert chairs == {(KIND_COMMITTEE_CHAIR_ELECT, provisional), (KIND_COMMITTEE_CHAIR, "500")}
    assert report.projected.counters()["confirmation"] == {"confirmed": 1}


def test_no_proposal_builds_no_projected_officer() -> None:
    families = build_families(_projected_inputs(), current_biennium=CURRENT, as_of=ALL_DUE)
    assert not [s for s in families[SOURCE] if s.kind == KIND_COMMITTEE_CHAIR_ELECT]


# --- #717: the flip's seatless ghost ------------------------------------------------------

KILDUFF, JACOBSEN, TORRES = "20753", "31528", "34047"
SITTING = [str(n) for n in range(1, 20)]
NEWCOMERS = [f"9{n}" for n in range(5)]
FLIP_BIENNIUMS = ("2019-20", "2021-22", "2023-24", "2025-26", "2027-28")
EVE = date(2027, 1, 10)


def _house_row(member_id: str, biennium: str, **over) -> dict:
    return _sponsor(member_id, biennium, agency="House", district="28", **over)


def _house_seat(member_id: str, frm: date, to: date | None, *, current: str) -> TenureSpan:
    return TenureSpan(
        member_id=member_id,
        kind=KIND_HOUSE,
        discriminator="ld-28-position-1",
        start_biennium=term_biennium_on(frm),
        end_biennium=term_biennium_on(to) if to else current,
        valid_from=frm,
        valid_to=to,
        is_active=to is None,
        terms=WA_TERMS,
    )


def _flip_inputs() -> SpanInputs:
    """The 2027-28 flip as #451 rehearsed it, in miniature. WSL's 2027-28 committee rosters are
    2025-26's carried forward, so the newcomers sit on none: coverage 20/27 = 0.74, under the
    floor, while 2025-26 clears it (21/22). Kilduff left in 2020 and is listed every biennium
    since; Jacobsen lost in 2026 and is carried forward on her committees; Torres is a senator
    off the carried-forward rosters (her LD8 seat is an operator event, out of this frame)."""
    sponsors, committees = [], []
    for b in FLIP_BIENNIUMS:
        for m in [*SITTING, JACOBSEN]:
            sponsors.append(_house_row(m, b))
            committees.append(_committee_member(m, b))
        sponsors.append(_house_row(KILDUFF, b))
        sponsors.append(_sponsor(TORRES, b, district="15", party="R"))
        if b <= "2025-26":
            committees.append(_committee_member(TORRES, b))
    committees.append(_committee_member(KILDUFF, "2019-20"))
    sponsors += [_house_row(m, "2027-28") for m in NEWCOMERS]
    return SpanInputs(
        sponsors=sponsors,
        committee_members=committees,
        events=[SuccessionEvent(JACOBSEN, "departed", EVE)],
    )


def _flip_house(current: str) -> list[TenureSpan]:
    """The House family as the ballot builds it: no seat for Kilduff after 2020, Jacobsen's
    closing at the flip, the newcomers' opening on it."""
    first, flip = date(2019, 1, 14), date(2027, 1, 11)
    after = current == "2027-28"
    return [
        *(_house_seat(m, first, None, current=current) for m in SITTING),
        _house_seat(KILDUFF, first, date(2021, 1, 10), current=current),
        _house_seat(JACOBSEN, first, EVE if after else None, current=current),
        *((_house_seat(m, flip, None, current=current) for m in NEWCOMERS) if after else ()),
    ]


def _pinned_build(monkeypatch, *, pin: str | None, today: date) -> list[TenureSpan]:
    if pin:
        monkeypatch.setenv("USA_WA_BIENNIUM", pin)
    else:
        monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    current, as_of = current_biennium(today=today), as_of_date(today=today)
    return build_all_spans(
        without_future_bienniums(_flip_inputs(), current_biennium=current),
        current_biennium=current,
        as_of=as_of,
        extra_observations=NO_DEEPENING,
        house_spans=_flip_house(current),
    )


def _party(spans: list[TenureSpan], member_id: str) -> list[tuple]:
    return [
        (s.valid_from, s.valid_to)
        for s in spans
        if s.member_id == member_id and s.kind == KIND_PARTY
    ]


def _seatless_active_party(spans: list[TenureSpan]) -> set[str]:
    seated = {s.member_id for s in spans if s.kind in (KIND_HOUSE, KIND_SENATE) and s.is_active}
    return {s.member_id for s in spans if s.kind == KIND_PARTY and s.is_active} - seated


def test_the_flip_build_publishes_no_active_party_span_without_a_seat(monkeypatch, caplog) -> None:
    """#717: under the 2027-28 pin the stale screen is off (coverage under the floor), and
    Kilduff's 2027-28 listing re-opened her 2015 party span with no seat. The House family
    seats her nowhere that term, so the row is dropped and her span ends where production
    ends it today, at the 2019-20 term's last day."""
    with caplog.at_level("INFO"):
        spans = _pinned_build(monkeypatch, pin="2027-28", today=date(2026, 12, 13))
    assert any(r.getMessage() == "stale_exclusion_skipped_low_coverage" for r in caplog.records)
    [record] = [r for r in caplog.records if r.getMessage() == "stale_exclusion_seatless"]
    assert (record.biennium, record.member_ids, record.levelname) == ("2027-28", [KILDUFF], "INFO")
    assert _seatless_active_party(spans) == set()
    assert _party(spans, KILDUFF) == [(date(2019, 1, 14), date(2021, 1, 10))]
    assert sum(1 for s in spans if s.kind == KIND_PARTY and s.is_active) == 19 + 5 + 1


def test_the_eve_of_the_flip_builds_what_it_did(monkeypatch, caplog) -> None:
    """The 01-10 nightly (2025-26, coverage clears the floor): the stale screen already drops
    Kilduff, so the seat signal adds nothing, logs nothing (CR 3: the line names only what
    the seat excluded and the floor let through), and every span is the one it was."""
    with caplog.at_level("INFO"):
        spans = _pinned_build(monkeypatch, pin=None, today=EVE)
    assert not any(r.getMessage() == "stale_exclusion_seatless" for r in caplog.records)
    monkeypatch.setattr(spans_module, "seatless_exclusions", lambda *a, **k: set())
    assert _pinned_build(monkeypatch, pin=None, today=EVE) == spans
    assert _party(spans, KILDUFF) == [(date(2019, 1, 14), date(2021, 1, 10))]
    assert _party(spans, JACOBSEN) == [(date(2019, 1, 14), None)]


def test_the_flip_keeps_the_hazards_spans(monkeypatch) -> None:
    """Jacobsen is on the carried-forward committees, so the rule never reaches her: her
    `departed` closes her once, at the flip. Torres is Senate-listed: her row is her seat,
    and a missing House seat says nothing about her party."""
    spans = _pinned_build(monkeypatch, pin="2027-28", today=date(2026, 12, 13))
    assert _party(spans, JACOBSEN) == [(date(2019, 1, 14), EVE)]
    assert _party(spans, TORRES) == [(date(2019, 1, 14), None)]
    assert {s.member_id for s in spans if s.kind == KIND_SENATE and s.is_active} == {TORRES}


def test_history_s_seatless_appointee_keeps_its_party_span() -> None:
    """The scope is the current biennium. In history a House listing with no House seat and
    no committee is a mid-term appointee the ballot-built family can't seat (#717's ten,
    Carol Gregory 2015-16 among them), not a ghost: their party span stays."""
    sponsors = [_house_row(m, b) for m in SITTING for b in ("2013-14", "2015-16", CURRENT)]
    sponsors += [_house_row("21043", "2013-14"), _house_row("21043", "2015-16")]
    committees = [_committee_member(m, b) for m in SITTING for b in ("2013-14", "2015-16", CURRENT)]
    committees.append(_committee_member("21043", "2013-14"))
    spans = build_all_spans(
        SpanInputs(sponsors=sponsors, committee_members=committees, events=[]),
        current_biennium=CURRENT,
        as_of=ALL_DUE,
        extra_observations=NO_DEEPENING,
        house_spans=NO_HOUSE,
        stale_min_coverage=0.99,
    )
    assert _party(spans, "21043") == [(date(2013, 1, 14), date(2017, 1, 8))]


def test_an_operator_touched_seatless_member_keeps_the_row_their_event_dates(monkeypatch) -> None:
    """CR 1: the seat's exclusions join ``stale`` BEFORE the #145 exemption. A seatless ghost
    with an event in the current biennium keeps the row, so the overlay has a span to date:
    Kilduff's `departed` 2027-02-01 closes her party there instead of at 2021."""
    monkeypatch.setenv("USA_WA_BIENNIUM", "2027-28")
    current, as_of = current_biennium(today=date(2027, 3, 1)), as_of_date(today=date(2027, 3, 1))
    inputs = replace(
        _flip_inputs(),
        events=[SuccessionEvent(KILDUFF, "departed", date(2027, 2, 1))],
    )
    spans = build_all_spans(
        without_future_bienniums(inputs, current_biennium=current),
        current_biennium=current,
        as_of=as_of,
        extra_observations=NO_DEEPENING,
        house_spans=_flip_house(current),
    )
    assert _party(spans, KILDUFF)[-1][1] == date(2027, 2, 1)
