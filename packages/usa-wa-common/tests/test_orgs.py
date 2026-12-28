"""The declared organizations: structural (#309) and provisional committees (#722)."""

import re

from usa_wa_common.orgs import PROVISIONAL_COMMITTEES, STRUCTURAL_ORGS
from usa_wa_common.parties import PARTY_SLUGS


def test_every_party_slug_has_exactly_one_structural_party_org():
    """``PARTY_SLUGS`` and the party rows of ``STRUCTURAL_ORGS`` are one set, both ways.

    The registrar registers every ``STRUCTURAL_ORGS`` key nightly, and the conformed
    ``roles`` model points a party role at ``party-<slug>``. A slug with no Org here
    would bind its party roles to nothing. The dbt model discards ``role_rows``'
    ``unregistered_orgs`` counter; the nightly gate on it runs only after the registrar
    and after publish (``registry_coverage``, the post-registrar probe split out of
    ``parity_spans``), so it reports a gap that has already shipped. This is the offline guard
    that stops it before merge. It replaces the power-map live-Org probe deleted in
    #413, and outlived the Postgres-tier synthesis tests (``test_synthesis``,
    ``test_bootstrap``) that #412 deleted.
    """
    party_orgs = {key for key, org in STRUCTURAL_ORGS.items() if org.org_type == "party"}

    assert party_orgs == {f"party-{slug}" for slug in PARTY_SLUGS}


def test_structural_orgs_declare_whether_they_are_active():
    """``organizations.active`` (#428) for the synthesized anchors is a WA fact, not
    something a wire attests: the legislature and its chambers stand, the two major
    parties seat members today, and the six historical parties are gone for good.
    Seat-holding is not the test — a party with no seated member is still a party —
    so the flag is declared here rather than derived from assignments."""
    active = {key for key, org in STRUCTURAL_ORGS.items() if org.active}

    assert active == {
        "usa_wa_legislature",
        "usa_wa_house",
        "usa_wa_senate",
        "party-democratic",
        "party-republican",
    }


def test_the_provisional_committees_are_the_five_the_caucuses_named():
    """#722: declared, never derived. An entry is never removed — its registry key never
    unbinds, and the org would publish nameless — so the ids are pinned here."""
    assert {
        source_id: (c.biennium, c.agency, c.printed_name)
        for source_id, c in PROVISIONAL_COMMITTEES.items()
    } == {
        "provisional_committee_2027_28_house_business_and_economic_development": (
            "2027-28",
            "House",
            "Business & Economic Development",
        ),
        "provisional_committee_2027_28_house_local_government_and_housing": (
            "2027-28",
            "House",
            "Local Government & Housing",
        ),
        "provisional_committee_2027_28_house_state_tribal_and_veterans_affairs": (
            "2027-28",
            "House",
            "State, Tribal & Veterans Affairs",
        ),
        "provisional_committee_2027_28_house_tenant_and_consumer_protection": (
            "2027-28",
            "House",
            "Tenant & Consumer Protection",
        ),
        "provisional_committee_2027_28_senate_housing_and_local_government": (
            "2027-28",
            "Senate",
            "Housing & Local Government",
        ),
    }


def test_a_provisional_id_carries_neither_separator_a_span_key_splits_on():
    """``assignment_id`` splits on colons, an officer discriminator at its first hyphen."""
    for source_id in PROVISIONAL_COMMITTEES:
        assert re.fullmatch(r"provisional_committee_[a-z0-9_]+", source_id)
        assert source_id not in STRUCTURAL_ORGS


def test_a_provisional_committee_says_so_in_its_name():
    """Its status is in the name: ``organizations`` has no status field (#722)."""
    committee = PROVISIONAL_COMMITTEES[
        "provisional_committee_2027_28_house_tenant_and_consumer_protection"
    ]
    assert committee.name == "Tenant & Consumer Protection (proposed)"
