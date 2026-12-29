"""Conformed persons/orgs survivorship (#309): registry ⨝ staging, pure."""

import pandas as pd
import pytest

import usa_wa_pipeline.conformed.entities as mod
from usa_wa_adapter_legislature.roster_pdf.identity import identity_fold
from usa_wa_pipeline.conformed.entities import ORG_COLUMNS, org_rows, person_rows

CROSSWALK = [
    {
        "entity_id": "01A",
        "key_namespace": "usa_wa_legislature",
        "key_value": "27992",
        "merged_into": None,
    },
    {"entity_id": "01A", "key_namespace": "wa_pdc", "key_value": "7710", "merged_into": None},
    {
        "entity_id": "01A",
        "key_namespace": "usa_wa_legislature_roster",
        "key_value": "danawhitfield:2015",
        "merged_into": None,
    },
    {"entity_id": "01B", "key_namespace": "wa_pdc", "key_value": "999", "merged_into": None},
    {
        "entity_id": "01C",
        "key_namespace": "usa_wa_legislature",
        "key_value": "5",
        "merged_into": "01A",
    },
]

SPONSORS = [
    {"biennium": "2023-24", "member_id": "27992", "name": "Dana W. Whitfield", "agency": "House"},
    {"biennium": "2025-26", "member_id": "27992", "name": "Dana Whitfield", "agency": "House"},
]
ROSTER = [
    {"year": 2015, "name": "Dana Whitfield", "district": 14, "chamber": "house"},
    {"year": 2025, "name": "Dana Whitfield-Lee", "district": 14, "chamber": "house"},
]
PDC = [{"person_id": "999", "filer_name": "DOE JANE", "election_year": 2024}]


def test_person_survivorship_roster_over_wsl_over_pdc(monkeypatch) -> None:

    monkeypatch.setattr(mod, "identity_fold", lambda name: "danawhitfield")
    rows = person_rows(CROSSWALK, sponsors=SPONSORS, roster=ROSTER, pdc=PDC)
    by_id = {r["entity_id"]: r for r in rows}
    # merged-away entities do not appear as conformed persons
    assert set(by_id) == {"01A", "01B"}
    # roster (latest revision-year name) wins over WSL
    assert by_id["01A"]["name_full"] == "Dana Whitfield-Lee"
    assert by_id["01A"]["name_source"] == "roster"
    # PDC-only person falls back to the (title-cased) filer name
    assert by_id["01B"]["name_source"] == "pdc"


def test_person_wsl_fallback_uses_latest_biennium() -> None:
    crosswalk = [c for c in CROSSWALK if c["key_namespace"] != "usa_wa_legislature_roster"]
    rows = person_rows(crosswalk, sponsors=SPONSORS, roster=[], pdc=PDC)
    by_id = {r["entity_id"]: r for r in rows}
    assert by_id["01A"]["name_full"] == "Dana Whitfield"
    assert by_id["01A"]["name_source"] == "wsl"


ORG_CROSSWALK = [
    {
        "entity_id": "02A",
        "key_namespace": "usa_wa_legislature",
        "key_value": "1754",
        "merged_into": None,
    },
]
COMMITTEES = [
    {
        "biennium": "2023-24",
        "committee_id": "1754",
        "agency": "House",
        "name": "Ag",
        "long_name": "Agriculture",
        "acronym": "AG",
        "phone": None,
    },
    {
        "biennium": "2025-26",
        "committee_id": "1754",
        "agency": "House",
        "name": "Ag & Water",
        "long_name": "Agriculture & Water",
        "acronym": "AGW",
        "phone": None,
    },
]


def test_org_rows_take_latest_biennium_attributes() -> None:
    rows = org_rows(ORG_CROSSWALK, committees=COMMITTEES, meetings=[], current_biennium="2025-26")
    [row] = rows
    assert row["entity_id"] == "02A"
    assert row["name"] == "Ag & Water"
    assert row["long_name"] == "Agriculture & Water"
    assert row["agency"] == "House"
    assert row["first_biennium"] == "2023-24"
    assert row["last_biennium"] == "2025-26"


def test_org_rows_meeting_derived_fallback() -> None:
    crosswalk = [
        {
            "entity_id": "02B",
            "key_namespace": "usa_wa_legislature",
            "key_value": "-5",
            "merged_into": None,
        }
    ]
    meetings = [
        {
            "committee_id": "-5",
            "committee_agency": "Joint",
            "committee_name": "JLARC",
            "meeting_window": "2023-01-01:2024-12-31",
        }
    ]
    [row] = org_rows(crosswalk, committees=[], meetings=meetings, current_biennium="2025-26")
    assert row["name"] == "JLARC"
    assert row["agency"] == "Joint"


def test_org_rows_structural_branch_uses_verbatim_vocabulary() -> None:
    """CR 31g: the chambers/legislature/parties take their names and types from
    STRUCTURAL_ORGS, not from any attested wire."""
    crosswalk = [
        {
            "entity_id": "03A",
            "key_namespace": "usa_wa_legislature",
            "key_value": "usa_wa_house",
            "merged_into": None,
        },
    ]
    [row] = org_rows(crosswalk, committees=COMMITTEES, meetings=[], current_biennium="2025-26")
    assert row["name"] == "Washington State House of Representatives"
    assert row["org_type"] == "chamber"
    assert row["first_biennium"] is None


def test_org_rows_drop_tombstoned_entities() -> None:
    """A tombstoned id is never published under its own ULID.

    #366 narrowed what this test may assert. It used to demand the row vanish
    ENTIRELY, which encoded the drop that cost Denny Heck his name: the keys go
    to the survivor now, so a merge whose survivor is otherwise keyless
    publishes under the survivor's id. What the guard is actually for — that
    the retired id stops being addressable — is unchanged, and stated directly.
    """
    merged = [dict(ORG_CROSSWALK[0], merged_into="09Z")]
    rows = org_rows(merged, committees=COMMITTEES, meetings=[], current_biennium="2025-26")
    assert [r["entity_id"] for r in rows] == ["09Z"]
    assert not [r for r in rows if r["entity_id"] == "02A"]


# --- #364: a blank is not a name -------------------------------------------
#
# `GetSponsors` returns a name-blanked STUB for a superseded / departed (member,
# chamber-tenure): a real `Id`, `Name` a single space, no first/last, no
# district, no party. The canonical path has always screened those
# (`member_rows.is_person`); the conformed survivorship did not, so four
# sitting legislators published `' '` as their legal name — found downstream by
# power-map#497, not here.

STUB = {
    "biennium": "2027-28",
    "member_id": "27992",
    "name": " ",
    "first_name": None,
    "last_name": None,
    "agency": "House",
}


def test_a_name_blanked_wsl_stub_never_wins_the_name() -> None:
    """The departed-member stub is the LATEST attestation and still loses.

    Newest-attestation-wins is a rule about names; a stub carries none, so it
    is not an attestation to be newest among. This is Tim Sheldon's shape
    exactly — real names through 2021-22, a blank in 2023-24 — and Robert
    Sutherland's and Simon Sefzik's; all three published as `' '`.
    """
    crosswalk = [c for c in CROSSWALK if c["key_namespace"] != "usa_wa_legislature_roster"]
    rows = person_rows(crosswalk, sponsors=[*SPONSORS, STUB], roster=[], pdc=PDC)
    by_id = {r["entity_id"]: r for r in rows}
    assert by_id["01A"]["name_full"] == "Dana Whitfield"
    assert by_id["01A"]["name_source"] == "wsl"


def test_a_row_flagged_stub_never_wins_the_name() -> None:
    """#755: the flag is the rule, not the blank. A flagged row is no attestation even with a
    name in it, so the newest NAMED listing still names the person."""
    crosswalk = [c for c in CROSSWALK if c["key_namespace"] != "usa_wa_legislature_roster"]
    flagged = {**STUB, "name": "Not A Name", "stub": True}
    rows = person_rows(crosswalk, sponsors=[*SPONSORS, flagged], roster=[], pdc=PDC)
    by_id = {r["entity_id"]: r for r in rows}
    assert by_id["01A"]["name_full"] == "Dana Whitfield"


def test_a_blank_is_absent_not_a_name() -> None:
    """With nothing but stubs, the person has NO name — null, never `' '`.

    Null is the honest reading and the one the #490 contract needs: a consumer
    applying a producer-owned legal name naively must not be handed whitespace.
    """
    crosswalk = [c for c in CROSSWALK if c["key_namespace"] == "usa_wa_legislature"]
    [row] = person_rows(crosswalk, sponsors=[STUB], roster=[], pdc=[])
    assert row["name_full"] is None
    assert row["name_source"] is None


def test_a_blank_roster_or_pdc_name_falls_through_to_the_next_source() -> None:
    """Survivorship skips a blank rather than stopping at it.

    The bug was WSL's, but precedence is a chain: a blank winning at any link
    would publish whitespace just the same, so all three clean identically.
    """
    roster = [{"year": 2025, "name": "  ", "district": 14, "chamber": "house"}]
    pdc = [{"person_id": "999", "filer_name": " ", "election_year": 2024}]
    rows = person_rows(CROSSWALK, sponsors=SPONSORS, roster=roster, pdc=pdc)
    by_id = {r["entity_id"]: r for r in rows}
    assert by_id["01A"]["name_source"] == "wsl"  # roster blank → next link
    assert by_id["01B"]["name_full"] is None  # PDC blank → no name at all


def test_a_pandas_null_is_absent_not_the_string_nan() -> None:
    """CR 1: `person_rows` reads pandas records, where a null in a non-object
    column arrives as float NaN. `str(nan)` is `'nan'` — a name, as far as
    everything downstream is concerned, and exactly the silent-wrong-name shape
    #364 exists to end. Today's name columns are VARCHAR so this cannot fire;
    what it must never do is fire QUIETLY if that changes."""
    crosswalk = [c for c in CROSSWALK if c["key_namespace"] == "usa_wa_legislature"]
    # CR 9: all three of pandas' nulls, not just the float one. `pd.NA` broke the
    # first cut of this guard outright — `pd.NA != pd.NA` is `pd.NA`, and its
    # truth value RAISES — so a fix aimed at one silent wrong name had bought an
    # uncaught abort of the whole nightly build in its place.
    for null in (float("nan"), pd.NA, pd.NaT):
        sponsors = [dict(STUB, name=null, biennium="2029-30")]
        [row] = person_rows(crosswalk, sponsors=sponsors, roster=[], pdc=[])
        assert row["name_full"] is None, null


def test_a_published_name_is_trimmed(monkeypatch) -> None:
    """Real names arrive with trailing whitespace too — `'Marlo Braun '` from
    WSL, `'MICHAEL JAMES BAUMGARTNER '` from PDC. The stored name is the name."""
    monkeypatch.setattr(mod, "identity_fold", lambda name: "danawhitfield")
    roster = [{"year": 2025, "name": " Dana Whitfield-Lee ", "district": 14, "chamber": "house"}]
    pdc = [{"person_id": "999", "filer_name": "DOE JANE ", "election_year": 2024}]
    by_id = {r["entity_id"]: r for r in person_rows(CROSSWALK, sponsors=[], roster=roster, pdc=pdc)}
    assert by_id["01A"]["name_full"] == "Dana Whitfield-Lee"
    assert by_id["01B"]["name_full"] == "Doe Jane"


def test_org_names_get_the_same_blank_screen(monkeypatch) -> None:
    """CR 5: the same defect class one function over. A committee wire has never
    answered blank — measured zero across `stg_wsl_committees` and
    `stg_wsl_meetings` on the 2026-09-10 archive — but `organizations.name` is
    published under the same producer-owns-the-name contract as a person's, and
    nothing screened it. A no-op on today's corpus, by construction."""
    committees = [
        dict(COMMITTEES[0], biennium="2025-26", name=" ", long_name=" Agriculture ", acronym="AG  ")
    ]
    [row] = org_rows(ORG_CROSSWALK, committees=committees, meetings=[], current_biennium="2025-26")
    assert row["name"] is None
    assert row["long_name"] == "Agriculture"
    # the acronym is deliberately NOT screened — CR 8, held
    assert row["acronym"] == "AG  "

    meetings = [{"committee_id": "-5", "committee_agency": "Joint", "committee_name": "  "}]
    crosswalk = [dict(ORG_CROSSWALK[0], entity_id="02B", key_value="-5")]
    [ref_row] = org_rows(crosswalk, committees=[], meetings=meetings, current_biennium="2025-26")
    assert ref_row["name"] is None


# --- #366: a merge re-points, it does not delete ----------------------------
#
# The published crosswalk's tombstone is its only re-point signal, and two of
# the three conformed consumers already say so out loud: `spans.entity_index`
# ("an assignment must follow a merge rather than vanish with it") and
# `citations._key_index` both resolve to the survivor. `_live_entities` alone
# dropped the loser's rows, so the FIRST real merge (Denny Heck, #366) moved his
# 1977-85 party span and his roster citation onto the survivor and left the name
# behind — `persons` went from publishing "Dennis L. Heck" on one entity to
# publishing no name at all.

MERGED_CROSSWALK = [
    {
        "entity_id": "01WSL",
        "key_namespace": "usa_wa_legislature",
        "key_value": "31656",
        "merged_into": None,
    },
    {
        "entity_id": "01ROSTER",
        "key_namespace": "usa_wa_legislature_roster",
        "key_value": "danawhitfield:1977",
        "merged_into": "01WSL",
    },
]


def test_a_merged_entitys_keys_belong_to_the_survivor(monkeypatch) -> None:
    """The survivor is named by the loser's roster key, not left nameless."""
    monkeypatch.setattr(mod, "identity_fold", lambda name: "danawhitfield")
    roster = [{"year": 1977, "name": "Dana Whitfield", "district": 17, "chamber": "house"}]
    rows = person_rows(MERGED_CROSSWALK, sponsors=[], roster=roster, pdc=[])
    assert [r["entity_id"] for r in rows] == ["01WSL"]
    assert rows[0]["name_full"] == "Dana Whitfield"
    assert rows[0]["name_source"] == "roster"


def test_a_merge_chain_resolves_to_the_last_survivor(monkeypatch) -> None:
    """A→B→C: the name lands on C. The merge verb refuses a tombstoned survivor
    so a cycle cannot arise, but the walk is bounded the way the other two
    consumers bound theirs."""
    monkeypatch.setattr(mod, "identity_fold", lambda name: "danawhitfield")
    # CR 13: `merged_into` is a property of the ENTITY, so every row of an
    # entity carries the same value — `registry_read` cannot emit `01WSL` as
    # live on one row and tombstoned on another. The first cut of this test did
    # exactly that, and a chain test built on input the registry cannot produce
    # is not evidence that chains resolve.
    chain = [
        {**MERGED_CROSSWALK[0], "merged_into": "01FINAL"},
        MERGED_CROSSWALK[1],
        {
            "entity_id": "01FINAL",
            "key_namespace": "usa_wa_legislature",
            "key_value": "999",
            "merged_into": None,
        },
    ]
    roster = [{"year": 1977, "name": "Dana Whitfield", "district": 17, "chamber": "house"}]
    rows = person_rows(chain, sponsors=[], roster=roster, pdc=[])
    assert [r["entity_id"] for r in rows] == ["01FINAL"]
    assert rows[0]["name_full"] == "Dana Whitfield"


def test_org_rows_follow_a_merge_too() -> None:
    """Same function, same rule: a merged committee's attributes are the
    survivor's."""
    crosswalk = [
        {
            "entity_id": "02NEW",
            "key_namespace": "usa_wa_legislature",
            "key_value": "9999",
            "merged_into": None,
        },
        dict(ORG_CROSSWALK[0], merged_into="02NEW"),
    ]
    [row] = org_rows(crosswalk, committees=COMMITTEES, meetings=[], current_biennium="2025-26")
    assert row["entity_id"] == "02NEW"
    assert row["name"] == "Ag & Water"


# --- published names carry no tenure annotation (usa-wa#378) ------------------

KREIDLER_NOTE = (
    "Myron “Mike” Kreidler (On leave of absence for military duty Jan. 8, 1991 to April 18, 1991)"
)


def test_a_roster_tenure_note_is_not_published_as_a_name() -> None:
    """The roster prints service facts inside the name column; `name_full` is a name.

    #378's prerequisite. This row's entity is one of the 17 roster/member-id
    duplicates, and merging it makes the ROSTER name win survivorship — so
    without this screen a leave-of-absence note becomes the published legal name
    of a live, power-map-resolved legislator. That is the #364 shape exactly, and
    power-map#497 is how #364 was found: downstream, in a consumer.

    The fold is asserted alongside on purpose. The note is stripped for
    *publication* only — `identity_fold` already ignored it, so the row is still
    located by the same registry key and no identity moves. A screen that
    changed the fold would re-key the person, which is the one thing this must
    not do.
    """
    crosswalk = [
        {
            "entity_id": "01K",
            "key_namespace": "usa_wa_legislature_roster",
            "key_value": "myronkreidler:1977",
            "merged_into": None,
        }
    ]
    roster = [{"year": 1977, "name": KREIDLER_NOTE, "district": 2, "chamber": "house"}]

    [row] = person_rows(crosswalk, sponsors=[], roster=roster, pdc=[])

    assert row["name_full"] == "Myron “Mike” Kreidler"
    assert row["name_source"] == "roster"


def test_a_marital_print_form_is_left_alone() -> None:
    """Whether she is published under her husband's name is an editorial call
    (#378 follow-on 2), so the screen does not quietly make it. Pinned here
    because the tempting fix — reusing `strip_non_name_parts` — would answer it
    by accident, and answer it wrong: it yields `Irwin LeCocq` for Mary."""
    crosswalk = [
        {
            "entity_id": "01R",
            "key_namespace": "usa_wa_legislature_roster",
            "key_value": "bellereeves:1923",
            "merged_into": None,
        }
    ]
    roster = [
        {"year": 1923, "name": "Belle (Mrs. Frank) Reeves", "district": 1, "chamber": "house"}
    ]

    [row] = person_rows(crosswalk, sponsors=[], roster=roster, pdc=[])

    assert row["name_full"] == "Belle (Mrs. Frank) Reeves"


# --- a name that is ALL annotation is absent, not blank (CR 151) --------------

ALL_NOTE = "(Resgnd Dec. 31, 1982)"


def test_an_all_annotation_roster_name_publishes_no_name() -> None:
    """Stripping must not turn a name into `''` — #364's shape, not a fix for it.

    Reachable, not theoretical: `identity_fold(ALL_NOTE)` is `''`, so a roster
    key of `:<year>` selects this row and publishes `name_full=''` with
    `name_source='roster'` — which `dbt/tests/persons_named.sql` fails the
    nightly build on. The roster branch is the one source whose selection does
    not guard on truthiness (`if fold in roster_latest` then takes `[1]`), so it
    is where an emptied name actually lands.
    """
    crosswalk = [
        {
            "entity_id": "01Z",
            "key_namespace": "usa_wa_legislature_roster",
            "key_value": ":1900",
            "merged_into": None,
        }
    ]
    roster = [{"year": 1900, "name": ALL_NOTE, "district": 1, "chamber": "house"}]

    [row] = person_rows(crosswalk, sponsors=[], roster=roster, pdc=[])

    assert row["name_full"] is None
    assert row["name_source"] is None


def test_display_name_returns_absent_not_blank() -> None:
    """`_display_name` extends `_name`, so it owes `_name`'s contract: a name or
    None, never `''`. The WSL and PDC call sites happen to guard on truthiness
    and so survive a blank today; that is incidental, and a future site written
    as `is not None` would republish #364."""
    assert mod._display_name(ALL_NOTE) is None
    assert mod._display_name("   ") is None
    assert mod._display_name(None) is None
    assert mod._display_name("Patty Murray") == "Patty Murray"


# --- a published name carries no seat designator (usa-wa#367) -----------------

#: The roster's position designator for the split districts, printed into the
#: name cell: LD-19 and LD-39, positions A and B. 8 rows of 3,134 carry one.
WYNNE_SUFFIX = "John Wynne – 39A"


def test_a_roster_seat_suffix_is_not_published_as_a_name() -> None:
    """`– 39A` is #229's Position signal, not part of the person's name.

    power-map#499 found these downstream: 8 of the applier's 26 person-name
    disagreements were this artifact rather than a real difference, and the only
    consumer-side answer to a parse artifact is a hand-written curation overlay
    asserting a name that is properly the producer's.

    Not a new screen. `strip_position_suffix` has existed since CR #88 and its
    docstring says it is public *"so the display-name minter shares one
    definition of what counts as seat metadata"* — the display-name minter never
    called it. This is the wiring, not the rule.
    """
    crosswalk = [
        {
            "entity_id": "01W",
            "key_namespace": "usa_wa_legislature_roster",
            "key_value": "johnwynne:1963",
            "merged_into": None,
        }
    ]
    roster = [{"year": 1963, "name": WYNNE_SUFFIX, "district": 39, "chamber": "house"}]

    [row] = person_rows(crosswalk, sponsors=[], roster=roster, pdc=[])

    assert row["name_full"] == "John Wynne"
    assert row["name_source"] == "roster"


def test_the_seat_suffix_screen_does_not_move_the_fold() -> None:
    """Same separation the tenure-note screen keeps (#378): publication only.

    `identity_fold` runs `clean_name`, which already applies
    `strip_position_suffix`, so the row is located by the same registry key
    either way. A screen that changed the fold would re-key eight people — which
    for a dataset power-map anchors on is the one outcome worse than the wrong
    name.
    """
    assert identity_fold(WYNNE_SUFFIX) == identity_fold("John Wynne")


def test_a_note_and_a_suffix_on_one_name_both_go() -> None:
    """Order matters, so it is pinned.

    The suffix pattern anchors on end-of-string, so a name carrying both — the
    roster prints `Bob Basich – 19B` and prints tenure notes — only loses the
    suffix once the note that follows it is gone. Stripping in the other order
    leaves `Bob Basich – 19B` published.
    """
    assert mod._display_name("Bob Basich – 19B (Resgnd Dec. 31, 1982)") == "Bob Basich"


def test_a_name_that_is_only_a_suffix_is_absent_not_blank() -> None:
    """CR 151's lesson, applied to the second screen rather than relearned."""
    assert mod._display_name("– 19B") is None


def _org(entity_id: str, committee_id: str) -> dict:
    return {
        "entity_id": entity_id,
        "key_namespace": "usa_wa_legislature",
        "key_value": committee_id,
        "merged_into": None,
    }


def _meeting(committee_id: str, window: str) -> dict:
    return {
        "committee_id": committee_id,
        "committee_agency": "Joint",
        "committee_name": "JLARC",
        "meeting_window": window,
    }


def test_active_is_the_last_published_column() -> None:
    """#428 is additive: `active` is appended, so a positional reader of 1.0.0's
    eight columns still reads them where they were."""
    assert ORG_COLUMNS[-1] == "active"
    assert mod.ORG_SCHEMA["active"] == "BOOLEAN"


def test_a_committee_is_active_iff_the_current_biennium_attests_it() -> None:
    """The committees-roster wire is the attestation. Prod, 2026-09-28: this rule
    and canonical's `active` agreed on all 186 committees (34 active, 152 not)."""
    [row] = org_rows(ORG_CROSSWALK, committees=COMMITTEES, meetings=[], current_biennium="2025-26")
    assert row["active"] is True

    [row] = org_rows(ORG_CROSSWALK, committees=COMMITTEES, meetings=[], current_biennium="2027-28")
    assert row["active"] is False


def test_a_meeting_derived_body_is_active_iff_it_met_this_biennium() -> None:
    """Joint/`Other` bodies (#39) have no roster wire, only meetings — so the
    same rule on the one wire they have. Canonical never demoted them."""
    crosswalk = [_org("02B", "-5"), _org("02C", "-4")]
    meetings = [
        _meeting("-5", "2023-01-01:2024-12-31"),
        _meeting("-5", "2025-01-01:2026-12-31"),
        _meeting("-4", "2023-01-01:2024-12-31"),
    ]
    rows = org_rows(crosswalk, committees=[], meetings=meetings, current_biennium="2025-26")
    assert {r["entity_id"]: r["active"] for r in rows} == {"02B": True, "02C": False}


def test_a_filing_window_names_its_biennium_by_the_filing_calendar() -> None:
    """#597: meetings windows are filing windows, which open on the first Monday in December
    of the year BEFORE the biennium. 2024-12-02:2026-12-06 is 2025-26, not 2023-24, and
    2026-12-07:2028-12-03 is 2027-28. The calendar-year windows archived before #597 still
    name the same biennium as they always did."""
    crosswalk = [_org("02B", "-5"), _org("02C", "-4"), _org("02D", "-3")]
    meetings = [
        _meeting("-5", "2024-12-02:2026-12-06"),
        _meeting("-4", "2026-12-07:2028-12-03"),
        _meeting("-3", "2025-01-01:2026-12-31"),
    ]
    rows = org_rows(crosswalk, committees=[], meetings=meetings, current_biennium="2025-26")
    assert {r["entity_id"]: r["active"] for r in rows} == {"02B": True, "02C": False, "02D": True}
    rows = org_rows(crosswalk, committees=[], meetings=meetings, current_biennium="2027-28")
    assert {r["entity_id"]: r["active"] for r in rows} == {
        "02B": False,
        "02C": True,
        "02D": False,
    }


def test_a_meeting_window_that_does_not_parse_attests_nothing() -> None:
    """The window is our own resource id, but a malformed one must not abort the
    nightly build: it simply attests no biennium."""
    rows = org_rows(
        [_org("02B", "-5")],
        committees=[],
        meetings=[_meeting("-5", "not-a-window")],
        current_biennium="2025-26",
    )
    assert rows[0]["active"] is False


def _named(committee_id: str, window: str, name: str | None, agency: str = "Joint") -> dict:
    return dict(_meeting(committee_id, window), committee_name=name, committee_agency=agency)


@pytest.mark.parametrize("newest_first", [False, True])
def test_a_meeting_derived_body_takes_its_newest_windows_name(newest_first: bool) -> None:
    """#797: staging yields windows oldest first, and the first ref used to win, so
    archiving an older window would have put a renamed body back to its old name. The
    agency comes from the same ref as the name."""
    meetings = [
        _named("13945", "2021-01-01:2022-12-31", "Energy Supply", agency="Other"),
        _named("13945", "2023-01-01:2024-12-31", "Energy Resilience"),
    ]
    if newest_first:
        meetings.reverse()
    [row] = org_rows(
        [_org("02B", "13945")], committees=[], meetings=meetings, current_biennium="2025-26"
    )
    assert (row["name"], row["agency"]) == ("Energy Resilience", "Joint")


def test_a_blank_ref_never_outranks_a_named_one() -> None:
    """#364's rule, one wire over: newest wins only among refs that carry a name."""
    meetings = [
        _named("-5", "2023-01-01:2024-12-31", "JLARC"),
        _named("-5", "2024-12-02:2026-12-06", "  "),
        _named("-5", "2026-12-07:2028-12-03", None),
    ]
    [row] = org_rows(
        [_org("02B", "-5")], committees=[], meetings=meetings, current_biennium="2025-26"
    )
    assert row["name"] == "JLARC"


def test_a_window_that_does_not_parse_never_names_a_body_over_one_that_does() -> None:
    meetings = [
        _named("-5", "2023-01-01:2024-12-31", "JLARC"),
        _named("-5", "not-a-window", "Stale"),
    ]
    [row] = org_rows(
        [_org("02B", "-5")], committees=[], meetings=meetings, current_biennium="2025-26"
    )
    assert row["name"] == "JLARC"


def test_a_merged_body_takes_the_newest_name_over_all_its_ids() -> None:
    """A roster committee already reads its newest row over every id it holds."""
    meetings = [
        _named("-5", "2023-01-01:2024-12-31", "Old id"),
        _named("-6", "2024-12-02:2026-12-06", "New id"),
    ]
    [row] = org_rows(
        [_org("02B", "-5"), _org("02B", "-6")],
        committees=[],
        meetings=meetings,
        current_biennium="2025-26",
    )
    assert row["name"] == "New id"


def test_a_structural_org_takes_active_from_the_vocabulary() -> None:
    """A historical party stays inactive whatever biennium it is; a chamber stays
    active. Neither is attested by a wire."""
    crosswalk = [_org("03A", "usa_wa_house"), _org("03B", "party-populist")]
    rows = org_rows(crosswalk, committees=[], meetings=[], current_biennium="2025-26")
    assert {r["entity_id"]: r["active"] for r in rows} == {"03A": True, "03B": False}


def test_a_pinned_past_biennium_still_reads_its_committees_active() -> None:
    """CR 2: `active` is "attested in the current biennium", not "the newest
    attestation is current". Under a `USA_WA_BIENNIUM` pin to 2023-24 (a scoped
    rebuild), that biennium's spans stay open, so a committee attested then must
    read active too, or INV1 fails the build on a committee that was live."""
    [row] = org_rows(ORG_CROSSWALK, committees=COMMITTEES, meetings=[], current_biennium="2023-24")
    assert row["active"] is True
    assert row["last_biennium"] == "2025-26"


def test_a_succeeded_predecessor_reads_inactive_though_it_met_this_biennium() -> None:
    """INV2, derived (#447). Civic Health: 35341 met in 2025-26 and expired in
    January 2026 when SCR 8406 re-established it as 36500 — "met this biennium"
    kept it `active=true` until the 2027-01-01 rollover (power-map#592). Its
    `succeeded_by` link is the fact the meeting wire cannot carry."""
    crosswalk = [_org("04A", "35341"), _org("04B", "36500")]
    meetings = [
        _meeting("35341", "2025-01-01:2026-12-31"),
        _meeting("36500", "2025-01-01:2026-12-31"),
    ]
    rows = org_rows(
        crosswalk,
        committees=[],
        meetings=meetings,
        current_biennium="2025-26",
        retired={"04A"},
    )
    assert {r["entity_id"]: r["active"] for r in rows} == {"04A": False, "04B": True}


def test_a_retired_committee_reads_inactive_on_a_current_roster_too() -> None:
    """The same rule on the roster branch: a link outranks a back-stamped
    attestation (WSL stamps a re-keyed id onto the biennium before the rename)."""
    [row] = org_rows(
        ORG_CROSSWALK,
        committees=COMMITTEES,
        meetings=[],
        current_biennium="2025-26",
        retired={ORG_CROSSWALK[0]["entity_id"]},
    )
    assert row["active"] is False


# --- an adjudicated split names each side from its own rows (#525) ------------


def _roster_key(entity_id: str, key_value: str) -> dict:
    return {
        "entity_id": entity_id,
        "key_namespace": "usa_wa_legislature_roster",
        "key_value": key_value,
        "merged_into": None,
    }


def _roster_row(year: int, name: str, district: int = 32) -> dict:
    return {"year": year, "name": name, "district": district, "chamber": "house"}


def test_a_widow_split_names_him_from_his_rows_and_her_from_hers() -> None:
    """Survivorship was keyed by fold, so both sides of a split read the fold's newest
    row: his entity published her printed form. Each side now reads its own rows."""
    crosswalk = [_roster_key("01H", "juriebsmith:1941"), _roster_key("01W", "juriebsmith:1943")]
    roster = [
        _roster_row(1941, "Jurie B. Smith"),
        _roster_row(1943, "Jurie B. Smith"),
        _roster_row(1943, "Mrs. Jurie B. Smith"),
        _roster_row(1945, "Mrs. Jurie B.(Nettie Luella) Smith"),
    ]

    by_id = {r["entity_id"]: r for r in person_rows(crosswalk, sponsors=[], roster=roster, pdc=[])}

    assert by_id["01H"]["name_full"] == "Jurie B. Smith"
    assert by_id["01W"]["name_full"] == "Mrs. Jurie B.(Nettie Luella) Smith"


def test_a_year_split_names_each_side_from_its_own_rows() -> None:
    """The latent half of the same defect: the two Elmer E. Johnstons print alike today,
    which is all that hid it. A printed difference must stay on its own side."""
    crosswalk = [
        _roster_key("01E", "elmerejohnston:1899"),
        _roster_key("01F", "elmerejohnston:1947"),
    ]
    roster = [
        _roster_row(1899, "Elmer E. Johnston", 44),
        _roster_row(1947, "Hon. Elmer E. Johnston", 6),
    ]

    by_id = {r["entity_id"]: r for r in person_rows(crosswalk, sponsors=[], roster=roster, pdc=[])}

    assert by_id["01E"]["name_full"] == "Elmer E. Johnston"
    assert by_id["01F"]["name_full"] == "Hon. Elmer E. Johnston"


def _roster_key(entity_id: str, key_value: str) -> dict:
    return {
        "entity_id": entity_id,
        "key_namespace": "usa_wa_legislature_roster",
        "key_value": key_value,
        "merged_into": None,
    }


def test_a_president_who_never_sat_is_named_from_the_officers_table() -> None:
    """#479: nine Presidents of the Senate have no member row to name them; the same
    members PDF prints them in its officers table, so the name is the roster's."""
    crosswalk = [_roster_key("01H", "mehay:1909")]
    officers = [{"year": 1909, "order": 1, "name": "M. E. Hay", "title": "Lt. Governor"}]
    [row] = person_rows(crosswalk, sponsors=[], roster=[], pdc=[], officers=officers)
    assert (row["name_full"], row["name_source"]) == ("M. E. Hay", "roster")


def test_a_member_row_still_names_a_president_who_sat() -> None:
    """The officers table is a fallback: a legislator keeps the name their member rows give,
    so no published person changes."""
    crosswalk = [_roster_key("01S", "johnjamessmith:1899")]
    roster = [{"year": 1899, "name": "John James Smith", "district": 24, "chamber": "senate"}]
    officers = [{"year": 1903, "order": 1, "name": "Dr. John James Smith", "title": "President"}]
    [row] = person_rows(crosswalk, sponsors=[], roster=roster, pdc=[], officers=officers)
    assert row["name_full"] == "John James Smith"


def test_a_provisional_committee_is_a_committee_that_is_never_active() -> None:
    """#722: a caucus named it before the chamber adopted it. Named as proposed, inactive by
    declaration, and with no biennium: WSL's roster never listed it, not even once WSL lists
    the adopted committee of the same name, which is its own org."""
    provisional = "provisional_committee_2027_28_house_local_government_and_housing"
    adopted = {
        "committee_id": "36600",
        "biennium": "2027-28",
        "name": "Local Government & Housing",
        "agency": "House",
    }
    rows = org_rows(
        [_org("05A", provisional), _org("05B", "36600")],
        committees=[adopted],
        meetings=[],
        current_biennium="2027-28",
    )
    assert rows[0] == {
        "entity_id": "05A",
        "name": "Local Government & Housing (proposed)",
        "long_name": None,
        "acronym": None,
        "agency": "House",
        "org_type": "committee",
        "first_biennium": None,
        "last_biennium": None,
        "active": False,
    }
    assert (rows[1]["name"], rows[1]["active"]) == ("Local Government & Housing", True)


def test_a_wsl_listing_outranks_a_provisional_declaration() -> None:
    """A provisional committee is linked, never merged (#444); were one merged all the same,
    the survivor is the committee WSL lists, not a proposal with live members."""
    provisional = "provisional_committee_2027_28_house_local_government_and_housing"
    listed = {
        "committee_id": "36600",
        "biennium": "2027-28",
        "name": "Local Government & Housing",
        "agency": "House",
    }
    [row] = org_rows(
        [_org("05A", provisional), _org("05A", "36600")],
        committees=[listed],
        meetings=[],
        current_biennium="2027-28",
    )
    assert (row["name"], row["active"]) == ("Local Government & Housing", True)
