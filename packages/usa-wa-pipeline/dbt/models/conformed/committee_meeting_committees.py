"""committee_meeting_committees (#67): the committees each meeting names, with their
registered organizations.

Thin binder over `usa_wa_pipeline.conformed.meetings.meeting_committee_rows`.
"""

from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.conformed.meetings import MEETING_COMMITTEE_SCHEMA, meeting_committee_rows
from usa_wa_pipeline.conformed.spans import entity_index
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = meeting_committee_rows(
        records(dbt.ref("stg_wsl_committee_meeting_committees")),
        orgs=entity_index(records(dbt.ref("org_crosswalk"))),
    )
    return typed_relation(session, rows, MEETING_COMMITTEE_SCHEMA)
