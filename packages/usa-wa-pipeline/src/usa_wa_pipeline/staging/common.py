"""Shared staging plumbing (#306/#307): raw-store iteration + field coercion."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_common.legislative_calendar import SITE_TZ

#: The raw-store coordinates every staging row carries (#313). Appended last by
#: each builder's column list, so the published staging schemas stay additive.
PROVENANCE_SCHEMA = {"source": "VARCHAR", "resource_id": "VARCHAR"}
PROVENANCE_COLUMNS = list(PROVENANCE_SCHEMA)


def provenance(store: RawStore, resource_id: str) -> dict[str, str]:
    """The raw coordinates of the wire a row was read from (#313).

    Two columns, not five: the attestation itself (``sha256``, ``fetched_at``,
    the URL) lives once per resource in ``stg_raw_fetches``, and duplicating a
    64-char digest onto every one of ~10^4 staging rows would buy nothing a
    join does not. This pair is the join key.
    """
    return {"source": store.source, "resource_id": resource_id}


def latest_wires(store: RawStore, prefix: str) -> Iterator[tuple[str, bytes]]:
    """The newest ok wire per resource id under ``prefix``, id-sorted for determinism."""
    for resource_id, entry in sorted(store.latest().items()):
        if resource_id.startswith(prefix):
            yield resource_id, store.object_path(entry["sha256"]).read_bytes()


def text(value: Any) -> str | None:
    """Source ids as text, uniformly — sources render ints, resource ids carry strings."""
    return None if value is None else str(value)


def trimmed(value: Any) -> str | None:
    """A padded WSL code as its text; blank is null."""
    return (str(value).strip() or None) if value is not None else None


def pacific_moment(value: datetime | date | None) -> datetime | None:
    """A WSL wire time as a naive UTC instant, or ``None`` for WSL's ``0001-01-01`` null.

    WSL serves no offset, and its clock is the Legislature's: the times of day it carries
    (2007-2015) peak at 10:00-21:00, the Pacific floor's hours (#719 CR 1). So the value is
    read as Pacific wall-clock and converted, DST included; a date-only value is midnight
    Pacific. Naive, as every staged TIMESTAMP is UTC by convention."""
    if value is None or value.year == 1:
        return None
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    return value.replace(tzinfo=SITE_TZ).astimezone(UTC).replace(tzinfo=None)


def ok_fetches(store: RawStore, prefix: str) -> list[tuple[str, str, str]]:
    """Every ok fetch ever recorded under ``prefix``, as ``(fetched_at, resource_id, sha256)``
    in fetch order, walking every run manifest: staging otherwise reads only the newest wire.

    The nightly records an unchanged refetch again, so a wire may appear many times. Manifest
    timestamps share one format, so they order as text. A half-written manifest contributes
    nothing."""
    fetches = []
    for path in store.manifest_paths():
        try:
            manifest = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        for entry in manifest.get("entries", []):
            resource_id = entry.get("resource_id") or ""
            sha, fetched_at = entry.get("sha256"), entry.get("fetched_at")
            if (
                resource_id.startswith(prefix)
                and entry.get("status") == "ok"
                and sha
                and fetched_at
            ):
                fetches.append((fetched_at, resource_id, sha))
    return sorted(fetches)


def first_fetches(store: RawStore, prefix: str) -> dict[tuple[str, str], str]:
    """Every distinct wire ever archived under ``prefix`` → its EARLIEST ok fetch (#600).

    ``(resource_id, sha256) → fetched_at``: how a builder learns when a wire's content first
    appeared."""
    earliest: dict[tuple[str, str], str] = {}
    for fetched_at, resource_id, sha in ok_fetches(store, prefix):
        earliest.setdefault((resource_id, sha), fetched_at)
    return earliest
