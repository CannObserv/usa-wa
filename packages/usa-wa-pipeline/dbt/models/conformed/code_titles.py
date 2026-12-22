"""code_titles (#761, spec § Dataset contracts): the WAC's titles.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.ocrfiles`
(docs/PIPELINE.md § TDD policy): every title, its built chapters counted.
"""

from usa_wa_pipeline.conformed import ocrfiles
from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = ocrfiles.title_rows(
        records(dbt.ref("stg_code_titles")), records(dbt.ref("stg_code_chapters"))
    )
    return typed_relation(session, rows, ocrfiles.TITLE_SCHEMA)
