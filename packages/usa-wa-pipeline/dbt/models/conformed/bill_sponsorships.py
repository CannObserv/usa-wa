"""bill_sponsorships (#28): each observation of a version's sponsor list.

Thin binder over `usa_wa_pipeline.conformed.legislation.bill_sponsorship_rows`:
a sponsor's kind is the crosswalk (person or org) that resolves its WSL id.
"""

from clearinghouse_core.registry import KIND_ORG, KIND_PERSON
from usa_wa_pipeline.conformed.legislation import (
    BILL_SPONSORSHIP_SCHEMA,
    bill_sponsorship_rows,
    records,
)
from usa_wa_pipeline.conformed.spans import entity_index
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.registry_read import crosswalk_frame


def model(dbt, session):
    dbt.config(materialized="table")
    rows, _counters = bill_sponsorship_rows(
        records(dbt.ref("stg_wsl_bill_sponsors")),
        persons=entity_index(crosswalk_frame(KIND_PERSON)),
        orgs=entity_index(crosswalk_frame(KIND_ORG)),
    )
    return typed_relation(session, rows, BILL_SPONSORSHIP_SCHEMA)
