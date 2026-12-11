"""PDC raw-tier harvest (#304): winner-cohort wires into the file store."""

import json
import logging
from dataclasses import dataclass
from datetime import date

import pytest

from clearinghouse_core.job import JobFailure
from clearinghouse_core.rawstore import RawRun, RawStore
from usa_wa_adapter_pdc.raw_harvest import SOURCE_SLUG, harvest_raw, job_outcome
from usa_wa_adapter_pdc.transport import PDCClient
from usa_wa_common.elections import (
    election_years_for_biennium,
    senate_election_years_for_biennium,
)

BIENNIUM = "2025-26"

#: Before the Nov 2026 general, so no lookahead cohort (#135): the plan is exactly the
#: biennium's decisive set. Pinned because the real date passes the election.
TODAY = date(2026, 9, 30)

#: The cohorts the Nov 2026 general decides — they seat 2027-28.
COHORTS_2026 = {"house-winners:2026", "senate-winners:2026"}

#: 2027-28's cohorts before its odd-year general (2027-11-02) is held (#715): the 2026
#: seating cohorts plus the Senate's mid-term 2024 one.
HELD_2027_28 = COHORTS_2026 | {"senate-winners:2024"}


def biennium_resource_ids(biennium: str) -> list[str]:
    """Every winner cohort that decides ``biennium``'s membership (#121): both House
    generals and the three Senate cohorts. Restated here, from the shared calendar, as the
    oracle the harvest is checked against."""
    house = [f"house-winners:{y}" for y in election_years_for_biennium(biennium)]
    return house + [f"senate-winners:{y}" for y in senate_election_years_for_biennium(biennium)]


@dataclass
class _Wire:
    wire: bytes
    content_type: str = "text/csv"


class FakePDCClient:
    def __init__(self, *, fail_years: set[int] | None = None) -> None:
        self.calls: list[tuple[str, int]] = []
        self.fail_years = fail_years or set()

    async def fetch_house_winners(self, election_year: int) -> _Wire:
        self.calls.append(("house", election_year))
        if election_year in self.fail_years:
            raise RuntimeError("socrata down")
        return _Wire(wire=f"house-{election_year}".encode())

    async def fetch_senate_winners(self, election_year: int) -> _Wire:
        self.calls.append(("senate", election_year))
        if election_year in self.fail_years:
            raise RuntimeError("socrata down")
        return _Wire(wire=f"senate-{election_year}".encode())


async def test_harvests_every_winner_cohort(tmp_path) -> None:
    client = FakePDCClient()
    summary = await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=client)

    store = RawStore(tmp_path, SOURCE_SLUG)
    [manifest_path] = store.manifest_paths()
    manifest = json.loads(manifest_path.read_text())
    recorded = {e["resource_id"] for e in manifest["entries"]}
    assert recorded == set(biennium_resource_ids(BIENNIUM))
    assert all(e["status"] == "ok" for e in manifest["entries"])
    assert summary["fetched"] == len(recorded)
    assert summary["errors"] == 0


async def test_one_cohort_failure_is_contained(tmp_path) -> None:
    years = {int(r.rsplit(":", 1)[-1]) for r in biennium_resource_ids(BIENNIUM)}
    bad_year = sorted(years)[0]
    client = FakePDCClient(fail_years={bad_year})
    summary = await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=client)
    assert summary["errors"] >= 1
    assert summary["fetched"] >= 1

    store = RawStore(tmp_path, SOURCE_SLUG)
    manifest = json.loads(store.manifest_paths()[0].read_text())
    statuses = {e["resource_id"]: e["status"] for e in manifest["entries"]}
    assert "err" in statuses.values()
    assert "ok" in statuses.values()


class _NullWireSenateClient(FakePDCClient):
    async def fetch_senate_winners(self, election_year: int) -> _Wire:
        return _Wire(wire=None)


async def test_broken_transport_contract_fails_with_the_counters_reached(tmp_path) -> None:
    """#331: ``wire=None`` raises (CR 44), and the failure carries the House cohorts
    that landed before it, so the alert says how far the run got."""
    with pytest.raises(JobFailure) as caught:
        await harvest_raw(
            tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=_NullWireSenateClient()
        )
    assert isinstance(caught.value.__cause__, ValueError)
    assert caught.value.counters["fetched"] == len(election_years_for_biennium(BIENNIUM))
    manifest = json.loads(RawStore(tmp_path, SOURCE_SLUG).manifest_paths()[0].read_text())
    assert len(manifest["entries"]) == caught.value.counters["fetched"]


async def test_a_failed_manifest_write_still_reports_the_counters(tmp_path, monkeypatch) -> None:
    """CR 1: ``run.close()`` is the manifest write — the I/O step a full disk fails —
    so its failure is wrapped too, not only the fetch loop's."""

    def _disk_full(self) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(RawRun, "close", _disk_full)
    with pytest.raises(JobFailure) as caught:
        await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=FakePDCClient())
    assert isinstance(caught.value.__cause__, OSError)
    assert caught.value.counters["fetched"] == len(biennium_resource_ids(BIENNIUM))


async def test_ttl_skips_fresh_resources(tmp_path) -> None:
    client = FakePDCClient()
    await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=client)
    second = FakePDCClient()
    summary = await harvest_raw(
        tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=second, ttl_days=1
    )
    assert second.calls == []
    assert summary["skipped_fresh"] == len(biennium_resource_ids(BIENNIUM))
    assert summary["fetched"] == 0


async def test_refetch_is_deduped_not_restored(tmp_path) -> None:
    await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=FakePDCClient())
    summary = await harvest_raw(
        tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=FakePDCClient()
    )
    assert summary["unchanged"] == len(biennium_resource_ids(BIENNIUM))
    store = RawStore(tmp_path, SOURCE_SLUG)
    assert len(store.manifest_paths()) == 2


async def test_manifest_url_is_replayable_soda_request(tmp_path) -> None:
    await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=FakePDCClient())
    store = RawStore(tmp_path, SOURCE_SLUG)
    manifest = json.loads(store.manifest_paths()[0].read_text())
    for entry in manifest["entries"]:
        year = entry["resource_id"].rsplit(":", 1)[-1]
        assert entry["url"].startswith(PDCClient().winners_url() + "?")
        assert f"election_year={year}" in entry["url"]


def test_job_outcome_degrades_on_ttl_masked_outage() -> None:
    """A whole-source outage must alert even when TTL skips mask it (#302 CR)."""
    base = {"fetched": 0, "unchanged": 0, "skipped_fresh": 0, "errors": 0}
    assert job_outcome({**base, "fetched": 5}).outcome == "ok"
    assert job_outcome(base).outcome == "degraded"
    assert job_outcome({**base, "skipped_fresh": 2, "errors": 3}).outcome == "degraded"
    assert job_outcome({**base, "fetched": 1, "errors": 4}).outcome == "ok"


async def test_manifest_url_honors_the_injected_clients_base(tmp_path) -> None:
    """CR 45: provenance records the request the fetching client would make."""

    class MirrorClient(FakePDCClient):
        def winners_url(self) -> str:
            return "https://mirror.example/resource/abc.json"

    await harvest_raw(tmp_path, biennium=BIENNIUM, today=TODAY, pdc_client=MirrorClient())
    store = RawStore(tmp_path, SOURCE_SLUG)
    manifest = json.loads(store.manifest_paths()[0].read_text())
    assert all(e["url"].startswith("https://mirror.example/") for e in manifest["entries"])


def _recorded(root) -> set[str]:
    [manifest_path] = RawStore(root, SOURCE_SLUG).manifest_paths()
    return {e["resource_id"] for e in json.loads(manifest_path.read_text())["entries"]}


async def test_the_next_seating_election_is_captured_once_held(tmp_path, monkeypatch) -> None:
    """#135 early capture: from the day after the Nov 2026 general, its cohorts are fetched too,
    so the winners reach raw/ when PDC marks them (~early Dec), not on the Jan 1 rollover."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    await harvest_raw(tmp_path, today=date(2026, 11, 4), pdc_client=FakePDCClient())
    assert _recorded(tmp_path) == set(biennium_resource_ids(BIENNIUM)) | COHORTS_2026


async def test_no_lookahead_on_election_day(tmp_path, monkeypatch) -> None:
    """The nightly runs before the polls close: election day has no winners to fetch."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    await harvest_raw(tmp_path, today=date(2026, 11, 3), pdc_client=FakePDCClient())
    assert _recorded(tmp_path) == set(biennium_resource_ids(BIENNIUM))


async def test_the_filing_flip_hands_the_2026_cohorts_off_without_a_gap(
    tmp_path, monkeypatch
) -> None:
    """#597: the harvest targets the filing biennium, which turns on the first Monday in
    December. Dec 6 2026 fetches 2026 as 2025-26's lookahead; Dec 7 fetches it as 2027-28's
    own."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    await harvest_raw(tmp_path / "before", today=date(2026, 12, 6), pdc_client=FakePDCClient())
    await harvest_raw(tmp_path / "after", today=date(2026, 12, 7), pdc_client=FakePDCClient())
    assert _recorded(tmp_path / "after") == HELD_2027_28
    assert COHORTS_2026 <= _recorded(tmp_path / "before") & _recorded(tmp_path / "after")


async def test_a_pinned_biennium_looks_ahead_on_its_own_calendar(tmp_path, monkeypatch) -> None:
    """The rehearsal's pin (#135 item 2): 2027-28's lookahead is 2028, not yet held — nor is
    its odd-year general (#715)."""
    monkeypatch.setenv("USA_WA_BIENNIUM", "2027-28")
    await harvest_raw(tmp_path, today=date(2026, 12, 1), pdc_client=FakePDCClient())
    assert _recorded(tmp_path) == HELD_2027_28


async def test_an_odd_year_general_is_not_asked_for_before_it_is_held(
    tmp_path, monkeypatch
) -> None:
    """#715: SODA answers an unheld year with an empty cohort, so asking cost a request a night
    and landed nothing. Neither chamber asks for 2027 before 2027-11-02 is held."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    client = FakePDCClient()
    await harvest_raw(tmp_path, today=date(2026, 12, 11), pdc_client=client)
    assert all(year != 2027 for _, year in client.calls)
    assert _recorded(tmp_path) == HELD_2027_28


async def test_the_odd_year_general_is_asked_for_from_the_day_after(tmp_path, monkeypatch) -> None:
    """#715: from the day after the odd-year general, both chambers' specials are captured."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    await harvest_raw(tmp_path / "on", today=date(2027, 11, 2), pdc_client=FakePDCClient())
    await harvest_raw(tmp_path / "after", today=date(2027, 11, 3), pdc_client=FakePDCClient())
    assert _recorded(tmp_path / "on") == HELD_2027_28
    assert _recorded(tmp_path / "after") == set(biennium_resource_ids("2027-28"))


async def test_the_completion_log_names_the_fetched_and_pending_years(
    tmp_path, monkeypatch, caplog
) -> None:
    """#715 CR 1: a deferred cohort leaves a trace, per chamber."""
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    with caplog.at_level(logging.INFO):
        await harvest_raw(tmp_path, today=date(2026, 12, 11), pdc_client=FakePDCClient())
    [record] = [r for r in caplog.records if r.message == "pdc_raw_harvest_complete"]
    assert record.house_years == [2026]
    assert record.senate_years == [2026, 2024]
    assert record.pending_years == [2027]
