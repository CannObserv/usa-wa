"""Declared WA legislature organizations: vocabulary, not a WSL wire.

**Structural** (#309, :data:`STRUCTURAL_ORGS`).

The legislature, its two chambers, and the historical party organizations are
synthesized anchors (no source wire carries them); their names, types and
whether each is active (#428) are WA facts. Extracted verbatim from canonical
on 2026-09-03 (``active`` on 2026-09-28) so the conformed tier reproduces the
running system exactly; from now on this module is the source of truth. Keyed
by the ``usa_wa_legislature`` source id the registry crosswalk carries.

**Provisional committees** (#722, :data:`PROVISIONAL_COMMITTEES`). Committees a caucus
names officers for before WSL lists them.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StructuralOrg:
    """One synthesized organization: source id, display name, org type, and
    whether it is active (#428).

    ``active`` is declared, not derived: no wire attests a party's or a chamber's
    existence, and seat-holding is not the test (a party with no seated member is
    still a party). The six historical parties are closed facts.
    """

    source_id: str
    name: str
    org_type: str
    active: bool


STRUCTURAL_ORGS: dict[str, StructuralOrg] = {
    org.source_id: org
    for org in (
        StructuralOrg("usa_wa_legislature", "Washington State Legislature", "legislature", True),
        StructuralOrg("usa_wa_house", "Washington State House of Representatives", "chamber", True),
        StructuralOrg("usa_wa_senate", "Washington State Senate", "chamber", True),
        StructuralOrg("party-democratic", "Washington State Democratic Party", "party", True),
        StructuralOrg("party-farmer-labor", "Washington State Farmer-Labor Party", "party", False),
        StructuralOrg("party-peoples", "Washington State People's Party", "party", False),
        StructuralOrg("party-populist", "Washington State Populist Party", "party", False),
        StructuralOrg("party-progressive", "Washington State Progressive Party", "party", False),
        StructuralOrg("party-republican", "Washington State Republican Party", "party", True),
        StructuralOrg(
            "party-silver-republican", "Washington State Silver Republican Party", "party", False
        ),
        StructuralOrg("party-socialist", "Socialist Party of Washington", "party", False),
    )
}


@dataclass(frozen=True)
class ProvisionalCommittee:
    """A committee a caucus proposed for ``biennium`` and WSL had not listed: the chamber
    (WSL's ``Agency``) and the name as the caucus prints it."""

    source_id: str
    biennium: str
    agency: str
    printed_name: str

    @property
    def name(self) -> str:
        """The display name, which carries the status: ``organizations`` has no field for it."""
        return f"{self.printed_name} (proposed)"


#: #722 (owner, 2026-12-13): the committees the 2027-28 slates name and WSL had not listed by
#: 2026-12-28. Each is its own organization, never active and never merged. The projected
#: officers bind to it by its folded name, in its own chamber and biennium, **always**: once
#: WSL lists the adopted committee, that is a second org, joined by an operator-attested
#: ``succeeded_by``, and no projected role re-keys.
#:
#: Never remove or re-key an entry: a registry key never unbinds, so the org would publish
#: with no name. An id is ``provisional_committee_<biennium>_<chamber>_<folded name>``,
#: written with no ``:`` or ``-`` because a span key splits on the one and an officer
#: discriminator at the other.
PROVISIONAL_COMMITTEES: dict[str, ProvisionalCommittee] = {
    committee.source_id: committee
    for committee in (
        ProvisionalCommittee(
            "provisional_committee_2027_28_house_business_and_economic_development",
            "2027-28",
            "House",
            "Business & Economic Development",
        ),
        ProvisionalCommittee(
            "provisional_committee_2027_28_house_local_government_and_housing",
            "2027-28",
            "House",
            "Local Government & Housing",
        ),
        ProvisionalCommittee(
            "provisional_committee_2027_28_house_state_tribal_and_veterans_affairs",
            "2027-28",
            "House",
            "State, Tribal & Veterans Affairs",
        ),
        ProvisionalCommittee(
            "provisional_committee_2027_28_house_tenant_and_consumer_protection",
            "2027-28",
            "House",
            "Tenant & Consumer Protection",
        ),
        ProvisionalCommittee(
            "provisional_committee_2027_28_senate_housing_and_local_government",
            "2027-28",
            "Senate",
            "Housing & Local Government",
        ),
    )
}
