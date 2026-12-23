"""Held research recordings, adopted under the harvest's own ids instead of asked for again
(#719, #748).

#728 imported #641's 24 amendment years (2003 → 2026) under ``research:641:<name>``, and #719's
audit imported its amendment document lists for 1991-92, 2001-02 and 2025-26 under
``research:719:<name>``. Each is exactly a request the harvest makes. Adopting one writes a
manifest entry under the harvest id citing the same object: no copy, no request. A target is
closed for good: the nightly never asks it again (owner, 12-18: never re-fetch a recorded
year). #719's two bill document lists, 2021-22 and 2025-26, are adopted the same way for #748's
text harvest, which reads them under ``bill-documents:<biennium>``.
"""

from __future__ import annotations

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import RawRun, adopt_recording, research_resource_id
from usa_wa_adapter_legislature.resources import (
    amendment_documents_resource_id,
    amendments_resource_id,
    bill_documents_resource_id,
)

logger = get_logger(__name__)

#: ``(audit issue, research name, harvest resource id)``, each pinned to its audit's ledger by
#: test. Explicit, not derived from the names: a name is a label, and the ledger is the request.
ADOPTIONS: tuple[tuple[int, str, str], ...] = (
    *(
        (641, f"amd_get_amendments_{year}", amendments_resource_id(year))
        for year in range(2003, 2027)
    ),
    *(
        (719, f"ldoc_all_{biennium}_amendments", amendment_documents_resource_id(biennium))
        for biennium in ("1991-92", "2001-02", "2025-26")
    ),
    *(
        (719, f"ldoc_all_{biennium}_bills", bill_documents_resource_id(biennium))
        for biennium in ("2021-22", "2025-26")
    ),
)

#: The harvest ids an adoption stands in for: closed, never asked again.
CLOSED: frozenset[str] = frozenset(target for _, _, target in ADOPTIONS)


def adoptable(landed: dict[str, dict]) -> list[tuple[str, str]]:
    """``(research id, harvest id)`` for each mapping ``landed`` (the store's ``latest()``)
    holds the recording of and not yet the harvest id: what :func:`adopt_held` adopts now."""
    return [
        (research_resource_id(issue, name), target)
        for issue, name, target in ADOPTIONS
        if target not in landed and research_resource_id(issue, name) in landed
    ]


def adopt_held(run: RawRun, landed: dict[str, dict]) -> list[str]:
    """Adopt each :func:`adoptable` mapping into ``run``; returns the harvest ids adopted. A
    harvest id already held, adopted or fetched, is left alone, so this is safe every night."""
    adopted = []
    for research_id, target in adoptable(landed):
        adopt_recording(run, research_id, target)
        adopted.append(target)
    if adopted:
        logger.info("wsl_amendments_adopted", extra={"adopted": len(adopted)})
    return adopted
