"""stg_statute_sections (#761): the RCW's sections.

One row per digest row, in legal order, the retired kept for P3, from the
newest complete snapshot. A thin adapter over staging.ocrfiles.section_rows.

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
    rows = ocrfiles.section_rows(store, STATUTE, manifests=ocrfiles.pinned(store))
    return typed_relation(session, rows, ocrfiles.SECTION_SCHEMA)
