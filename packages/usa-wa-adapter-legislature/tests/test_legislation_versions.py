"""Which versions the legislation harvest asks about (#28), read off parsed wire rows.

Rows are shaped as zeep serializes them: ``ShortLegislationType`` nests its code, and dates
are ``datetime``s, the .NET minimum (year 1) standing for none (#641 Q1)."""

from datetime import date, datetime

import pytest

from usa_wa_adapter_legislature.legislation.versions import (
    asks_sponsors,
    bill_numbers,
    names_before_engrossing,
    real_date,
    sponsor_list_versions,
    sponsor_versions,
)

SENTINEL = datetime(1, 1, 1)


def row(bill_id, number, *, biennium="2025-26", type_="B", sub=0, eng=0, introduced=None):
    return {
        "Biennium": biennium,
        "BillId": bill_id,
        "BillNumber": number,
        "SubstituteVersion": sub,
        "EngrossedVersion": eng,
        "ShortLegislationType": {"ShortLegislationType": type_, "LongLegislationType": "x"},
        "IntroducedDate": introduced,
    }


def test_the_net_minimum_date_reads_as_none() -> None:
    assert real_date(SENTINEL) is None
    assert real_date(None) is None
    assert real_date(datetime(2025, 1, 13)) == date(2025, 1, 13)


def test_sponsorless_types_are_never_asked() -> None:
    """Appointments have no sponsors and the ``IL26-…`` initiative ids fault (#641 Q4): the
    type is the wire's code, never the id."""
    assert asks_sponsors(row("SSB 5001", 5001, sub=1))
    assert not asks_sponsors(row("SGA 9061", 9061, type_="GA"))
    assert not asks_sponsors(row("HI IL26-638", 26638, type_="I"))
    for code in ("CR", "JM", "JR", "R"):
        assert asks_sponsors(row("x", 1, type_=code))


def test_sponsor_versions_keep_the_biennium_asked_and_a_real_introduced_date() -> None:
    """A bulk wire spans bienniums, and repeats a version: a copy with a real date wins over a
    sentinel copy, in either order."""
    rows = [
        row("HB 1001", 1001, introduced=SENTINEL),
        row("HB 1001", 1001, introduced=datetime(2025, 1, 13)),
        row("SHB 1002", 1002, sub=1, introduced=datetime(2025, 2, 1)),
        row("SHB 1002", 1002, sub=1, introduced=SENTINEL),
        row("HB 1003", 1003),
        row("EHB 1003", 1003, eng=1, introduced=datetime(2025, 1, 13)),
        row("HB 1001", 1001, biennium="2023-24", introduced=datetime(2023, 1, 9)),
        row("HB 1004", 1004),
    ]
    assert sponsor_versions(rows, "2025-26") == {
        "HB 1001": date(2025, 1, 13),
        "SHB 1002": date(2025, 2, 1),
        "HB 1003": None,
        "HB 1004": None,
    }


def test_an_engrossed_version_takes_its_un_engrossed_sibling_s_list() -> None:
    """#641 Q4: a version with its number, type and ``SubstituteVersion`` and
    ``EngrossedVersion = 0``. A substitute's list is its own (a committee's)."""
    rows = [
        row("SB 5001", 5001),
        row("SSB 5001", 5001, sub=1),
        row("ESSB 5001", 5001, sub=1, eng=1),
        row("2ESSB 5001", 5001, sub=1, eng=2),
    ]
    assert sponsor_list_versions(rows, "2025-26") == {
        "SB 5001": "SB 5001",
        "SSB 5001": "SSB 5001",
        "ESSB 5001": "SSB 5001",
        "2ESSB 5001": "SSB 5001",
    }


def test_with_no_un_engrossed_sibling_the_first_engrossed_version_is_asked() -> None:
    """WSL lists no ``SSB 5167`` in 2025-26, only ``ESSB 5167`` (and 2023-24 has hundreds
    like it): the audit's rule asks the engrossed version itself, and its doubled rows
    dedupe in staging. Its later engrossings take its list."""
    rows = [
        row("SB 5167", 5167),
        row("ESSB 5167", 5167, sub=1, eng=1, introduced=datetime(2025, 3, 1)),
        row("2ESSB 5167", 5167, sub=1, eng=2),
    ]
    assert sponsor_list_versions(rows, "2025-26")["2ESSB 5167"] == "ESSB 5167"
    assert sponsor_versions(rows, "2025-26") == {"SB 5167": None, "ESSB 5167": date(2025, 3, 1)}


def test_bill_numbers_are_the_bienniums_own() -> None:
    rows = [row("HB 1001", 1001), row("HB 1001", 1001, biennium="2023-24"), row("SB 5001", 5001)]
    assert bill_numbers(rows, "2025-26") == {1001, 5001}


@pytest.mark.parametrize(
    ("bill_id", "engrossed", "before"),
    [
        ("ESB 5175", 1, ["SB 5175"]),
        ("E2SHB 1332", 1, ["2SHB 1332"]),
        ("2E2SSB 5536", 2, ["2SSB 5536", "E2SSB 5536"]),
        ("3ESB 5517", 3, ["SB 5517", "ESB 5517", "2ESB 5517"]),
    ],
)
def test_an_engrossed_version_had_a_name_per_earlier_engrossing(bill_id, engrossed, before):
    """#828: real names, 2017-18 to 2023-24, earliest first."""
    assert names_before_engrossing(bill_id, engrossed) == before


def test_a_version_not_engrossed_or_named_otherwise_had_no_other_name():
    """An id that doesn't open with its own engrossing isn't guessed at: its items warn."""
    assert names_before_engrossing("SB 5175", 0) == []
    assert names_before_engrossing("SB 5175", None) == []
    assert names_before_engrossing("ESB 5175", 2) == []
