"""The conformed legislation tier (#28): the five D1 datasets from staging + the registry."""

from datetime import date
from typing import Any

import duckdb

from usa_wa_pipeline.conformed import legislation
from usa_wa_pipeline.staging.legislation import (
    ACTION_SCHEMA,
    BILL_SPONSOR_SCHEMA,
    COMPANION_SCHEMA,
    LEGISLATION_SCHEMA,
)

B = "2025-26"
WSL = "usa_wa_legislature"


def test_a_version_s_natural_key_is_its_biennium_and_its_opaque_id() -> None:
    assert (
        legislation.bill_version_natural_key("2025-26", "ESHB 1000")
        == "usa_wa_legislature:2025-26:ESHB 1000"
    )


def test_records_read_a_relation_as_native_values() -> None:
    """No NaN, no NaT: a null is None, a DATE a ``date``, a BOOLEAN a ``bool``."""
    con = duckdb.connect()
    relation = con.sql("select null::varchar a, date '2025-01-13' b, null::boolean c, true d")
    assert legislation.records(relation) == [
        {"a": None, "b": date(2025, 1, 13), "c": None, "d": True}
    ]


# --- fixtures in their staged shape -------------------------------------------------------


def staged_version(bill_id: str = "HB 1000", number: int = 1000, **over: Any) -> dict[str, Any]:
    row = dict.fromkeys(LEGISLATION_SCHEMA)
    row.update(
        biennium=B,
        bill_id=bill_id,
        bill_number=number,
        substitute_version=0,
        engrossed_version=0,
        legislation_type="B",
        namespace="bill",
        bill_key=f"bill:{B}:{number}",
        original_agency="House",
        active=True,
        request="H-0113.1",
        short_description="Tax credit",
        long_description="Providing tax relief.",
        legal_title="AN ACT Relating to tax relief;",
        introduced_date=date(2025, 1, 13),
        status_code="H Finance",
        status_history_line="Referred to Finance.",
        status_date=date(2025, 1, 13),
        prime_sponsor_wsl_id="20756",
        listed_only=False,
        copies=1,
        conflicting=False,
        source=WSL,
        resource_id="legislation-since:2025-01-01",
    )
    row.update(over)
    return row


def staged_action(
    bill_id: str = "HB 1000", day: date = date(2025, 1, 14), ordinal: int = 1, **over: Any
) -> dict[str, Any]:
    row = dict.fromkeys(ACTION_SCHEMA)
    row.update(
        biennium=B,
        bill_id=bill_id,
        action_date=day,
        ordinal=ordinal,
        history_line="Public hearing.",
        status_code="H Finance",
        amended_by_opposite_body=False,
        partial_veto=False,
        veto=False,
        amendments_exist=False,
        in_window=True,
        source=WSL,
        resource_id="legislation-status:2025-26:2025-01-01:2025-01-31",
    )
    row.update(over)
    return row


def staged_sponsor(sponsor_id: str, kind: str = "primary", rank: int = 1, **over: Any):
    row = dict.fromkeys(BILL_SPONSOR_SCHEMA)
    row.update(
        biennium=B,
        bill_id="HB 1000",
        observation="settled",
        observed_at="2026-12-17T11:00:00.000000Z",
        sponsor_wsl_id=sponsor_id,
        sponsor_type=kind,
        rank=rank,
        name="Scott, S.",
        source=WSL,
        resource_id="bill-sponsors-settled:2025-26:HB 1000",
    )
    row.update(over)
    return row


def versions_index(*bill_ids: str) -> dict[str, str]:
    return {f"{WSL}:{B}:{b}": f"01V{i}" for i, b in enumerate(bill_ids)}


PERSONS = {f"{WSL}:20756": "01PERSON"}
ORGS = {f"{WSL}:31649": "01COMMITTEE"}


def _versions(staged, actions=(), *, index=None, persons=PERSONS):
    ids = [v["bill_id"] for v in staged]
    return legislation.bill_version_rows(
        staged,
        list(actions),
        bill_versions=versions_index(*ids) if index is None else index,
        persons=persons,
    )


# --- bill_versions ------------------------------------------------------------------------


def test_a_registered_version_publishes_with_its_entity_and_prime_sponsor() -> None:
    rows, counters = _versions([staged_version()])
    [row] = rows
    assert row["entity_id"] == "01V0"
    assert row["bill_key"] == "bill:2025-26:1000"
    assert row["prime_sponsor_wsl_id"] == "20756"
    assert row["prime_sponsor_entity_id"] == "01PERSON"
    assert row["sponsor_list_bill_id"] == "HB 1000"
    assert row["source"] == WSL
    assert set(row) == set(legislation.BILL_VERSION_SCHEMA)
    assert counters["published"] == 1


def test_an_unregistered_version_is_counted_never_published_keyless() -> None:
    rows, counters = _versions([staged_version()], index={})
    assert rows == []
    assert counters["unregistered"] == 1


def test_a_refused_type_is_counted_and_not_published() -> None:
    refused = staged_version(namespace=None, bill_key=None, refusal="type_unknown")
    rows, counters = _versions([refused])
    assert rows == []
    assert counters["refused"] == 1


def test_an_unresolved_prime_sponsor_keeps_its_wsl_id_and_no_entity() -> None:
    """The People (5592) sponsor every initiative, and no crosswalk holds them."""
    rows, counters = _versions([staged_version(prime_sponsor_wsl_id="5592")])
    assert rows[0]["prime_sponsor_wsl_id"] == "5592"
    assert rows[0]["prime_sponsor_entity_id"] is None
    assert counters["prime_sponsor_unresolved"] == 1


def test_the_current_status_is_the_newest_action_over_the_version_s_own() -> None:
    staged = staged_version(status_code="H Finance", status_date=date(2025, 1, 13))
    actions = [
        staged_action(day=date(2025, 2, 1), ordinal=1, status_code="H Approps"),
        staged_action(day=date(2025, 2, 1), ordinal=2, status_code="H Rules R"),
        staged_action(day=date(2025, 1, 20), ordinal=1, status_code="H Finance"),
    ]
    [row] = _versions([staged], actions)[0]
    assert (row["current_status"], row["current_status_date"]) == ("H Rules R", date(2025, 2, 1))


def test_with_no_action_the_version_s_own_dated_status_stands_and_a_sentinel_never() -> None:
    [row] = _versions([staged_version()])[0]
    assert (row["current_status"], row["current_status_date"]) == ("H Finance", date(2025, 1, 13))
    [row] = _versions([staged_version(status_date=None)])[0]
    assert (row["current_status"], row["current_status_date"]) == (None, None)


def test_an_engrossed_version_takes_its_un_engrossed_sibling_s_sponsor_list() -> None:
    staged = [
        staged_version("SHB 1000", substitute_version=1),
        staged_version("ESHB 1000", substitute_version=1, engrossed_version=1),
        staged_version("2EHB 2000", 2000, engrossed_version=2),
    ]
    rows, _ = _versions(staged)
    lists = {r["bill_id"]: r["sponsor_list_bill_id"] for r in rows}
    assert lists == {"SHB 1000": "SHB 1000", "ESHB 1000": "SHB 1000", "2EHB 2000": "2EHB 2000"}


def test_a_sponsorless_type_has_no_sponsor_list() -> None:
    appointment = staged_version("SGA 9001", 9001, legislation_type="GA", prime_sponsor_wsl_id=None)
    [row] = _versions([appointment])[0]
    assert row["sponsor_list_bill_id"] is None


# --- bills --------------------------------------------------------------------------------


def _bills(*staged):
    rows, _ = _versions(list(staged))
    return legislation.bill_rows(rows)


def test_a_bill_is_its_versions_folded_onto_the_current_one() -> None:
    [bill] = _bills(
        staged_version("HB 1000", active=False, introduced_date=date(2025, 1, 13)),
        staged_version(
            "SHB 1000",
            substitute_version=1,
            short_description="Substitute",
            introduced_date=date(2025, 2, 1),
        ),
    )
    assert bill["bill_key"] == "bill:2025-26:1000"
    assert bill["current_bill_id"] == "SHB 1000"
    assert bill["short_description"] == "Substitute"
    assert bill["active"] is True
    assert bill["first_introduced_date"] == date(2025, 1, 13)
    assert set(bill) == set(legislation.BILL_SCHEMA)


def test_with_several_active_versions_the_latest_is_current() -> None:
    """Old listings flag every version active (7,302 bills on 12-17)."""
    [bill] = _bills(
        staged_version("HB 1000"),
        staged_version("SHB 1000", substitute_version=1),
        staged_version("ESHB 1000", substitute_version=1, engrossed_version=1),
    )
    assert bill["current_bill_id"] == "ESHB 1000"


def test_with_no_active_version_none_is_current_and_the_latest_describes_the_bill() -> None:
    [bill] = _bills(
        staged_version("HB 1000", active=False),
        staged_version("SHB 1000", active=False, substitute_version=1, short_description="S"),
    )
    assert bill["current_bill_id"] is None
    assert bill["active"] is False
    assert bill["short_description"] == "S"


def test_an_initiative_filed_in_both_chambers_has_no_original_agency() -> None:
    house = staged_version(
        "HI 638",
        638,
        legislation_type="I",
        namespace="initiative",
        bill_key=f"initiative:{B}:638",
        original_agency="House",
    )
    senate = {**house, "bill_id": "SI 638", "original_agency": "Senate"}
    [bill] = _bills(house, senate)
    assert bill["original_agency"] is None
    assert bill["namespace"] == "initiative"


# --- bill_sponsorships --------------------------------------------------------------------


def test_a_sponsor_s_kind_is_the_crosswalk_that_resolves_it() -> None:
    rows, counters = legislation.bill_sponsorship_rows(
        [staged_sponsor("20756"), staged_sponsor("31649", "secondary", 2)],
        persons=PERSONS,
        orgs=ORGS,
    )
    kinds = [(r["sponsor_wsl_id"], r["sponsor_kind"], r["sponsor_entity_id"]) for r in rows]
    assert kinds == [("20756", "person", "01PERSON"), ("31649", "committee", "01COMMITTEE")]
    assert set(rows[0]) == set(legislation.BILL_SPONSORSHIP_SCHEMA)
    assert counters["unresolved"] == 0


def test_a_sponsor_no_crosswalk_resolves_is_published_unresolved_and_counted() -> None:
    rows, counters = legislation.bill_sponsorship_rows(
        [staged_sponsor("99999")], persons=PERSONS, orgs=ORGS
    )
    assert (rows[0]["sponsor_kind"], rows[0]["sponsor_entity_id"]) == (None, None)
    assert counters["unresolved"] == 1


# --- bill_actions, bill_companions --------------------------------------------------------


def test_an_action_carries_its_bill_key_from_the_staged_version() -> None:
    [row] = legislation.bill_action_rows([staged_action()], [staged_version()])
    assert row["bill_key"] == "bill:2025-26:1000"
    assert (row["action_date"], row["ordinal"]) == (date(2025, 1, 14), 1)
    assert set(row) == set(legislation.BILL_ACTION_SCHEMA)


def test_an_action_of_a_version_staging_lacks_keeps_a_null_bill_key() -> None:
    [row] = legislation.bill_action_rows([staged_action("HB 9")], [staged_version()])
    assert row["bill_key"] is None


def test_companions_publish_as_staged() -> None:
    staged = dict.fromkeys(COMPANION_SCHEMA)
    staged.update(
        biennium=B,
        bill_id="HB 1000",
        companion_biennium=B,
        companion_bill_id="SB 5016",
        companion_status="SRules X",
        source=WSL,
        resource_id="legislation-since:2025-01-01",
    )
    [row] = legislation.bill_companion_rows([staged])
    assert row == staged
    assert list(legislation.BILL_COMPANION_SCHEMA) == list(COMPANION_SCHEMA)
