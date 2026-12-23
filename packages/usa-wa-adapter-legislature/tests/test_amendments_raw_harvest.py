"""The nightly amendment job (#719): its own ledger slug and stage, an outcome that mails on a
lost fetch or a drifted WSDL, and the operator's ``--documents-history`` one-shot."""

from __future__ import annotations

import argparse
from datetime import UTC, date, datetime

from amendment_fakes import FakeWSL, amendment

from clearinghouse_core.job import JobContext
from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.amendments import raw_harvest
from usa_wa_adapter_legislature.amendments.raw_harvest import job_outcome
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG


def test_outcomes() -> None:
    assert job_outcome({"fetched": 2, "errors": 0}).outcome == "ok"
    assert job_outcome({"fetched": 1, "errors": 1}).outcome == "degraded"
    assert job_outcome({"fetched": 2, "errors": 0, "wsdl_drift": ["X"]}).outcome == "degraded"
    assert job_outcome({"fetched": 2, "errors": 0, "wsdl_check_failed": 1}).outcome == "degraded"


def test_a_night_with_every_resource_closed_is_ok() -> None:
    assert job_outcome({"fetched": 0, "errors": 0, "closed": 2}).outcome == "ok"


def _unpublished(**over) -> dict:
    """The rollover night (live, 2026-12-18): ``GetAmendments(2027)`` answered 0 rows and
    ``GetAllDocumentsByClass("2027-28")`` faulted, the biennium not yet open to it."""
    counters = {
        "biennium": "2027-28",
        "fetched": 1,
        "errors": 1,
        "amendments": 0,
        "documents": None,
        "documents_held": False,
        # The Bills list (#748), open since the first bill was prefiled.
        "bill_documents": 292,
        "bill_documents_held": True,
    }
    counters.update(over)
    return counters


def test_a_list_fault_before_the_biennium_has_amendments_or_a_list_is_accepted() -> None:
    result = job_outcome(_unpublished())
    assert result.outcome == "ok"
    assert result.counters["documents_unpublished"] == "2027-28"


def test_a_list_fault_is_an_outage_once_the_year_has_amendments() -> None:
    assert job_outcome(_unpublished(amendments=3)).outcome == "degraded"


def test_a_list_fault_is_an_outage_once_a_list_was_held() -> None:
    assert job_outcome(_unpublished(documents_held=True)).outcome == "degraded"


def test_a_list_fault_beside_another_error_is_an_outage() -> None:
    assert job_outcome(_unpublished(errors=2)).outcome == "degraded"
    assert job_outcome(_unpublished(amendments=None)).outcome == "degraded"


def test_both_lists_refused_is_a_biennium_not_open_yet() -> None:
    """The rollover's first nights (#748): no bill prefiled, no list ever held."""
    result = job_outcome(_unpublished(errors=2, bill_documents=None, bill_documents_held=False))
    assert result.outcome == "ok"
    assert result.counters["documents_unpublished"] == "2027-28"


def test_a_bill_list_fault_is_an_outage_once_held_or_once_the_other_list_answers() -> None:
    held = _unpublished(errors=2, bill_documents=None, bill_documents_held=True)
    assert job_outcome(held).outcome == "degraded"
    alone = _unpublished(documents=4, bill_documents=None, bill_documents_held=False)
    assert job_outcome(alone).outcome == "degraded"
    in_session = _unpublished(
        errors=2, amendments=3, bill_documents=None, bill_documents_held=False
    )
    assert job_outcome(in_session).outcome == "degraded"


def test_an_accepted_list_fault_still_degrades_on_drift() -> None:
    assert job_outcome(_unpublished(wsdl_drift=["LegislativeDocumentService"])).outcome == (
        "degraded"
    )


def _ctx(tmp_path, *, history: bool = False) -> JobContext:
    return JobContext(
        name=raw_harvest.JOB_SLUG,
        args=argparse.Namespace(root=str(tmp_path), documents_history=history),
        session=None,
        session_factory=None,
        dry_run=False,
    )


def _patch(monkeypatch, client: FakeWSL, *, conflict: str | None = None) -> list:
    services: list[str] = []

    def make(service: str) -> FakeWSL:
        services.append(service)
        return client

    monkeypatch.setattr(raw_harvest, "WSLClient", make)
    monkeypatch.setattr(raw_harvest, "binding_drift", lambda clients: {"wsdl_drift": []})
    monkeypatch.setattr(raw_harvest, "_site_today", lambda: date(2026, 12, 18))
    monkeypatch.setattr(raw_harvest, "_now", lambda: datetime(2026, 12, 18, 16, tzinfo=UTC))
    monkeypatch.setattr(raw_harvest, "pipeline_conflict", lambda now, margin: conflict)
    monkeypatch.delenv("USA_WA_BIENNIUM", raising=False)
    return services


async def test_the_job_harvests_the_filing_biennium_s_year(tmp_path, monkeypatch) -> None:
    client = FakeWSL(years={2027: [amendment()]})
    services = _patch(monkeypatch, client)
    result = await raw_harvest._harvest_job(_ctx(tmp_path))
    assert result.outcome == "ok"
    assert services == ["AmendmentService", "LegislativeDocumentService"]
    assert result.counters["year"] == 2027
    assert "amendments:2027" in RawStore(tmp_path, WSL_SOURCE_SLUG).latest()


async def test_the_history_one_shot_asks_up_to_the_biennium_before_the_filing_one(
    tmp_path, monkeypatch
) -> None:
    client = FakeWSL()
    _patch(monkeypatch, client)
    result = await raw_harvest._harvest_job(_ctx(tmp_path, history=True))
    assert result.outcome == "ok"
    asked = [arg for op, arg in client.calls]
    assert asked[0] == "2003-04"
    assert asked[-1] == "2023-24"  # 2025-26 is adopted (closed), never asked
    assert len(asked) == 11
    assert not any(op == "GetAmendments" for op, _ in client.calls)


async def test_the_history_refuses_while_the_nightly_runs(tmp_path, monkeypatch) -> None:
    client = FakeWSL()
    _patch(monkeypatch, client, conflict="the nightly is running")
    result = await raw_harvest._harvest_job(_ctx(tmp_path, history=True))
    assert result.outcome == "failed"
    assert client.calls == []
