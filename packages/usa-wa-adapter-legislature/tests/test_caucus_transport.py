"""The caucus transport (#647): a generic agent, one courtesy limiter per host."""

from __future__ import annotations

import hashlib

import httpx
import pytest
import respx

from usa_wa_adapter_legislature.caucus import transport as transport_module
from usa_wa_adapter_legislature.caucus.transport import (
    CAUCUS_MIN_INTERVAL_ENV,
    DEFAULT_CAUCUS_MIN_REQUEST_INTERVAL,
    GENERIC_USER_AGENT,
    CaucusClient,
    HostLimiters,
)
from usa_wa_adapter_legislature.ratelimit import RateLimiter

URL = "https://senatedemocrats.wa.gov/wp-content/uploads/2026/11/a.pdf"


class TestUserAgent:
    def test_it_names_neither_the_project_nor_a_person(self) -> None:
        """#643's privacy lesson: the audit's first requests told every caucus site this
        repository's issue URL."""
        lowered = GENERIC_USER_AGENT.lower()
        for word in ("usa-wa", "usa_wa", "github", "cannobserv", "http", "@", "issue"):
            assert word not in lowered

    def test_it_does_not_pose_as_a_browser(self) -> None:
        for word in ("mozilla", "chrome", "safari", "gecko", "applewebkit"):
            assert word not in GENERIC_USER_AGENT.lower()

    @respx.mock
    async def test_every_request_sends_it(self) -> None:
        route = respx.get(URL).mock(return_value=httpx.Response(200, content=b"%PDF-1.7"))
        async with CaucusClient() as client:
            await client.get(URL)
        assert route.calls.last.request.headers["user-agent"] == GENERIC_USER_AGENT


class TestGet:
    @respx.mock
    async def test_a_fetch_carries_its_digest_and_final_url(self) -> None:
        moved = "https://housedemocrats.wa.gov/blog/2026/12/10/post/"
        respx.get("https://housedemocrats.wa.gov/?p=1").mock(
            return_value=httpx.Response(301, headers={"location": moved})
        )
        respx.get(moved).mock(
            return_value=httpx.Response(
                200,
                content=b"<html/>",
                headers={"content-type": "text/html", "last-modified": "Tue, 24 Nov 2026"},
            )
        )
        async with CaucusClient() as client:
            fetched = await client.get("https://housedemocrats.wa.gov/?p=1")
        assert fetched.url == moved
        assert fetched.wire == b"<html/>"
        assert fetched.sha256 == hashlib.sha256(b"<html/>").hexdigest()
        assert fetched.content_type == "text/html"
        assert fetched.headers["last-modified"] == "Tue, 24 Nov 2026"

    @respx.mock
    async def test_an_error_status_raises(self) -> None:
        respx.get(URL).mock(return_value=httpx.Response(403))
        async with CaucusClient() as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(URL)

    @respx.mock
    async def test_a_404_can_be_asked_for(self) -> None:
        """The end of a paged feed is a 404, not a fault."""
        respx.get(URL).mock(return_value=httpx.Response(404))
        async with CaucusClient() as client:
            assert await client.get(URL, missing_ok=True) is None

    async def test_outside_a_context_it_refuses(self) -> None:
        with pytest.raises(RuntimeError):
            await CaucusClient().get(URL)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class TestHostLimiters:
    def test_one_limiter_per_host(self) -> None:
        clock = _Clock()
        limiters = HostLimiters(
            2.0, factory=lambda i: RateLimiter(i, monotonic=clock.monotonic, sleep=clock.sleep)
        )
        limiters.acquire("senatedemocrats.wa.gov")
        limiters.acquire("web.archive.org")
        assert clock.slept == []  # a different host never waits on another's slot
        limiters.acquire("senatedemocrats.wa.gov")
        assert clock.slept == [2.0]

    def test_set_interval_reaches_every_host(self) -> None:
        clock = _Clock()
        limiters = HostLimiters(
            2.0, factory=lambda i: RateLimiter(i, monotonic=clock.monotonic, sleep=clock.sleep)
        )
        limiters.acquire("a")
        limiters.set_interval(0.0)
        limiters.acquire("a")
        limiters.acquire("b")
        limiters.acquire("b")
        assert clock.slept == []

    @respx.mock
    async def test_every_request_and_redirect_hop_is_gated(self) -> None:
        seen: list[str] = []

        class Recording(HostLimiters):
            def acquire(self, host: str) -> None:
                seen.append(host)

        respx.get("https://a.example/1").mock(
            return_value=httpx.Response(302, headers={"location": "https://b.example/2"})
        )
        respx.get("https://b.example/2").mock(return_value=httpx.Response(200))
        async with CaucusClient(limiters=Recording(0.0)) as client:
            await client.get("https://a.example/1")
        assert seen == ["a.example", "b.example"]


def test_the_default_interval(monkeypatch) -> None:
    monkeypatch.delenv(CAUCUS_MIN_INTERVAL_ENV, raising=False)
    assert transport_module._env_min_interval() == DEFAULT_CAUCUS_MIN_REQUEST_INTERVAL
    monkeypatch.setenv(CAUCUS_MIN_INTERVAL_ENV, "3")
    assert transport_module._env_min_interval() == 3.0


class TestRetry:
    """CR 9: the Internet Archive answers 503/504 under load and when it rate-limits. Weather
    like that must not become a daily operator alert, so transient failures are retried with
    backoff before they reach the harvest."""

    def _client(self, slept: list[float]) -> CaucusClient:
        async def sleep(seconds: float) -> None:
            slept.append(seconds)

        return CaucusClient(backoff=(20.0, 60.0), sleep=sleep)

    @pytest.mark.parametrize("status", [429, 502, 503, 504])
    @respx.mock
    async def test_a_transient_status_is_retried(self, status: int) -> None:
        route = respx.get(URL).mock(
            side_effect=[httpx.Response(status), httpx.Response(200, content=b"ok")]
        )
        slept: list[float] = []
        async with self._client(slept) as client:
            fetched = await client.get(URL)
        assert fetched.wire == b"ok"
        assert route.call_count == 2
        assert slept == [20.0]

    @respx.mock
    async def test_a_timeout_is_retried(self) -> None:
        respx.get(URL).mock(
            side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, content=b"ok")]
        )
        async with self._client([]) as client:
            assert (await client.get(URL)).wire == b"ok"

    @respx.mock
    async def test_it_gives_up_after_the_backoff_runs_out(self) -> None:
        route = respx.get(URL).mock(return_value=httpx.Response(503))
        slept: list[float] = []
        async with self._client(slept) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(URL)
        assert route.call_count == 3
        assert slept == [20.0, 60.0]

    @respx.mock
    async def test_retry_after_is_honoured_up_to_a_ceiling(self) -> None:
        respx.get(URL).mock(
            side_effect=[
                httpx.Response(429, headers={"retry-after": "45"}),
                httpx.Response(429, headers={"retry-after": "100000"}),
                httpx.Response(200),
            ]
        )
        slept: list[float] = []
        async with self._client(slept) as client:
            await client.get(URL)
        assert slept == [45.0, transport_module.MAX_RETRY_AFTER]

    @pytest.mark.parametrize("status", [403, 404, 500])
    @respx.mock
    async def test_a_lasting_refusal_is_not_retried(self, status: int) -> None:
        route = respx.get(URL).mock(return_value=httpx.Response(status))
        async with self._client([]) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(URL)
        assert route.call_count == 1


def test_production_clients_retry_by_default() -> None:
    """The suite runs with no retries (conftest); production must not inherit that."""
    transport_module.configure_caucus_backoff(transport_module.DEFAULT_BACKOFF)
    try:
        assert CaucusClient()._backoff == transport_module.DEFAULT_BACKOFF
    finally:
        transport_module.configure_caucus_backoff(())
