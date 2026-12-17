"""Which versions the legislation harvest asks about (#28), read off parsed wire rows.

Rows are shaped as zeep serializes them: ``ShortLegislationType`` nests its code, and dates
are ``datetime``s, the .NET minimum (year 1) standing for none (#641 Q1)."""

from datetime import date, datetime

from usa_wa_adapter_legislature.legislation.versions import (
    asks_sponsors,
    bill_numbers,
    real_date,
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


def test_engrossed_versions_and_sponsorless_types_are_never_asked() -> None:
    """Owner, 12-14: engrossing never changes the list. Appointments have no sponsors and the
    ``IL26-…`` initiative ids fault (#641 Q4): the type is the wire's code, never the id."""
    assert asks_sponsors(row("SSB 5001", 5001, sub=1))
    assert not asks_sponsors(row("ESSB 5001", 5001, sub=1, eng=1))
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
        row("EHB 1003", 1003, eng=1, introduced=datetime(2025, 1, 13)),
        row("HB 1001", 1001, biennium="2023-24", introduced=datetime(2023, 1, 9)),
        row("HB 1004", 1004),
    ]
    assert sponsor_versions(rows, "2025-26") == {
        "HB 1001": date(2025, 1, 13),
        "SHB 1002": date(2025, 2, 1),
        "HB 1004": None,
    }


def test_bill_numbers_are_the_bienniums_own() -> None:
    rows = [row("HB 1001", 1001), row("HB 1001", 1001, biennium="2023-24"), row("SB 5001", 5001)]
    assert bill_numbers(rows, "2025-26") == {1001, 5001}
