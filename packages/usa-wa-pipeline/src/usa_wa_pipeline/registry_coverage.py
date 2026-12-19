"""Registry coverage probe (#412 PR B): the registry binds every identity the build derives.

    python -m usa_wa_pipeline.registry_coverage [--db PATH]

Write-free. Rebuilds both span families from the built duckdb's own staging
tables (the inputs the ``assignments`` model read) plus the curated operator
events, then joins them against the registry **as the registrar has just left
it**, and gates three counters at zero:

- ``unregistered_spans`` — spans whose member has no person key. The
  ``assignments`` model inner-joins the crosswalk, so these drop from the
  published table silently; nothing in the build can see them (#403).
- ``unregistered_orgs`` / ``unregistered_roles`` — role-dimension rows whose
  org or role key is unbound. ``roles.org_entity_id`` is untested and
  ``roles.entity_id`` is only ``unique``, so a null publishes.
- ``unregistered_bill_versions`` (#28) — staged legislation versions with no
  ``bill_version`` key. ``bill_versions`` inner-joins the crosswalk, so these
  drop from every legislation dataset silently.

**Split out of ``parity_spans``,** which compared against the canonical oracle
and retired with it in PR E. These three never needed that oracle, and they are
the only nightly alarm for data silently falling out of the published tables.

**Post-registrar, never in-build.** The registrar runs between the nightly's two
builds (#661): after the staging and matching tiers it reads, before the conformed
tier that reads the registry, so a new legislator, seat or committee is bound in
the build that first sees it. Only a gap the registrar did NOT close (a refusal
left for triage) alarms. As a dbt test that gap would abort the night before
publish, where a registrar refusal is counted, never fatal; here it runs where the
parity probes ran, after publish, and is counted like them.

``seat_overlaps_unclipped`` (#360) rides along, reported and not gated: the
``assignments`` model computes it on every build and a dbt model cannot report.
So do the roster annotation windows' counts (``annotation_windows``, #501 D6a):
``contradicted`` names an operator event its own roster clause disagrees with. And the
committee officers (``committee_officers``, #650): staged, built and refused per biennium,
the join rate, a sample of the refusals by name, and the titles excluded by decision (a
budget cabinet), counted apart under ``excluded``. Under its ``adopted`` (#675), the day-one
Journals' adoptions: per Journal, how many were staged, joined to ids, dated a start (and how
many of those no CAS signer evidences), kept ``observed`` or refused, each refusal by name, and
any Journal read from an issue other than its latest, which read no list (``not_latest``).
Under its ``listed`` (#678), the directories' listings: per edition, how many were staged,
joined to ids, confirmed a sighted or adopted tenure, built one alone (``listed_only``) or
were refused, each refusal by name. And ``wsl_stubs`` (#755): WSL's name-blanked stubs per
biennium in ``stg_wsl_sponsors`` and ``stg_wsl_first_seen``, which every reader screens out
(``usa_wa_pipeline.stubs``). Counted so a new pattern is noticed rather than absorbed: the
2027-28 listing gaining its first stubs, or a biennium's count jumping.

Exit ``0`` clean · ``1`` any gated counter nonzero · ``4`` degraded — the build
holds no sponsors, no roster rows, or sponsors with no ballot rows. Each would
read as zero unregistered identities having compared nothing.
"""

from __future__ import annotations

import argparse
import os
from collections import Counter
from datetime import date
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.registry import KIND_BILL_VERSION, KIND_ORG, KIND_PERSON, KIND_ROLE
from clearinghouse_domain_legislative.seat_clipping import Capacity
from clearinghouse_domain_legislative.tenure_spans import TenureSpan
from usa_wa_pipeline.conformed.capacity import seat_capacity
from usa_wa_pipeline.conformed.officers import OfficerReport
from usa_wa_pipeline.conformed.roles import SOURCE as ROLE_SOURCE
from usa_wa_pipeline.conformed.roles import role_rows, span_slots
from usa_wa_pipeline.conformed.spans import (
    SpanInputs,
    as_of_date,
    assignment_rows,
    build_families,
    current_biennium,
    entity_index,
)
from usa_wa_pipeline.operator_read import operator_event_rows
from usa_wa_pipeline.registrar import load_bill_version_keys
from usa_wa_pipeline.registry_read import crosswalk_rows
from usa_wa_pipeline.staging_read import load_staging
from usa_wa_pipeline.stubs import stubs_by_biennium

logger = get_logger(__name__)

#: Stable ledger identity (#178).
JOB_SLUG = "registry-coverage"

_DEFAULT_DB = "data/pipeline.duckdb"

#: Counters that must be ZERO. The exit code is the alert (#49): a counter that
#: only reaches journald tells nobody.
GATED_COUNTERS = (
    "unregistered_spans",
    "unregistered_orgs",
    "unregistered_roles",
    "unregistered_bill_versions",
)

#: How many unbound keys of each kind a report names.
_SAMPLE = 20


def coverage_counters(
    families: dict[str, list[TenureSpan]],
    *,
    persons: dict[str, str],
    orgs: dict[str, str],
    roles: dict[str, str],
    capacity: Capacity | None = None,
) -> dict[str, Any]:
    """Both families ⨝ the three crosswalks → the counters, plus a sample of each
    unbound key so the report says what to register or adjudicate.

    The roles are derived from every span, not only the registered ones —
    ``parity_spans``' rule (CR 86): from the joined rows, a person gap would hide
    the roles only that person's spans name.
    """
    _rows, join = assignment_rows(families, persons, capacity=capacity)
    derived_roles, role_join = role_rows(span_slots(families), orgs, roles)
    return {
        "spans": join["spans"],
        "registered_spans": join["published"],
        "unregistered_spans": join["unregistered_spans"],
        "seat_overlaps_unclipped": join["seat_overlaps_unclipped"],
        "roles": role_join["roles"],
        "unregistered_orgs": role_join["unregistered_orgs"],
        "unregistered_roles": role_join["unregistered_roles"],
        "unregistered_sample": {
            "persons": sorted(
                {
                    f"{source}:{span.member_id}"
                    for source, family in families.items()
                    for span in family
                    if f"{source}:{span.member_id}" not in persons
                }
            )[:_SAMPLE],
            "orgs": sorted(
                {
                    f"{ROLE_SOURCE}:{row['org_source_id']}"
                    for row in derived_roles
                    if row["org_entity_id"] is None
                }
            )[:_SAMPLE],
            "roles": sorted(
                f"{ROLE_SOURCE}:{row['role_key']}"
                for row in derived_roles
                if row["entity_id"] is None
            )[:_SAMPLE],
        },
    }


def run_coverage(
    staging: dict[str, list[dict[str, Any]]],
    *,
    events: list[Any],
    persons: dict[str, str],
    orgs: dict[str, str],
    roles: dict[str, str],
    bill_version_keys: list[str],
    bill_versions: dict[str, str],
    current_biennium: str,
    as_of: date,
) -> JobResult:
    """Rebuild the families and gate the join. Pure: the job does the reads."""
    # Each guard names what is missing (CR 69's rule): the builders would either
    # raise through the harness, losing the counters, or build a family short
    # and report the missing identities as none.
    if not staging["sponsors"]:
        logger.warning("registry_coverage_empty_sponsors")
        return JobResult.degraded({"empty_sponsors": True})
    if not staging["roster"]:
        logger.warning("registry_coverage_empty_roster_rows")
        return JobResult.degraded({"empty_roster_rows": True})
    if not staging["sos_results"]:
        logger.warning("registry_coverage_empty_sos_rows")
        return JobResult.degraded({"empty_sos_rows": True})
    if not staging["sos_archive"]:
        logger.warning("registry_coverage_empty_archive_rows")
        return JobResult.degraded({"empty_archive_rows": True})

    window_counts: Counter = Counter()
    elect_counts: Counter = Counter()
    officer_report = OfficerReport()
    families = build_families(
        SpanInputs(**staging, events=events),
        current_biennium=current_biennium,
        as_of=as_of,
        window_counts=window_counts,
        elect_counts=elect_counts,
        officer_report=officer_report,
    )
    counters = coverage_counters(
        families,
        persons=persons,
        orgs=orgs,
        roles=roles,
        # the capacity the `assignments` model clips with (#501 D4)
        capacity=seat_capacity(staging["roster"]),
    )
    # the roster's annotation windows (#501 D6a): `contradicted` is an operator event
    # that disagrees with its own roster clause — reported, never gated (CR 7)
    counters["annotation_windows"] = dict(window_counts)
    # #600: WSL lists winners for weeks after the general, so an unlisted one is a count
    # here, never a gate; `ambiguous` and `no_evidence` are the never-guessed seats
    counters["member_elects"] = dict(elect_counts)
    # #650: the committee officers' per-biennium join rate and every refusal by name —
    # reported, never gated: a title the build can't place is a finding, not a failed night
    counters["committee_officers"] = officer_report.counters(sample=_SAMPLE)
    # #755: WSL's name-blanked stubs per biennium in both flagged staging datasets — reported,
    # never gated, so a new pattern (a roll of departures into a new listing) is noticed
    counters["wsl_stubs"] = {
        "sponsors": stubs_by_biennium(staging["sponsors"]),
        "first_seen": stubs_by_biennium(staging.get("first_seen", [])),
    }
    unbound_versions = sorted(key for key in bill_version_keys if key not in bill_versions)
    counters["bill_versions"] = len(bill_version_keys)
    counters["unregistered_bill_versions"] = len(unbound_versions)
    counters["unregistered_sample"]["bill_versions"] = unbound_versions[:_SAMPLE]
    counters["integrity_failures"] = [name for name in GATED_COUNTERS if counters[name]]
    clean = not counters["integrity_failures"]
    (logger.info if clean else logger.error)(
        "registry_coverage_report", extra={"summary": counters}
    )
    if not clean:
        return JobResult.failed(counters, exit_code=1)
    return JobResult.ok(counters)


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--db",
        default=None,
        help="Built pipeline duckdb (default: USA_WA_PIPELINE_DB, else data/pipeline.duckdb).",
    )


async def _coverage_job(ctx: JobContext) -> JobResult:
    """Read the build and the registry, then gate."""
    session = ctx.require_session()
    db_path = ctx.args.db or os.environ.get("USA_WA_PIPELINE_DB", _DEFAULT_DB)
    return run_coverage(
        load_staging(db_path),
        events=await operator_event_rows(session),
        persons=entity_index(await crosswalk_rows(session, KIND_PERSON)),
        orgs=entity_index(await crosswalk_rows(session, KIND_ORG)),
        roles=entity_index(await crosswalk_rows(session, KIND_ROLE)),
        bill_version_keys=load_bill_version_keys(db_path),
        bill_versions=entity_index(await crosswalk_rows(session, KIND_BILL_VERSION)),
        current_biennium=current_biennium(),
        as_of=as_of_date(),
    )


def main(argv: list[str] | None = None) -> int:
    """Gate the registry's coverage of the build at zero unbound identities."""
    return run_job(
        JOB_SLUG,
        _coverage_job,
        argv=argv,
        prog="python -m usa_wa_pipeline.registry_coverage",
        description="Write-free: the registry binds every person, org and role the build derives.",
        extra_args=_add_args,
        commit=False,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
