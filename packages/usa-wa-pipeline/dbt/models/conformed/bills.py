"""bills (#28): one row per bill key, its published versions folded onto the current one.

Thin binder over `usa_wa_pipeline.conformed.legislation.bill_rows`. A bill is
structural (`<namespace>:<biennium>:<number>`), no registry entity.
"""

from usa_wa_pipeline.conformed.legislation import BILL_SCHEMA, bill_rows, records
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    return typed_relation(session, bill_rows(records(dbt.ref("bill_versions"))), BILL_SCHEMA)
