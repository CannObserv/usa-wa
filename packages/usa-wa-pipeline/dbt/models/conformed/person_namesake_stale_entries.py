"""person_namesake_stale_entries (#637, #663): allowed folds two live entities no longer share.

Thin adapter over usa_wa_pipeline.conformed.namesakes.stale_namesake_entries. An
allowed fold (a `DISTINCT_NAMESAKES` entry, or since #663 a roster split) whose
adjudicated people one live entity or none now are (a later merge, a corrected name,
a stranger standing in for a split's merged side) excuses nothing. `kind` says the
fix: remove a namesake entry; re-adjudicate a split, whose removal is a re-keying.

NOT published, but materialized as the cleanup list. The hermetic build reads empty
sources, so every entry lands here; `tests/persons_namesakes_stale.sql` judges it
only outside that build.
"""

from usa_wa_pipeline.conformed.namesakes import STALE_NAMESAKE_SCHEMA, stale_namesake_entries
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = stale_namesake_entries(dbt.ref("persons").df().to_dict("records"))
    return typed_relation(session, rows, STALE_NAMESAKE_SCHEMA)
