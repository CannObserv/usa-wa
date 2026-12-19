"""The one stub screen every pipeline reader of a WSL sponsor listing applies (#755).

WSL's ``GetSponsors`` lists each superseded or departed (member, chamber) tenure as a
name-blanked **stub**: a real ``Id`` and nothing else. Staging keeps the rows as evidence
(#364) and flags them ``stub`` (``stg_wsl_sponsors`` 1.5.0, ``stg_wsl_first_seen`` 1.1.0),
deriving the flag from the adapter's ``member_rows.is_person``. This module is that rule's
pipeline-side twin: a reader screens on the **flag**, never on the blank name, district or
party that happened to keep a stub out before (#755 § "Implicit screening") — a reader keyed
on ``(biennium, member_id)`` alone counted them.

A row without the column (a hand-built fixture) or with a null flag (which the staging
``not_null`` test refuses before any reader runs) is a named row; the SQL readers write the
same rule as ``not coalesce(stub, false)``. The readers, and the one that keeps stubs on
purpose (``chamber_move_departures``): docs/PIPELINE-CONFORMED-ENTITIES.md.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

import pandas as pd

#: The flag's column in ``stg_wsl_sponsors`` and ``stg_wsl_first_seen``.
STUB = "stub"


def is_stub(row: dict[str, Any]) -> bool:
    """Whether a staged sponsor or first-seen row is a name-blanked stub."""
    flag = row.get(STUB)
    # a dbt frame hands back numpy.bool_ (never `is True`), NaN for a null
    return flag is not None and not pd.isna(flag) and bool(flag)


def named(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` without their stubs, in order."""
    return [row for row in rows if not is_stub(row)]


def named_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """A staged frame without its stubs; a frame without the column is returned as is."""
    if STUB not in frame.columns:
        return frame
    return frame[~frame[STUB].fillna(False).astype(bool)]


def stubs_by_biennium(rows: Iterable[dict[str, Any]]) -> dict[str, int]:
    """How many of ``rows`` are stubs, per biennium, in biennium order; a biennium with
    none is left out. ``registry_coverage`` reports it nightly, never gated."""
    counts = Counter(str(row.get("biennium")) for row in rows if is_stub(row))
    return dict(sorted(counts.items()))
