"""Amendment staging row-builders (#719): raw AmendmentService + document-list wires → rows.

The logic under the dbt Python models (docs/PIPELINE.md § TDD). Parsers are injected: a wire
here is the JSON of the rows the real offline parse hands back, dates as ISO text; the real
SOAP parse is the adapter's contract, fixture-tested there.
"""

import json
from datetime import datetime
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_pipeline.staging import amendments

SENTINEL = "0001-01-01T00:00:00"
_DATES = {
    "FloorActionDate",
    "HtmCreateDate",
    "HtmLastModifiedDate",
    "PdfCreateDate",
    "PdfLastModifiedDate",
}


def _hook(obj: dict[str, Any]) -> dict[str, Any]:
    return {k: datetime.fromisoformat(v) if k in _DATES and v else v for k, v in obj.items()}


def _parse(wire: bytes) -> list[dict[str, Any]]:
    return json.loads(wire, object_hook=_hook) if wire else []


def _wire(*rows: dict[str, Any]) -> bytes:
    return json.dumps(list(rows)).encode()


def _run(store: RawStore, when: str, resources: dict[str, bytes]) -> None:
    run = store.open_run(run_id=when)
    for resource_id, body in resources.items():
        run.record(resource_id, body, url="u", fetched_at=datetime.fromisoformat(when))
    run.close()


def _store(tmp_path, resources: dict[str, bytes], when: str = "2026-12-18T08:00:00") -> RawStore:
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(store, when, resources)
    return store


def _amendment(name: str = "5195-S AMH THAR H2391.1", **over: Any) -> dict[str, Any]:
    row = {
        "BillNumber": 5195,
        "Name": name,
        "BillId": "SSB 5195",
        "LegislativeSession": "2025 Regular Session",
        "Type": "Floor",
        "FloorNumber": 1457,
        "SponsorName": "Tharinger",
        "Description": "Striker",
        "Drafter": "H2391.1",
        "FloorAction": "ADOPTED",
        "FloorActionDate": "2025-04-27T00:00:00",
        "DocumentExists": True,
        "HtmUrl": f"http://lawfilesext.leg.wa.gov/biennium/2025-26/Htm/Amendments/House/{name}.htm",
        "PdfUrl": f"http://lawfilesext.leg.wa.gov/biennium/2025-26/Pdf/Amendments/House/{name}.pdf",
        "Agency": "House",
    }
    row.update(over)
    return row


def _document(name: str = "5195-S AMH THAR H2391.1", **over: Any) -> dict[str, Any]:
    row = {
        "Name": name,
        "ShortFriendlyName": "House amd to 1st sub by Rep. Tharinger (H2391.1)",
        "Biennium": "2025-26",
        "LongFriendlyName": "House Amendment (H2391.1) to Substitute Senate Bill 5195",
        "Description": "AMD 1457 ADOPTED 04/27/2025",
        "Type": "House",
        "Class": "Amendments",
        "HtmUrl": "http://lawfilesext.leg.wa.gov/x.htm",
        "HtmCreateDate": "2025-04-26T10:00:00",
        "HtmLastModifiedDate": "2025-04-27T10:00:00",
        "PdfUrl": "http://lawfilesext.leg.wa.gov/x.pdf",
        "PdfCreateDate": "2025-04-26T10:00:01",
        "PdfLastModifiedDate": "2025-04-27T10:00:01",
        "BillId": "SSB 5195",
    }
    row.update(over)
    return row


def _amendments(store: RawStore) -> list[dict[str, Any]]:
    return amendments.amendment_rows(store, parse=_parse)


def _documents(store: RawStore) -> list[dict[str, Any]]:
    return amendments.amendment_document_rows(store, parse=_parse)


# --- stg_wsl_amendments ------------------------------------------------------------------


def test_a_wire_row_stages_with_its_year_and_biennium_from_the_resource_id(tmp_path) -> None:
    store = _store(tmp_path, {"amendments:2025": _wire(_amendment())})
    [row] = _amendments(store)
    assert row == {
        "year": 2025,
        "biennium": "2025-26",
        "name": "5195-S AMH THAR H2391.1",
        "floor_number": 1457,
        "ordinal": 1,
        "bill_id": "SSB 5195",
        "bill_number": 5195,
        "legislative_session": "2025 Regular Session",
        "amendment_type": "Floor",
        "agency": "House",
        "sponsor_name": "Tharinger",
        "description": "Striker",
        "drafter": "H2391.1",
        "floor_action": "ADOPTED",
        "floor_action_date": datetime(2025, 4, 27, 7),  # midnight PDT
        "document_exists": True,
        "htm_url": _amendment()["HtmUrl"],
        "pdf_url": _amendment()["PdfUrl"],
        "source": "usa_wa_legislature",
        "resource_id": "amendments:2025",
    }
    assert list(row) == list(amendments.AMENDMENT_SCHEMA)


def test_an_even_year_stages_in_its_biennium(tmp_path) -> None:
    store = _store(tmp_path, {"amendments:2026": _wire(_amendment())})
    assert [r["biennium"] for r in _amendments(store)] == ["2025-26"]


def test_exact_duplicates_collapse_to_one_row(tmp_path) -> None:
    store = _store(tmp_path, {"amendments:2025": _wire(_amendment(), _amendment())})
    assert [(r["name"], r["ordinal"]) for r in _amendments(store)] == [
        ("5195-S AMH THAR H2391.1", 1)
    ]


def test_a_conference_pair_is_ordered_by_date_then_action_never_by_wire_order(
    tmp_path,
) -> None:
    """The 42 AMC pairs (Q2): one Name, FloorNumber 0, one row per chamber's action."""
    name = "1217.E AMC CONF S3348.2"
    house = _amendment(
        name,
        Type="Committee",
        FloorNumber=0,
        Agency=None,
        SponsorName=None,
        FloorAction="HOUSE ADOPTED",
        FloorActionDate="2025-04-26T00:00:00",
    )
    senate = dict(house, FloorAction="SENATE OUT OF ORDER", FloorActionDate="2025-04-25T00:00:00")
    for wire in (_wire(house, senate), _wire(senate, house)):
        store = _store(tmp_path / str(hash(wire)), {"amendments:2025": wire})
        assert [(r["ordinal"], r["floor_action"]) for r in _amendments(store)] == [
            (1, "SENATE OUT OF ORDER"),
            (2, "HOUSE ADOPTED"),
        ]


def test_a_null_date_orders_last_and_a_tie_orders_by_action(tmp_path) -> None:
    name = "1217.E AMC CONF S3348.2"
    base = _amendment(name, FloorNumber=0, FloorActionDate="2025-04-25T00:00:00")
    rows = (
        dict(base, FloorAction="Z LAST DATED", FloorActionDate=SENTINEL),
        dict(base, FloorAction="B"),
        dict(base, FloorAction="A"),
    )
    store = _store(tmp_path, {"amendments:2025": _wire(*rows)})
    assert [(r["ordinal"], r["floor_action"]) for r in _amendments(store)] == [
        (1, "A"),
        (2, "B"),
        (3, "Z LAST DATED"),
    ]


def test_rows_differing_only_off_the_ordering_still_order_deterministically(tmp_path) -> None:
    """Same date and action, different content: the content breaks the tie, so a re-read in
    another order numbers them the same."""
    base = _amendment(FloorNumber=0)
    first, second = dict(base, Drafter="A 001"), dict(base, Drafter="B 002")
    orders = []
    for wire in (_wire(first, second), _wire(second, first)):
        store = _store(tmp_path / str(hash(wire)), {"amendments:2025": wire})
        orders.append([(r["ordinal"], r["drafter"]) for r in _amendments(store)])
    assert orders[0] == orders[1] == [(1, "A 001"), (2, "B 002")]


def test_the_sentinel_date_is_null_and_padded_codes_are_trimmed(tmp_path) -> None:
    row = _amendment(FloorActionDate=SENTINEL, FloorAction="ADOPTED    ", Type="Floor   ")
    store = _store(tmp_path, {"amendments:2025": _wire(row)})
    [staged] = _amendments(store)
    assert staged["floor_action_date"] is None
    assert staged["floor_action"] == "ADOPTED"
    assert staged["amendment_type"] == "Floor"


def test_a_padded_name_is_trimmed_and_numbers_with_its_twin(tmp_path) -> None:
    """2013's ``5805 AMS .... S2028.1 `` is the one wire name with a trailing space; its
    document's name has none. Trimmed, a twin with the same number shares its ordinals."""
    padded = _amendment("5805 AMS .... S2028.1 ", FloorNumber=77, FloorAction="NOT CONSIDERED")
    plain = _amendment("5805 AMS .... S2028.1", FloorNumber=77, FloorAction="ADOPTED")
    store = _store(tmp_path, {"amendments:2013": _wire(padded, plain)})
    assert [(r["name"], r["ordinal"]) for r in _amendments(store)] == [
        ("5805 AMS .... S2028.1", 1),
        ("5805 AMS .... S2028.1", 2),
    ]


def test_a_padded_document_name_is_trimmed(tmp_path) -> None:
    store = _store(tmp_path, {"amendment-documents:2013-14": _wire(_document(Name=" X  "))})
    assert [r["name"] for r in _documents(store)] == ["X"]


def test_a_wsl_time_is_pacific_wall_clock_staged_as_utc(tmp_path) -> None:
    """WSL serves no offset; its times of day peak 10:00-21:00, the Pacific floor's hours
    (#719 CR 1). PST is UTC-8, PDT UTC-7; a date-only row is midnight Pacific."""
    rows = (
        _amendment("PST", FloorActionDate="2011-01-14T13:05:09"),
        _amendment("PDT", FloorActionDate="2011-04-14T13:05:09"),
        _amendment("DATE", FloorActionDate="2025-02-03T00:00:00"),
    )
    store = _store(tmp_path, {"amendments:2011": _wire(*rows)})
    assert {r["name"]: r["floor_action_date"] for r in _amendments(store)} == {
        "DATE": datetime(2025, 2, 3, 8),
        "PDT": datetime(2011, 4, 14, 20, 5, 9),
        "PST": datetime(2011, 1, 14, 21, 5, 9),
    }


def test_a_blank_action_is_null(tmp_path) -> None:
    store = _store(tmp_path, {"amendments:2025": _wire(_amendment(FloorAction="   "))})
    assert [r["floor_action"] for r in _amendments(store)] == [None]


def test_an_empty_year_stages_nothing_and_other_wires_are_not_read(tmp_path) -> None:
    store = _store(
        tmp_path,
        {
            "amendments:2001": b"",
            "amendment-documents:2025-26": _wire(_document()),
            "legislation:2025-26:HB 1000": _wire({"unrelated": True}),
        },
    )
    assert _amendments(store) == []


def test_only_the_newest_wire_per_year_stages(tmp_path) -> None:
    store = _store(tmp_path, {"amendments:2027": _wire(_amendment(FloorAction="OFFERED"))})
    _run(store, "2026-12-19T08:00:00", {"amendments:2027": _wire(_amendment())})
    assert [r["floor_action"] for r in _amendments(store)] == ["ADOPTED"]


def test_rows_sort_by_the_key(tmp_path) -> None:
    store = _store(
        tmp_path,
        {
            "amendments:2026": _wire(_amendment("B")),
            "amendments:2025": _wire(_amendment("B", FloorNumber=2), _amendment("A")),
        },
    )
    keys = [(r["year"], r["name"], r["floor_number"]) for r in _amendments(store)]
    assert keys == [(2025, "A", 1457), (2025, "B", 2), (2026, "B", 1457)]


# --- stg_wsl_amendment_documents ---------------------------------------------------------


def test_a_document_stages_with_its_chamber_and_the_request_s_biennium(tmp_path) -> None:
    store = _store(tmp_path, {"amendment-documents:2025-26": _wire(_document(Type="House  "))})
    [row] = _documents(store)
    assert row == {
        "biennium": "2025-26",
        "name": "5195-S AMH THAR H2391.1",
        "chamber": "House",
        "bill_id": "SSB 5195",
        "document_class": "Amendments",
        "short_friendly_name": "House amd to 1st sub by Rep. Tharinger (H2391.1)",
        "long_friendly_name": "House Amendment (H2391.1) to Substitute Senate Bill 5195",
        "description": "AMD 1457 ADOPTED 04/27/2025",
        "htm_url": "http://lawfilesext.leg.wa.gov/x.htm",
        "htm_create_date": datetime(2025, 4, 26, 17),
        "htm_last_modified_date": datetime(2025, 4, 27, 17),
        "pdf_url": "http://lawfilesext.leg.wa.gov/x.pdf",
        "pdf_create_date": datetime(2025, 4, 26, 17, 0, 1),
        "pdf_last_modified_date": datetime(2025, 4, 27, 17, 0, 1),
        "copies": 1,
        "source": "usa_wa_legislature",
        "resource_id": "amendment-documents:2025-26",
    }
    assert list(row) == list(amendments.AMENDMENT_DOCUMENT_SCHEMA)


def test_a_repeated_document_name_stages_once_the_newest_modified(tmp_path) -> None:
    old = _document(Description="OLD", HtmLastModifiedDate="2025-04-27T10:00:00")
    new = _document(Description="NEW", HtmLastModifiedDate="2025-05-01T10:00:00")
    for wire in (_wire(old, new), _wire(new, old)):
        store = _store(tmp_path / str(hash(wire)), {"amendment-documents:2025-26": wire})
        assert [(r["description"], r["copies"]) for r in _documents(store)] == [("NEW", 2)]


def test_a_document_s_sentinel_dates_are_null(tmp_path) -> None:
    row = _document(HtmCreateDate=SENTINEL, PdfLastModifiedDate=SENTINEL)
    store = _store(tmp_path, {"amendment-documents:1991-92": _wire(row)})
    [staged] = _documents(store)
    assert staged["htm_create_date"] is None
    assert staged["pdf_last_modified_date"] is None
    assert staged["biennium"] == "1991-92"


def test_document_rows_sort_by_biennium_and_name_and_read_only_document_wires(tmp_path) -> None:
    store = _store(
        tmp_path,
        {
            "amendment-documents:2025-26": _wire(_document("B"), _document("A")),
            "amendment-documents:1991-92": _wire(_document("C")),
            "amendments:2025": _wire(_amendment()),
        },
    )
    assert [(r["biennium"], r["name"]) for r in _documents(store)] == [
        ("1991-92", "C"),
        ("2025-26", "A"),
        ("2025-26", "B"),
    ]


# --- stg_wsl_bill_documents (#748) --------------------------------------------------------


def test_a_bill_document_stages_with_its_type(tmp_path) -> None:
    listed = _document("1217-S", Class="Bills", Type="House Bills ", BillId="SHB 1217")
    store = _store(
        tmp_path,
        {
            "bill-documents:2025-26": _wire(listed),
            "amendment-documents:2025-26": _wire(_document()),
        },
    )
    [row] = amendments.bill_document_rows(store, parse=_parse)
    assert (row["biennium"], row["name"], row["document_type"], row["bill_id"]) == (
        "2025-26",
        "1217-S",
        "House Bills",
        "SHB 1217",
    )
    assert (row["source"], row["resource_id"]) == ("usa_wa_legislature", "bill-documents:2025-26")
    assert list(row) == list(amendments.BILL_DOCUMENT_SCHEMA)


def test_the_two_document_lists_stage_the_same_columns_but_one() -> None:
    bills, amends = amendments.BILL_DOCUMENT_SCHEMA, amendments.AMENDMENT_DOCUMENT_SCHEMA
    assert ["chamber" if c == "document_type" else c for c in bills] == list(amends)
