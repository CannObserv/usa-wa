"""committee_meeting_agendas (#67): one row per closed-biennium agenda, keyed agenda_id.

Thin binder over `usa_wa_pipeline.conformed.agendas.agenda_rows`.
"""

from usa_wa_common.legislative_calendar import harvest_biennium
from usa_wa_pipeline.conformed.agendas import AGENDA_SCHEMA, agenda_rows
from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = agenda_rows(
        records(dbt.ref("stg_wsl_meeting_agendas")),
        meetings=records(dbt.ref("committee_meetings")),
        filing=harvest_biennium(),
    )
    return typed_relation(session, rows, AGENDA_SCHEMA)
