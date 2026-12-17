"""Legislation staging row-builders (#28): raw LegislationService wires → natural-key rows.

The logic under the dbt Python models (docs/PIPELINE.md § TDD). Parsers are injected: a
wire here is the JSON of the rows the real offline parse hands back, dates as ISO text; the
real SOAP parse is the adapter's contract, cassette-tested there.
"""

import json
from datetime import date, datetime
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_pipeline.staging import legislation

SENTINEL = "0001-01-01T00:00:00"
_DATES = {"IntroducedDate", "ActionDate"}


def _hook(obj: dict[str, Any]) -> dict[str, Any]:
    return {k: datetime.fromisoformat(v) if k in _DATES and v else v for k, v in obj.items()}


def _parse(wire: bytes) -> list[dict[str, Any]]:
    return json.loads(wire, object_hook=_hook) if wire else []


PARSERS = {prefix: _parse for prefix in legislation.VERSION_PARSERS}


def _wire(*rows: dict[str, Any]) -> bytes:
    return json.dumps(list(rows)).encode()


def _run(store: RawStore, when: str, resources: dict[str, bytes]) -> None:
    run = store.open_run(run_id=when)
    for resource_id, body in resources.items():
        run.record(resource_id, body, url="u", fetched_at=datetime.fromisoformat(when))
    run.close()


def _store(tmp_path, resources: dict[str, bytes], when: str = "2026-12-17T08:00:00") -> RawStore:
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(store, when, resources)
    return store


def _version(bill_id: str = "HB 1000", number: int = 1000, **over: Any) -> dict[str, Any]:
    row = {
        "Biennium": "2025-26",
        "BillId": bill_id,
        "BillNumber": number,
        "SubstituteVersion": 0,
        "EngrossedVersion": 0,
        "ShortLegislationType": {"ShortLegislationType": "B", "LongLegislationType": "Bill"},
        "OriginalAgency": "House",
        "Active": True,
        "DisplayNumber": None,
        "StateFiscalNote": True,
        "LocalFiscalNote": False,
        "Appropriations": False,
        "RequestedByGovernor": False,
        "RequestedByBudgetCommittee": False,
        "RequestedByDepartment": False,
        "RequestedByOther": True,
        "ShortDescription": "Working families' tax credit",
        "Request": "H-0113.1",
        "IntroducedDate": "2025-01-13T00:00:00",
        "CurrentStatus": {
            "BillId": bill_id,
            "HistoryLine": "First reading, referred to Finance.",
            "ActionDate": "2025-01-13T00:00:00",
            "AmendedByOppositeBody": False,
            "PartialVeto": False,
            "Veto": False,
            "AmendmentsExist": False,
            "Status": "H Finance     ",
        },
        "Sponsor": "(Stokesbary)",
        "PrimeSponsorID": 20756,
        "LongDescription": "Providing sales tax relief.",
        "LegalTitle": "AN ACT Relating to sales tax relief;",
        "Companions": None,
    }
    row.update(over)
    return row


def _listed(bill_id: str = "HB 1000", number: int = 1000, **over: Any) -> dict[str, Any]:
    """A ``GetLegislationByYear`` row: the version's identity, nothing more."""
    full = _version(bill_id, number)
    row = {k: full[k] for k in legislation.LISTED_FIELDS}
    row.update(over)
    return row


def _versions(tmp_path, resources, when="2026-12-17T08:00:00"):
    return legislation.legislation_rows(_store(tmp_path, resources, when), parsers=PARSERS)


# --- stg_wsl_legislation -----------------------------------------------------------------


def test_a_version_stages_its_fields_and_its_bill_key(tmp_path) -> None:
    [row] = _versions(tmp_path, {"legislation-since:2025-01-01": _wire(_version())})
    assert row["biennium"] == "2025-26"
    assert row["bill_id"] == "HB 1000"
    assert row["bill_number"] == 1000
    assert row["legislation_type"] == "B"
    assert row["namespace"] == "bill"
    assert row["bill_key"] == "bill:2025-26:1000"
    assert row["refusal"] is None
    assert row["introduced_date"] == date(2025, 1, 13)
    assert row["request"] == "H-0113.1"
    assert row["requested_by_other"] is True
    assert row["prime_sponsor_wsl_id"] == "20756"
    assert row["status_code"] == "H Finance"
    assert row["status_date"] == date(2025, 1, 13)
    assert row["listed_only"] is False
    assert row["copies"] == 1
    assert row["conflicting"] is False
    assert row["source"] == "usa_wa_legislature"
    assert row["resource_id"] == "legislation-since:2025-01-01"
    assert set(row) == set(legislation.LEGISLATION_SCHEMA)


def test_wsl_s_minimum_date_is_null_never_a_date(tmp_path) -> None:
    sentinel_status = {**_version()["CurrentStatus"], "ActionDate": SENTINEL}
    [row] = _versions(
        tmp_path,
        {
            "legislation:2023-24:1193": _wire(
                _version(IntroducedDate=SENTINEL, CurrentStatus=sentinel_status)
            )
        },
    )
    assert row["introduced_date"] is None
    assert row["status_date"] is None


def test_a_prime_sponsor_id_of_zero_is_no_sponsor(tmp_path) -> None:
    """Every gubernatorial appointment carries ``PrimeSponsorID`` 0 (798 staged, 12-17)."""
    appointment = _version(
        "SGA 9001",
        9001,
        ShortLegislationType={"ShortLegislationType": "GA", "LongLegislationType": "x"},
        PrimeSponsorID=0,
    )
    [row] = _versions(tmp_path, {"legislation-since:2025-01-01": _wire(appointment)})
    assert row["prime_sponsor_wsl_id"] is None


def test_an_initiative_keys_in_its_own_namespace(tmp_path) -> None:
    initiative = _version(
        "HI IL26-638",
        638,
        ShortLegislationType={"ShortLegislationType": "I", "LongLegislationType": "Initiative"},
        PrimeSponsorID=5592,
    )
    [row] = _versions(tmp_path, {"legislation-since:2025-01-01": _wire(initiative)})
    assert row["namespace"] == "initiative"
    assert row["bill_key"] == "initiative:2025-26:638"


def test_an_unknown_type_is_refused_never_keyed_or_dropped(tmp_path) -> None:
    strange = _version(
        ShortLegislationType={"ShortLegislationType": "ZZ", "LongLegislationType": "Novel"}
    )
    [row] = _versions(tmp_path, {"legislation-since:2025-01-01": _wire(strange)})
    assert row["legislation_type"] == "ZZ"
    assert row["bill_key"] is None
    assert row["namespace"] is None
    assert row["refusal"] == legislation.REFUSAL_TYPE_UNKNOWN


def test_repeated_copies_in_one_wire_prefer_active_then_request_then_a_dated_status(
    tmp_path,
) -> None:
    sentinel_status = {**_version()["CurrentStatus"], "ActionDate": SENTINEL}
    inactive = _version(Active=False, Request=None, CurrentStatus=sentinel_status)
    active = _version(ShortDescription="the active copy")
    [row] = _versions(tmp_path, {"legislation-since:2025-01-01": _wire(inactive, active)})
    assert row["short_description"] == "the active copy"
    assert row["active"] is True
    assert row["copies"] == 2
    assert row["conflicting"] is True

    with_request = _version(Active=False, ShortDescription="with request")
    without = _version(Active=False, Request=None)
    [row] = _versions(
        tmp_path / "b", {"legislation-since:2025-01-01": _wire(without, with_request)}
    )
    assert row["short_description"] == "with request"

    dated = _version(Active=False, Request=None, ShortDescription="dated")
    undated = _version(Active=False, Request=None, CurrentStatus=sentinel_status)
    [row] = _versions(tmp_path / "c", {"legislation-since:2025-01-01": _wire(undated, dated)})
    assert row["short_description"] == "dated"


def test_among_equal_copies_the_first_served_wins_and_identical_ones_do_not_conflict(
    tmp_path,
) -> None:
    first = _version(ShortDescription="first")
    second = _version(ShortDescription="second")
    [row] = _versions(tmp_path, {"legislation-since:2025-01-01": _wire(first, second)})
    assert row["short_description"] == "first"
    assert row["copies"] == 2
    assert row["conflicting"] is False


def test_across_wires_the_newest_fetch_wins(tmp_path) -> None:
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(store, "2026-12-13T22:00:00", {"legislation-since:2023-01-01": _wire(_version())})
    _run(
        store,
        "2026-12-17T08:00:00",
        {"legislation-since:2026-12-07": _wire(_version(Active=False, ShortDescription="new"))},
    )
    [row] = legislation.legislation_rows(store, parsers=PARSERS)
    assert row["short_description"] == "new"
    assert row["active"] is False
    assert row["resource_id"] == "legislation-since:2026-12-07"


def test_a_full_row_outranks_a_newer_listing(tmp_path) -> None:
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(store, "2026-12-13T22:00:00", {"legislation:2025-26:1000": _wire(_version())})
    _run(store, "2026-12-17T08:00:00", {"legislation-list:2025": _wire(_listed())})
    [row] = legislation.legislation_rows(store, parsers=PARSERS)
    assert row["resource_id"] == "legislation:2025-26:1000"
    assert row["listed_only"] is False


def test_a_version_only_listed_stages_with_what_the_listing_carries(tmp_path) -> None:
    [row] = _versions(tmp_path, {"legislation-list:2025": _wire(_listed())})
    assert row["listed_only"] is True
    assert row["bill_key"] == "bill:2025-26:1000"
    assert row["short_description"] is None
    assert row["introduced_date"] is None


def test_rows_attribute_by_their_own_biennium(tmp_path) -> None:
    rows = _versions(
        tmp_path,
        {
            "legislation-since:2023-01-01": _wire(
                _version(Biennium="2023-24"), _version(Biennium="2025-26")
            )
        },
    )
    assert sorted((r["biennium"], r["bill_key"]) for r in rows) == [
        ("2023-24", "bill:2023-24:1000"),
        ("2025-26", "bill:2025-26:1000"),
    ]


def test_versions_read_only_the_four_legislation_prefixes(tmp_path) -> None:
    rows = _versions(
        tmp_path,
        {
            "legislation-prefiled:2027-28": _wire(_version("HB 1001", 1001)),
            "legislation-status:2025-26:2025-01-01:2025-01-31": _wire(_version("HB 9", 9)),
            "bill-sponsors:2025-26:HB 1000": _wire(_version("HB 8", 8)),
        },
    )
    assert [r["bill_id"] for r in rows] == ["HB 1001"]


# --- stg_wsl_bill_companions -------------------------------------------------------------


def test_companions_stage_one_row_per_link_from_the_chosen_copy(tmp_path) -> None:
    linked = _version(
        Companions={
            "Companion": [{"Biennium": "2025-26", "BillId": "SB 5016", "Status": "SRules X  "}]
        }
    )
    store = _store(tmp_path, {"legislation-since:2025-01-01": _wire(linked)})
    [row] = legislation.companion_rows(store, parsers=PARSERS)
    assert row == {
        "biennium": "2025-26",
        "bill_id": "HB 1000",
        "companion_biennium": "2025-26",
        "companion_bill_id": "SB 5016",
        "companion_status": "SRules X",
        "source": "usa_wa_legislature",
        "resource_id": "legislation-since:2025-01-01",
    }


def test_a_lone_companion_may_come_as_one_dict(tmp_path) -> None:
    linked = _version(
        Companions={"Companion": {"Biennium": "2025-26", "BillId": "SB 5016", "Status": "X"}}
    )
    store = _store(tmp_path, {"legislation-since:2025-01-01": _wire(linked)})
    assert [r["companion_bill_id"] for r in legislation.companion_rows(store, parsers=PARSERS)] == [
        "SB 5016"
    ]


# --- stg_wsl_bill_actions (D2) -----------------------------------------------------------


def _action(bill_id: str, day: str, line: str, status: str = "H Finance  ") -> dict[str, Any]:
    return {
        "BillId": bill_id,
        "HistoryLine": line,
        "ActionDate": f"{day}T00:00:00",
        "AmendedByOppositeBody": False,
        "PartialVeto": False,
        "Veto": False,
        "AmendmentsExist": False,
        "Status": status,
    }


JAN = "legislation-status:2025-26:2025-01-01:2025-01-31"
FEB = "legislation-status:2025-26:2025-02-01:2025-02-28"


def _actions(store: RawStore) -> list[dict[str, Any]]:
    return legislation.action_rows(store, parse=_parse)


def test_an_actions_ordinal_is_its_place_among_its_bill_s_rows_that_day(tmp_path) -> None:
    store = _store(
        tmp_path,
        {
            JAN: _wire(
                _action("HB 1000", "2025-01-13", "First reading"),
                _action("HB 2000", "2025-01-13", "First reading"),
                _action("HB 1000", "2025-01-13", "Referred to Finance"),
                _action("HB 1000", "2025-01-13", "Referred to Finance"),
                _action("HB 1000", "2025-01-14", "Hearing"),
            )
        },
    )
    rows = [
        (r["bill_id"], r["action_date"], r["ordinal"], r["history_line"]) for r in _actions(store)
    ]
    assert rows == [
        ("HB 1000", date(2025, 1, 13), 1, "First reading"),
        ("HB 1000", date(2025, 1, 13), 2, "Referred to Finance"),
        ("HB 1000", date(2025, 1, 13), 3, "Referred to Finance"),
        ("HB 1000", date(2025, 1, 14), 1, "Hearing"),
        ("HB 2000", date(2025, 1, 13), 1, "First reading"),
    ]


def test_an_action_stages_its_flags_its_trimmed_code_and_its_wire(tmp_path) -> None:
    store = _store(tmp_path, {JAN: _wire({**_action("HB 1000", "2025-01-13", "x"), "Veto": True})})
    [row] = _actions(store)
    assert row["biennium"] == "2025-26"
    assert row["status_code"] == "H Finance"
    assert row["veto"] is True
    assert row["in_window"] is True
    assert row["resource_id"] == JAN
    assert set(row) == set(legislation.ACTION_SCHEMA)


def test_the_newest_covering_wire_replaces_a_day_wholesale(tmp_path) -> None:
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(
        store,
        "2026-12-13T22:00:00",
        {
            JAN: _wire(
                _action("HB 1000", "2025-01-13", "old a"), _action("HB 1000", "2025-01-13", "old b")
            )
        },
    )
    nightly = "legislation-status:2025-26:2025-01-10:2025-01-20"
    _run(store, "2026-12-17T08:00:00", {nightly: _wire(_action("HB 1000", "2025-01-13", "new"))})
    rows = _actions(store)
    assert [(r["ordinal"], r["history_line"], r["resource_id"]) for r in rows] == [
        (1, "new", nightly)
    ]


def test_a_newer_wire_replaces_a_day_it_covers_even_with_no_rows_that_day(tmp_path) -> None:
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(store, "2026-12-13T22:00:00", {JAN: _wire(_action("HB 1000", "2025-01-13", "gone"))})
    nightly = "legislation-status:2025-26:2025-01-10:2025-01-20"
    _run(store, "2026-12-17T08:00:00", {nightly: _wire(_action("HB 1000", "2025-01-14", "kept"))})
    assert [r["history_line"] for r in _actions(store)] == ["kept"]


def test_a_row_outside_its_window_counts_only_where_no_wire_covers_its_day(tmp_path) -> None:
    store = _store(
        tmp_path,
        {
            # WSL applies the window loosely (#641 Q5): January's ask returns a Feb 3 row
            # and a Dec 30 row; February's covers Feb 3, nothing covers Dec 30.
            JAN: _wire(
                _action("HB 1000", "2025-02-03", "stray"),
                _action("HB 1000", "2024-12-30", "prefiled"),
            ),
            FEB: _wire(_action("HB 1000", "2025-02-03", "covered")),
        },
    )
    rows = {(r["history_line"], r["in_window"], r["resource_id"]) for r in _actions(store)}
    assert rows == {("covered", True, FEB), ("prefiled", False, JAN)}


def test_an_undated_action_cannot_be_keyed_and_stages_nothing(tmp_path) -> None:
    store = _store(
        tmp_path, {JAN: _wire({**_action("HB 1000", "2025-01-13", "x"), "ActionDate": SENTINEL})}
    )
    assert _actions(store) == []


def test_bienniums_never_share_a_day_s_wire(tmp_path) -> None:
    store = _store(
        tmp_path,
        {
            JAN: _wire(_action("HB 1000", "2025-01-13", "this biennium")),
            "legislation-status:2023-24:2025-01-01:2025-01-31": _wire(
                _action("HB 1000", "2025-01-13", "reintroduced elsewhere")
            ),
        },
    )
    assert sorted((r["biennium"], r["history_line"]) for r in _actions(store)) == [
        ("2023-24", "reintroduced elsewhere"),
        ("2025-26", "this biennium"),
    ]


# --- stg_wsl_bill_sponsors ---------------------------------------------------------------


def _sponsor(sponsor_id: int, kind: str, order: int, name: str = "Scott, S.") -> dict[str, Any]:
    return {
        "Id": sponsor_id,
        "Name": name,
        "LongName": f"Representative {name}",
        "Agency": "House",
        "Acronym": "SCOT",
        "Type": kind,
        "Order": order,
        "Phone": "(360) 786-7920",
        "Email": "someone@leg.wa.gov",
        "FirstName": "Shaun",
        "LastName": "Scott",
    }


def _sponsors(store: RawStore) -> list[dict[str, Any]]:
    return legislation.bill_sponsor_rows(store, parse=_parse)


def test_two_prefixes_are_two_observations_of_one_version(tmp_path) -> None:
    store = RawStore(tmp_path, "usa_wa_legislature")
    _run(
        store,
        "2026-12-17T08:05:17",
        {"bill-sponsors:2027-28:HB 1000": _wire(_sponsor(1, "Primary", 0))},
    )
    _run(
        store,
        "2026-12-18T08:05:17",
        {
            "bill-sponsors-settled:2027-28:HB 1000": _wire(
                _sponsor(1, "Primary", 0), _sponsor(2, "Secondary", 1, "Doe, J.")
            )
        },
    )
    rows = [
        (r["observation"], r["observed_at"], r["sponsor_wsl_id"], r["sponsor_type"], r["rank"])
        for r in _sponsors(store)
    ]
    assert rows == [
        ("first_seen", "2026-12-17T08:05:17.000000Z", "1", "primary", 1),
        ("settled", "2026-12-18T08:05:17.000000Z", "1", "primary", 1),
        ("settled", "2026-12-18T08:05:17.000000Z", "2", "secondary", 2),
    ]


def test_a_sponsor_row_carries_the_version_and_its_wire(tmp_path) -> None:
    rid = "bill-sponsors-settled:2025-26:ESHB 1000"
    [row] = _sponsors(_store(tmp_path, {rid: _wire(_sponsor(1, "Primary", 1))}))
    assert row["biennium"] == "2025-26"
    assert row["bill_id"] == "ESHB 1000"
    assert row["name"] == "Scott, S."
    assert row["agency"] == "House"
    assert row["resource_id"] == rid
    assert set(row) == set(legislation.BILL_SPONSOR_SCHEMA)


def test_order_is_read_as_a_rank_whether_it_starts_at_zero_or_one(tmp_path) -> None:
    zero = _wire(
        _sponsor(3, "Secondary", 2), _sponsor(1, "Primary", 0), _sponsor(2, "Secondary", 1)
    )
    one = _wire(_sponsor(1, "Primary", 1), _sponsor(2, "Secondary", 2), _sponsor(3, "Secondary", 3))
    store = _store(
        tmp_path,
        {"bill-sponsors-settled:2009-10:HB 1": zero, "bill-sponsors-settled:1991-92:HB 1": one},
    )
    ranks = {(r["biennium"], r["sponsor_wsl_id"], r["rank"]) for r in _sponsors(store)}
    assert ranks == {
        ("1991-92", "1", 1),
        ("1991-92", "2", 2),
        ("1991-92", "3", 3),
        ("2009-10", "1", 1),
        ("2009-10", "2", 2),
        ("2009-10", "3", 3),
    }


def test_an_engrossed_version_s_doubled_rows_stage_once(tmp_path) -> None:
    doubled = _wire(
        _sponsor(1, "Primary", 0),
        _sponsor(2, "Secondary", 1),
        _sponsor(1, "Primary", 0),
        _sponsor(2, "Secondary", 1),
    )
    rows = _sponsors(_store(tmp_path, {"bill-sponsors-settled:2025-26:EHB 1000": doubled}))
    assert [(r["sponsor_wsl_id"], r["rank"]) for r in rows] == [("1", 1), ("2", 2)]


def test_an_empty_list_stages_nothing(tmp_path) -> None:
    assert _sponsors(_store(tmp_path, {"bill-sponsors-settled:2025-26:SGA 9001": _wire()})) == []


# --- stg_wsl_legislation_types -----------------------------------------------------------


def test_types_stage_with_their_namespace_and_an_unknown_one_with_none(tmp_path) -> None:
    store = _store(
        tmp_path,
        {
            "legislation-types:2027-28": _wire(
                {"ShortLegislationType": "B", "LongLegislationType": "Bill"},
                {"ShortLegislationType": "ZZ", "LongLegislationType": "Novel"},
            )
        },
    )
    rows = legislation.legislation_type_rows(store, parse=_parse)
    assert [(r["legislation_type"], r["long_legislation_type"], r["namespace"]) for r in rows] == [
        ("B", "Bill", "bill"),
        ("ZZ", "Novel", None),
    ]
    assert rows[0]["resource_id"] == "legislation-types:2027-28"
