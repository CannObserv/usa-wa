"""SOS staging rows (#307): archived legislative results wires, and the results archive (#140).

Election date rides each resource id (``sos-legresults:<YYYYMMDD>``). Columns
are the verbatim CSV headers, snake-cased; the source corroborates seats
rather than minting entities, so these rows feed the conformed span builders
(#309), not the registry. The filings source and its ``stg_sos_filings``
model retired in #333.

**The results archive (#140)** stages apart, in :func:`archive_house_rows`: the House
candidacies of the even-year generals that seat a WSL biennium (:data:`ARCHIVE_HOUSE_YEARS`),
parsed and guarded by :mod:`usa_wa_adapter_sos.archive.house`. It never joins
``stg_sos_results``: that model is published, and ``seat_winners`` reads both chambers and every
year of it, where the archive's Senate half and odd years are untrusted (#585).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from clearinghouse_core.rawstore import RawStore
from clearinghouse_core.source_coverage import claim_for
from usa_wa_adapter_legislature.coverage import SPONSOR_ROSTER_COVERAGE
from usa_wa_adapter_sos import parsing
from usa_wa_adapter_sos.archive.house import house_general_rows
from usa_wa_adapter_sos.archive.resources import ARCHIVE_RESOURCE_ID
from usa_wa_adapter_sos.coverage import HOUSE_GENERAL, SOS_RESULTS_ARCHIVE_COVERAGE
from usa_wa_adapter_sos.results.resources import (
    ELECTION_RESOURCE_PREFIX,
    LEGRESULTS_RESOURCE_PREFIX,
)
from usa_wa_facts_seats.house.positions import biennium_election_years
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA, first_fetches
from usa_wa_pipeline.staging.common import latest_wires as _latest_wires
from usa_wa_pipeline.staging.common import provenance as _provenance

# the adapter's exported prefix (#302 CR): a rename upstream must break the
# import, never silently empty this staging model
_LEGRESULTS_PREFIX = LEGRESULTS_RESOURCE_PREFIX

Parser = Callable[[bytes], list[dict[str, Any]]]

RESULT_SCHEMA = {
    "election_date": "VARCHAR",
    "race": "VARCHAR",
    "candidate": "VARCHAR",
    "party": "VARCHAR",
    "votes": "VARCHAR",
    "percentage_of_total_votes": "VARCHAR",
    "jurisdiction_name": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
RESULT_COLUMNS = list(RESULT_SCHEMA)
#: #600: one row per distinct platform election JSON, at its first fetch. The first row
#: whose ``is_official_results`` is true dates certification for that general.
ELECTION_SCHEMA = {
    "election_date": "VARCHAR",
    "fetched_at": "VARCHAR",
    "sha256": "VARCHAR",
    "is_official_results": "BOOLEAN",
    "last_updated": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
ELECTION_COLUMNS = list(ELECTION_SCHEMA)

#: #140: one row per House candidacy of an archive general, the ballot's own values.
ARCHIVE_HOUSE_SCHEMA = {
    "election_year": "INTEGER",
    "ld": "INTEGER",
    "position": "VARCHAR",
    "candidate": "VARCHAR",
    "party": "VARCHAR",
    "votes": "BIGINT",
    **PROVENANCE_SCHEMA,
}
ARCHIVE_HOUSE_COLUMNS = list(ARCHIVE_HOUSE_SCHEMA)

_HOUSE_GENERAL = claim_for(SOS_RESULTS_ARCHIVE_COVERAGE, HOUSE_GENERAL)

#: The archive generals the House build reads, first and last (#140): from the general that
#: seats the WSL sponsor floor (1990, for 1991-92) through the ``house_general`` claim's ceiling
#: (2006). The verified generals before 1990 seat no WSL biennium and wait on a pre-WSL build
#: (#585 Recommendation 6). ``sos-legresults`` serves 2008 on; the two never meet.
ARCHIVE_HOUSE_YEARS = (
    max(
        biennium_election_years(SPONSOR_ROSTER_COVERAGE.range_start)[0],
        int(_HOUSE_GENERAL.range_start),
    ),
    int(_HOUSE_GENERAL.range_end),
)

ArchiveParser = Callable[[bytes], list[dict[str, Any]]]


def result_rows(
    store: RawStore, *, parse: Parser = parsing.parse_legislative_results
) -> list[dict[str, Any]]:
    """One row per (election, race, candidate) from the results exports."""
    rows = []
    for resource_id, wire in _latest_wires(store, _LEGRESULTS_PREFIX):
        date = resource_id.removeprefix(_LEGRESULTS_PREFIX)
        for record in parse(wire):
            rows.append(
                {
                    "election_date": date,
                    "race": record.get("Race"),
                    "candidate": record.get("Candidate"),
                    "party": record.get("Party"),
                    "votes": record.get("Votes"),
                    "percentage_of_total_votes": record.get("PercentageOfTotalVotes"),
                    "jurisdiction_name": record.get("JurisdictionName"),
                    **_provenance(store, resource_id),
                }
            )
    return rows


def archive_house_rows(
    store: RawStore, *, parse: ArchiveParser = house_general_rows
) -> list[dict[str, Any]]:
    """The results archive's House general candidacies inside :data:`ARCHIVE_HOUSE_YEARS`, every
    candidacy (the build reduces each race to its winner). An empty store stages nothing."""
    first, last = ARCHIVE_HOUSE_YEARS
    return [
        {**record, **_provenance(store, resource_id)}
        for resource_id, wire in _latest_wires(store, ARCHIVE_RESOURCE_ID)
        for record in parse(wire)
        if first <= record["election_year"] <= last
    ]


def election_rows(store: RawStore) -> list[dict[str, Any]]:
    """Every distinct ``sos-election:<YYYYMMDD>`` wire, at its earliest fetch (#600).

    The flag is read with ``.get`` and kept only when it is a real boolean: a body that
    isn't the election JSON (an HTML error page served 200) asserts nothing, so its row
    carries null rather than a guess."""
    rows = []
    for (resource_id, sha), fetched_at in sorted(
        first_fetches(store, ELECTION_RESOURCE_PREFIX).items()
    ):
        election = _json_object(store.object_path(sha).read_bytes())
        official = election.get("isOfficialResults")
        rows.append(
            {
                "election_date": resource_id.removeprefix(ELECTION_RESOURCE_PREFIX),
                "fetched_at": fetched_at,
                "sha256": sha,
                "is_official_results": official if isinstance(official, bool) else None,
                "last_updated": election.get("lastUpdated"),
                **_provenance(store, resource_id),
            }
        )
    return rows


def _json_object(wire: bytes) -> dict[str, Any]:
    try:
        decoded = json.loads(wire)
    except ValueError:
        return {}
    return decoded if isinstance(decoded, dict) else {}
