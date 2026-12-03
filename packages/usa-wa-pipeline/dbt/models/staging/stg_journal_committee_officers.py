"""stg_journal_committee_officers: thin adapter over staging.journal.journal_officer_rows (#675).

Logic + tests live in the Python package (docs/PIPELINE.md § TDD for dbt
models); this file only binds the raw store to a DataFrame.
"""

from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_legislature.leg_documents.coverage import JOURNAL_SOURCE_SLUG
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import journal


def model(dbt, session):
    dbt.config(materialized="table")
    rows = journal.journal_officer_rows(RawStore(get_raw_root(), JOURNAL_SOURCE_SLUG))
    return typed_relation(session, rows, journal.JOURNAL_OFFICER_SCHEMA)
