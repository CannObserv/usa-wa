"""legislative_document_versions (#748): one row per preserved version of a bill or amendment text.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.documents`
(docs/PIPELINE.md § TDD policy): the staged versions confirmed in the bucket ⨝ WSL's newest
document lists ⨝ bill_versions on (biennium, bill_id).
"""

from usa_wa_pipeline.conformed.documents import DOCUMENT_VERSION_SCHEMA, document_version_rows
from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows, _counters = document_version_rows(
        records(dbt.ref("stg_bill_text_versions")),
        bill_documents=records(dbt.ref("stg_wsl_bill_documents")),
        amendment_documents=records(dbt.ref("stg_wsl_amendment_documents")),
        bill_versions=records(dbt.ref("bill_versions")),
    )
    return typed_relation(session, rows, DOCUMENT_VERSION_SCHEMA)
