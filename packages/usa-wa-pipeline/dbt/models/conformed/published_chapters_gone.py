"""published_chapters_gone (#761, spec § How the gates apply): the chapters the catalog's last
statute_chapters / code_chapters has and this build doesn't, each with why.

Thin binder over the pure, pytest-covered `usa_wa_pipeline.conformed.published_chapters`
(docs/PIPELINE.md § TDD policy).

NOT published: `publish.PUBLISHED_DATASETS` is an explicit list. Materialized all the same: it is
the work order when tests/published_chapters_{lost,left,unlisted}.sql has rows.
"""

from usa_wa_pipeline.conformed import published_chapters
from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.published_read import latest_published


def model(dbt, session):
    dbt.config(materialized="table")
    fetched = records(dbt.ref("stg_raw_fetches").select("source", "resource_id", "url"))
    rows = [
        *published_chapters.gone_rows(
            "statute_chapters",
            latest_published("statute_chapters"),
            records(dbt.ref("stg_statute_titles")),
            records(dbt.ref("stg_statute_chapters")),
            fetched,
        ),
        *published_chapters.gone_rows(
            "code_chapters",
            latest_published("code_chapters"),
            records(dbt.ref("stg_code_titles")),
            records(dbt.ref("stg_code_chapters")),
            fetched,
        ),
    ]
    return typed_relation(session, rows, published_chapters.GONE_SCHEMA)
