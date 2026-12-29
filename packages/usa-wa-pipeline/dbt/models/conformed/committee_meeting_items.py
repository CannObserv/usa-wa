"""committee_meeting_items (#67): one row per closed-biennium agenda item, keyed
(agenda_id, position).

Thin binder over `usa_wa_pipeline.conformed.agendas.agenda_item_rows`.
"""

from usa_wa_common.legislative_calendar import harvest_biennium
from usa_wa_pipeline.conformed.agendas import AGENDA_ITEM_SCHEMA, agenda_item_rows
from usa_wa_pipeline.conformed.legislation import records
from usa_wa_pipeline.frames import typed_relation


def model(dbt, session):
    dbt.config(materialized="table")
    rows = agenda_item_rows(
        records(dbt.ref("stg_wsl_meeting_agenda_items")),
        meetings=records(dbt.ref("committee_meetings")),
        versions=records(dbt.ref("bill_versions")),
        filing=harvest_biennium(),
    )
    return typed_relation(session, rows, AGENDA_ITEM_SCHEMA)
