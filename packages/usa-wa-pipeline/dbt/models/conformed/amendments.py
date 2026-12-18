"""amendments (#719): one row per amendment offering, keyed (year, name, floor_number, ordinal).

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.amendments`
(docs/PIPELINE.md § TDD policy): staging ⨝ bill_versions on (biennium, bill_id), the
document list's chamber, and the sponsor matched by name, then through the crosswalks.
"""

from clearinghouse_core.registry import KIND_ORG, KIND_PERSON
from usa_wa_pipeline.conformed.amendments import AMENDMENTS_SCHEMA, amendment_rows
from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.conformed.spans import entity_index
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.registry_read import crosswalk_frame


def model(dbt, session):
    dbt.config(materialized="table")
    rows, _counters = amendment_rows(
        records(dbt.ref("stg_wsl_amendments")),
        documents=records(dbt.ref("stg_wsl_amendment_documents")),
        members=records(dbt.ref("stg_wsl_sponsors")),
        committees=records(dbt.ref("stg_wsl_committees")),
        versions=records(dbt.ref("bill_versions")),
        persons=entity_index(crosswalk_frame(KIND_PERSON)),
        orgs=entity_index(crosswalk_frame(KIND_ORG)),
    )
    return typed_relation(session, rows, AMENDMENTS_SCHEMA)
