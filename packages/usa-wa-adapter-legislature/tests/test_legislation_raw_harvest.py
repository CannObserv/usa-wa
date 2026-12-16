"""The nightly legislation job (#28): its own ledger slug, so a failure is contained beside the
other harvests, and an outcome that mails on a lost fetch or a drifted WSDL."""

from __future__ import annotations

import argparse
from datetime import date

from legislation_fakes import FakeLegislation, version

from clearinghouse_core.job import JobContext
from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.legislation import raw_harvest
from usa_wa_adapter_legislature.legislation.raw_harvest import job_outcome


def _counters(**overrides):
    counters = {"biennium": "2027-28", "fetched": 6, "errors": 0}
    counters.update(overrides)
    return counters


def test_a_clean_night_is_ok() -> None:
    assert job_outcome(_counters()).outcome == "ok"


def test_a_lost_fetch_degrades() -> None:
    assert job_outcome(_counters(errors=1)).outcome == "degraded"


def test_a_night_that_landed_nothing_degrades() -> None:
    assert job_outcome(_counters(fetched=0)).outcome == "degraded"


def test_an_unchanged_night_is_ok() -> None:
    """The interim: every wire answers as it did yesterday (``unchanged`` ⊂ ``fetched``)."""
    assert job_outcome(_counters(fetched=6, unchanged=6)).outcome == "ok"


def test_a_drifted_or_unchecked_binding_degrades() -> None:
    assert job_outcome(_counters(wsdl_drift=["LegislationService"])).outcome == "degraded"
    assert job_outcome(_counters(wsdl_check_failed=1)).outcome == "degraded"


async def test_the_job_harvests_the_filing_biennium_on_the_site_day(tmp_path, monkeypatch) -> None:
    client = FakeLegislation(prefiled=[version("HB 1000", 1000, "2027-28")])
    monkeypatch.setattr(raw_harvest, "WSLClient", lambda service: client)
    monkeypatch.setattr(raw_harvest, "binding_drift", lambda clients: {"wsdl_drift": []})
    monkeypatch.setattr(raw_harvest, "_site_today", lambda: date(2026, 12, 17))
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    ctx = JobContext(
        name=raw_harvest.JOB_SLUG,
        args=argparse.Namespace(root=str(tmp_path)),
        session=None,
        session_factory=None,
        dry_run=False,
    )
    result = await raw_harvest._harvest_job(ctx)
    assert result.outcome == "ok"
    assert result.counters["biennium"] == "2027-28"
    assert "bill-sponsors:2027-28:HB 1000" in RawStore(tmp_path, WSL_SOURCE_SLUG).latest()


async def test_a_crashed_drift_check_keeps_the_counters(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(raw_harvest, "WSLClient", lambda service: FakeLegislation())
    monkeypatch.setattr(raw_harvest, "_site_today", lambda: date(2026, 12, 17))

    def boom(clients):
        raise RuntimeError("zeep")

    monkeypatch.setattr(raw_harvest, "binding_drift", boom)
    ctx = JobContext(
        name=raw_harvest.JOB_SLUG,
        args=argparse.Namespace(root=str(tmp_path)),
        session=None,
        session_factory=None,
        dry_run=False,
    )
    result = await raw_harvest._harvest_job(ctx)
    assert result.outcome == "degraded"
    assert result.counters["wsdl_check_failed"] == 1
