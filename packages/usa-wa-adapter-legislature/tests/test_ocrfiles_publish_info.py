"""The publish-info parser (#761): currency date and, for the WAC, the WSR issue."""

from __future__ import annotations

from datetime import date

import pytest
from ocrfiles_fakes import ocr_wire

from usa_wa_adapter_legislature.ocrfiles.publish_info import (
    PublishInfo,
    UnreadablePublishInfo,
    parse_publish_info,
)


def test_rcw_publish_info():
    info = parse_publish_info(ocr_wire("rcw_publish_info"))
    assert info == PublishInfo(
        currency_date=date(2026, 12, 9),
        wsr_issue=None,
        requested_currency_date="September 1, 2023",
    )


def test_wac_publish_info_carries_its_wsr_issue():
    info = parse_publish_info(ocr_wire("wac_publish_info"))
    assert info.currency_date == date(2026, 11, 18)
    assert info.wsr_issue == "26-24"
    assert info.requested_currency_date is None


@pytest.mark.parametrize(
    "prose", ["December 9, 2026", "December  9,2026", " december 09, 2026 ", "Dec 9, 2026"]
)
def test_the_prose_date_is_read_tolerantly(prose):
    wire = f"<SearchBase><CurrencyDate>{prose}</CurrencyDate></SearchBase>".encode()
    assert parse_publish_info(wire).currency_date == date(2026, 12, 9)


@pytest.mark.parametrize(
    "wire",
    [
        b"",
        b"<html>not found</html>",
        b"<SearchBase><Issue>26-24</Issue></SearchBase>",
        b"<SearchBase><CurrencyDate>soon</CurrencyDate></SearchBase>",
        b"<SearchBase><CurrencyDate>",
    ],
)
def test_an_unreadable_wire_is_refused(wire):
    with pytest.raises(UnreadablePublishInfo):
        parse_publish_info(wire)
