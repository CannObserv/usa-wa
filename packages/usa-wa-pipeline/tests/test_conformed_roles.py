"""Roles and seats as deterministic structural keys (#309 part 2, increment 4).

A Role is a named slot in an Organization; an Assignment binds one in time
(ONTOLOGY.md § 2). The span already carries the slot's identity as
``(span_kind, span_discriminator)`` — these pin the derivation of the *key* the
Postgres tier minted from that pair, so the published `assignments` can name its
role and a consumer can join a real dimension instead of re-deriving one.

Every key function is imported unchanged from the adapter and the vocabulary
package; what is tested here is the mapping and its refusals.
"""

from datetime import date

import pytest

from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_pipeline.conformed.projected import projected_qualifiers
from usa_wa_pipeline.conformed.roles import (
    ROLE_COLUMNS,
    officer_qualifiers,
    role_for_span,
    role_natural_keys,
    role_rows,
    span_slots,
)


def _span(member_id: str, kind: str, discriminator: str) -> TenureSpan:
    return TenureSpan(
        member_id=member_id,
        kind=kind,
        discriminator=discriminator,
        start_biennium="2025-26",
        end_biennium="2025-26",
        valid_from=date(2025, 1, 13),
        valid_to=None,
        is_active=True,
    )


def test_a_party_span_names_its_party_member_role() -> None:
    role = role_for_span("party", "republican")
    assert role.role_key == "party-role:republican"
    assert role.role_type == "party_member"
    assert role.org_source_id == "party-republican"
    assert role.district is None and role.qualifier is None


def test_a_committee_span_names_that_committee_s_member_role() -> None:
    role = role_for_span("committee", "28240")
    assert role.role_key == "committee-member-role:28240"
    assert role.role_type == "committee_member"
    # the committee IS the org — its own source_id, not a structural one
    assert role.org_source_id == "28240"


def test_a_senate_span_names_the_seat_for_its_district() -> None:
    role = role_for_span("chamber-senate", "22")
    assert role.role_key == "seat:senate:ld-22"
    assert role.role_type == "state_senator"
    assert role.org_source_id == "usa_wa_senate"
    assert role.district == 22
    assert role.qualifier is None, "one Senate seat per LD needs no disambiguator"


def test_a_house_span_names_the_positioned_seat() -> None:
    """The House discriminator round-trips: `ld-5-position-1` is the same
    (LD, position) pair the seat key encodes, which is why a redistricting
    renumber opens a new seat rather than silently re-pointing an old one."""
    role = role_for_span("chamber-house", "ld-5-position-1")
    assert role.role_key == "seat:house:ld-5:position-1"
    assert role.role_type == "state_representative"
    assert role.org_source_id == "usa_wa_house"
    assert role.district == 5
    assert role.qualifier == "Position 1"


def test_a_member_elect_names_the_seat_elect_role_in_the_chamber() -> None:
    """#600 spec § 2.1: its own role type, in the chamber's org, on the seat's own key."""
    house = role_for_span("chamber-house-elect", "ld-4-position-1")
    assert house.role_key == "seat-elect:house:ld-4:position-1"
    assert house.role_type == "state_representative_elect"
    assert house.org_source_id == "usa_wa_house"
    assert (house.district, house.qualifier) == (4, "Position 1")
    assert house.name == "Washington State Representative-elect, LD-4, Position 1"
    senate = role_for_span("chamber-senate-elect", "26")
    assert senate.role_key == "seat-elect:senate:ld-26"
    assert senate.role_type == "state_senator_elect"
    assert senate.org_source_id == "usa_wa_senate"
    assert (senate.district, senate.qualifier) == (26, None)


def test_an_unknown_kind_is_refused() -> None:
    """A new span kind must be given a role mapping deliberately. Guessing one
    would publish an assignment pointing at a role nothing defines."""
    with pytest.raises(ValueError, match="span kind"):
        role_for_span("chamber-tribunal", "ld-5")


def test_an_unparseable_discriminator_is_refused() -> None:
    with pytest.raises(ValueError, match="discriminator"):
        role_for_span("chamber-senate", "not-a-district")


def test_a_role_carries_its_own_registry_ulid() -> None:
    """#313: roles get a ULID so the API has a stable handle when the derived
    `role_key` moves. The key stays first-class beside it — nothing a
    subscriber matches on is mediated away."""
    rows, counters = role_rows(
        [{"span_kind": "chamber-senate", "span_discriminator": "22"}],
        {"usa_wa_legislature:usa_wa_senate": "01SENATE"},
        {"usa_wa_legislature:seat:senate:ld-22": "01ROLE"},
    )
    [row] = rows
    assert row["entity_id"] == "01ROLE"
    assert row["role_key"] == "seat:senate:ld-22"
    assert counters["unregistered_roles"] == 0


def test_a_role_the_registry_has_not_reached_is_counted_not_dropped() -> None:
    """Same asymmetry as the org join, for the same reason: a seat exists whether
    or not the registry has reached it (since #661 the registrar runs before the
    conformed build, so an unbound seat is one it did not bind). Dropping it would
    delete the dimension row a published assignment already names; the counter is
    what makes the gap visible instead of silent."""
    rows, counters = role_rows(
        [{"span_kind": "committee", "span_discriminator": "999"}],
        {"usa_wa_legislature:999": "01ORG"},
        {},
    )
    [row] = rows
    assert row["entity_id"] is None
    assert row["role_key"] == "committee-member-role:999"
    assert counters["unregistered_roles"] == 1


def test_role_rows_are_one_per_slot_and_carry_the_org_entity() -> None:
    """The dimension is keyed on the role, not the assignment: two members in
    one seat across time are one row. The org entity comes from the crosswalk,
    so a consumer reaches the organization without re-deriving identity."""
    assignments = [
        {"span_kind": "chamber-senate", "span_discriminator": "22"},
        {"span_kind": "chamber-senate", "span_discriminator": "22"},
        {"span_kind": "party", "span_discriminator": "democratic"},
    ]
    rows, counters = role_rows(
        assignments,
        {
            "usa_wa_legislature:usa_wa_senate": "01SENATE",
            "usa_wa_legislature:party-democratic": "01DEMS",
        },
        {
            "usa_wa_legislature:seat:senate:ld-22": "01SEAT",
            "usa_wa_legislature:party-role:democratic": "01PARTYROLE",
        },
    )
    assert len(rows) == 2
    assert list(rows[0]) == ROLE_COLUMNS
    by_key = {r["role_key"]: r for r in rows}
    assert by_key["seat:senate:ld-22"]["org_entity_id"] == "01SENATE"
    assert by_key["party-role:democratic"]["org_entity_id"] == "01DEMS"
    assert counters["roles"] == 2
    assert counters["unregistered_orgs"] == 0


def test_a_role_whose_org_is_unregistered_is_counted_not_dropped() -> None:
    """Unlike an assignment, a role with no org entity is still a real slot —
    the seat exists whether or not the registry has minted its chamber yet. It
    publishes with a null org and is counted, so the gap is visible rather than
    silently deleting the dimension row an assignment points at."""
    rows, counters = role_rows(
        [{"span_kind": "committee", "span_discriminator": "999"}],
        {},
        {"usa_wa_legislature:committee-member-role:999": "01ROLE"},
    )
    [row] = rows
    assert row["org_entity_id"] is None
    assert counters["unregistered_orgs"] == 1


def test_span_slots_name_every_span_of_both_families() -> None:
    """CR 86, #655: a slot exists whether or not its holder is registered, so the
    slots are read off the spans themselves, never off the crosswalk-joined rows."""
    families = {
        "wsl": [_span("100", "party", "democratic"), _span("100", "chamber-senate", "14")],
        "roster": [_span("wilbur", "party", "republican")],
    }
    assert span_slots(families) == [
        {"span_kind": "party", "span_discriminator": "democratic"},
        {"span_kind": "chamber-senate", "span_discriminator": "14"},
        {"span_kind": "party", "span_discriminator": "republican"},
    ]


def test_role_natural_keys_are_one_per_slot_under_the_role_source() -> None:
    """#655: the registrar's role keys — `<source>:<role_key>`, the shape the seed
    and the probe address — one per slot however many tenures fill it."""
    families = {
        "wsl": [_span("100", "chamber-senate", "14"), _span("200", "chamber-senate", "14")],
        "roster": [_span("wilbur", "party", "republican")],
    }
    assert role_natural_keys(families) == [
        "usa_wa_legislature:party-role:republican",
        "usa_wa_legislature:seat:senate:ld-14",
    ]


# ---- committee officers (#650) -------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "role_type", "name"),
    [
        ("committee-chair", "committee_chair", "Chair"),
        ("committee-vice-chair", "committee_vice_chair", "Vice Chair"),
        ("committee-ranking-member", "committee_ranking_member", "Ranking Member"),
        (
            "committee-assistant-ranking-member",
            "committee_assistant_ranking_member",
            "Assistant Ranking Member",
        ),
    ],
)
def test_an_officer_span_names_its_title_on_the_committee(kind, role_type, name) -> None:
    role = role_for_span(kind, "902")
    assert role.role_key == f"{kind}-role:902"
    assert (role.role_type, role.name) == (role_type, name)
    # the committee IS the org, as for its members
    assert role.org_source_id == "902"
    assert role.district is None and role.qualifier is None


def test_a_qualified_officer_role_keys_its_qualifier_and_sits_on_the_committee() -> None:
    role = role_for_span("committee-vice-chair", "4024-operating")
    assert role.role_key == "committee-vice-chair-role:4024:operating"
    assert role.org_source_id == "4024"


def test_an_officer_role_shows_the_source_s_qualifier() -> None:
    """The key folds the qualifier; the row shows it as WSL prints it, never invented."""
    qualifiers = officer_qualifiers(
        [
            {
                "biennium": "2023-24",
                "committee_id": "4024",
                "officer_kind": "committee-vice-chair",
                "qualifier": "operating",
                "qualifier_slug": "operating",
            },
            {
                "biennium": "2025-26",
                "committee_id": "4024",
                "officer_kind": "committee-vice-chair",
                "qualifier": "Operating",
                "qualifier_slug": "operating",
            },
            {
                "biennium": "2025-26",
                "committee_id": "902",
                "officer_kind": "committee-chair",
                "qualifier": None,
                "qualifier_slug": None,
            },
            {
                "biennium": "2025-26",
                "committee_id": "902",
                "officer_kind": None,
                "qualifier": None,
                "qualifier_slug": None,
            },
        ]
    )
    assert qualifiers == {"committee-vice-chair-role:4024:operating": ("Operating", None)}
    rows, _ = role_rows(
        [{"span_kind": "committee-vice-chair", "span_discriminator": "4024-operating"}],
        {},
        {},
        qualifiers=qualifiers,
    )
    [row] = rows
    assert (row["role_type"], row["name"], row["qualifier"]) == (
        "committee_vice_chair",
        "Vice Chair, Operating",
        "Operating",
    )


def test_a_prefix_qualified_role_is_named_as_the_source_prints_its_title() -> None:
    """A co-chair is a "Co-Chair", never "Chair, Co": a qualified officer role's name is the
    title WSL prints, from the same latest sighting as its qualifier."""
    officers = [
        {
            "biennium": "2013-14",
            "committee_id": "438",
            "officer_kind": "committee-chair",
            "position": "Co-Chair",
            "qualifier": "Co",
            "qualifier_slug": "co",
        },
        {
            "biennium": "2019-20",
            "committee_id": "3532",
            "officer_kind": "committee-vice-chair",
            "position": "2nd Vice Chair",
            "qualifier": "2nd",
            "qualifier_slug": "2nd",
        },
    ]
    rows, _ = role_rows(
        [
            {"span_kind": "committee-chair", "span_discriminator": "438-co"},
            {"span_kind": "committee-vice-chair", "span_discriminator": "3532-2nd"},
        ],
        {},
        {},
        qualifiers=officer_qualifiers(officers),
    )
    assert {(r["role_key"], r["name"], r["qualifier"]) for r in rows} == {
        ("committee-chair-role:438:co", "Co-Chair", "Co"),
        ("committee-vice-chair-role:3532:2nd", "2nd Vice Chair", "2nd"),
    }


def test_the_printed_title_does_not_depend_on_row_order() -> None:
    rows = [
        {
            "biennium": "2025-26",
            "committee_id": "4024",
            "officer_kind": "committee-vice-chair",
            "position": position,
            "qualifier": "Operating",
            "qualifier_slug": "operating",
        }
        for position in ("Vice Chair, Operating", "Vice-Chair, Operating")
    ]
    assert officer_qualifiers(rows) == officer_qualifiers(rows[::-1])


def test_an_acting_holder_never_names_the_slot() -> None:
    """CR 8: ``acting`` is how a holder holds the title, not what the slot is called."""
    base = {
        "committee_id": "4024",
        "officer_kind": "committee-vice-chair",
        "qualifier": "Operating",
        "qualifier_slug": "operating",
    }
    principal = {
        **base,
        "biennium": "2023-24",
        "position": "Vice Chair, Operating",
        "membership_type": "principal",
    }
    acting = {
        **base,
        "biennium": "2025-26",
        "position": "Acting Vice Chair, Operating",
        "membership_type": "acting",
    }
    assert officer_qualifiers([principal, acting]) == {
        "committee-vice-chair-role:4024:operating": ("Operating", "Vice Chair, Operating")
    }
    # with only an acting holder, the slot is named from its title and qualifier
    assert officer_qualifiers([acting]) == {
        "committee-vice-chair-role:4024:operating": ("Operating", None)
    }


def _titled(**over) -> dict:
    row = {
        "biennium": "2025-26",
        "committee_id": "4024",
        "officer_kind": "committee-vice-chair",
        "position": "Vice Chair, Operating",
        "qualifier": "Operating",
        "qualifier_slug": "operating",
    }
    row.update(over)
    return row


def test_a_role_only_a_journal_names_shows_the_journal_s_qualifier() -> None:
    """#675: a qualified role no CAS signer ever held under is named as its Journal prints
    it — the source's own text, never invented."""
    adopted = _titled(
        position="Asst. Ranking Member, Capital", qualifier="Capital", qualifier_slug="capital"
    )
    qualifiers = officer_qualifiers([_titled()], adopted=[adopted])
    assert qualifiers == {
        "committee-vice-chair-role:4024:capital": ("Capital", "Asst. Ranking Member, Capital"),
        "committee-vice-chair-role:4024:operating": ("Operating", "Vice Chair, Operating"),
    }


def test_cas_names_a_role_both_sources_print() -> None:
    """A role CAS names keeps its name: the Journal abbreviates (``Asst.``), and a role's
    published name must not flip with the source that happened to print it last."""
    adopted = _titled(biennium="2027-28", position="V. Chair, Operating", qualifier="OPERATING")
    assert officer_qualifiers([_titled()], adopted=[adopted]) == {
        "committee-vice-chair-role:4024:operating": ("Operating", "Vice Chair, Operating")
    }


def test_a_role_only_a_directory_names_shows_the_directory_s_qualifier() -> None:
    """#678: a qualified role neither CAS nor a Journal names is named as the edition
    prints it; either of them names a role both print."""
    listed = _titled(
        biennium="1995-96",
        position="Vice Chair, Higher Education",
        qualifier="Higher Education",
        qualifier_slug="higher-education",
    )
    printed_again = _titled(position="Vice Chair, OPERATING", qualifier="OPERATING")
    assert officer_qualifiers([_titled()], listed=[listed, printed_again]) == {
        "committee-vice-chair-role:4024:higher-education": (
            "Higher Education",
            "Vice Chair, Higher Education",
        ),
        "committee-vice-chair-role:4024:operating": ("Operating", "Vice Chair, Operating"),
    }
    adopted = _titled(position="Vice Chair, Op.", qualifier="Op")
    assert officer_qualifiers([], adopted=[adopted], listed=[printed_again]) == {
        "committee-vice-chair-role:4024:operating": ("Op", "Vice Chair, Op.")
    }


def test_the_president_names_the_senate_s_own_role() -> None:
    """#479: one role on the Senate org, keyed ``<kind>-role:<org source id>`` (#231)."""
    role = role_for_span("president", "usa_wa_senate")
    assert role.role_key == "president-role:usa_wa_senate"
    assert role.role_type == "president_of_the_senate"
    assert role.name == "President of the Senate"
    assert role.org_source_id == "usa_wa_senate"
    assert (role.district, role.qualifier) == (None, None)


# ---- projected officers (#676) -------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "role_type", "name"),
    [
        ("committee-chair-elect", "committee_chair_elect", "Chair-elect"),
        ("committee-vice-chair-elect", "committee_vice_chair_elect", "Vice Chair-elect"),
        (
            "committee-ranking-member-elect",
            "committee_ranking_member_elect",
            "Ranking Member-elect",
        ),
        (
            "committee-assistant-ranking-member-elect",
            "committee_assistant_ranking_member_elect",
            "Assistant Ranking Member-elect",
        ),
    ],
)
def test_a_projected_officer_is_rendered_elect_on_the_committee(kind, role_type, name) -> None:
    """Owner, 2026-12-08: Chair-elect, Vice Chair-elect, whatever verb the source uses."""
    role = role_for_span(kind, "31649")
    assert role.role_key == f"{kind}-role:31649"
    assert (role.role_type, role.name, role.org_source_id) == (role_type, name, "31649")


def test_a_projected_role_shows_the_caucus_s_qualifier() -> None:
    qualifiers = projected_qualifiers(
        [
            {
                "biennium": "2027-28",
                "chamber": "Senate",
                "committee_name": "Ways & Means",
                "officer_kind": "committee-vice-chair",
                "qualifier": "Operating",
                "qualifier_slug": "operating",
                "refusal": None,
            },
            {
                "biennium": "2027-28",
                "chamber": "Senate",
                "committee_name": "Housing & Local Government",
                "officer_kind": "committee-vice-chair",
                "qualifier": "Housing",
                "qualifier_slug": "housing",
                "refusal": None,
            },
        ],
        committees=[
            {
                "biennium": "2027-28",
                "agency": "Senate",
                "committee_id": "456",
                "name": "Ways & Means",
            }
        ],
    )
    assert qualifiers == {"committee-vice-chair-elect-role:456:operating": ("Operating", None)}
    rows, _ = role_rows(
        [{"span_kind": "committee-vice-chair-elect", "span_discriminator": "456-operating"}],
        {},
        {},
        qualifiers=qualifiers,
    )
    [row] = rows
    assert (row["role_type"], row["name"], row["qualifier"]) == (
        "committee_vice_chair_elect",
        "Vice Chair-elect, Operating",
        "Operating",
    )
