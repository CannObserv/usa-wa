"""House coverage checks (#591): what a ballot backfill may never take from the record.

Two pure reads over ``assignments``-shaped rows. The #140 ballot backfill and #591's
acceptance test run them over the full published set:

- :func:`lost_house_days`: the published ``chamber-house`` tenures whose days a rebuild
  no longer holds for the same holder in the same seat. A tenure counts as lost by days,
  not by ``span_key``. A backfill re-keys a tenure whenever it finds an earlier start
  (#591: 61 deepened, 5 successors re-keyed by the #282 lookback), and every day of
  those tenures is still held.
- :func:`unpositioned_member_bienniums`: House sponsor member-bienniums that no
  ``chamber-house`` tenure of the member overlaps, by date, within that biennium's
  term. Date overlap, not key coverage. A mid-biennium seating keyed to the next
  biennium (Orcutt, seated 2002-01-04, keyed 2003-04) still positions the biennium it
  opened in. A member who left before the term opened (Lovick, 2007-01-05) is
  positioned in nothing.

Both take ``date`` values (``None`` for an open end), as the span build emits them. A
caller reading the published CSV parses the dates first.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from typing import Any

from usa_wa_common.legislative_calendar import term_end, term_start

KIND = "chamber-house"

_DAY = timedelta(days=1)


def _holder_seat(row: Mapping[str, Any]) -> tuple[str, str, str]:
    return (str(row["source"]), str(row["member_id"]), str(row["role_key"]))


def _first_unheld(lo: date, hi: date, held: list[tuple[date, date]]) -> date | None:
    """The first day of ``[lo, hi]`` the ``held`` intervals miss, or ``None``.

    Two intervals that meet (one ends the day the next opens, or the day before)
    hold every day between them: ``valid_to`` is a handoff day.
    """
    reach: date | None = None
    for start, end in sorted(held):
        if end < lo:
            continue
        if start > (lo if reach is None else reach + _DAY):
            break
        reach = end if reach is None else max(reach, end)
        if reach >= hi:
            return None
    return lo if reach is None else reach + _DAY


def lost_house_days(
    published: Iterable[Mapping[str, Any]], rebuilt: Iterable[Mapping[str, Any]]
) -> list[tuple[Mapping[str, Any], date]]:
    """Each published House tenure whose days ``rebuilt`` no longer holds, paired with
    the first such day.

    Held means a ``rebuilt`` House tenure of the same holder (``source``, ``member_id``)
    in the same seat (``role_key``) covers the day. Tenures of other kinds are not
    checked.
    """
    held: dict[tuple[str, str, str], list[tuple[date, date]]] = defaultdict(list)
    for row in rebuilt:
        if row["span_kind"] == KIND:
            held[_holder_seat(row)].append((row["valid_from"], row["valid_to"] or date.max))
    lost = []
    for row in published:
        if row["span_kind"] != KIND:
            continue
        first = _first_unheld(
            row["valid_from"], row["valid_to"] or date.max, held.get(_holder_seat(row), [])
        )
        if first is not None:
            lost.append((row, first))
    return lost


def unpositioned_member_bienniums(
    rows: Iterable[Mapping[str, Any]],
    sponsors: Iterable[Mapping[str, Any]],
    *,
    through: str,
) -> dict[tuple[str, str], str]:
    """``(member_id, biennium)`` → ``"Last (LD n)"`` for each House sponsor row up to
    ``through`` with a district that no House tenure of the member overlaps within
    that biennium's term.

    A tenure overlaps the term when it opens on or before the term's last day and
    ends after its first day. Ending *on* the first day is a handoff, so that day
    does not count.
    """
    tenures: dict[str, list[tuple[date, date | None]]] = defaultdict(list)
    for row in rows:
        if row["span_kind"] == KIND:
            tenures[str(row["member_id"])].append((row["valid_from"], row["valid_to"]))

    def _overlaps(member_id: str, biennium: str) -> bool:
        lo, hi = term_start(biennium), term_end(biennium)
        return any(start <= hi and (end is None or end > lo) for start, end in tenures[member_id])

    return {
        (str(s["member_id"]), s["biennium"]): f"{s['last_name']} (LD {s['district']})"
        for s in sponsors
        if s["agency"] == "House"
        and s["district"] is not None
        and s["biennium"] <= through
        and not _overlaps(str(s["member_id"]), s["biennium"])
    }
