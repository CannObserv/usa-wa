"""One request, two readings (#599, #760): a harvest pass that has to look at a failure before
it is recorded.

:func:`~clearinghouse_core.rawstore.record_fetch` logs every failure at ERROR and counts it. A
pass that knows some failures mean "WSL hasn't published this yet" takes the :func:`attempt`
itself, decides, and hands everything else back through :func:`replay`, so an outage is recorded
exactly as a direct fetch's would be, with one request to WSL.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any


async def attempt(fetch: Callable[[], Awaitable[Any]]) -> tuple[Any, Exception | None]:
    """One fetch, its failure caught rather than raised: the caller decides whether it
    is "not yet" (a gate) or an outage (replayed into ``record_fetch``)."""
    try:
        return await fetch(), None
    except Exception as exc:
        return None, exc


def replay(payload: Any, failure: Exception | None) -> Callable[[], Awaitable[Any]]:
    """A fetcher that hands ``record_fetch`` an attempt already made, so a gated
    fetch is recorded (``ok`` or ``err``) exactly as a direct one would be, with one
    request to WSL."""

    async def fetcher() -> Any:
        if failure is not None:
            raise failure
        return payload

    return fetcher
