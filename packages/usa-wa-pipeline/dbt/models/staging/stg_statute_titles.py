"""stg_statute_titles (#761): the RCW's titles.

One row per title the root listing names, from the newest complete
snapshot. A thin adapter over staging.ocrfiles.title_rows.

Logic + tests live in the Python package (docs/PIPELINE.md § TDD for dbt
models); this file only binds the raw store to a DataFrame.
"""

from clearinghouse_core.rawstore import RawStore, get_raw_root
from usa_wa_adapter_legislature.ocrfiles.coverage import STATUTE
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import ocrfiles


def model(dbt, session):
    dbt.config(materialized="table")
    store = RawStore(get_raw_root(), STATUTE.slug)
    rows = ocrfiles.title_rows(store, STATUTE, manifests=ocrfiles.pinned(store))
    return typed_relation(session, rows, ocrfiles.TITLE_SCHEMA)
