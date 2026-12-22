"""statute_sections (#761, spec § Dataset contracts): the RCW's sections.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.ocrfiles`
(docs/PIPELINE.md § TDD policy): each built chapter's current sections, in legal order.
"""

from usa_wa_pipeline.conformed import ocrfiles
from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = ocrfiles.section_rows(
        records(dbt.ref("stg_statute_sections")), records(dbt.ref("stg_statute_chapters"))
    )
    return typed_relation(session, rows, ocrfiles.SECTION_SCHEMA)
