"""stg_wsl_legislation_types (#28): the type list.

A thin adapter over staging.legislation.legislation_type_rows.

Logic + tests live in the Python package (docs/PIPELINE.md § TDD for dbt
models); this file only binds the raw store to a DataFrame.
"""

from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import legislation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = legislation.legislation_type_rows(RawStore(get_raw_root(), WSL_SOURCE_SLUG))
    return typed_relation(session, rows, legislation.LEGISLATION_TYPE_SCHEMA)
