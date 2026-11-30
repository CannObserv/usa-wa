"""person_initial_variant_stale_entries (#383 CR 6): table entries no live pair answers.

Thin adapter over usa_wa_pipeline.conformed.namesakes.stale_initial_variant_entries.
An entry in `DISTINCT_INITIAL_VARIANTS` whose pair the rule no longer finds (a key
merged, moved or re-minted; a name corrected) excuses nothing and is to be removed.

NOT published, but materialized as the cleanup list. The hermetic build reads empty
sources, so every entry lands here; `tests/persons_initial_variants_stale.sql`
judges it only outside that build.
"""

from usa_wa_pipeline.conformed.namesakes import STALE_ENTRY_SCHEMA, stale_initial_variant_entries
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = stale_initial_variant_entries(
        dbt.ref("persons").df().to_dict("records"),
        dbt.ref("person_crosswalk").df().to_dict("records"),
    )
    return typed_relation(session, rows, STALE_ENTRY_SCHEMA)
