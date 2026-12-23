"""stg_bill_text_versions (#748): every version held of every bill and amendment text.

A thin adapter over staging.bill_text.version_rows, given the receipt the nightly's
text_receipt step kept. Reads the text store's manifests, never a stored file. When a run is
missing from them, the rows this table already holds stand.

Logic + tests live in the Python package (docs/PIPELINE.md § TDD for dbt
models); this file only binds the text store to a DataFrame.
"""

from clearinghouse_core.textstore import TextStore, get_text_root
from usa_wa_adapter_legislature.bill_text.coverage import BILL_TEXT_SOURCE_SLUG
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import bill_text
from usa_wa_pipeline.text_receipt import kept_receipt


def model(dbt, session):
    dbt.config(materialized="table")
    this = str(dbt.this)
    rows = bill_text.version_rows(
        TextStore(get_text_root(), BILL_TEXT_SOURCE_SLUG),
        kept_receipt(),
        last_good=lambda: bill_text.last_built(session, this),
    )
    return typed_relation(session, rows, bill_text.VERSION_SCHEMA)
