"""bill_companions (#28): companion links between versions, never a merge.

Thin binder over `usa_wa_pipeline.conformed.legislation.bill_companion_rows`.
"""

from usa_wa_pipeline.conformed.legislation import (
    BILL_COMPANION_SCHEMA,
    bill_companion_rows,
    records,
)
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = bill_companion_rows(records(dbt.ref("stg_wsl_bill_companions")))
    return typed_relation(session, rows, BILL_COMPANION_SCHEMA)
