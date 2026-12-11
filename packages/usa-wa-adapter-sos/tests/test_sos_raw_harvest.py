"""SOS raw-tier harvest (#304): the results wires into the file store.

The filings source retired in #333: the votewa WhoFiled export serves only 2008–2018, and the
harvest only ever asked for later years."""

import json
import logging
from dataclasses import dataclass
from datetime import date

import pytest

from clearinghouse_core.job import JobFailure
from clearinghouse_core.rawstore import RawRun, RawStore
from usa_wa_adapter_sos.raw_harvest import (
    ACCEPTED_OUTAGES,
    AcceptedOutage,
    harvest_raw,
    job_outcome,
)
from usa_wa_adapter_sos.results.resources import election_resource_id, legresults_resource_id
from usa_wa_common.elections import election_years_for_biennium

BIENNIUM = "2025-26"

#: Before the Nov 2026 general, so no lookahead year (#135): the harvest fetches exactly the
#: biennium's decisive years. Pinned because the real date passes the election.
TODAY = date(2026, 9, 30)


@dataclass
class _Wire:
    wire: bytes
    content_type: str = "text/csv"


class FakeResultsClient:
    def __init__(self, *, fail_years: set[int] | None = None) -> None:
        self.fail_years = fail_years or set()

    async def fetch_legislative_results(self, election_year: int) -> _Wire:
        if election_year in self.fail_years:
            raise RuntimeError("sos down")
        return _Wire(wire=f"results-{election_year}".encode())


def _results_manifest(root) -> dict:
    return json.loads(RawStore(root, "usa_wa_sos_results").manifest_paths()[0].read_text())


async def test_harvests_results_per_year(tmp_path) -> None:
    summary = await harvest_raw(
        tmp_path, biennium=BIENNIUM, today=TODAY, results_client=FakeResultsClient()
    )
    years = election_years_for_biennium(BIENNIUM)

    assert {e["resource_id"] for e in _results_manifest(tmp_path)["entries"]} == {
        legresults_resource_id(y) for y in years
    }
    assert summary["errors"] == 0
    assert summary["fetched"] == len(years)


async def test_the_retired_filings_source_is_never_asked(tmp_path) -> None:
    """#333: the WhoFiled export serves 2008–2018 only (``coverage.py``), and the harvest
    asked only for the biennium's years, all 2020 on. Three 500s a night bought nothing, so
    the harvest no longer touches votewa: no request, no ``usa_wa_sos`` run, no filings
    counters."""
    summary = await harvest_raw(
        tmp_path, biennium=BIENNIUM, today=TODAY, results_client=FakeResultsClient()
    )
    assert not (tmp_path / "usa_wa_sos").exists()
    assert set(summary) == {"fetched", "unchanged", "skipped_fresh", "errors", "results"}


async def test_a_failed_cohort_is_counted_not_raised(tmp_path) -> None:
    years = election_years_for_biennium(BIENNIUM)
    summary = await harvest_raw(
        tmp_path,
        biennium=BIENNIUM,
        today=TODAY,
        results_client=FakeResultsClient(fail_years={years[0]}),
    )
    assert summary["errors"] == 1
    assert summary["fetched"] == len(years) - 1


class _NullWireResultsClient:
    async def fetch_legislative_results(self, election_year: int) -> _Wire:
        return _Wire(wire=None)


async def test_broken_transport_contract_fails_with_the_counters_reached(tmp_path) -> None:
    """#331: ``wire=None`` raises (CR 44) mid-results, and the failure carries the
    same shape a completed run reports."""
    with pytest.raises(JobFailure) as caught:
        await harvest_raw(
            tmp_path, biennium=BIENNIUM, today=TODAY, results_client=_NullWireResultsClient()
        )
    assert isinstance(caught.value.__cause__, ValueError)
    counters = caught.value.counters
    assert counters["results"]["fetched"] == 0
    assert counters["fetched"] == 0


async def test_a_failed_manifest_write_still_reports_the_counters(tmp_path, monkeypatch) -> None:
    """CR 1: ``run.close()`` is the manifest write — the I/O step a full disk fails.
    A clean loop whose close fails must still report the wires that landed."""

    def _disk_full(self) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(RawRun, "close", _disk_full)
    years = election_years_for_biennium(BIENNIUM)
    with pytest.raises(JobFailure) as caught:
        await harvest_raw(
            tmp_path, biennium=BIENNIUM, today=TODAY, results_client=FakeResultsClient()
        )
    assert isinstance(caught.value.__cause__, OSError)
    assert caught.value.counters["results"]["fetched"] == len(years)


async def test_ttl_skips_fresh_resources(tmp_path) -> None:
    await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, results_client=FakeResultsClient())

    class MustNotFetchResults(FakeResultsClient):
        async def fetch_legislative_results(self, election_year: int) -> _Wire:
            raise AssertionError("fresh resource must not be fetched")

    summary = await harvest_raw(
        tmp_path,
        biennium=BIENNIUM,
        today=TODAY,
        results_client=MustNotFetchResults(),
        ttl_days=1,
    )
    assert summary["fetched"] == 0
    assert summary["skipped_fresh"] == len(election_years_for_biennium(BIENNIUM))


async def test_refetch_is_deduped_not_restored(tmp_path) -> None:
    await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, results_client=FakeResultsClient())
    summary = await harvest_raw(
        tmp_path, biennium=BIENNIUM, today=TODAY, results_client=FakeResultsClient()
    )
    assert summary["unchanged"] == len(election_years_for_biennium(BIENNIUM))
    assert len(RawStore(tmp_path, "usa_wa_sos_results").manifest_paths()) == 2


async def test_manifest_urls_are_real_endpoints(tmp_path) -> None:
    """The manifest ``url`` is the #54 provenance record: the actual export
    endpoint, not a fabricated sos.wa.gov path."""
    await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, results_client=FakeResultsClient())
    for entry in _results_manifest(tmp_path)["entries"]:
        assert entry["url"].endswith("/export.html")


async def test_a_platform_fetch_records_the_url_it_came_from(tmp_path) -> None:
    """A 2026+ year comes off the results.votewa.gov platform (#575): its manifest row is the
    platform URL the transport reports, not the old export index it 404'd on."""
    platform = "https://results.votewa.gov/results/public/api/elections/washington/20251104"

    @dataclass
    class _PlatformWire(_Wire):
        url: str | None = None

    class PlatformForOneYear(FakeResultsClient):
        async def fetch_legislative_results(self, election_year: int) -> _Wire:
            wire = f"results-{election_year}".encode()
            return _PlatformWire(wire=wire, url=platform if election_year == 2025 else None)

    await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, results_client=PlatformForOneYear())
    urls = {e["resource_id"]: e["url"] for e in _results_manifest(tmp_path)["entries"]}
    assert urls[legresults_resource_id(2025)] == platform
    assert urls[legresults_resource_id(2024)].endswith("/export.html")


async def test_a_platform_fetch_archives_its_election_json_beside_the_results(tmp_path) -> None:
    """#600: the election JSON carries isOfficialResults, the certification evidence. It is
    archived under its own id, from the platform URL; the results counters don't count it."""
    platform = "https://results.votewa.gov/results/public/api/elections/washington/20251104"

    @dataclass
    class _PlatformWire(_Wire):
        url: str | None = None
        election: bytes | None = None

    class PlatformForOneYear(FakeResultsClient):
        async def fetch_legislative_results(self, election_year: int) -> _Wire:
            wire = f"results-{election_year}".encode()
            if election_year != 2025:
                return _Wire(wire=wire)
            return _PlatformWire(wire=wire, url=platform, election=b'{"isOfficialResults":true}')

    summary = await harvest_raw(
        tmp_path, biennium=BIENNIUM, today=TODAY, results_client=PlatformForOneYear()
    )
    store = RawStore(tmp_path, "usa_wa_sos_results")
    entries = {
        e["resource_id"]: e for e in json.loads(store.manifest_paths()[0].read_text())["entries"]
    }
    election = entries[election_resource_id(2025)]
    assert election["url"] == platform
    assert election["content_type"] == "application/json"
    assert store.object_path(election["sha256"]).read_bytes() == b'{"isOfficialResults":true}'
    assert election_resource_id(2024) not in entries  # the CSV path has none
    assert summary["results"]["fetched"] == 2


HEALTHY = {"fetched": 2, "unchanged": 0, "skipped_fresh": 0, "errors": 0}
DEAD = {"fetched": 0, "unchanged": 0, "skipped_fresh": 0, "errors": 2}


def test_job_outcome_degrades_a_dead_source() -> None:
    """A source that landed nothing degrades the run, even when TTL masks it.

    Driven with NO acceptances so it keeps pinning the underlying rule rather
    than whatever `ACCEPTED_OUTAGES` happens to hold today.
    """
    masked = {"fetched": 0, "unchanged": 0, "skipped_fresh": 1, "errors": 1}
    fresh = {"fetched": 0, "unchanged": 0, "skipped_fresh": 2, "errors": 0}
    none: tuple = ()
    assert job_outcome({"results": HEALTHY}, accepted=none).outcome == "ok"
    assert job_outcome({"results": DEAD}, accepted=none).outcome == "degraded"
    assert job_outcome({"results": masked}, accepted=none).outcome == "degraded"
    assert job_outcome({"results": fresh}, accepted=none).outcome == "ok"


class TestAcceptedOutages:
    """A KNOWN upstream outage must not mail the operator every night (#333).

    The mechanism outlived its first entry. The WhoFiled "outage" it waived was
    the export's declared 2020-on retirement, so the cure was retiring the
    source, not waiving it. What stays is the rule for the next one: an
    exemption named in code with a reason and an issue, which goes stale loudly
    the day the source recovers.
    """

    ACCEPT_RESULTS = (
        AcceptedOutage(
            source="results",
            reason="upstream 500",
            issue="#999",
            observed="2026-12-05",
            # Required, not defaulted: an acceptance you cannot describe the
            # cleanup for is one whose cleanup will not happen.
            follow_up=("remove this entry",),
        ),
    )

    def test_nothing_is_accepted_today(self) -> None:
        """Pins what is shipped, so adding an exemption is a deliberate diff. #333 removed
        the only entry it ever held."""
        assert ACCEPTED_OUTAGES == ()

    def test_an_accepted_outage_does_not_degrade_the_run(self) -> None:
        result = job_outcome({"results": DEAD}, accepted=self.ACCEPT_RESULTS)
        assert result.outcome == "ok"
        assert result.counters["accepted_outages"] == ["results"]

    def test_an_accepted_source_that_recovers_makes_the_acceptance_stale(self, caplog) -> None:
        """The self-clearing half, and the reason this is safe to use at all.

        The day upstream comes back, the acceptance is a lie sitting in the
        code — so it degrades ONCE and names itself and its whole cleanup.
        """
        with caplog.at_level(logging.WARNING):
            result = job_outcome({"results": HEALTHY}, accepted=self.ACCEPT_RESULTS)
        assert result.outcome == "degraded"
        assert result.counters["stale_acceptances"] == ["results"]
        [record] = [r for r in caplog.records if r.message == "sos_raw_harvest_acceptance_stale"]
        assert record.follow_up == ["remove this entry"]

    def test_todays_live_shape_is_ok(self) -> None:
        result = job_outcome({"results": HEALTHY})
        assert result.outcome == "ok"
        assert result.counters["accepted_outages"] == []
        assert result.counters["stale_acceptances"] == []


async def test_manifest_url_honors_an_injected_client_base(tmp_path) -> None:
    """CR 45: provenance records the request the fetching client would make."""

    class MirrorResults(FakeResultsClient):
        def export_index_url(self, election_date: str) -> str:
            return f"https://mirror.example/results/{election_date}/export.html"

    await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, results_client=MirrorResults())
    entries = _results_manifest(tmp_path)["entries"]
    assert all(e["url"].startswith("https://mirror.example/results/") for e in entries)


def _recorded(root, slug: str) -> set[str]:
    [manifest_path] = RawStore(root, slug).manifest_paths()
    return {e["resource_id"] for e in json.loads(manifest_path.read_text())["entries"]}


async def _harvest_on(root, today: date) -> set[str]:
    await harvest_raw(root, today=today, results_client=FakeResultsClient())
    return _recorded(root, "usa_wa_sos_results")


async def test_the_next_seating_election_is_captured_once_held(tmp_path, monkeypatch) -> None:
    """#135 early capture: from the day after the Nov 2026 general its results are fetched
    nightly, so election-night returns and then the certified export (~early Dec) reach raw/
    as each is published, not on the Jan 1 rollover."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    results = await _harvest_on(tmp_path, date(2026, 11, 4))
    assert results == {legresults_resource_id(y) for y in (2024, 2025, 2026)}


async def test_no_lookahead_on_election_day(tmp_path, monkeypatch) -> None:
    """The nightly runs before the polls close: election day has no export to fetch, and
    asking would only log an error."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    results = await _harvest_on(tmp_path, date(2026, 11, 3))
    assert results == {legresults_resource_id(y) for y in election_years_for_biennium(BIENNIUM)}


async def test_the_filing_flip_hands_2026_off_without_a_gap(tmp_path, monkeypatch) -> None:
    """#597: the harvest targets the filing biennium, which turns on the first Monday in
    December. Dec 6 2026 fetches 2026 as 2025-26's lookahead; Dec 7 fetches it as 2027-28's
    own."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    before = await _harvest_on(tmp_path / "before", date(2026, 12, 6))
    after = await _harvest_on(tmp_path / "after", date(2026, 12, 7))
    assert after == {legresults_resource_id(2026)}
    assert legresults_resource_id(2026) in before & after


async def test_a_pinned_biennium_looks_ahead_on_its_own_calendar(tmp_path, monkeypatch) -> None:
    """The rehearsal's pin (#135 item 2): 2027-28's lookahead is 2028, not yet held — nor is
    its odd-year general (#715)."""
    monkeypatch.setenv("USA_WA_BIENNIUM", "2027-28")
    results = await _harvest_on(tmp_path, date(2026, 12, 1))
    assert results == {legresults_resource_id(2026)}


async def test_an_odd_year_general_is_not_asked_for_before_it_is_held(
    tmp_path, monkeypatch
) -> None:
    """#715: neither results host serves 2027-28's odd-year general (2027-11-02) until it is
    held. Asking for it nightly from the 12-07 flip on logged a 404 as ``errors=1``."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    summary = await harvest_raw(
        tmp_path,
        today=date(2026, 12, 11),
        results_client=FakeResultsClient(fail_years={2027}),
    )
    assert summary["errors"] == 0
    assert _recorded(tmp_path, "usa_wa_sos_results") == {legresults_resource_id(2026)}


async def test_the_odd_year_general_is_asked_for_from_the_day_after(tmp_path, monkeypatch) -> None:
    """#715: the mid-biennium specials (#106) are captured from the day after the odd-year
    general, the same rule as the lookahead (#135); election day itself still has no results."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    on_the_day = await _harvest_on(tmp_path / "on", date(2027, 11, 2))
    after = await _harvest_on(tmp_path / "after", date(2027, 11, 3))
    assert on_the_day == {legresults_resource_id(2026)}
    assert after == {legresults_resource_id(y) for y in election_years_for_biennium("2027-28")}


async def test_the_completion_log_names_the_fetched_and_pending_years(
    tmp_path, monkeypatch, caplog
) -> None:
    """#715 CR 1: a deferred year leaves a trace, so its absence is never just a missing
    request, and the day it starts to be fetched shows in the journal."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    with caplog.at_level(logging.INFO):
        await harvest_raw(tmp_path, today=date(2026, 12, 11), results_client=FakeResultsClient())
    [record] = [r for r in caplog.records if r.message == "sos_raw_harvest_complete"]
    assert record.years == [2026]
    assert record.pending_years == [2027]
