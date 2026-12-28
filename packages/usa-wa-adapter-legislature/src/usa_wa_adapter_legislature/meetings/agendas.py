"""One meeting's agenda, asked of WSL and kept (#67): what the hourly capture
(:mod:`.agenda_capture`) and the history backfill (:mod:`.agenda_backfill`) share.

An agenda is ``GetCommitteeMeetingItems(agendaId)`` under ``committee-meeting-items:<id>``. The
wire is the record, not its parse: an answer the vendored binding can't read is kept all the same,
because an agenda changes and the next answer may not say it again. An answer identical to the
newest one held is not recorded twice; the caller counts it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from datetime import time as day_time
from pathlib import Path
from typing import Any, Literal

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import (
    RawRun,
    RawStore,
    adopt_recording,
    research_resource_id,
)
from usa_wa_adapter_legislature.committee_actions.raw_backfill import (
    exclusive_lock,
    pipeline_conflict,
)
from usa_wa_adapter_legislature.resources import meeting_items_resource_id
from usa_wa_adapter_legislature.transport import WSL_BASE_URL, WSLClient, vendored_wsdl
from usa_wa_common.legislative_calendar import SITE_TZ

logger = get_logger(__name__)

SERVICE = "CommitteeMeetingService"
SERVICE_URL = f"{WSL_BASE_URL}/{SERVICE}.asmx"

#: The audit whose recordings are adopted, once :mod:`clearinghouse_core.research_import` has
#: put them in the store.
RESEARCH_ISSUE = 67

#: Failures in a row that stop a run. Each may take the transport's 30 s timeout (#669).
STOP_AFTER = 3

#: What every answer to this operation holds, parsed or not; a SOAP fault or an error page
#: does not.
_ANSWER = b"GetCommitteeMeetingItemsResponse"

Kept = Literal["new", "changed", "unchanged", "failed"]


def meetings_client() -> WSLClient:
    """A client bound to the vendored WSDL (#563), so WSL sees no ``?wsdl`` request."""
    return WSLClient(SERVICE, wsdl=vendored_wsdl(SERVICE))


def meeting_start(value: datetime | None) -> datetime | None:
    """A wire ``Date`` as an aware instant. WSL serves the Pacific clock with no offset.

    ``None`` for its ``0001-01-01`` null. Midnight is a day with no stated time (staging reads
    it so too), so the day's end stands in: the agenda must not close before the meeting."""
    if value is None or value.year == 1:
        return None
    if value.time() == day_time(0):
        value += timedelta(days=1)
    return value.replace(tzinfo=SITE_TZ).astimezone(UTC)


def adopt_agenda(run: RawRun, latest: dict[str, dict], agenda_id: int) -> bool:
    """Cite the audit's recording of an agenda ``latest`` (the store's index, updated here) has
    no answer for, if the recording is held. ``True`` when it did."""
    target = meeting_items_resource_id(agenda_id)
    recording = research_resource_id(RESEARCH_ISSUE, f"items_{agenda_id}")
    if target in latest or recording not in latest:
        return False
    adopted = adopt_recording(run, recording, target)
    latest[target] = {"sha256": adopted.sha256, "fetched_at": adopted.fetched_at}
    return True


async def ask_agenda(
    run: RawRun,
    store: RawStore,
    client: Any,
    agenda_id: int,
    *,
    held: dict | None,
    at: datetime | None = None,
) -> Kept:
    """Ask for one agenda and record what it says, against ``held``, the store's newest answer
    (its ``latest()`` entry). ``unchanged`` records nothing. A failure is contained: recorded
    ``err``, logged, returned as ``failed``."""
    resource_id = meeting_items_resource_id(agenda_id)
    url = f"{SERVICE_URL}?agendaId={agenda_id}#GetCommitteeMeetingItems"
    content_type = "text/xml"
    try:
        fetched = await client.fetch_committee_meeting_items(agenda_id)
        wire, content_type = fetched.wire, fetched.content_type
        if not wire:
            raise ValueError("WSL answered with no bytes")
    except Exception:
        wire = client.last_wire
        if not wire or _ANSWER not in wire:
            logger.exception("wsl_agenda_ask_failed", extra={"resource_id": resource_id})
            run.record(resource_id, None, url=url, status="err", fetched_at=at)
            return "failed"
        # The nightly's binding check (#563) says when the vendored WSDL needs replacing.
        logger.exception("wsl_agenda_unparsed", extra={"resource_id": resource_id})
    sha256, _ = store.put_object(wire)
    if held is not None and held["sha256"] == sha256:
        return "unchanged"
    run.record(resource_id, wire, url=url, content_type=content_type, fetched_at=at)
    return "new" if held is None else "changed"


def wsl_busy(lock: Path, margin: timedelta | None) -> str | None:
    """Why another job has WSL now, or ``None``: the nightly, running or due within ``margin``
    (``None`` skips that check), or whoever holds the shared backfill lock. The courtesy
    interval holds within one process, so two at once would double the rate."""
    if margin is not None and (reason := pipeline_conflict(datetime.now(UTC), margin=margin)):
        return reason
    with exclusive_lock(lock) as free:
        return None if free else "another WSL job holds the backfill lock"


async def wait_until_clear(
    busy: Callable[[], str | None],
    *,
    limit: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    every: float = 30.0,
) -> str | None:
    """Ask ``busy`` until it has no reason to wait, for at most ``limit`` seconds; its last
    reason, or ``None`` once clear."""
    waited = 0.0
    while reason := busy():
        if waited >= limit:
            return reason
        await sleep(every)
        waited += every
    return None
