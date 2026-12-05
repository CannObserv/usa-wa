"""The directories' and journals' transport (#648): the roster's host limiter, a generic agent."""

from __future__ import annotations

import logging

import httpx
import pytest
import respx

from usa_wa_adapter_legislature.caucus.transport import GENERIC_USER_AGENT
from usa_wa_adapter_legislature.leg_documents.transport import LegDocumentsClient
from usa_wa_adapter_legislature.ratelimit import RateLimiter
from usa_wa_adapter_legislature.roster_pdf import transport as roster_transport_module
from usa_wa_adapter_legislature.roster_pdf.transport import configure_leg_rate_limit, leg_limiter

URL = "https://leg.wa.gov/media/ciafahjr/1929-telephone-directory.pdf"
INDEX = "https://leg.wa.gov/legislators/legislator-directories/"


class _FakeClock:
    """``sleep(d)`` advances time by ``d`` and records it."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, d: float) -> None:
        self.sleeps.append(d)
        self.t += d


class TestFetch:
    @respx.mock
    async def test_a_validator_the_site_starts_sending_is_logged(self, caplog) -> None:
        """#695 (owner: "check for ETAG"): #648 measured none, so the harvest keys on the
        href; every nightly request re-checks for free, and names one if it appears."""
        respx.get(URL).mock(
            return_value=httpx.Response(
                200, content=b"%PDF-1.4", headers={"etag": '"abc"', "last-modified": "x"}
            )
        )
        with caplog.at_level(logging.INFO):
            async with LegDocumentsClient() as client:
                await client.get(URL)
        [seen] = [r for r in caplog.records if r.message == "leg_documents_validator_seen"]
        assert (seen.url, seen.etag, seen.last_modified) == (URL, '"abc"', "x")

    @respx.mock
    async def test_no_validator_logs_nothing(self, caplog) -> None:
        respx.get(URL).mock(return_value=httpx.Response(200, content=b"%PDF-1.4"))
        with caplog.at_level(logging.INFO):
            async with LegDocumentsClient() as client:
                await client.get(URL)
        assert not [r for r in caplog.records if r.message == "leg_documents_validator_seen"]

    @respx.mock
    async def test_returns_the_bytes_their_digest_and_the_final_url(self) -> None:
        moved = "https://leg.wa.gov/media/zzzzzzzz/1929-telephone-directory.pdf"
        respx.get(URL).mock(return_value=httpx.Response(301, headers={"location": moved}))
        respx.get(moved).mock(
            return_value=httpx.Response(
                200, content=b"%PDF-1.4", headers={"content-type": "application/pdf"}
            )
        )
        async with LegDocumentsClient() as client:
            fetched = await client.get(URL)
        assert fetched.wire == b"%PDF-1.4"
        assert fetched.url == moved
        assert fetched.content_type == "application/pdf"
        assert len(fetched.sha256) == 64

    @respx.mock
    async def test_sends_a_generic_user_agent(self) -> None:
        """#643's privacy lesson: no project, person or contact address in the agent."""
        route = respx.get(INDEX).mock(return_value=httpx.Response(200, text="<html/>"))
        async with LegDocumentsClient() as client:
            await client.get(INDEX)
        assert route.calls[0].request.headers["user-agent"] == GENERIC_USER_AGENT

    @respx.mock
    @pytest.mark.parametrize("status", [404, 500, 503])
    async def test_a_non_2xx_raises(self, status: int) -> None:
        respx.get(URL).mock(return_value=httpx.Response(status))
        async with LegDocumentsClient() as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(URL)

    async def test_get_outside_the_context_is_refused(self) -> None:
        with pytest.raises(RuntimeError):
            await LegDocumentsClient().get(URL)


class TestTheSharedHostLimiter:
    """One ``leg.wa.gov`` limiter for the roster, the directories and the journals (#236)."""

    def test_the_accessor_returns_the_roster_limiter(self) -> None:
        assert leg_limiter() is roster_transport_module._LEG_LIMITER

    @respx.mock
    async def test_a_default_client_waits_on_the_roster_limiter(self, monkeypatch) -> None:
        respx.get(URL).mock(return_value=httpx.Response(200, content=b"%PDF"))
        clock = _FakeClock()
        host = RateLimiter(1.0, monotonic=clock.monotonic, sleep=clock.sleep)
        host.acquire()  # the roster harvest just sent one: this one must wait
        monkeypatch.setattr(roster_transport_module, "_LEG_LIMITER", host)
        async with LegDocumentsClient() as client:
            await client.get(URL)
        assert clock.sleeps == [1.0]

    @respx.mock
    async def test_every_hop_is_gated(self, monkeypatch) -> None:
        moved = "https://leg.wa.gov/media/zzzzzzzz/1929-telephone-directory.pdf"
        respx.get(URL).mock(return_value=httpx.Response(302, headers={"location": moved}))
        respx.get(moved).mock(return_value=httpx.Response(200, content=b"%PDF"))
        clock = _FakeClock()
        monkeypatch.setattr(
            roster_transport_module,
            "_LEG_LIMITER",
            RateLimiter(1.0, monotonic=clock.monotonic, sleep=clock.sleep),
        )
        async with LegDocumentsClient() as client:
            await client.get(URL)
            await client.get(URL)
        assert clock.sleeps == [1.0, 1.0, 1.0]

    @respx.mock
    async def test_pause_seconds_reaches_it(self, monkeypatch) -> None:
        respx.get(URL).mock(return_value=httpx.Response(200, content=b"%PDF"))
        clock = _FakeClock()
        host = RateLimiter(0.0, monotonic=clock.monotonic, sleep=clock.sleep)
        monkeypatch.setattr(roster_transport_module, "_LEG_LIMITER", host)
        configure_leg_rate_limit(2.0)
        host.acquire()
        async with LegDocumentsClient() as client:
            await client.get(URL)
        assert clock.sleeps == [2.0]
