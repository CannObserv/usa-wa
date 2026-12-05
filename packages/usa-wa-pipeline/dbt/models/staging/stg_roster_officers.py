"""stg_roster_officers: thin dbt adapter over usa_wa_pipeline.staging.roster (#479).

The newest archived roster-PDF revision's *Presidents of the Senate* table, through the
adapter's real extraction; logic + tests live in the Python package.
"""

from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_legislature.roster_pdf.coverage import ROSTER_SOURCE_SLUG
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import roster


def model(dbt, session):
    dbt.config(materialized="table")
    rows = roster.roster_officer_rows(RawStore(get_raw_root(), ROSTER_SOURCE_SLUG))
    return typed_relation(session, rows, roster.ROSTER_OFFICER_SCHEMA)
