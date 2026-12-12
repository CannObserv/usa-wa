"""stg_caucus_committee_officers: thin adapter over staging.caucus.caucus_officer_rows (#676).

Logic + tests live in the Python package (docs/PIPELINE.md § TDD for dbt
models); this file only binds the four caucus raw stores to a DataFrame.
"""

from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_legislature.caucus.coverage import CAUCUSES
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import caucus


def model(dbt, session):
    dbt.config(materialized="table")
    root = get_raw_root()
    rows = caucus.caucus_officer_rows((c, RawStore(root, c.slug)) for c in CAUCUSES)
    return typed_relation(session, rows, caucus.CAUCUS_OFFICER_SCHEMA)
