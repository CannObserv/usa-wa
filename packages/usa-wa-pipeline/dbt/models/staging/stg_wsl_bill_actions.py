"""stg_wsl_bill_actions (#28): the action history (D2).

A thin adapter over staging.legislation.action_rows.

Logic + tests live in the Python package (docs/PIPELINE.md § TDD for dbt
models); this file only binds the raw store to a DataFrame.
"""

from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import legislation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = legislation.action_rows(RawStore(get_raw_root(), WSL_SOURCE_SLUG))
    return typed_relation(session, rows, legislation.ACTION_SCHEMA)
