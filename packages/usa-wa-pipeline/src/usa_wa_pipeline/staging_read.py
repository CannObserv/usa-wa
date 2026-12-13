"""Read seam for the span build's staging inputs, from the built duckdb (#412 PR B, #655).

Two jobs rebuild the span families outside dbt, after ``dbt build``: the registrar,
which registers a role for every slot a span names (#655), and
``registry_coverage``, which gates the registry's coverage of the same spans. Both
read the build's **own** staging tables — the inputs the ``assignments`` model
refs — rather than the raw store, so each rebuilds exactly what the build built,
and the two cannot disagree about which roles exist.
"""

from __future__ import annotations

from typing import Any

import duckdb

#: ``SpanInputs`` field → the staging model it is read from: the same tables the
#: ``assignments`` model refs, so a rebuild rebuilds what the build built.
STAGING_INPUTS = {
    "sponsors": "stg_wsl_sponsors",
    "committee_members": "stg_wsl_committee_members",
    "roster": "stg_roster_members",
    "sos_results": "stg_sos_results",
    "sos_archive": "stg_sos_archive_house",
    "first_seen": "stg_wsl_first_seen",
    "elections": "stg_sos_election",
    "committee_officers": "stg_wsl_committee_officers",
    "committees": "stg_wsl_committees",
    "journal_officers": "stg_journal_committee_officers",
    "directory_officers": "stg_directory_committee_officers",
    "roster_officers": "stg_roster_officers",
    "journal_presiding": "stg_journal_presiding_officers",
    "caucus_officers": "stg_caucus_committee_officers",
}


def load_staging(db_path: str) -> dict[str, list[dict[str, Any]]]:
    """The span build's staging inputs, read back from the built duckdb.

    Converted exactly as the ``assignments`` model converts them
    (``.df().to_dict("records")``), so a null reaches the builders in the shape
    it reached them during the build.
    """
    con = duckdb.connect(db_path, read_only=True)
    try:
        return {
            field: con.table(model).df().to_dict("records")
            for field, model in STAGING_INPUTS.items()
        }
    finally:
        con.close()
