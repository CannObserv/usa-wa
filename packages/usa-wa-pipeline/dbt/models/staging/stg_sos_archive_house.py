"""stg_sos_archive_house: thin dbt adapter over ``staging.sos.archive_house_rows`` (#140).

The results archive's House general candidacies for the WSL era, kept out of
``stg_sos_results`` (published, and read for both chambers by ``seat_winners``).
Internal: no published dataset. Logic + tests live in the Python package
(docs/PIPELINE.md § TDD for dbt models); this file only binds the raw store.
"""

from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_sos.coverage import SOS_RESULTS_ARCHIVE_SOURCE_SLUG
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import sos


def model(dbt, session):
    dbt.config(materialized="table")
    rows = sos.archive_house_rows(RawStore(get_raw_root(), SOS_RESULTS_ARCHIVE_SOURCE_SLUG))
    return typed_relation(session, rows, sos.ARCHIVE_HOUSE_SCHEMA)
