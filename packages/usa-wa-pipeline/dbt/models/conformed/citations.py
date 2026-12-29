"""citations (#313): every published entity → the raw wires that attest it.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.citations`
(docs/PIPELINE.md § TDD policy). Internal tier: materialized and loaded into the
serving schema so `/provenance/{type}/{id}` keeps answering now the Postgres
provenance tables are gone (#412 PR F), but not part of the subscriber contract.

Counters were reported by `usa_wa_pipeline.parity_spans` (retired, #412 PR E), not from here — a
`dbt build` never calls `configure_logging`, so a logger in a Python model
emits nothing (the round-4 lesson recorded in `conformed/assignments.py`).
"""

from usa_wa_pipeline.conformed.adopted import adopt_officers
from usa_wa_pipeline.conformed.citations import CITATION_SCHEMA, CitationInputs, citation_rows
from usa_wa_pipeline.conformed.listed import list_officers
from usa_wa_pipeline.conformed.presidents import presiding_wires
from usa_wa_pipeline.conformed.projected import projected_wires, provisional_wires
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    sponsors = dbt.ref("stg_wsl_sponsors").df().to_dict("records")
    committees = dbt.ref("stg_wsl_committees").df().to_dict("records")
    caucus_officers = dbt.ref("stg_caucus_committee_officers").df().to_dict("records")
    rows, _counters = citation_rows(
        CitationInputs(
            person_crosswalk=dbt.ref("person_crosswalk").df().to_dict("records"),
            org_crosswalk=dbt.ref("org_crosswalk").df().to_dict("records"),
            roles=dbt.ref("roles").df().to_dict("records"),
            assignments=dbt.ref("assignments").df().to_dict("records"),
            sponsors=sponsors,
            committee_members=dbt.ref("stg_wsl_committee_members").df().to_dict("records"),
            committees=committees,
            meetings=dbt.ref("stg_wsl_meetings").df().to_dict("records"),
            pdc=dbt.ref("stg_pdc_winners").df().to_dict("records"),
            roster=dbt.ref("stg_roster_members").df().to_dict("records"),
            committee_officers=dbt.ref("stg_wsl_committee_officers").df().to_dict("records"),
            # #675: the Journal that dated an adopted officer's start, joined as the span
            # build joins it
            adopted_officers=adopt_officers(
                dbt.ref("stg_journal_committee_officers").df().to_dict("records"),
                sponsors=sponsors,
                committees=committees,
            ),
            # #678: each edition that lists an officer's tenure, joined as the span build
            # joins it
            listed_officers=list_officers(
                dbt.ref("stg_directory_committee_officers").df().to_dict("records"),
                sponsors=sponsors,
                committees=committees,
            ),
            # #479: the Presidents of the Senate table, and the listings that print the
            # President as Senate Rules' chair
            roster_officers=dbt.ref("stg_roster_officers").df().to_dict("records"),
            # #695: the day-one Journals that open a biennium the table does not print
            journal_presiding=dbt.ref("stg_journal_presiding_officers").df().to_dict("records"),
            presiding_wires=presiding_wires(
                dbt.ref("stg_directory_committee_officers").df().to_dict("records"),
                dbt.ref("stg_journal_committee_officers").df().to_dict("records"),
                committees=committees,
            ),
            # #676: the caucus revisions that printed each projected officer
            projected_wires=projected_wires(
                caucus_officers,
                sponsors=sponsors,
                committees=committees,
            ),
            # #722: the revision that first printed each provisional committee
            provisional_wires=provisional_wires(caucus_officers),
        )
    )
    return typed_relation(session, rows, CITATION_SCHEMA)
