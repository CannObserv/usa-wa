"""The published chapters tonight's build leaves out, and why (#761 PR D).

Pure over the catalog's last ``statute_chapters`` / ``code_chapters`` and the staged snapshot.
Absence is how a dataset retracts, and the publisher's shrink gate passes anything under 10%, so
a chapter may leave only for a reason the source gives (spec § How the gates apply; CR 57):

- ``lost``: no page of it that read is held; or its code stages no snapshot at all; or an older
  one than was published, of a store that never saw the published publication (restored from an
  earlier backup), whose listings don't name it. Only a raw store that lost its wires does that,
  so the build fails and nothing publishes.
- ``leftover``: its title's digest stopped naming it. A chapter that left the code does this, and
  so would a digest that looks whole and isn't: warned.
- ``title-unlisted``: its whole title left the root listing: warned, as titles seldom go.
- ``unlisted``: its title's listing stopped naming it: how a chapter properly leaves, so only
  counted. ``ocr_titles_unlisted_chapters`` warns if the title's digest still lists it.
- ``unconfirmed``: the same, with no title digest to say whether it is still law (a listing
  served empty names none), or in a snapshot older than the published one, whose listings may
  predate it, though the store knows the newer: warned.
- ``absent``: answered 404 in two runs, with no older page that may stand in.
  ``ocr_digests_absent`` warns; the row is context.
- ``unread``: the catalog lists a version whose file is gone, so nothing could be compared: one
  row, no chapter, warned.
- ``older``: the staged snapshot's currency date is before the published one's: one row, no
  chapter, warned, since sections the newer one added may go with no chapter missing.

A departure warns for one night: the version published after it no longer has the chapter.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from usa_wa_adapter_legislature.ocrfiles.snapshot import (
    VERDICT_ABSENT,
    VERDICT_CURRENT,
    VERDICT_LEFTOVER,
)
from usa_wa_pipeline.conformed.ocrfiles import BUILT
from usa_wa_pipeline.published_read import PublishedRows

GONE_SCHEMA = {
    "dataset": "VARCHAR",
    "chapter_key": "VARCHAR",
    "title_key": "VARCHAR",
    "reason": "VARCHAR",
    "published_version": "VARCHAR",
}

LOST = "lost"
TITLE_UNLISTED = "title-unlisted"
UNLISTED = "unlisted"
UNCONFIRMED = "unconfirmed"
UNREAD = "unread"
OLDER = "older"

Row = dict[str, Any]


def gone_rows(
    dataset: str,
    published: PublishedRows | None,
    titles: Sequence[Mapping[str, Any]],
    chapters: Sequence[Mapping[str, Any]],
    publications: Sequence[Mapping[str, Any]],
) -> list[Row]:
    """One row per chapter of ``published`` that the staged ``titles`` and ``chapters`` of the
    same code don't build, and one for a version older or unread; none before ``dataset`` was
    ever published. ``publications`` are the code's staged ones: every one the store saw."""
    if published is None:
        return []

    def row(chapter_key: str | None, title_key: str | None, reason: str) -> Row:
        return {
            "dataset": dataset,
            "chapter_key": chapter_key,
            "title_key": title_key,
            "reason": reason,
            "published_version": published.version,
        }

    if published.rows is None:
        return [row(None, None, UNREAD)]
    staged = {c["chapter_key"]: c for c in chapters}
    listed = {t["title_key"]: t["digest_status"] for t in titles}
    held = max((str(t["currency_date"]) for t in titles), default=None)
    stood = max((was["currency_date"] for was in published.rows), default="")
    older = held is not None and held < stood
    unseen = stood not in {str(p["currency_date"]) for p in publications}
    rows = [row(None, None, OLDER)] if older else []
    for was in published.rows:
        reason = _reason(staged.get(was["chapter_key"]), was["title_key"], listed)
        if older and reason in (UNLISTED, UNCONFIRMED, TITLE_UNLISTED):
            reason = LOST if unseen else UNCONFIRMED
        if reason is not None:
            rows.append(row(was["chapter_key"], was["title_key"], reason))
    return rows


def _reason(
    chapter: Mapping[str, Any] | None, title_key: str, listed: Mapping[str, str | None]
) -> str | None:
    """Why a published chapter isn't built; ``None`` when it is. ``listed`` is each staged
    title's ``digest_status``."""
    if chapter is None:
        if not listed:  # no snapshot staged
            return LOST
        if title_key not in listed:
            return TITLE_UNLISTED
        return UNLISTED if listed[title_key] == VERDICT_CURRENT else UNCONFIRMED
    if chapter["status"] in BUILT:
        return None
    if chapter["status"] == VERDICT_LEFTOVER:
        return VERDICT_LEFTOVER
    return VERDICT_ABSENT if chapter["has_wire"] else LOST
