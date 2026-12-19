"""The post-registrar registry-coverage probe (#412 PR B).

Three counters split out of ``parity_spans``, which PR E retired with the
canonical oracle it compared against. These three never needed that oracle:
each asks whether the REGISTRY, as the registrar has just left it, binds every
identity the build derives. They must not become in-build dbt tests — a new
legislator or committee is unregistered in the first build that sees it by
design, and a failed build never reaches the registrar that would register it.
"""

from argparse import Namespace
from dataclasses import replace
from datetime import date

import pytest
from staging_fakes import (
    CURRENT,
    archive_row,
    ballot_row,
    roster_row,
    sponsor_row,
    write_staging_db,
)

from clearinghouse_core.job import OUTCOME_DEGRADED, OUTCOME_FAILED, OUTCOME_OK, JobContext
from clearinghouse_domain_legislative.seat_clipping import CapacityPeriod
from clearinghouse_domain_legislative.span_kinds import KIND_PARTY, KIND_SENATE
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_pipeline.conformed.spans import ROSTER_SOURCE, SOURCE
from usa_wa_pipeline.registry_coverage import (
    GATED_COUNTERS,
    _coverage_job,
    coverage_counters,
    run_coverage,
)

#: Every operator event due (usa-wa#617); the #617 cases below pass their own day.
ALL_DUE = date.max


def _span(member_id: str, kind: str = KIND_PARTY, discriminator: str = "democratic") -> TenureSpan:
    return TenureSpan(
        member_id=member_id,
        kind=kind,
        discriminator=discriminator,
        start_biennium="2023-24",
        end_biennium="2025-26",
        valid_from=date(2023, 1, 9),
        valid_to=None,
        is_active=True,
    )


#: A registry that binds everything `_span("100")` derives.
PERSONS = {f"{SOURCE}:100": "01PERSON"}
ORGS = {f"{SOURCE}:party-democratic": "01ORG"}
ROLES = {f"{SOURCE}:party-role:democratic": "01ROLE"}


def _counters(families, *, persons=PERSONS, orgs=ORGS, roles=ROLES) -> dict:
    return coverage_counters(families, persons=persons, orgs=orgs, roles=roles)


def test_the_unclipped_count_reads_the_builds_capacity():
    """The same capacity the `assignments` model passes (#501 D4), so the counter is the
    build's own: a lawful co-holder is declined as a multi-holder period, not clipped."""

    def seat(member: str, frm: date) -> TenureSpan:
        return replace(
            _span(member, KIND_SENATE, "19"),
            start_biennium="1889-90",
            end_biennium="1889-90",
            valid_from=frm,
            valid_to=date(1890, 12, 31),
            is_active=False,
            start_basis="dated" if frm.month > 1 else "observed",
            end_basis="observed",
        )

    families = {SOURCE: [seat("100", date(1889, 1, 1)), seat("200", date(1889, 3, 1))]}
    capacity = {(KIND_SENATE, "19"): (CapacityPeriod(date(1889, 1, 1), date(1890, 12, 31), 5),)}
    counters = coverage_counters(
        families, persons=PERSONS, orgs=ORGS, roles=ROLES, capacity=capacity
    )
    assert counters["seat_overlaps_unclipped"] == 1


def test_a_fully_registered_build_counts_zero():
    counters = _counters({SOURCE: [_span("100")], ROSTER_SOURCE: []})
    span_gates = ("unregistered_spans", "unregistered_orgs", "unregistered_roles")
    assert {name: counters[name] for name in span_gates} == dict.fromkeys(span_gates, 0)
    assert (counters["spans"], counters["registered_spans"], counters["roles"]) == (1, 1, 1)


def test_an_unregistered_person_is_counted_not_dropped():
    """The `assignments` model's inner join drops this span silently (#403 class);
    here it is counted."""
    counters = _counters({SOURCE: [_span("100"), _span("200")], ROSTER_SOURCE: []})
    assert counters["unregistered_spans"] == 1
    assert counters["registered_spans"] == 1
    assert counters["unregistered_sample"]["persons"] == [f"{SOURCE}:200"]


def test_roles_are_derived_from_every_span_not_only_registered_ones():
    """A seat exists whether or not its holder is registered (CR 86): with no
    person key at all, the role is still derived, and still bound."""
    counters = _counters({SOURCE: [_span("100")], ROSTER_SOURCE: []}, persons={})
    assert counters["roles"] == 1
    assert counters["unregistered_roles"] == counters["unregistered_orgs"] == 0


def test_the_clip_residue_is_reported_beside_the_gate():
    """`seat_overlaps_unclipped` (#360) moved here from `parity_spans` too:
    reported, never gated."""
    counters = _counters({SOURCE: [_span("100")], ROSTER_SOURCE: []})
    assert counters["seat_overlaps_unclipped"] == 0
    assert "seat_overlaps_unclipped" not in GATED_COUNTERS


def test_the_two_families_resolve_in_their_own_identity_spaces():
    """A roster member id is a key in the roster source's space, never the WSL one."""
    counters = _counters({SOURCE: [], ROSTER_SOURCE: [_span("100")]})
    assert counters["unregistered_spans"] == 1


def test_an_unregistered_org_is_counted():
    assert _counters({SOURCE: [_span("100")], ROSTER_SOURCE: []}, orgs={})["unregistered_orgs"] == 1


def test_an_unregistered_role_is_counted():
    counters = _counters({SOURCE: [_span("100")], ROSTER_SOURCE: []}, roles={})
    assert counters["unregistered_roles"] == 1


def test_the_gated_counters_are_the_three_split_out_of_parity_spans_and_the_versions():
    assert GATED_COUNTERS == (
        "unregistered_spans",
        "unregistered_orgs",
        "unregistered_roles",
        "unregistered_bill_versions",
    )


# --- the gate ------------------------------------------------------------------


def _staging(**over) -> dict:
    staging = {
        "sponsors": [sponsor_row()],
        "committee_members": [],
        "roster": [roster_row()],
        "sos_results": [ballot_row()],
        "sos_archive": [archive_row()],
    }
    staging.update(over)
    return staging


VERSION_KEYS = ["usa_wa_legislature:2025-26:HB 1000"]


def _run(staging, *, persons=None, orgs=None, roles=None, bill_versions=None, version_keys=None):
    return run_coverage(
        staging,
        events=[],
        persons=persons if persons is not None else {},
        orgs=orgs if orgs is not None else {},
        roles=roles if roles is not None else {},
        bill_version_keys=VERSION_KEYS if version_keys is None else version_keys,
        bill_versions=bill_versions if bill_versions is not None else {},
        current_biennium=CURRENT,
        as_of=ALL_DUE,
    )


def test_an_empty_registry_fails_and_names_what_tripped():
    result = _run(_staging())
    assert result.outcome == OUTCOME_FAILED
    assert result.exit_code == 1
    assert set(result.counters["integrity_failures"]) == set(GATED_COUNTERS)


def test_a_registry_binding_everything_passes():
    """Bind every key the fixture derives — read off a failing run, so the test
    states no key shape of its own."""
    staging = _staging()
    first = _run(staging)
    assert first.outcome == OUTCOME_FAILED
    keys = first.counters["unregistered_sample"]
    result = _run(
        staging,
        persons=dict.fromkeys(keys["persons"], "01P"),
        orgs=dict.fromkeys(keys["orgs"], "01O"),
        roles=dict.fromkeys(keys["roles"], "01R"),
        bill_versions=dict.fromkeys(keys["bill_versions"], "01V"),
    )
    assert result.outcome == OUTCOME_OK, result.counters
    assert result.counters["integrity_failures"] == []


def test_an_unregistered_bill_version_is_counted_and_named():
    """#28: a staged version the registrar left unbound drops out of bill_versions'
    entity join; only this probe sees it."""
    result = _run(_staging(), version_keys=VERSION_KEYS + ["usa_wa_legislature:2025-26:SHB 1000"])
    assert result.counters["bill_versions"] == 2
    assert result.counters["unregistered_bill_versions"] == 2
    assert result.counters["unregistered_sample"]["bill_versions"] == [
        "usa_wa_legislature:2025-26:HB 1000",
        "usa_wa_legislature:2025-26:SHB 1000",
    ]
    assert "unregistered_bill_versions" in result.counters["integrity_failures"]


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"sponsors": []}, "empty_sponsors"),
        ({"roster": []}, "empty_roster_rows"),
        ({"sos_results": []}, "empty_sos_rows"),
        ({"sos_archive": []}, "empty_archive_rows"),
    ],
)
def test_a_build_missing_an_input_degrades_rather_than_passing(over, reason):
    """A probe that compared nothing must say so: an empty input would read as
    zero unregistered identities."""
    result = _run(_staging(**over))
    assert result.outcome == OUTCOME_DEGRADED
    assert result.counters[reason] is True


def test_the_wsl_stubs_are_counted_per_biennium_and_never_gated():
    """#755: an informational count of WSL's name-blanked stubs per biennium, in both
    staging datasets that carry the flag, so a new pattern (a 2027-28 roll of departures,
    say) is noticed rather than absorbed. Bienniums without a stub are left out."""
    stub = {"name": " ", "first_name": None, "last_name": None, "district": None, "stub": True}
    sponsors = [
        sponsor_row(),
        sponsor_row("7", biennium="2023-24", **stub),
        sponsor_row("8", biennium="2023-24", **stub),
        sponsor_row("9", **stub),
    ]
    first_seen = [
        {
            "biennium": "2023-24",
            "member_id": "7",
            "first_seen_at": "2026-11-25T08:03:42Z",
            "stub": True,
        },
        {
            "biennium": CURRENT,
            "member_id": "100",
            "first_seen_at": "2026-11-25T08:03:42Z",
            "stub": False,
        },
    ]
    result = _run(_staging(sponsors=sponsors, first_seen=first_seen))
    assert result.counters["wsl_stubs"] == {
        "sponsors": {"2023-24": 2, CURRENT: 1},
        "first_seen": {"2023-24": 1},
    }
    assert "wsl_stubs" not in result.counters["integrity_failures"]
    assert _run(_staging()).counters["wsl_stubs"] == {"sponsors": {}, "first_seen": {}}


def test_the_committee_officers_are_reported_by_biennium_with_each_refusal_named():
    """#650: refusals are counted and named, never gated — a CAS title the build can't
    place costs the night nothing, and the operator reads which one and why."""
    officer = {
        "biennium": CURRENT,
        "committee_id": "902",
        "member_id": "9",
        "name": "Owen",
        "position": "Chair",
        "officer_kind": "committee-chair",
        "refusal": None,
        "source": "usa_wa_legislature",
        "resource_id": f"committee-exec-actions:{CURRENT}:1",
    }
    result = _run(_staging(committee_officers=[officer]))
    report = result.counters["committee_officers"]
    assert report["bienniums"][CURRENT] == {
        "staged": 1,
        "built": 0,
        "refused": {"member_not_listed": 1},
    }
    assert report["join_rate"][CURRENT] == 0.0
    assert [(r["member_id"], r["reason"]) for r in report["refusals"]] == [
        ("9", "member_not_listed")
    ]
    assert "committee_officers" not in result.counters["integrity_failures"]


def test_the_adopted_officers_are_reported_by_journal_with_each_refusal_named():
    """#675: an adoption that joins nothing is counted and named, never gated."""
    adoption = {
        "journal": "sj_25_001",
        "chamber": "Senate",
        "biennium": CURRENT,
        "adopted_on": "2025-01-13",
        "committee_name": "Rules",
        "printed_name": "Heck",
        "surname": "Heck",
        "position": "Chair",
        "officer_kind": "committee-chair",
        "refusal": None,
        "latest_issue": True,
        "source": "usa_wa_legislature_journal",
        "resource_id": "legjournal:sj_25_001:d7e025565c75",
    }
    result = _run(_staging(journal_officers=[adoption]))
    report = result.counters["committee_officers"]["adopted"]
    assert report["journals"]["sj_25_001"]["staged"] == 1
    assert report["journals"]["sj_25_001"]["refused"] == {"committee_not_listed": 1}
    assert [(r["printed_name"], r["reason"]) for r in report["refusals"]] == [
        ("Heck", "committee_not_listed")
    ]
    assert "committee_officers" not in result.counters["integrity_failures"]


def test_the_listed_officers_are_reported_by_edition_with_each_refusal_named():
    """#678: a listing that joins nothing is counted and named, never gated."""
    listing = {
        "edition": "2025-26-committee-assignment-telephone-directory",
        "chamber": "Senate",
        "printed_year": 2025,
        "biennium": CURRENT,
        "committee_name": "Rules",
        "printed_name": "Heck",
        "surname": "Heck",
        "position": "Chair",
        "officer_kind": "committee-chair",
        "refusal": None,
        "source": "usa_wa_legislature_directory",
        "resource_id": "legdir:2025-26-committee-assignment-telephone-directory:0123456789ab",
    }
    result = _run(_staging(directory_officers=[listing]))
    report = result.counters["committee_officers"]["listed"]
    edition = report["editions"]["2025-26-committee-assignment-telephone-directory"]
    assert (edition["staged"], edition["refused"]) == (1, {"presiding_officer": 1})
    assert "committee_officers" not in result.counters["integrity_failures"]


# --- the job, against the test database's (empty) registry --------------------


@pytest.mark.db
async def test_the_job_reads_the_build_and_the_registry(db_session, tmp_path):
    db_path = write_staging_db(
        str(tmp_path / "pipeline.duckdb"),
        sponsors=[sponsor_row()],
        roster=[roster_row()],
        sos=[ballot_row()],
        archive=[archive_row()],
    )
    ctx = JobContext(
        name="registry-coverage",
        args=Namespace(db=db_path),
        session=db_session,
        session_factory=None,
        dry_run=False,
    )
    result = await _coverage_job(ctx)
    assert result.outcome == OUTCOME_FAILED
    assert result.counters["unregistered_spans"] == result.counters["spans"] > 0
    # #501 CR 7: the annotation-window counts reach the operator here, reported only
    assert isinstance(result.counters["annotation_windows"], dict)
    assert "annotation_windows" not in GATED_COUNTERS
