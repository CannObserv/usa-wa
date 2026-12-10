"""The caucus transport (#647): a generic agent, one courtesy limiter per host."""

from __future__ import annotations

import hashlib
import logging
import time

import httpx
import pytest
import respx

from usa_wa_adapter_legislature.caucus import transport as transport_module
from usa_wa_adapter_legislature.caucus.transport import (
    ARCHIVE_BACKOFF,
    CAUCUS_MIN_INTERVAL_ENV,
    DEFAULT_CAUCUS_MIN_REQUEST_INTERVAL,
    GENERIC_USER_AGENT,
    ArchiveBusy,
    CaucusClient,
    HostLimiters,
    is_transient,
)
from usa_wa_adapter_legislature.ratelimit import RateLimiter

URL = "https://senatedemocrats.wa.gov/wp-content/uploads/2026/11/a.pdf"
CDX = "https://web.archive.org/cdx/search/cdx"
SNAPSHOT = "https://web.archive.org/web/20261212000000id_/https://src.wastateleg.org/a.pdf"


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
    transport_module.configure_caucus_backoff(
        transport_module.DEFAULT_BACKOFF, archive_backoff=ARCHIVE_BACKOFF
    )
    try:
        assert CaucusClient()._backoff == transport_module.DEFAULT_BACKOFF
        assert CaucusClient()._archive_backoff == ARCHIVE_BACKOFF
    finally:
        transport_module.configure_caucus_backoff(())


def test_the_suite_retries_nothing_at_the_archive_either() -> None:
    """conftest's ``configure_caucus_backoff(())`` reaches the Archive's backoff too."""
    assert CaucusClient()._archive_backoff == ()


class TestTheArchiveIsAskedLess:
    """#708: of 101 CDX requests in nine days, 51 failed (43 × 503 in about five seconds:
    the Archive shedding load). It gets one retry, and after a final busy answer it is
    asked nothing more that run."""

    def _client(self, slept: list[float] | None = None) -> CaucusClient:
        async def sleep(seconds: float) -> None:
            if slept is not None:
                slept.append(seconds)

        return CaucusClient(backoff=(20.0, 60.0), archive_backoff=(45.0,), sleep=sleep)

    @respx.mock
    async def test_it_is_retried_once_not_twice(self) -> None:
        route = respx.get(CDX).mock(return_value=httpx.Response(503))
        slept: list[float] = []
        async with self._client(slept) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(CDX)
        assert route.call_count == 2
        assert slept == [45.0]

    @respx.mock
    async def test_other_hosts_keep_their_own_backoff(self) -> None:
        route = respx.get(URL).mock(return_value=httpx.Response(503))
        slept: list[float] = []
        async with self._client(slept) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(URL)
        assert route.call_count == 3
        assert slept == [20.0, 60.0]

    @pytest.mark.parametrize(
        "busy", [httpx.Response(502), httpx.Response(503), httpx.Response(504), "timeout"]
    )
    @respx.mock
    async def test_after_a_busy_answer_the_archive_is_asked_nothing_more(self, busy) -> None:
        side = httpx.ReadTimeout("slow") if busy == "timeout" else busy
        cdx = respx.get(CDX).mock(side_effect=side)
        snapshot = respx.get(SNAPSHOT).mock(return_value=httpx.Response(200, content=b"x"))
        async with self._client() as client:
            with pytest.raises(httpx.HTTPError):
                await client.get(CDX)
            with pytest.raises(ArchiveBusy, match="busy") as raised:
                await client.get(SNAPSHOT)
            with pytest.raises(ArchiveBusy):
                await client.get(CDX, params={"url": "another/month/"})
        assert cdx.call_count == 2
        assert snapshot.call_count == 0
        assert "not asked" in str(raised.value)

    @respx.mock
    async def test_a_busy_archive_leaves_the_caucus_sites_alone(self) -> None:
        respx.get(CDX).mock(return_value=httpx.Response(503))
        site = respx.get(URL).mock(return_value=httpx.Response(200, content=b"%PDF"))
        async with self._client() as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(CDX)
            assert (await client.get(URL)).wire == b"%PDF"
        assert site.call_count == 1

    @respx.mock
    async def test_a_rescued_query_leaves_the_archive_open(self) -> None:
        respx.get(CDX).mock(side_effect=[httpx.Response(503), httpx.Response(200, json=[])])
        snapshot = respx.get(SNAPSHOT).mock(return_value=httpx.Response(200, content=b"x"))
        async with self._client() as client:
            await client.get(CDX)
            await client.get(SNAPSHOT)
        assert snapshot.call_count == 1

    @respx.mock
    async def test_a_lasting_refusal_is_not_busy(self) -> None:
        """A 403 or a 404 is an answer, not weather: the next request still goes."""
        respx.get(CDX).mock(return_value=httpx.Response(403))
        snapshot = respx.get(SNAPSHOT).mock(return_value=httpx.Response(200, content=b"x"))
        async with self._client() as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(CDX)
            await client.get(SNAPSHOT)
        assert snapshot.call_count == 1

    @respx.mock
    async def test_a_fresh_client_starts_open(self) -> None:
        """Busy lasts one run: tomorrow's run asks again."""
        route = respx.get(CDX).mock(return_value=httpx.Response(503))
        for _ in range(2):
            async with self._client() as client:
                with pytest.raises(httpx.HTTPStatusError):
                    await client.get(CDX)
        assert route.call_count == 4


class TestIsTransient:
    def _status_error(self, status: int) -> httpx.HTTPStatusError:
        request = httpx.Request("GET", CDX)
        return httpx.HTTPStatusError(
            "x", request=request, response=httpx.Response(status, request=request)
        )

    @pytest.mark.parametrize("status", [429, 502, 503, 504])
    def test_a_busy_status_is_transient(self, status: int) -> None:
        assert is_transient(self._status_error(status))

    @pytest.mark.parametrize("status", [403, 404, 500])
    def test_a_lasting_answer_is_not(self, status: int) -> None:
        assert not is_transient(self._status_error(status))

    def test_a_timeout_and_a_skip_are_transient(self) -> None:
        assert is_transient(httpx.ReadTimeout("slow"))
        assert is_transient(ArchiveBusy("not asked"))

    def test_anything_else_is_not(self) -> None:
        assert not is_transient(ValueError("CDX listing is not JSON"))
        assert not is_transient(httpx.ConnectError("refused"))


class TestTheArchivesAnswersAreLogged:
    """#708: whether a 503 is aimed at us or at everyone shows only in its headers and its
    timing, so every non-200 from the Archive is logged with both."""

    def _records(self, caplog, message: str) -> list[logging.LogRecord]:
        return [r for r in caplog.records if r.message == message]

    @respx.mock
    async def test_a_busy_answer_is_logged_with_its_headers_and_timing(self, caplog) -> None:
        respx.get(CDX).mock(
            return_value=httpx.Response(
                503,
                headers={"retry-after": "30", "server": "nginx", "set-cookie": "s=secret"},
            )
        )
        slept: list[float] = []

        async def sleep(seconds: float) -> None:
            slept.append(seconds)

        with caplog.at_level(logging.INFO):
            async with CaucusClient(archive_backoff=(0.0,), sleep=sleep) as client:
                with pytest.raises(httpx.HTTPStatusError):
                    await client.get(CDX, params={"url": "x/2026/12/"})
        assert slept == [30.0]  # its Retry-After, not the backoff
        first, second = self._records(caplog, "caucus_archive_response")
        assert (first.status, first.attempt, second.attempt) == (503, 1, 2)
        assert first.retry_after == "30"
        assert first.headers["server"] == "nginx"
        assert "set-cookie" not in first.headers
        assert isinstance(first.elapsed_ms, int)
        assert first.url.startswith(CDX)
        assert first.levelno == logging.WARNING

    @respx.mock
    async def test_a_timeout_is_logged_with_how_long_it_waited(self, caplog) -> None:
        respx.get(CDX).mock(side_effect=httpx.ReadTimeout("slow"))
        with caplog.at_level(logging.INFO):
            async with CaucusClient() as client:
                with pytest.raises(httpx.ReadTimeout):
                    await client.get(CDX)
        [record] = self._records(caplog, "caucus_archive_timeout")
        assert isinstance(record.elapsed_ms, int)
        assert record.attempt == 1

    @respx.mock
    async def test_a_timeouts_wait_leaves_out_our_own_spacing(self, caplog) -> None:
        """CR 4: like ``response.elapsed``, from the send, not from before the limiter's
        wait, so the two records' timings compare."""

        class SlowGate:
            def acquire(self, host: str) -> None:
                time.sleep(0.3)

        respx.get(CDX).mock(side_effect=httpx.ReadTimeout("slow"))
        with caplog.at_level(logging.INFO):
            async with CaucusClient(limiters=SlowGate()) as client:
                with pytest.raises(httpx.ReadTimeout):
                    await client.get(CDX)
        [record] = self._records(caplog, "caucus_archive_timeout")
        assert record.elapsed_ms < 300

    @respx.mock
    async def test_a_skipped_request_is_logged_once(self, caplog) -> None:
        respx.get(CDX).mock(return_value=httpx.Response(503))
        with caplog.at_level(logging.INFO):
            async with CaucusClient() as client:
                with pytest.raises(httpx.HTTPStatusError):
                    await client.get(CDX)
                for _ in range(3):
                    with pytest.raises(ArchiveBusy):
                        await client.get(SNAPSHOT)
        [record] = self._records(caplog, "caucus_archive_busy")
        assert record.status == "503"

    @respx.mock
    async def test_a_200_and_other_hosts_are_not_logged(self, caplog) -> None:
        respx.get(CDX).mock(return_value=httpx.Response(200, json=[]))
        respx.get(URL).mock(return_value=httpx.Response(503))
        with caplog.at_level(logging.INFO):
            async with CaucusClient() as client:
                await client.get(CDX)
                with pytest.raises(httpx.HTTPStatusError):
                    await client.get(URL)
        assert not [r for r in caplog.records if r.message.startswith("caucus_archive")]
