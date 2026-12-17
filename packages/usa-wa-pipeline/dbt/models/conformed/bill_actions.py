"""bill_actions (#28): each version's action history, keyed by the D2 ordinal.

Thin binder over `usa_wa_pipeline.conformed.legislation.bill_action_rows`.
"""

from usa_wa_pipeline.conformed.legislation import BILL_ACTION_SCHEMA, bill_action_rows, records
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = bill_action_rows(
        records(dbt.ref("stg_wsl_bill_actions")), records(dbt.ref("stg_wsl_legislation"))
    )
    return typed_relation(session, rows, BILL_ACTION_SCHEMA)
