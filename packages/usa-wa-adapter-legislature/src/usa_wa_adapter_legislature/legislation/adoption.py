"""#641's held recordings, adopted under the harvest's own ids instead of asked for again (#28).

#728 imported #641's 77 oversize recordings under ``research:641:<name>``. 52 of them are a
request the harvest would make: every ``GetLegislationByYear`` list (1991 → 2026), the two bulk
``GetLegislationIntroducedSince`` calls, 2025-26's whole-biennium status range, and the 13
January status windows, each exactly a month the backfill asks (status goes a month at a time,
:mod:`.passes`). Adopting one writes a manifest entry under the harvest id citing the same
object (no copy, no request). The 24 amendment years are #719's, and the passed-legislature
list is out of scope.
"""

from __future__ import annotations

from datetime import date

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawRun, adopt_recording, research_resource_id
from usa_wa_adapter_legislature.resources import (
    legislation_list_resource_id,
    legislation_since_resource_id,
    legislation_status_resource_id,
)

logger = get_logger(__name__)

#: The source audit whose recordings these are.
RESEARCH_ISSUE = 641

#: ``(research name, harvest resource id)``, each pinned to #641's ``LEDGER.tsv`` arguments by
#: test. Explicit, not derived from the names: a name is a label, and the ledger is the request.
ADOPTIONS: tuple[tuple[str, str], ...] = (
    *((f"leg_by_year_{year}", legislation_list_resource_id(year)) for year in range(1991, 2027)),
    ("leg_introduced_since_2023-01-01", legislation_since_resource_id(date(2023, 1, 1))),
    ("leg_introduced_since_2025-01-01", legislation_since_resource_id(date(2025, 1, 1))),
    (
        "leg_status_range_2025-26_full",
        legislation_status_resource_id("2025-26", date(2025, 1, 1), date(2026, 12, 31)),
    ),
    *(
        (
            f"leg_status_range_{start}-{(start + 1) % 100:02d}_jan",
            legislation_status_resource_id(
                f"{start}-{(start + 1) % 100:02d}", date(start, 1, 1), date(start, 1, 31)
            ),
        )
        for start in range(2001, 2027, 2)
    ),
)


def adoptable(landed: dict[str, dict]) -> list[tuple[str, str]]:
    """The mappings ``landed`` (the store's ``latest()``) holds the recording of and not yet the
    harvest id: what :func:`adopt_held` would adopt now."""
    return [
        (name, target)
        for name, target in ADOPTIONS
        if target not in landed and research_resource_id(RESEARCH_ISSUE, name) in landed
    ]


def adopt_held(run: RawRun, landed: dict[str, dict]) -> list[str]:
    """Adopt every mapped recording ``landed`` (the store's ``latest()``) holds and whose
    harvest id it does not; returns the harvest ids adopted. A harvest id already present —
    adopted earlier, or fetched — is left alone, so this is safe to run every time."""
    adopted = []
    for name, target in adoptable(landed):
        adopt_recording(run, research_resource_id(RESEARCH_ISSUE, name), target)
        adopted.append(target)
    if adopted:
        logger.info("wsl_legislation_adopted", extra={"adopted": len(adopted)})
    return adopted
