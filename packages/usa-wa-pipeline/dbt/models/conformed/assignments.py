"""assignments (#309): merged tenure spans, joined to the person crosswalk.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.spans`
(docs/PIPELINE.md § TDD policy). The span engine and every guard it carries
are imported unchanged from the domain and the adapter; the 4-part span
`source_id` becomes real columns here.
"""

from clearinghouse_core.registry import KIND_PERSON
from usa_wa_pipeline.conformed.capacity import seat_capacity
from usa_wa_pipeline.conformed.memberships import unmatched_memberships
from usa_wa_pipeline.conformed.spans import (
    ASSIGNMENT_SCHEMA,
    SpanInputs,
    as_of_date,
    assignment_rows,
    build_families,
    current_biennium,
    entity_index,
)
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.operator_read import operator_events
from usa_wa_pipeline.registry_read import crosswalk_frame


def model(dbt, session):
    dbt.config(materialized="table")
    roster = dbt.ref("stg_roster_members").df().to_dict("records")
    never_seated_stale: list = []
    # One resolve of the roster corpus feeds both families — see
    # `conformed.spans.build_families`, the sequence `registry_coverage` runs
    # too.
    families = build_families(
        SpanInputs(
            sponsors=dbt.ref("stg_wsl_sponsors").df().to_dict("records"),
            committee_members=dbt.ref("stg_wsl_committee_members").df().to_dict("records"),
            roster=roster,
            sos_results=dbt.ref("stg_sos_results").df().to_dict("records"),
            # #140: the results archive's House generals, 1990-2006, never in stg_sos_results
            sos_archive=dbt.ref("stg_sos_archive_house").df().to_dict("records"),
            first_seen=dbt.ref("stg_wsl_first_seen").df().to_dict("records"),
            elections=dbt.ref("stg_sos_election").df().to_dict("records"),
            # #650: the committee officers, clamped to the memberships built beside them
            committee_officers=dbt.ref("stg_wsl_committee_officers").df().to_dict("records"),
            committees=dbt.ref("stg_wsl_committees").df().to_dict("records"),
            # #675: the day-one Journals' adoptions, folded with the sightings of one tenure
            journal_officers=dbt.ref("stg_journal_committee_officers").df().to_dict("records"),
            # #678: the directories' listings, confirming a tenure or standing alone
            directory_officers=dbt.ref("stg_directory_committee_officers").df().to_dict("records"),
            # #479: the Presidents of the Senate, from the members PDF's officers table
            roster_officers=dbt.ref("stg_roster_officers").df().to_dict("records"),
            # #695: the day-one Senate Journals' presiding Presidents, for a biennium the
            # table prints no session of
            journal_presiding=dbt.ref("stg_journal_presiding_officers").df().to_dict("records"),
            # #676: the caucus proposals' projected officers (Chair-elect, Vice Chair-elect)
            caucus_officers=dbt.ref("stg_caucus_committee_officers").df().to_dict("records"),
            events=operator_events(),
        ),
        # USA_WA_BIENNIUM pins a scoped rebuild; shared with both probes
        current_biennium=current_biennium(),
        # the day an operator event must reach to apply, from the same pin (#617)
        as_of=as_of_date(),
        never_seated_stale=never_seated_stale,
    )
    # An inert substitute entry is a stale adjudication (#501 D5): its span
    # re-keyed or its member merged away. Refused here, where the whole corpus is
    # in hand; a hermetic build has no spans to judge.
    if any(families.values()) and (stale := unmatched_memberships(families)):
        raise ValueError(
            "SUBSTITUTE_TENURES entries match no built span — re-adjudicate them in "
            f"usa_wa_pipeline/conformed/memberships.py: {[t.key for t in stale]}"
        )
    # Likewise a never_seated attestation no family applied (#598 spec § 1.5, which
    # replaced #546's curated table): its spans re-keyed, and would publish again.
    if any(families.values()) and never_seated_stale:
        raise ValueError(
            "never_seated operator events remove no span — supersede or retract them "
            "(python -m usa_wa_adapter_legislature.operators.cli --list): "
            f"{[(e.member_id, e.effective_date.isoformat()) for e in never_seated_stale]}"
        )
    # The join's counters — `unregistered_spans` above all — are reported by
    # `usa_wa_pipeline.registry_coverage`, not from here (CR 68; #412 PR B). A
    # `dbt build` never calls `configure_logging`, so a logger in a Python model
    # emits nothing: the info path is dropped and the warning path reaches
    # `logging.lastResort`, which prints the message and discards `extra`.
    # Round 4 logged from here and the counters reached no one; the probe
    # recomputes the same join under the job harness, after the registrar.
    # The clip reads the same capacity `role_periods` publishes (#501 D1/D4).
    rows, _counters = assignment_rows(
        families, entity_index(crosswalk_frame(KIND_PERSON)), capacity=seat_capacity(roster)
    )
    return typed_relation(session, rows, ASSIGNMENT_SCHEMA)
