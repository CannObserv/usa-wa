"""``AmendmentService`` and ``LegislativeDocumentService`` transport (#719): the archival pulls
and their offline parse.

Cassettes are real recordings, cookies and the research ``User-Agent`` dropped:

- ``amendment_service_get_amendments_2001`` joins #643's ``?wsdl`` GET to #641's
  ``GetAmendments(2001)``, which answered empty with no fault.
- ``legislative_document_service_get_document_classes_2025-26`` joins #643's ``?wsdl`` GET to
  #719's ``GetDocumentClasses(2025-26)``.
- ``legislative_document_service_get_all_documents_by_class_2025-26_amendments`` is #719's
  ``GetAllDocumentsByClass(2025-26, "Amendments")``, trimmed to 5 of its 4,051 documents to stay
  under the 256 K ceiling. The full body was 3,713,048 bytes, sha256 ``4ca4de1d…``, held as
  ``research:719:ldoc_all_2025-26_amendments``.
- ``legislative_document_service_get_all_documents_by_class_2027-28_bills`` is #748's
  ``GetAllDocumentsByClass(2027-28, "Bills")``, trimmed to 4 of its 292 documents.

``fixtures/amendments/amendments_2025_sample.xml`` is the held ``research:641:
amd_get_amendments_2025`` wire trimmed to 7 of its 2,217 rows (both conference pairs of EHB 1217,
a committee amendment, a namesake sponsor, a House floor amendment), envelope and rows as WSL
sent them.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from usa_wa_adapter_legislature import parsing
from usa_wa_adapter_legislature.transport import WSLClient, vendored_wsdl

FIXTURES = Path(__file__).parent / "fixtures" / "amendments"
AMENDMENTS = "AmendmentService"
DOCUMENTS = "LegislativeDocumentService"


async def test_an_empty_year_is_an_empty_answer_not_a_fault(wsl_vcr) -> None:
    """2001 answers no amendments (#641 Q1): the nightly's 0-row night has this shape."""
    with wsl_vcr.use_cassette("amendment_service_get_amendments_2001.yaml"):
        client = WSLClient(AMENDMENTS)
        fetched = await client.fetch_amendments(2001)
        assert await client.parse_amendments(fetched.wire) == fetched.records
    assert b"GetAmendmentsResponse" in fetched.wire
    assert fetched.records == []


def test_a_year_parses_offline_every_row_and_field() -> None:
    rows = parsing.parse_amendments((FIXTURES / "amendments_2025_sample.xml").read_bytes())
    assert len(rows) == 7
    assert set(rows[0]) == {
        "BillNumber",
        "Name",
        "BillId",
        "LegislativeSession",
        "Type",
        "FloorNumber",
        "SponsorName",
        "Description",
        "Drafter",
        "FloorAction",
        "FloorActionDate",
        "DocumentExists",
        "HtmUrl",
        "PdfUrl",
        "Agency",
    }
    pair = [r for r in rows if r["Name"] == "1217.E AMC CONF S3348.2"]
    assert sorted(r["FloorAction"] for r in pair) == ["HOUSE NOT CONSIDERED", "SENATE OUT OF ORDER"]
    assert {r["Agency"] for r in pair} == {None}


async def test_the_document_list_names_each_amendment_with_its_chamber(wsl_vcr) -> None:
    cassette = "legislative_document_service_get_all_documents_by_class_2025-26_amendments.yaml"
    with wsl_vcr.use_cassette(cassette):
        client = WSLClient(DOCUMENTS, wsdl=vendored_wsdl(DOCUMENTS))
        fetched = await client.fetch_amendment_documents("2025-26")
    assert parsing.parse_amendment_documents(fetched.wire) == fetched.records
    by_name = {r["Name"]: r for r in fetched.records}
    assert len(by_name) == 5
    assert by_name["1264-S AMS TRAN S2768.1"]["Type"] == "Senate"
    assert by_name["1264-S AMS TRAN S2768.1"]["Class"] == "Amendments"
    assert by_name["1264-S AMS TRAN S2768.1"]["BillId"] == "SHB 1264"


async def test_the_bill_document_list_names_each_version_with_its_file(wsl_vcr) -> None:
    """#748's probe of the open biennium, trimmed to 4 of its 292 documents: a House bill
    already rewritten since it was prefiled, a Senate one, and two resolutions, one of whose
    file names carries its title."""
    cassette = "legislative_document_service_get_all_documents_by_class_2027-28_bills.yaml"
    with wsl_vcr.use_cassette(cassette):
        client = WSLClient(DOCUMENTS, wsdl=vendored_wsdl(DOCUMENTS))
        fetched = await client.fetch_bill_documents("2027-28")
    assert parsing.parse_bill_documents(fetched.wire) == fetched.records
    assert {r["Class"] for r in fetched.records} == {"Bills"}
    by_name = {r["Name"]: r for r in fetched.records}
    assert by_name["1000"]["BillId"] == "HB 1000"
    assert by_name["1000"]["HtmLastModifiedDate"] > by_name["1000"]["HtmCreateDate"]


@pytest.mark.parametrize(
    ("method", "document_class"),
    [("fetch_amendment_documents", "Amendments"), ("fetch_bill_documents", "Bills")],
)
async def test_each_list_asks_for_its_own_class(monkeypatch, method, document_class) -> None:
    """The cassettes match on the path alone, so the class sent is pinned here."""
    asked: list[dict] = []
    client = WSLClient(DOCUMENTS, wsdl=vendored_wsdl(DOCUMENTS))
    service = SimpleNamespace(GetAllDocumentsByClass=lambda **kwargs: asked.append(kwargs))
    monkeypatch.setattr(client, "_ensure_client", lambda: SimpleNamespace(service=service))
    monkeypatch.setattr(client, "_archived", lambda result: result)
    await getattr(client, method)("2027-28")
    assert asked == [{"biennium": "2027-28", "documentClass": document_class}]


async def test_the_class_list_loads_the_live_wsdl_and_names_amendments(wsl_vcr) -> None:
    with wsl_vcr.use_cassette("legislative_document_service_get_document_classes_2025-26.yaml"):
        classes = await WSLClient(DOCUMENTS).get_document_classes("2025-26")
    assert "Amendments" in classes
    assert "Bills" in classes


@pytest.mark.parametrize(
    ("service", "method", "args"),
    [
        ("LegislationService", "fetch_amendments", (2025,)),
        ("AmendmentService", "fetch_amendment_documents", ("2025-26",)),
        ("AmendmentService", "fetch_bill_documents", ("2027-28",)),
        ("AmendmentService", "get_document_classes", ("2025-26",)),
    ],
)
async def test_each_operation_refuses_another_service(service, method, args) -> None:
    with pytest.raises(ValueError, match=method):
        await getattr(WSLClient(service), method)(*args)


def test_an_empty_wire_parses_empty() -> None:
    assert parsing.parse_amendments(b"") == []
    assert parsing.parse_amendment_documents(b"") == []
    assert parsing.parse_bill_documents(b"") == []
