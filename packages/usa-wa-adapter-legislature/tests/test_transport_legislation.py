"""``LegislationService`` transport (#28): the archival pulls and their offline parse.

Cassettes are #641's recordings, reused (cookies and the research ``User-Agent`` dropped):
only ``…_types`` carries a recorded ``?wsdl`` GET (#827's), and the rest replay through a client
bound to the vendored WSDL, so each holds one POST. ``…_prefiled_legislation_2026-12-16`` is
#28's one live call (owner, 2026-12-16), trimmed to 6 of its 219 rows to stay under the 256 K
cassette ceiling: the full body was 326,649 bytes, sha256 ``1f546454…3892aa``, and every row
carried ``IntroducedDate`` 0001-01-01.

The non-empty bulk wires (status range, ``ByYear``, ``IntroducedSince``) are 1–15 MB, so their
parse tests read ``fixtures/legislation/``: each a held raw-store wire (``research:641:…``)
trimmed to selected rows, envelope and row content as WSL sent them.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from zeep.exceptions import Fault

from usa_wa_adapter_legislature.transport import WSLClient, vendored_wsdl

FIXTURES = Path(__file__).parent / "fixtures" / "legislation"
SERVICE = "LegislationService"


def _client() -> WSLClient:
    """A live-shaped client bound to the vendored WSDL: POSTs replay, no ``?wsdl`` GET."""
    return WSLClient(SERVICE, wsdl=vendored_wsdl(SERVICE))


async def test_types_load_the_live_wsdl_and_name_seven_codes(wsl_vcr) -> None:
    with wsl_vcr.use_cassette("legislation_service_get_legislation_types.yaml"):
        client = WSLClient(SERVICE)
        fetched = await client.fetch_legislation_types()
        assert await client.parse_legislation_types(fetched.wire) == fetched.records
    assert b"GetLegislationTypesResponse" in fetched.wire
    assert {row["ShortLegislationType"] for row in fetched.records} == {
        "B",
        "CR",
        "JM",
        "JR",
        "R",
        "GA",
        "I",
    }


async def test_one_number_returns_every_version_repeats_included(wsl_vcr) -> None:
    """HB 1217 (2025-26): three copies upstream, differing only in ``CurrentStatus.Status``
    (#641 Q1). The transport keeps them all; staging dedupes."""
    with wsl_vcr.use_cassette("legislation_service_get_legislation_2025-26_1217.yaml"):
        client = _client()
        fetched = await client.fetch_legislation("2025-26", 1217)
        assert await client.parse_legislation(fetched.wire) == fetched.records
    assert {row["BillNumber"] for row in fetched.records} == {1217}
    assert [row["BillId"] for row in fetched.records].count("HB 1217") == 3


async def test_a_shared_number_returns_both_measures(wsl_vcr) -> None:
    """2023-24's 2109 is a House bill and an initiative filed in both chambers (#641 Q2.3)."""
    with wsl_vcr.use_cassette("legislation_service_get_legislation_2023-24_2109.yaml"):
        fetched = await _client().fetch_legislation("2023-24", 2109)
    types = {row["ShortLegislationType"]["ShortLegislationType"] for row in fetched.records}
    assert types == {"B", "I"}


async def test_below_the_floor_faults_rather_than_answering_empty(wsl_vcr) -> None:
    with wsl_vcr.use_cassette("legislation_service_get_legislation_1989-90_1001.yaml"):
        with pytest.raises(Fault):
            await _client().fetch_legislation("1989-90", 1001)


async def test_a_versions_sponsors_name_their_type_and_rank(wsl_vcr) -> None:
    with wsl_vcr.use_cassette("legislation_service_get_sponsors_2025-26_2SSB_5186.yaml"):
        client = _client()
        fetched = await client.fetch_bill_sponsors("2025-26", "2SSB 5186")
        assert await client.parse_bill_sponsors(fetched.wire) == fetched.records
    assert fetched.records
    assert {row["Type"] for row in fetched.records} <= {"Primary", "Secondary"}
    assert all(isinstance(row["Order"], int) for row in fetched.records)


async def test_an_engrossed_versions_rows_come_twice(wsl_vcr) -> None:
    """#641 Q4: every engrossed version sampled doubles every row, the reason the harvest
    never asks one."""
    with wsl_vcr.use_cassette("legislation_service_get_sponsors_2025-26_ESB_5081.yaml"):
        fetched = await _client().fetch_bill_sponsors("2025-26", "ESB 5081")
    keys = [(row["Id"], row["Type"], row["Order"]) for row in fetched.records]
    assert len(keys) == 2 * len(set(keys))


async def test_a_new_initiative_id_faults(wsl_vcr) -> None:
    with wsl_vcr.use_cassette("legislation_service_get_sponsors_2025-26_HI_IL26-638.yaml"):
        with pytest.raises(Fault):
            await _client().fetch_bill_sponsors("2025-26", "HI IL26-638")


async def test_introduced_since_answers_empty_before_introduction(wsl_vcr) -> None:
    """2026-12-01 → 0 rows on 2026-12-13: prefiled bills are not yet introduced."""
    with wsl_vcr.use_cassette(
        "legislation_service_get_legislation_introduced_since_2026-12-01.yaml"
    ):
        fetched = await _client().fetch_legislation_introduced_since(date(2026, 12, 1))
    assert fetched.records == []
    assert b"GetLegislationIntroducedSinceResponse" in fetched.wire


async def test_prefiled_bills_are_dated_by_status_not_by_introduction(wsl_vcr) -> None:
    """#28's since-date question, settled by its one recorded call: a prefiled bill carries
    the .NET minimum ``IntroducedDate`` until it is introduced, and its prefile date only on
    ``CurrentStatus``."""
    with wsl_vcr.use_cassette("legislation_service_get_prefiled_legislation_2026-12-16.yaml"):
        client = _client()
        fetched = await client.fetch_prefiled_legislation()
        assert await client.parse_prefiled_legislation(fetched.wire) == fetched.records
    assert {row["Biennium"] for row in fetched.records} == {"2027-28"}
    assert {row["IntroducedDate"].year for row in fetched.records} == {1}
    assert all(row["CurrentStatus"]["ActionDate"].year == 2026 for row in fetched.records)


async def test_status_changes_by_date_range_below_the_floor_are_empty(wsl_vcr) -> None:
    with wsl_vcr.use_cassette(
        "legislation_service_get_legislative_status_changes_1999-00_jan.yaml"
    ):
        fetched = await _client().fetch_legislative_status_changes(
            "1999-00", date(1999, 1, 1), date(1999, 1, 31)
        )
    assert fetched.records == []
    assert b"GetLegislativeStatusChangesByDateRangeResponse" in fetched.wire


def test_the_collapsed_status_operation_is_the_date_range_overload() -> None:
    """zeep keeps the last of the three ``GetLegislativeStatusChanges`` overloads under the
    shared name (#28 C5). The build calls only ``ByDateRange``; this pins that zeep's choice
    still is it, so a zeep bump that changes it fails here, not in production."""
    binding = _client()._ensure_client().service._binding
    operation = binding.get("GetLegislativeStatusChanges")
    assert operation.soapaction.endswith("/GetLegislativeStatusChangesByDateRange")


def test_a_different_overload_under_the_shared_name_is_refused(monkeypatch) -> None:
    client = _client()
    operation = client._ensure_client().service._binding.get("GetLegislativeStatusChanges")
    monkeypatch.setattr(
        operation,
        "soapaction",
        "http://WSLWebServices.leg.wa.gov/GetLegislativeStatusChangesByBillId",
    )
    with pytest.raises(RuntimeError, match="ByDateRange"):
        client._fetch_legislative_status_changes_sync("2025-26", date(2025, 1, 1), date(2025, 1, 2))


async def test_status_rows_parse_offline_in_wire_order() -> None:
    wire = (FIXTURES / "status_2025-26_hb1217_sga9061.xml").read_bytes()
    rows = await WSLClient.offline(SERVICE).parse_legislative_status_changes(wire)
    assert len(rows) == 76
    assert {row["BillId"] for row in rows} == {"SHB 1217", "2SHB 1217", "EHB 1217", "SGA 9061"}
    # #641 Q1/Q5: a byte-identical repeat, and rows dated before the window asked.
    lines = [(r["BillId"], r["HistoryLine"], r["ActionDate"]) for r in rows]
    assert len(lines) > len(set(lines))
    assert min(r["ActionDate"] for r in rows if r["BillId"] == "SGA 9061").year == 2024


async def test_by_year_rows_parse_offline() -> None:
    wire = (FIXTURES / "by_year_2025_sample.xml").read_bytes()
    rows = await WSLClient.offline(SERVICE).parse_legislation_by_year(wire)
    assert {row["BillNumber"] for row in rows} == {1001, 1002, 1688}
    assert {row["Biennium"] for row in rows} == {"2025-26"}


async def test_introduced_since_rows_parse_offline() -> None:
    wire = (FIXTURES / "introduced_since_2025-01-01_sample.xml").read_bytes()
    rows = await WSLClient.offline(SERVICE).parse_legislation_introduced_since(wire)
    assert {row["BillNumber"] for row in rows} == {1217, 1688, 26638}
    assert any(row["Companions"] for row in rows)  # #641 Q2.6: companions ride the bulk record


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("fetch_legislation_types", ()),
        ("fetch_legislation_by_year", (2025,)),
        ("fetch_legislation", ("2025-26", 1001)),
        ("fetch_legislation_introduced_since", (date(2025, 1, 1),)),
        ("fetch_prefiled_legislation", ()),
        ("fetch_legislative_status_changes", ("2025-26", date(2025, 1, 1), date(2025, 1, 31))),
        ("fetch_bill_sponsors", ("2025-26", "HB 1001")),
        ("parse_legislation_types", (b"",)),
        ("parse_legislation_by_year", (b"",)),
        ("parse_legislation", (b"",)),
        ("parse_legislation_introduced_since", (b"",)),
        ("parse_prefiled_legislation", (b"",)),
        ("parse_legislative_status_changes", (b"",)),
        ("parse_bill_sponsors", (b"",)),
    ],
)
async def test_the_wrong_service_is_refused(method: str, args: tuple) -> None:
    """``SponsorService`` too: its ``GetSponsors`` is the member roster, not a version's list."""
    with pytest.raises(ValueError, match="LegislationService"):
        await getattr(WSLClient("SponsorService"), method)(*args)
