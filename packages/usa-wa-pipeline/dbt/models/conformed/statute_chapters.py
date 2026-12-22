"""statute_chapters (#761, spec § Dataset contracts): the RCW's chapters.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.ocrfiles`
(docs/PIPELINE.md § TDD policy): each chapter that built (current or fell back),
its current sections counted.
"""

from usa_wa_pipeline.conformed import ocrfiles
from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = ocrfiles.chapter_rows(
        records(dbt.ref("stg_statute_chapters")), records(dbt.ref("stg_statute_sections"))
    )
    return typed_relation(session, rows, ocrfiles.CHAPTER_SCHEMA)
