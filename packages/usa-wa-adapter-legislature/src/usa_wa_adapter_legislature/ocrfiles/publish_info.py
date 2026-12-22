"""The publish-info parser (#761): a code's currency date, and the WAC's WSR issue.

``LawPublishInfo/RcwPublishInfo.xml`` and ``WacPublishInfo.xml`` are under 200 B each (audit,
finding 1)::

    <SearchBase>
      <CurrencyDate>December 9, 2026</CurrencyDate>
      <RequestedCurrencyDate>September 1, 2023</RequestedCurrencyDate>   (RCW only)
      <Issue>26-24</Issue>                                               (WAC only)
    </SearchBase>

The date is prose, so it is read tolerantly: any spacing, any case, the month's full name or
its abbreviation. ``RequestedCurrencyDate``'s meaning is not stated, so it is kept as printed
and nothing is built on it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from xml.etree import ElementTree


class UnreadablePublishInfo(ValueError):
    """A wire that isn't a publish-info document with a readable currency date."""


@dataclass(frozen=True)
class PublishInfo:
    """One publish-info wire, read."""

    currency_date: date
    wsr_issue: str | None
    requested_currency_date: str | None


_SPACE = re.compile(r"\s+")
_PROSE_DATE = re.compile(r"^([A-Za-z]+)\.? (\d{1,2}) ?, ?(\d{4})$")


def _prose_date(text: str) -> date:
    """``December 9, 2026`` → 2026-12-09, tolerant of spacing, case and abbreviation."""
    match = _PROSE_DATE.match(_SPACE.sub(" ", text).strip())
    if match is None:
        raise UnreadablePublishInfo(f"not a date: {text!r}")
    month, day, year = match.groups()
    for fmt in ("%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(f"{month.title()} {day} {year}", fmt).date()
        except ValueError:
            continue
    raise UnreadablePublishInfo(f"not a date: {text!r}")


def _text(root: ElementTree.Element, tag: str) -> str | None:
    found = root.find(tag)
    if found is None or found.text is None:
        return None
    return _SPACE.sub(" ", found.text).strip() or None


def parse_publish_info(wire: bytes) -> PublishInfo:
    """Read one publish-info wire; :class:`UnreadablePublishInfo` if it isn't one."""
    try:
        # expat (2.4+) caps entity expansion and ElementTree resolves no external entities;
        # the file is ~190 B.
        root = ElementTree.fromstring(wire.lstrip(b"\xef\xbb\xbf"))  # noqa: S314
    except ElementTree.ParseError as exc:
        raise UnreadablePublishInfo(f"not XML: {exc}") from exc
    currency = _text(root, "CurrencyDate")
    if currency is None:
        raise UnreadablePublishInfo("no CurrencyDate")
    return PublishInfo(
        currency_date=_prose_date(currency),
        wsr_issue=_text(root, "Issue"),
        requested_currency_date=_text(root, "RequestedCurrencyDate"),
    )
