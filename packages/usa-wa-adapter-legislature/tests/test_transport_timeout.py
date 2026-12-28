"""The WSL timeout (#669): a WSL that accepts a connection and never answers must raise.

zeep's default ``Transport`` bounds only the WSDL load, at 300 s, and leaves every SOAP
operation unbounded. A live ``WSLClient`` loads ``?wsdl`` inside its first call and retries the
load on every later one while it fails, so both requests take the bound. Each test points the
client at a loopback :class:`StalledWSL` with a sub-second bound; ``asyncio.wait_for`` stops a
regression from hanging the suite.
"""

from __future__ import annotations

import asyncio
import time

import pytest
import requests

from usa_wa_adapter_legislature.transport import (
    DEFAULT_WSL_OPERATION_TIMEOUT,
    WSLClient,
)

#: The bound under test: sub-second, so a stall costs the suite almost nothing.
TIMEOUT = 0.2
#: Long enough for any ``TIMEOUT``-bounded call, far shorter than zeep's 300 s default.
GUARD = 10


async def test_a_wsdl_load_that_never_answers_raises_within_the_timeout(stalled_wsl) -> None:
    host = stalled_wsl()
    client = WSLClient("SponsorService", base_url=host.base_url, timeout=TIMEOUT)
    started = time.monotonic()
    with pytest.raises(requests.exceptions.Timeout):
        await asyncio.wait_for(client.fetch_sponsors("2025-26"), GUARD)
    assert time.monotonic() - started < 5 * TIMEOUT + 1
    assert host.requests == 1  # the ?wsdl GET: nothing was posted


async def test_an_operation_that_never_answers_raises_within_the_timeout(stalled_wsl) -> None:
    host = stalled_wsl(serve_wsdl=True)
    client = WSLClient("SponsorService", base_url=host.base_url, timeout=TIMEOUT)
    started = time.monotonic()
    with pytest.raises(requests.exceptions.Timeout):
        await asyncio.wait_for(client.fetch_sponsors("2025-26"), GUARD)
    assert time.monotonic() - started < 5 * TIMEOUT + 1
    assert host.requests == 2  # the WSDL answered, then the POST stalled


async def test_a_request_nobody_answered_leaves_no_earlier_answer(stalled_wsl) -> None:
    """``last_wire`` belongs to the newest request (#797): an older reply would be kept as
    this one's."""
    client = WSLClient(
        "SponsorService", base_url=stalled_wsl(serve_wsdl=True).base_url, timeout=TIMEOUT
    )
    client._transport.last_wire = b"<earlier/>"
    with pytest.raises(requests.exceptions.Timeout):
        await asyncio.wait_for(client.fetch_sponsors("2025-26"), GUARD)
    assert client.last_wire is None


async def test_a_failed_load_is_bounded_again_on_the_next_call(stalled_wsl) -> None:
    # A failed load leaves no client, so the next call loads again, under the same bound.
    host = stalled_wsl()
    client = WSLClient("SponsorService", base_url=host.base_url, timeout=TIMEOUT)
    for _ in range(2):
        with pytest.raises(requests.exceptions.Timeout):
            await asyncio.wait_for(client.fetch_sponsors("2025-26"), GUARD)
    assert host.requests == 2


def test_the_timeout_comes_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("USA_WA_WSL_OPERATION_TIMEOUT", "12.5")
    transport = WSLClient("SponsorService")._transport
    assert transport.operation_timeout == 12.5
    assert transport.load_timeout == 12.5


def test_the_constructor_wins_over_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("USA_WA_WSL_OPERATION_TIMEOUT", "12.5")
    transport = WSLClient("SponsorService", timeout=3.0)._transport
    assert (transport.operation_timeout, transport.load_timeout) == (3.0, 3.0)


@pytest.mark.parametrize("bound", [0, -1.0])
def test_a_constructor_bound_that_is_not_positive_is_refused(bound: float) -> None:
    # Refused where it is set, not at the first request ``requests`` would reject it on.
    with pytest.raises(ValueError, match="timeout"):
        WSLClient("SponsorService", timeout=bound)


def test_the_default_applies_when_the_variable_is_unset(monkeypatch) -> None:
    monkeypatch.delenv("USA_WA_WSL_OPERATION_TIMEOUT", raising=False)
    transport = WSLClient("SponsorService")._transport
    assert transport.operation_timeout == DEFAULT_WSL_OPERATION_TIMEOUT
    assert transport.load_timeout == DEFAULT_WSL_OPERATION_TIMEOUT


@pytest.mark.parametrize("raw", ["slow", "inf", "nan", "0", "-5"])
def test_an_unusable_value_falls_back_to_the_default(monkeypatch, raw: str) -> None:
    # requests refuses 0, and "0 disables" would bring the hang back: neither is a bound.
    monkeypatch.setenv("USA_WA_WSL_OPERATION_TIMEOUT", raw)
    assert WSLClient("SponsorService")._transport.operation_timeout == (
        DEFAULT_WSL_OPERATION_TIMEOUT
    )


def test_the_default_is_thirty_seconds() -> None:
    # Measured (#669): the slowest of 28,725 replies took at most 6.1 s; 30 s keeps a fully
    # hung night inside the pipeline unit's TimeoutStartSec (docs/MODULES-LEGISLATURE.md).
    assert DEFAULT_WSL_OPERATION_TIMEOUT == 30.0
