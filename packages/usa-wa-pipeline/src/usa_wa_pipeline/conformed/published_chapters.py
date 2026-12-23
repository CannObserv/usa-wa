"""The published chapters tonight's build leaves out, and why (#761 PR D).

Pure over the catalog's last ``statute_chapters`` / ``code_chapters`` and the staged snapshot.
Absence is how a dataset retracts, and the publisher's shrink gate passes anything under 10%, so
a chapter may leave only for a reason the source gives (spec § How the gates apply; CR 57):

- ``lost``: no page of it that read is held, or its code stages no snapshot at all. Only a raw
  store that lost its wires does that, so the build fails and nothing publishes.
- ``leftover``: its title's digest stopped naming it. A chapter that left the code does this, and
  so would a digest that looks whole and isn't: warned.
- ``title-unlisted``: its whole title left the root listing: warned, as titles seldom go.
- ``unlisted``: its title's listing stopped naming it: how a chapter properly leaves, so only
  counted. ``ocr_titles_unlisted_chapters`` warns if the title's digest still lists it.
- ``absent``: answered 404 in two runs, with no older page that may stand in.
  ``ocr_digests_absent`` warns; the row is context.
- ``unread``: the catalog lists a version whose file is gone, so nothing could be compared.

A departure warns for one night: the version published after it no longer has the chapter.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from usa_wa_adapter_legislature.ocrfiles.snapshot import VERDICT_ABSENT, VERDICT_LEFTOVER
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
UNREAD = "unread"

Row = dict[str, Any]


def gone_rows(
    dataset: str,
    published: PublishedRows | None,
    titles: Sequence[Mapping[str, Any]],
    chapters: Sequence[Mapping[str, Any]],
) -> list[Row]:
    """One row per chapter of ``published`` that the staged ``titles`` and ``chapters`` of the
    same code don't build; none before ``dataset`` was ever published."""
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
    listed = {t["title_key"] for t in titles}
    rows = []
    for was in published.rows:
        reason = _reason(staged.get(was["chapter_key"]), was["title_key"], listed)
        if reason is not None:
            rows.append(row(was["chapter_key"], was["title_key"], reason))
    return rows


def _reason(chapter: Mapping[str, Any] | None, title_key: str, listed: set[str]) -> str | None:
    """Why a published chapter isn't built; ``None`` when it is."""
    if chapter is None:
        if not listed:  # no snapshot staged
            return LOST
        return UNLISTED if title_key in listed else TITLE_UNLISTED
    if chapter["status"] in BUILT:
        return None
    if chapter["status"] == VERDICT_LEFTOVER:
        return VERDICT_LEFTOVER
    return VERDICT_ABSENT if chapter["has_wire"] else LOST
