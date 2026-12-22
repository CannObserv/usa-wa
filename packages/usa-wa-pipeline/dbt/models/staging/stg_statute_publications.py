"""stg_statute_publications (#761): the RCW's publications.

One row per currency date the store ever saw. A thin adapter over staging.ocrfiles.publication_rows.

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
    rows = ocrfiles.publication_rows(store, STATUTE, manifests=ocrfiles.pinned(store))
    return typed_relation(session, rows, ocrfiles.PUBLICATION_SCHEMA)
