"""Staged cells as the dbt frame hands them (#650, #675): one reading, shared.

A model reads its staging through ``.df().to_dict("records")``, so a null VARCHAR arrives as
NaN and a DATE as a pandas ``Timestamp`` (``NaT`` for a null). The officer builders read
those the same way, here, so two of them can never disagree about what is absent.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any


def text(value: Any) -> str | None:
    """A staged cell as text; pandas' NaN and None both read as absent."""
    if value is None or (isinstance(value, float) and value != value):
        return None
    return str(value)


def day(value: Any) -> date | None:
    """A staged DATE as a ``date``: a dbt frame hands a Timestamp, NaT for a null."""
    if value is None or text(value) is None or str(value) == "NaT":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])
