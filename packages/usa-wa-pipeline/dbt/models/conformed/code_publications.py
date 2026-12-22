"""code_publications (#761, spec § Dataset contracts): the WAC's publications.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.ocrfiles`
(docs/PIPELINE.md § TDD policy): every currency date observed.
"""

from usa_wa_pipeline.conformed import ocrfiles
from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = ocrfiles.publication_rows(
        records(dbt.ref("stg_code_publications")), ocrfiles.CODE_PUBLICATION_SCHEMA
    )
    return typed_relation(session, rows, ocrfiles.CODE_PUBLICATION_SCHEMA)
