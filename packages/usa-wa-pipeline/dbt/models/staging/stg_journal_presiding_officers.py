"""stg_journal_presiding_officers: thin adapter over journal_presiding.presiding_rows (#695).

Logic + tests live in the Python package (docs/PIPELINE.md § TDD for dbt
models); this file only binds the raw store to a DataFrame.
"""

from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_legislature.leg_documents.coverage import JOURNAL_SOURCE_SLUG
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import journal_presiding


def model(dbt, session):
    dbt.config(materialized="table")
    rows = journal_presiding.presiding_rows(RawStore(get_raw_root(), JOURNAL_SOURCE_SLUG))
    return typed_relation(session, rows, journal_presiding.PRESIDING_SCHEMA)
