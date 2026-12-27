"""The conformed committee-meeting tier (#67): staging ⨝ the org crosswalk.

A meeting's identity is WSL's ``AgendaId``: no registry kind, so the registrar is untouched.
``committee_meetings`` publishes as staged; ``committee_meeting_committees`` adds the
committee's registered organization, which every committee a meeting names has, because the
registrar reads the same wires' refs (``stg_wsl_meetings``) before this tier builds. One it
lacks publishes with no entity and a dbt ``warn`` names it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA
from usa_wa_pipeline.staging.meetings import (
    COMMITTEE_MEETING_SCHEMA as STAGED_MEETING_SCHEMA,
)

COMMITTEE_MEETING_SCHEMA = dict(STAGED_MEETING_SCHEMA)
MEETING_COMMITTEE_SCHEMA = {
    "biennium": "VARCHAR",
    "agenda_id": "VARCHAR",
    "committee_wsl_id": "VARCHAR",
    "committee_entity_id": "VARCHAR",
    "committee_agency": "VARCHAR",
    "committee_name": "VARCHAR",
    **PROVENANCE_SCHEMA,
}


def meeting_rows(staged: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Staged meetings → ``committee_meetings`` rows, in staged order."""
    return [{column: row[column] for column in COMMITTEE_MEETING_SCHEMA} for row in staged]


def meeting_committee_rows(
    staged: Iterable[dict[str, Any]], *, orgs: dict[str, str]
) -> list[dict[str, Any]]:
    """Staged (meeting, committee) refs → ``committee_meeting_committees`` rows.

    ``orgs`` is ``spans.entity_index`` over the org crosswalk, so a merged committee
    resolves to its survivor."""
    rows = []
    for ref in staged:
        row = {
            **ref,
            "committee_entity_id": orgs.get(f"{WSL_SOURCE_SLUG}:{ref['committee_wsl_id']}"),
        }
        rows.append({column: row[column] for column in MEETING_COMMITTEE_SCHEMA})
    return rows
