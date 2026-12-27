"""committee_meetings (#67): one row per committee meeting, keyed agenda_id.

Thin binder over `usa_wa_pipeline.conformed.meetings.meeting_rows`.
"""

from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.conformed.meetings import COMMITTEE_MEETING_SCHEMA, meeting_rows
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = meeting_rows(records(dbt.ref("stg_wsl_committee_meetings")))
    return typed_relation(session, rows, COMMITTEE_MEETING_SCHEMA)
