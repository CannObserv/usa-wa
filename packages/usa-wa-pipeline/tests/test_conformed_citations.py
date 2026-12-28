"""The citations artifact (#313): entity → the raw resources that attest it.

The replacement for the Postgres ``Citation`` chain, computed as a stateless
join instead of written as a ledger. What the incumbent did per biennium at
emit time (``span_emit._ensure_citations``), this does per biennium at build
time — the same rule, from staging rows that now remember their own wire.
"""

import pytest

from usa_wa_pipeline.conformed import citations
from usa_wa_pipeline.conformed.citations import CitationInputs, citation_rows

WSL = "usa_wa_legislature"
ROSTER_SOURCE = "usa_wa_legislature_roster"
PDC = "usa_wa_pdc"

PERSON_A = "01JAAAAAAAAAAAAAAAAAAAAAAA"
PERSON_B = "01JBBBBBBBBBBBBBBBBBBBBBBB"
ORG_A = "01JCCCCCCCCCCCCCCCCCCCCCCC"
ROLE_A = "01JDDDDDDDDDDDDDDDDDDDDDDD"


def _key(natural_key: str, entity_id: str, merged_into: str | None = None) -> dict:
    namespace, _, value = natural_key.partition(":")
    return {
        "entity_id": entity_id,
        "natural_key": natural_key,
        "key_namespace": namespace,
        "key_value": value,
        "registered_by": "registrar",
        "merged_into": merged_into,
    }


def _sponsor(member_id: str, biennium: str, resource: str | None = None) -> dict:
    return {
        "member_id": member_id,
        "biennium": biennium,
        "name": f"M{member_id}",
        "source": WSL,
        "resource_id": resource or f"sponsors:{biennium}",
    }


def _committee_member(member_id: str, committee_id: str, biennium: str) -> dict:
    return {
        "member_id": member_id,
        "committee_id": committee_id,
        "biennium": biennium,
        "source": WSL,
        "resource_id": f"committee-members-hist:{biennium}:{committee_id}:House:Ag",
    }


def _assignment(**over) -> dict:
    row = {
        "entity_id": PERSON_A,
        "member_id": "100",
        "source": WSL,
        "role_key": "party-role:D",
        "span_kind": "party",
        "span_discriminator": "D",
        "span_start_biennium": "2019-20",
        "span_end_biennium": "2019-20",
        "valid_from": "2019-01-14",
        "valid_to": "2020-12-31",
        "is_active": False,
    }
    row.update(over)
    return row


def _inputs(**over) -> CitationInputs:
    base = {
        "person_crosswalk": [],
        "org_crosswalk": [],
        "roles": [],
        "assignments": [],
        "sponsors": [],
        "committee_members": [],
        "committees": [],
        "meetings": [],
        "pdc": [],
        "roster": [],
    }
    base.update(over)
    return CitationInputs(**base)


def _cited(rows, entity_type, entity_id) -> set[tuple[str, str]]:
    return {
        (r["source"], r["resource_id"])
        for r in rows
        if r["entity_type"] == entity_type and r["entity_id"] == entity_id
    }


class TestPersons:
    def test_every_source_that_names_a_person_cites_it(self) -> None:
        rows, _ = citation_rows(
            _inputs(
                person_crosswalk=[
                    _key(f"{WSL}:100", PERSON_A),
                    _key("wa_pdc:p9", PERSON_A),
                ],
                sponsors=[_sponsor("100", "2019-20")],
                pdc=[
                    {
                        "person_id": "p9",
                        "source": PDC,
                        "resource_id": "house-winners:2018",
                    }
                ],
            )
        )
        assert _cited(rows, "person", PERSON_A) == {
            (WSL, "sponsors:2019-20"),
            (PDC, "house-winners:2018"),
        }

    def test_a_person_cited_by_two_wires_of_one_source_gets_both(self) -> None:
        rows, _ = citation_rows(
            _inputs(
                person_crosswalk=[_key(f"{WSL}:100", PERSON_A)],
                sponsors=[_sponsor("100", "2019-20"), _sponsor("100", "2021-22")],
            )
        )
        assert _cited(rows, "person", PERSON_A) == {
            (WSL, "sponsors:2019-20"),
            (WSL, "sponsors:2021-22"),
        }

    def test_a_stub_cites_nothing(self) -> None:
        """#755: a listing that lists the member as a stub (a departure WSL rolled forward)
        attests nothing about them, so its wire is no citation of the person."""
        rows, _ = citation_rows(
            _inputs(
                person_crosswalk=[_key(f"{WSL}:100", PERSON_A)],
                sponsors=[_sponsor("100", "2019-20"), {**_sponsor("100", "2021-22"), "stub": True}],
            )
        )
        assert _cited(rows, "person", PERSON_A) == {(WSL, "sponsors:2019-20")}

    def test_a_merged_key_cites_the_survivor(self) -> None:
        """The tombstone is the only re-point signal a consumer gets, and a
        citation pointing at a retired entity is a dangling one."""
        rows, _ = citation_rows(
            _inputs(
                person_crosswalk=[_key(f"{WSL}:100", PERSON_B, merged_into=PERSON_A)],
                sponsors=[_sponsor("100", "2019-20")],
            )
        )
        assert _cited(rows, "person", PERSON_A) == {(WSL, "sponsors:2019-20")}
        assert _cited(rows, "person", PERSON_B) == set()

    def test_a_roster_row_cites_through_its_fold(self) -> None:
        """Roster natural keys are ``<fold>:<first-session-year>``; the row
        carries only a name, so the fold half is the join."""
        rows, _ = citation_rows(
            _inputs(
                person_crosswalk=[_key(f"{ROSTER_SOURCE}:jsmith:1937", PERSON_A)],
                roster=[
                    {
                        "name": "J. Smith",
                        "year": 1937,
                        "source": ROSTER_SOURCE,
                        "resource_id": "legroster:2025-06-05",
                    }
                ],
            )
        )
        assert _cited(rows, "person", PERSON_A) == {(ROSTER_SOURCE, "legroster:2025-06-05")}

    def test_an_ambiguous_fold_is_counted_not_guessed(self) -> None:
        """Two entities under one fold is the Jr/Sr signature. Citing either
        would attribute a life to the wrong person."""
        rows, counters = citation_rows(
            _inputs(
                person_crosswalk=[
                    _key(f"{ROSTER_SOURCE}:jsmith:1937", PERSON_A),
                    _key(f"{ROSTER_SOURCE}:jsmith:1975", PERSON_B),
                ],
                roster=[
                    {
                        "name": "J. Smith",
                        "year": 1937,
                        "source": ROSTER_SOURCE,
                        "resource_id": "legroster:2025-06-05",
                    }
                ],
            )
        )
        assert _cited(rows, "person", PERSON_A) == set()
        assert counters["ambiguous_roster_folds"] == 1

    def test_an_adjudicated_split_cites_each_side_through_its_own_key(self) -> None:
        """A split fold is shared by two entities on purpose, so the fold guard
        left both uncited — and `uncited_persons` above its ratchet (#525). The
        split's own rule tells the rows apart: his cite him, hers cite her, and
        the fold is not counted ambiguous."""

        def _row(name: str, year: int, resource: str) -> dict:
            return {"name": name, "year": year, "source": ROSTER_SOURCE, "resource_id": resource}

        rows, counters = citation_rows(
            _inputs(
                person_crosswalk=[
                    _key(f"{ROSTER_SOURCE}:juriebsmith:1933", PERSON_A),
                    _key(f"{ROSTER_SOURCE}:juriebsmith:1943", PERSON_B),
                ],
                roster=[
                    _row("Jurie B. Smith", 1933, "legroster:his"),
                    _row("Jurie B. Smith", 1943, "legroster:his"),
                    _row("Mrs. Jurie B. Smith", 1943, "legroster:hers"),
                ],
            )
        )
        assert _cited(rows, "person", PERSON_A) == {(ROSTER_SOURCE, "legroster:his")}
        assert _cited(rows, "person", PERSON_B) == {(ROSTER_SOURCE, "legroster:hers")}
        assert counters["ambiguous_roster_folds"] == 0
        assert counters["uncited_persons"] == 0

    def test_an_unregistered_side_of_a_split_never_cites_the_other(self) -> None:
        """Her key unregistered (the window before `register`): her rows cite
        nobody. The fold alone would name him — the defect this split fixes."""
        rows, _ = citation_rows(
            _inputs(
                person_crosswalk=[_key(f"{ROSTER_SOURCE}:juriebsmith:1933", PERSON_A)],
                roster=[
                    {
                        "name": "Mrs. Jurie B. Smith",
                        "year": 1943,
                        "source": ROSTER_SOURCE,
                        "resource_id": "legroster:hers",
                    }
                ],
            )
        )
        assert _cited(rows, "person", PERSON_A) == set()

    def test_a_key_no_staging_row_names_leaves_the_person_uncited(self) -> None:
        _, counters = citation_rows(
            _inputs(person_crosswalk=[_key(f"{WSL}:100", PERSON_A)], sponsors=[])
        )
        assert counters["uncited_persons"] == 1


class TestOrganizations:
    def test_committee_and_meeting_wires_both_cite_the_org(self) -> None:
        rows, _ = citation_rows(
            _inputs(
                org_crosswalk=[_key(f"{WSL}:5", ORG_A)],
                committees=[
                    {
                        "committee_id": "5",
                        "biennium": "2025-26",
                        "source": WSL,
                        "resource_id": "committees-roster:2025-26",
                    }
                ],
                meetings=[
                    {
                        "committee_id": "5",
                        "source": WSL,
                        "resource_id": "committee-meetings:2025-01-01:2026-12-31",
                    }
                ],
            )
        )
        assert _cited(rows, "organization", ORG_A) == {
            (WSL, "committees-roster:2025-26"),
            (WSL, "committee-meetings:2025-01-01:2026-12-31"),
        }

    def test_a_committee_roster_wire_cites_the_org_it_rosters(self) -> None:
        rows, _ = citation_rows(
            _inputs(
                org_crosswalk=[_key(f"{WSL}:5", ORG_A)],
                committee_members=[_committee_member("100", "5", "2019-20")],
            )
        )
        assert _cited(rows, "organization", ORG_A) == {
            (WSL, "committee-members-hist:2019-20:5:House:Ag")
        }


class TestAssignments:
    def test_a_sponsor_span_is_cited_once_per_covered_biennium(self) -> None:
        """The incumbent rule, unchanged: one citation per biennium in range."""
        rows, _ = citation_rows(
            _inputs(
                assignments=[
                    _assignment(span_start_biennium="2019-20", span_end_biennium="2021-22")
                ],
                sponsors=[
                    _sponsor("100", "2017-18"),
                    _sponsor("100", "2019-20"),
                    _sponsor("100", "2021-22"),
                ],
            )
        )
        assert _cited(rows, "assignment", "100:party:D:2019-20") == {
            (WSL, "sponsors:2019-20"),
            (WSL, "sponsors:2021-22"),
        }

    def test_a_committee_span_cites_only_its_own_committee(self) -> None:
        rows, _ = citation_rows(
            _inputs(
                assignments=[
                    _assignment(
                        span_kind="committee",
                        span_discriminator="5",
                        role_key="committee-member-role:5",
                    )
                ],
                committee_members=[
                    _committee_member("100", "5", "2019-20"),
                    _committee_member("100", "9", "2019-20"),
                ],
            )
        )
        assert _cited(rows, "assignment", "100:committee:5:2019-20") == {
            (WSL, "committee-members-hist:2019-20:5:House:Ag")
        }

    def test_an_open_span_runs_to_the_newest_attestation(self) -> None:
        rows, _ = citation_rows(
            _inputs(
                assignments=[_assignment(span_end_biennium=None, valid_to=None, is_active=True)],
                sponsors=[_sponsor("100", "2019-20"), _sponsor("100", "2021-22")],
            )
        )
        assert _cited(rows, "assignment", "100:party:D:2019-20") == {
            (WSL, "sponsors:2019-20"),
            (WSL, "sponsors:2021-22"),
        }

    def test_a_roster_span_is_cited_even_when_its_years_miss_the_listing(self) -> None:
        """The §5 truncation bound derives a term from the NEXT listing on the
        seat, so a span's own bienniums routinely do not contain the listing
        year that attests it — Gary M. Odegaard's 1987-88 Senate span rests on
        a 1985 listing. A year filter here would silently uncite 49 spans."""
        rows, _ = citation_rows(
            _inputs(
                assignments=[
                    _assignment(
                        member_id="gmodegaard:1969",
                        source=ROSTER_SOURCE,
                        span_kind="chamber-senate",
                        span_discriminator="20",
                        span_start_biennium="1987-88",
                        span_end_biennium="1987-88",
                    )
                ],
                roster=[
                    {
                        "name": "G. Modegaard",
                        "year": 1985,
                        "source": ROSTER_SOURCE,
                        "resource_id": "legroster:2025-06-05",
                    }
                ],
            )
        )
        assert _cited(rows, "assignment", "gmodegaard:1969:chamber-senate:20:1987-88") == {
            (ROSTER_SOURCE, "legroster:2025-06-05")
        }

    def test_a_deepened_wsl_span_falls_back_to_the_registered_fold(self) -> None:
        """#228: the WSL archive starts in 1991, so a WSL-keyed span before it
        is roster-derived and the roster is what attests it."""
        rows, _ = citation_rows(
            _inputs(
                person_crosswalk=[
                    _key(f"{WSL}:100", PERSON_A),
                    _key(f"{ROSTER_SOURCE}:jsmith:1937", PERSON_A),
                ],
                assignments=[
                    _assignment(span_start_biennium="1939-40", span_end_biennium="1945-46")
                ],
                sponsors=[_sponsor("100", "1991-92")],
                roster=[
                    {
                        "name": "J. Smith",
                        "year": 1939,
                        "source": ROSTER_SOURCE,
                        "resource_id": "legroster:2025-06-05",
                    }
                ],
            )
        )
        assert _cited(rows, "assignment", "100:party:D:1939-40") == {
            (ROSTER_SOURCE, "legroster:2025-06-05")
        }

    def test_a_deepened_span_with_no_roster_key_still_cites_the_revision(self) -> None:
        """The link rule only proposes folds with a 1991+ listing, so a member
        who left before then carries no roster key at all. The fold that
        deepened the span is the resolver's, not the registry's — but the
        document is the same one either way, and staging keeps one revision."""
        rows, _ = citation_rows(
            _inputs(
                person_crosswalk=[_key(f"{WSL}:100", PERSON_A)],
                assignments=[
                    _assignment(span_start_biennium="1939-40", span_end_biennium="1945-46")
                ],
                sponsors=[_sponsor("100", "1991-92")],
                roster=[
                    {
                        "name": "Someone Else",
                        "year": 1939,
                        "source": ROSTER_SOURCE,
                        "resource_id": "legroster:2025-06-05",
                    }
                ],
            )
        )
        assert _cited(rows, "assignment", "100:party:D:1939-40") == {
            (ROSTER_SOURCE, "legroster:2025-06-05")
        }

    def test_a_span_inside_the_archive_never_falls_back_to_the_roster(self) -> None:
        """The fallback is bounded by the archive's own floor. A post-1991 span
        with no sponsor row is a REAL gap, and papering it with a roster
        citation would hide the one case worth reporting."""
        rows, counters = citation_rows(
            _inputs(
                person_crosswalk=[
                    _key(f"{WSL}:100", PERSON_A),
                    _key(f"{ROSTER_SOURCE}:jsmith:1937", PERSON_A),
                ],
                assignments=[
                    _assignment(span_start_biennium="2019-20", span_end_biennium="2019-20")
                ],
                sponsors=[_sponsor("999", "1991-92")],
                roster=[
                    {
                        "name": "J. Smith",
                        "year": 1939,
                        "source": ROSTER_SOURCE,
                        "resource_id": "legroster:2025-06-05",
                    }
                ],
            )
        )
        assert _cited(rows, "assignment", "100:party:D:2019-20") == set()
        assert counters["uncited_assignments"] == 1

    def test_a_roster_span_cites_the_revision_that_lists_it(self) -> None:
        rows, _ = citation_rows(
            _inputs(
                assignments=[
                    _assignment(
                        entity_id=PERSON_B,
                        member_id="jsmith:1937",
                        source=ROSTER_SOURCE,
                        span_kind="chamber-house",
                        span_discriminator="14",
                        span_start_biennium="1937-38",
                        span_end_biennium="1937-38",
                    )
                ],
                roster=[
                    {
                        "name": "J. Smith",
                        "year": 1937,
                        "source": ROSTER_SOURCE,
                        "resource_id": "legroster:2025-06-05",
                    }
                ],
            )
        )
        assert _cited(rows, "assignment", "jsmith:1937:chamber-house:14:1937-38") == {
            (ROSTER_SOURCE, "legroster:2025-06-05")
        }

    def test_a_span_no_staging_row_covers_is_counted(self) -> None:
        _, counters = citation_rows(_inputs(assignments=[_assignment()], sponsors=[]))
        assert counters["uncited_assignments"] == 1


class TestRoles:
    def test_a_role_inherits_the_citations_of_its_assignments(self) -> None:
        """A seat is attested by the wires that named someone sitting in it."""
        rows, _ = citation_rows(
            _inputs(
                roles=[{"entity_id": ROLE_A, "role_key": "party-role:D"}],
                assignments=[_assignment()],
                sponsors=[_sponsor("100", "2019-20")],
            )
        )
        assert _cited(rows, "role", ROLE_A) == {(WSL, "sponsors:2019-20")}

    def test_a_role_with_no_registry_ulid_is_counted_not_cited(self) -> None:
        rows, counters = citation_rows(
            _inputs(
                roles=[{"entity_id": None, "role_key": "party-role:D"}],
                assignments=[_assignment()],
                sponsors=[_sponsor("100", "2019-20")],
            )
        )
        assert not [r for r in rows if r["entity_type"] == "role"]
        assert counters["unregistered_roles"] == 1


class TestShape:
    def test_rows_are_deduplicated_and_deterministically_ordered(self) -> None:
        inputs = _inputs(
            person_crosswalk=[_key(f"{WSL}:100", PERSON_A)],
            sponsors=[_sponsor("100", "2019-20"), _sponsor("100", "2019-20")],
        )
        rows, counters = citation_rows(inputs)
        assert len(rows) == 1
        assert counters["citations"] == 1
        assert rows == sorted(rows, key=lambda r: tuple(r[c] for c in citations.CITATION_COLUMNS))

    def test_every_row_carries_exactly_the_declared_columns(self) -> None:
        rows, _ = citation_rows(
            _inputs(
                person_crosswalk=[_key(f"{WSL}:100", PERSON_A)],
                sponsors=[_sponsor("100", "2019-20")],
            )
        )
        assert all(list(row) == citations.CITATION_COLUMNS for row in rows)

    def test_a_staging_row_with_no_provenance_is_refused(self) -> None:
        """Provenance is the whole point; a row that lost it must not pass as
        an uncited entity — that reads as a coverage gap rather than a bug."""
        with pytest.raises(ValueError, match="resource_id"):
            citation_rows(
                _inputs(
                    person_crosswalk=[_key(f"{WSL}:100", PERSON_A)],
                    sponsors=[{"member_id": "100", "biennium": "2019-20"}],
                )
            )


# ---- committee officers (#650) -------------------------------------------------------
# An officer span is cited by the wires that date its published interval: the first
# sighting's (valid_from_latest) always, the last sighting's (valid_to_earliest) once the
# span has closed. An open span therefore cites one stable wire through a session, rather
# than re-minting `citations` every night a new report is signed.

FIRST = "committee-exec-actions:2023-24:1001"
LAST = "committee-exec-actions:2023-24:1200"


def _officer_row(**over) -> dict:
    row = {
        "biennium": "2023-24",
        "committee_id": "902",
        "member_id": "100",
        "officer_kind": "committee-chair",
        "qualifier_slug": None,
        "source": WSL,
        "resource_id": FIRST,
        "last_resource_id": LAST,
    }
    row.update(over)
    return row


def _officer_assignment(**over) -> dict:
    return _assignment(
        **{
            "role_key": "committee-chair-role:902",
            "span_kind": "committee-chair",
            "span_discriminator": "902",
            "span_start_biennium": "2023-24",
            "span_end_biennium": "2023-24",
            "valid_from": "2023-01-09",
            "valid_to": "2025-01-12",
            **over,
        }
    )


def test_a_closed_officer_span_cites_its_first_and_last_sighting() -> None:
    rows, counters = citation_rows(
        _inputs(
            assignments=[_officer_assignment()],
            committee_officers=[_officer_row()],
            roles=[{"entity_id": ROLE_A, "role_key": "committee-chair-role:902"}],
        )
    )
    assert _cited(rows, "assignment", "100:committee-chair:902:2023-24") == {
        (WSL, FIRST),
        (WSL, LAST),
    }
    # the role is cited by the union of its assignments', as every role is
    assert _cited(rows, "role", ROLE_A) == {(WSL, FIRST), (WSL, LAST)}
    assert counters["uncited_assignments"] == 0


def test_an_open_officer_span_cites_only_its_first_sighting() -> None:
    rows, _ = citation_rows(
        _inputs(
            assignments=[_officer_assignment(valid_to=None, is_active=True)],
            committee_officers=[_officer_row()],
        )
    )
    assert _cited(rows, "assignment", "100:committee-chair:902:2023-24") == {(WSL, FIRST)}


def test_a_qualified_officer_span_cites_its_own_title_only() -> None:
    capital = _officer_row(
        officer_kind="committee-vice-chair",
        committee_id="4024",
        qualifier_slug="capital",
        resource_id="committee-exec-actions:2023-24:9",
        last_resource_id="committee-exec-actions:2023-24:9",
    )
    operating = _officer_row(
        officer_kind="committee-vice-chair", committee_id="4024", qualifier_slug="operating"
    )
    rows, _ = citation_rows(
        _inputs(
            assignments=[
                _officer_assignment(
                    role_key="committee-vice-chair-role:4024:operating",
                    span_kind="committee-vice-chair",
                    span_discriminator="4024-operating",
                )
            ],
            committee_officers=[capital, operating],
        )
    )
    assert _cited(rows, "assignment", "100:committee-vice-chair:4024-operating:2023-24") == {
        (WSL, FIRST),
        (WSL, LAST),
    }


def test_an_officer_span_no_staged_row_names_is_uncited() -> None:
    _, counters = citation_rows(_inputs(assignments=[_officer_assignment()]))
    assert counters["uncited_assignments"] == 1


def test_an_officer_row_with_no_wire_is_refused_loudly() -> None:
    with pytest.raises(ValueError, match="resource_id"):
        citation_rows(_inputs(committee_officers=[_officer_row(resource_id=None)]))


# ---- adopted officers (#675): the Journal is cited where it dated the start --------------

JOURNAL = "usa_wa_legislature_journal"
ISSUE = "legjournal:hj_23_001:8c6b86077669"


def _adoption_row(**over) -> dict:
    """A joined adoption (``conformed.adopted``)."""
    row = {
        "biennium": "2023-24",
        "committee_id": "902",
        "member_id": "100",
        "officer_kind": "committee-chair",
        "qualifier_slug": None,
        "adopted_on": "2023-01-09",
        "journal": "hj_23_001",
        "source": JOURNAL,
        "resource_id": ISSUE,
    }
    row.update(over)
    return row


def test_an_officer_span_the_adoption_dated_cites_the_journal_beside_its_sightings() -> None:
    rows, counters = citation_rows(
        _inputs(
            assignments=[_officer_assignment(start_basis="dated")],
            committee_officers=[_officer_row()],
            adopted_officers=[_adoption_row()],
            roles=[{"entity_id": ROLE_A, "role_key": "committee-chair-role:902"}],
        )
    )
    expected = {(JOURNAL, ISSUE), (WSL, FIRST), (WSL, LAST)}
    assert _cited(rows, "assignment", "100:committee-chair:902:2023-24") == expected
    assert _cited(rows, "role", ROLE_A) == expected
    assert counters["uncited_assignments"] == 0


def test_an_officer_span_only_the_journal_attests_cites_the_journal() -> None:
    rows, counters = citation_rows(
        _inputs(
            assignments=[_officer_assignment(start_basis="dated")],
            adopted_officers=[_adoption_row()],
        )
    )
    assert _cited(rows, "assignment", "100:committee-chair:902:2023-24") == {(JOURNAL, ISSUE)}
    assert counters["uncited_assignments"] == 0


@pytest.mark.parametrize(
    "assignment",
    [
        {"start_basis": "observed"},  # a sighting preceded the adoption
        {"start_basis": "derived", "valid_from": "2023-01-20"},  # the adoption was refused
        {"start_basis": "dated", "valid_from": "2023-01-20"},  # dated by something else
    ],
)
def test_an_adoption_that_dated_nothing_is_never_cited(assignment) -> None:
    """A citation says how we know: a Journal the published row does not rest on is none."""
    rows, _ = citation_rows(
        _inputs(
            assignments=[_officer_assignment(**assignment)],
            committee_officers=[_officer_row()],
            adopted_officers=[_adoption_row()],
        )
    )
    assert _cited(rows, "assignment", "100:committee-chair:902:2023-24") == {
        (WSL, FIRST),
        (WSL, LAST),
    }


def test_an_adoption_cites_its_own_title_only() -> None:
    rows, _ = citation_rows(
        _inputs(
            assignments=[_officer_assignment(start_basis="dated")],
            committee_officers=[_officer_row()],
            adopted_officers=[_adoption_row(qualifier_slug="capital")],
        )
    )
    assert (JOURNAL, ISSUE) not in _cited(rows, "assignment", "100:committee-chair:902:2023-24")


def test_an_adoption_with_no_wire_is_refused_loudly() -> None:
    with pytest.raises(ValueError, match="resource_id"):
        citation_rows(_inputs(adopted_officers=[_adoption_row(resource_id=None)]))


# ---- listed officers (#678): the edition is cited on every tenure it lists -----------------

DIRECTORY = "usa_wa_legislature_directory"
EDITION_WIRE = "legdir:2023-telephone-directory-committee-assignments:aaaaaaaaaaaa"


def _listing_row(**over) -> dict:
    """A joined listing (``conformed.listed``)."""
    row = {
        "biennium": "2023-24",
        "committee_id": "902",
        "member_id": "100",
        "officer_kind": "committee-chair",
        "qualifier_slug": None,
        "edition": "2023-telephone-directory-committee-assignments",
        "source": DIRECTORY,
        "resource_id": EDITION_WIRE,
    }
    row.update(over)
    return row


def test_a_listed_officer_span_cites_the_edition_beside_its_sightings() -> None:
    """The edition confirms the holder in its biennium: a witness the row rests on too."""
    rows, _ = citation_rows(
        _inputs(
            assignments=[_officer_assignment()],
            committee_officers=[_officer_row()],
            listed_officers=[_listing_row()],
        )
    )
    assert _cited(rows, "assignment", "100:committee-chair:902:2023-24") == {
        (DIRECTORY, EDITION_WIRE),
        (WSL, FIRST),
        (WSL, LAST),
    }


def test_an_officer_span_only_editions_attest_cites_each_edition() -> None:
    later = _listing_row(resource_id="legdir:2024-telephone-directory:bbbbbbbbbbbb")
    rows, counters = citation_rows(
        _inputs(assignments=[_officer_assignment()], listed_officers=[_listing_row(), later])
    )
    assert _cited(rows, "assignment", "100:committee-chair:902:2023-24") == {
        (DIRECTORY, EDITION_WIRE),
        (DIRECTORY, "legdir:2024-telephone-directory:bbbbbbbbbbbb"),
    }
    assert counters["uncited_assignments"] == 0


def test_a_listing_cites_its_own_title_only() -> None:
    rows, _ = citation_rows(
        _inputs(
            assignments=[_officer_assignment()],
            committee_officers=[_officer_row()],
            listed_officers=[_listing_row(officer_kind="committee-vice-chair")],
        )
    )
    assert (DIRECTORY, EDITION_WIRE) not in _cited(
        rows, "assignment", "100:committee-chair:902:2023-24"
    )


def test_a_listing_with_no_wire_is_refused_loudly() -> None:
    with pytest.raises(ValueError, match="resource_id"):
        citation_rows(_inputs(listed_officers=[_listing_row(resource_id=None)]))


# ---- #479: the Presidents of the Senate and their ex-officio Rules chair ------------------

ROSTER_WIRE = "legroster:2025-06-05"


def _president_row(year: int, name: str) -> dict:
    return {
        "revision": "2025-06-05",
        "year": year,
        "order": 1,
        "name": name,
        "title": "Lt. Governor",
        "residence": None,
        "annotation": None,
        "source": ROSTER_SOURCE,
        "resource_id": ROSTER_WIRE,
    }


def _president_assignment(member_id: str, source: str, biennium: str, **over) -> dict:
    return _assignment(
        entity_id=PERSON_A,
        member_id=member_id,
        source=source,
        role_key="president-role:usa_wa_senate",
        span_kind="president",
        span_discriminator="usa_wa_senate",
        span_start_biennium=biennium,
        span_end_biennium=biennium,
        membership_type="ex_officio",
        **over,
    )


def test_a_president_who_never_sat_is_cited_by_the_officers_table() -> None:
    """The person and the span both rest on the table's row; no member row names them."""
    span = _president_assignment("mehay:1909", ROSTER_SOURCE, "1909-10")
    rows, counters = citation_rows(
        _inputs(
            person_crosswalk=[_key(f"{ROSTER_SOURCE}:mehay:1909", PERSON_A)],
            assignments=[span],
            roster_officers=[_president_row(1909, "M. E. Hay")],
        )
    )
    assert _cited(rows, "person", PERSON_A) == {(ROSTER_SOURCE, ROSTER_WIRE)}
    assert _cited(rows, "assignment", "mehay:1909:president:usa_wa_senate:1909-10") == {
        (ROSTER_SOURCE, ROSTER_WIRE)
    }
    assert (counters["uncited_persons"], counters["uncited_assignments"]) == (0, 0)


def test_a_wsl_president_span_is_cited_by_its_session_row_only() -> None:
    """A President's span is the table's claim, not the sponsor roster's: Owen was no
    senator in 2003, so his sponsor wires attest nothing about this office."""
    span = _president_assignment("321", WSL, "2003-04")
    rows, counters = citation_rows(
        _inputs(
            person_crosswalk=[_key(f"{WSL}:321", PERSON_A)],
            assignments=[span],
            sponsors=[_sponsor("321", "2003-04")],
            roster_officers=[_president_row(2003, "Brad Owen"), _president_row(2005, "Brad Owen")],
        )
    )
    assert _cited(rows, "assignment", "321:president:usa_wa_senate:2003-04") == {
        (ROSTER_SOURCE, ROSTER_WIRE)
    }
    assert counters["uncited_assignments"] == 0


def test_a_president_span_no_row_attests_is_uncited() -> None:
    span = _president_assignment("321", WSL, "2003-04")
    _, counters = citation_rows(_inputs(assignments=[span], roster_officers=[]))
    assert counters["uncited_assignments"] == 1


def test_the_ex_officio_chair_is_cited_by_the_listings_that_print_it() -> None:
    """Pritchard's 1991-92 chair is a roster-family span: it cites the directory that prints
    the Lt. Governor as chair, never his member rows (the roster family's default)."""
    chair = _assignment(
        entity_id=PERSON_A,
        member_id="joelmpritchard:1959",
        source=ROSTER_SOURCE,
        role_key="committee-chair-role:209",
        span_kind="committee-chair",
        span_discriminator="209",
        span_start_biennium="1991-92",
        span_end_biennium="1991-92",
        membership_type="ex_officio",
    )
    edition = ("usa_wa_legislature_directory", "legdir:1992-telephone-directory:aaaa")
    rows, counters = citation_rows(
        _inputs(
            assignments=[chair],
            roster=[
                {
                    "year": 1959,
                    "name": "Joel M. Pritchard",
                    **{"source": ROSTER_SOURCE, "resource_id": ROSTER_WIRE},
                }
            ],
            presiding_wires={("209", "1991-92"): {edition}},
        )
    )
    assert _cited(rows, "assignment", "joelmpritchard:1959:committee-chair:209:1991-92") == {
        edition
    }
    assert counters["uncited_assignments"] == 0


# ---- #695: a President a day-one Journal opens --------------------------------------------

JOURNAL_WIRE = ("usa_wa_legislature_journal", "legjournal:sj_27_001:abc")


def _presided_row(biennium: str) -> dict:
    return {
        "journal": "sj_27_001",
        "chamber": "Senate",
        "biennium": biennium,
        "presided_on": None,
        "printed_name": "Denny Heck",
        "title": "Lieutenant Governor",
        "signed_name": "DENNY HECK",
        "refusal": None,
        "source": JOURNAL_WIRE[0],
        "resource_id": JOURNAL_WIRE[1],
    }


def test_a_president_a_day_one_journal_opens_is_cited_by_that_journal() -> None:
    """H1: 2027-28 before an edition prints it — the span and the person rest on the
    Journal; the table's 2025-26 still cites the table alone."""
    rows, counters = citation_rows(
        _inputs(
            person_crosswalk=[_key(f"{WSL}:31656", PERSON_A)],
            assignments=[
                _president_assignment("31656", WSL, "2025-26"),
                _president_assignment("31656", WSL, "2027-28"),
            ],
            roster_officers=[_president_row(2025, "Denny Heck")],
            journal_presiding=[_presided_row("2027-28")],
        )
    )
    assert _cited(rows, "assignment", "31656:president:usa_wa_senate:2027-28") == {JOURNAL_WIRE}
    assert _cited(rows, "assignment", "31656:president:usa_wa_senate:2025-26") == {
        (ROSTER_SOURCE, ROSTER_WIRE)
    }
    assert JOURNAL_WIRE in _cited(rows, "person", PERSON_A)
    assert counters["uncited_assignments"] == 0


# ---- projected officers (#676) -------------------------------------------------------


def test_a_projected_officer_span_cites_every_revision_that_printed_it() -> None:
    """A Chair-elect is attested by the caucus documents that named them, never by the
    member's listing: that names the member, not the projection."""
    slate = ("usa_wa_caucus_hdc", "coc:2027-28:2026-12-07:7704e150407a:email/b60ee96c3e91cfd6")
    post = ("usa_wa_caucus_hdc", "coc:2027-28:2026-12-09:0f0b932d8bac:blog/x")
    key = ("100", "committee-chair-elect", "31643", "2027-28")
    rows, counters = citation_rows(
        _inputs(
            assignments=[
                _assignment(
                    role_key="committee-chair-elect-role:31643",
                    span_kind="committee-chair-elect",
                    span_discriminator="31643",
                    span_start_biennium="2027-28",
                    span_end_biennium="2027-28",
                    valid_from="2026-12-07",
                    valid_to="2027-01-10",
                )
            ],
            sponsors=[_sponsor("100", "2027-28")],
            projected_wires={key: {slate, post}},
        )
    )
    assert _cited(rows, "assignment", "100:committee-chair-elect:31643:2027-28") == {slate, post}
    assert counters["uncited_assignments"] == 0


def test_a_provisional_committee_is_cited_by_the_revision_that_first_prints_it() -> None:
    """#722: the org rests on a caucus revision, so it stays inside the zero gate."""
    provisional = "provisional_committee_2027_28_house_tenant_and_consumer_protection"
    wire = ("usa_wa_caucus_hdc", "coc:2027-28:2026-12-07:x:email/1")
    crosswalk = [_key(f"{WSL}:{provisional}", ORG_A)]
    rows, counters = citation_rows(
        _inputs(org_crosswalk=crosswalk, provisional_wires={provisional: wire})
    )
    assert _cited(rows, "organization", ORG_A) == {wire}
    assert counters["uncited_organizations"] == 0

    _, counters = citation_rows(_inputs(org_crosswalk=crosswalk))
    assert counters["uncited_organizations"] == 1
