"""The OCR file server's transport (#761): https only, a generic agent, conditional GETs, and
one host limiter at no less than a second (the owner's ceiling), which #748 imports."""

from __future__ import annotations

import asyncio

import httpx
import pytest
import respx
import vcr
from ocrfiles_fakes import CASSETTE_DIR, ocr_header, ocr_url, ocr_wire

from usa_wa_adapter_legislature.caucus.transport import GENERIC_USER_AGENT
from usa_wa_adapter_legislature.ocrfiles import transport as transport_module
from usa_wa_adapter_legislature.ocrfiles.transport import (
    FETCHED_NOT_MODIFIED,
    FETCHED_OK,
    MIN_REQUEST_INTERVAL_FLOOR,
    OcrFilesClient,
    RequestLimitReached,
    configure_ocrfiles_rate_limit,
    env_min_interval,
    ocrfiles_limiter,
)
from usa_wa_adapter_legislature.ratelimit import RateLimiter

URL = "https://lawfilesext.leg.wa.gov/Law/LawPublishInfo/RcwPublishInfo.xml"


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


@pytest.fixture
def clock(monkeypatch) -> _FakeClock:
    """The host limiter swapped for one on a fake clock, at the production interval."""
    fake = _FakeClock()
    limiter = RateLimiter(1.0, monotonic=fake.monotonic, sleep=fake.sleep)
    monkeypatch.setattr(transport_module, "_OCRFILES_LIMITER", limiter)
    return fake


class TestRecordedWire:
    async def test_a_recording_replays_through_the_client_with_its_validators(self) -> None:
        cassette = vcr.VCR(
            cassette_library_dir=str(CASSETTE_DIR),
            record_mode="none",
            match_on=["method", "scheme", "host", "path"],
        )
        with cassette.use_cassette("ocrfiles_rcw_publish_info.yaml"):
            async with OcrFilesClient() as client:
                fetched = await client.get(ocr_url("rcw_publish_info"))
        assert fetched.status == FETCHED_OK
        assert fetched.wire == ocr_wire("rcw_publish_info")
        assert fetched.etag == ocr_header("rcw_publish_info", "etag")
        assert fetched.last_modified == "Mon, 14 Dec 2026 21:33:35 GMT"
        assert fetched.content_type == "text/xml"
        assert fetched.validators == {
            "etag": '"fca617c6128cdd1:0"',
            "last_modified": "Mon, 14 Dec 2026 21:33:35 GMT",
        }


class TestFetch:
    @respx.mock
    async def test_sends_the_generic_user_agent_and_no_validators_unasked(self) -> None:
        route = respx.get(URL).mock(return_value=httpx.Response(200, content=b"<x/>"))
        async with OcrFilesClient() as client:
            await client.get(URL)
        request = route.calls[0].request
        assert request.headers["user-agent"] == GENERIC_USER_AGENT
        assert "if-none-match" not in request.headers
        assert "if-modified-since" not in request.headers

    @respx.mock
    async def test_a_conditional_get_sends_both_validators(self) -> None:
        route = respx.get(URL).mock(return_value=httpx.Response(304))
        async with OcrFilesClient() as client:
            fetched = await client.get(URL, etag='"abc"', last_modified="Mon, 14 Dec 2026")
        request = route.calls[0].request
        assert request.headers["if-none-match"] == '"abc"'
        assert request.headers["if-modified-since"] == "Mon, 14 Dec 2026"
        assert fetched.status == FETCHED_NOT_MODIFIED
        assert fetched.wire is None
        assert fetched.url == URL

    @respx.mock
    async def test_a_listing_without_validators_reports_none(self) -> None:
        respx.get(URL).mock(return_value=httpx.Response(200, content=b"<pre></pre>"))
        async with OcrFilesClient() as client:
            fetched = await client.get(URL)
        assert (fetched.etag, fetched.last_modified, fetched.validators) == (None, None, {})

    @respx.mock
    async def test_http_is_rewritten_to_https_before_sending(self) -> None:
        route = respx.get(URL).mock(return_value=httpx.Response(200, content=b"<x/>"))
        async with OcrFilesClient() as client:
            fetched = await client.get(URL.replace("https://", "http://"))
        assert route.called
        assert fetched.url == URL

    @respx.mock
    async def test_a_redirect_is_never_followed(self) -> None:
        moved = "https://lawfilesext.leg.wa.gov/Law/elsewhere.xml"
        respx.get(URL).mock(return_value=httpx.Response(301, headers={"location": moved}))
        followed = respx.get(moved).mock(return_value=httpx.Response(200))
        async with OcrFilesClient() as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(URL)
        assert not followed.called

    @pytest.mark.parametrize(
        "url",
        [
            "https://app.leg.wa.gov/RCW/default.aspx?cite=15.140",
            "https://wslwebservices.leg.wa.gov/x",
        ],
    )
    @respx.mock(assert_all_called=False)
    async def test_any_other_host_is_refused_before_a_request(self, url: str) -> None:
        async with OcrFilesClient() as client:
            with pytest.raises(ValueError):
                await client.get(url)
        assert not respx.calls

    @respx.mock
    @pytest.mark.parametrize("status", [403, 404, 500])
    async def test_a_lasting_answer_raises_without_a_retry(self, status: int) -> None:
        route = respx.get(URL).mock(return_value=httpx.Response(status))
        async with OcrFilesClient(backoff=(5.0,)) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(URL)
        assert route.call_count == 1

    @respx.mock
    async def test_a_transient_answer_is_retried_after_the_backoff(self) -> None:
        route = respx.get(URL).mock(
            side_effect=[httpx.Response(503), httpx.Response(200, content=b"<x/>")]
        )
        waits: list[float] = []

        async def sleep(d: float) -> None:
            waits.append(d)

        async with OcrFilesClient(backoff=(30.0,), sleep=sleep) as client:
            fetched = await client.get(URL)
        assert fetched.wire == b"<x/>"
        assert route.call_count == 2
        assert waits == [30.0]

    @respx.mock
    async def test_a_transient_answer_past_the_retries_raises(self) -> None:
        respx.get(URL).mock(return_value=httpx.Response(503))

        async def sleep(_d: float) -> None:
            pass

        async with OcrFilesClient(backoff=(1.0, 2.0), sleep=sleep) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await client.get(URL)

    @respx.mock
    async def test_a_timeout_is_retried(self) -> None:
        route = respx.get(URL).mock(
            side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, content=b"<x/>")]
        )

        async def sleep(_d: float) -> None:
            pass

        async with OcrFilesClient(backoff=(1.0,), sleep=sleep) as client:
            assert (await client.get(URL)).wire == b"<x/>"
        assert route.call_count == 2

    @respx.mock
    async def test_a_limit_stops_a_retry_before_it_is_sent(self) -> None:
        """Review round 5: the day's cap holds inside a retry, not only between fetches."""
        route = respx.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200)])

        async def sleep(_d: float) -> None:
            pass

        async with OcrFilesClient(backoff=(1.0,), sleep=sleep, limit=1) as client:
            with pytest.raises(RequestLimitReached):
                await client.get(URL)
            assert client.requests == 1
        assert route.call_count == 1

    @respx.mock
    async def test_an_answer_past_the_total_deadline_is_a_timeout(self) -> None:
        """Review round 5: httpx's timeout bounds each read, not the request; a trickled body
        must not hold the nightly past its bound."""
        calls = 0

        async def answer(_request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                await asyncio.sleep(5)
            return httpx.Response(200, content=b"<x/>")

        respx.get(URL).mock(side_effect=answer)

        async def sleep(_d: float) -> None:
            pass

        async with OcrFilesClient(timeout=0.05, backoff=(1.0,), sleep=sleep) as client:
            assert (await client.get(URL)).wire == b"<x/>"
        assert calls == 2
        calls = 0
        async with OcrFilesClient(timeout=0.05, backoff=(), sleep=sleep) as client:
            with pytest.raises(httpx.TimeoutException):
                await client.get(URL)

    @respx.mock
    async def test_the_limiter_wait_is_outside_the_deadline(self) -> None:
        """Review round 6: the courtesy wait is no part of an attempt's deadline, and a wait
        sends nothing, so it never counts."""
        configure_ocrfiles_rate_limit(0.2, below_floor=True)
        respx.get(URL).mock(return_value=httpx.Response(200, content=b"<x/>"))
        async with OcrFilesClient(timeout=0.05, backoff=()) as client:
            await client.get(URL)
            assert (await client.get(URL)).wire == b"<x/>"  # waited 0.2 s, then answered
            assert client.requests == 2

    async def test_get_outside_the_context_is_refused(self) -> None:
        with pytest.raises(RuntimeError):
            await OcrFilesClient().get(URL)

    @respx.mock
    async def test_requests_counts_every_send_retries_included(self) -> None:
        """The harvest's per-run cap counts requests the host saw, not fetches."""
        respx.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(304)])

        async def sleep(_d: float) -> None:
            pass

        async with OcrFilesClient(backoff=(1.0,), sleep=sleep) as client:
            assert client.requests == 0
            await client.get(URL, etag='"x"')
            assert client.requests == 2


class TestTheHostLimiter:
    def test_the_accessor_returns_the_module_limiter(self) -> None:
        """#748 imports this: one limiter for the host, never a second."""
        assert ocrfiles_limiter() is transport_module._OCRFILES_LIMITER

    @respx.mock
    async def test_every_request_waits_on_it(self, clock: _FakeClock) -> None:
        respx.get(URL).mock(return_value=httpx.Response(200, content=b"<x/>"))
        async with OcrFilesClient() as client:
            await client.get(URL)
            await client.get(URL)
        assert clock.sleeps == [1.0]

    @respx.mock
    async def test_a_retry_waits_on_it_too(self, clock: _FakeClock) -> None:
        respx.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200)])

        async def sleep(_d: float) -> None:
            pass

        async with OcrFilesClient(backoff=(0.0,), sleep=sleep) as client:
            await client.get(URL)
        assert clock.sleeps == [1.0]

    @respx.mock
    async def test_a_value_below_a_second_is_clamped(self, clock: _FakeClock) -> None:
        respx.get(URL).mock(return_value=httpx.Response(200))
        configure_ocrfiles_rate_limit(0.2)
        async with OcrFilesClient() as client:
            await client.get(URL)
            await client.get(URL)
        assert clock.sleeps == [MIN_REQUEST_INTERVAL_FLOOR]

    @respx.mock
    async def test_a_longer_value_holds(self, clock: _FakeClock) -> None:
        respx.get(URL).mock(return_value=httpx.Response(200))
        configure_ocrfiles_rate_limit(2.5)
        async with OcrFilesClient() as client:
            await client.get(URL)
            await client.get(URL)
        assert clock.sleeps == [2.5]

    @respx.mock
    async def test_only_the_test_seam_goes_below_the_floor(self, clock: _FakeClock) -> None:
        respx.get(URL).mock(return_value=httpx.Response(200))
        configure_ocrfiles_rate_limit(0.0, below_floor=True)
        async with OcrFilesClient() as client:
            await client.get(URL)
            await client.get(URL)
        assert clock.sleeps == []

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [(None, 1.0), ("3", 3.0), ("0.5", 1.0), ("0", 1.0), ("-2", 1.0), ("nan", 1.0), ("x", 1.0)],
    )
    def test_the_env_knob_is_clamped_too(self, monkeypatch, raw, expected) -> None:
        if raw is None:
            monkeypatch.delenv("USA_WA_OCRFILES_MIN_REQUEST_INTERVAL", raising=False)
        else:
            monkeypatch.setenv("USA_WA_OCRFILES_MIN_REQUEST_INTERVAL", raw)
        assert env_min_interval() == expected
