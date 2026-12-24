"""The published chapters tonight's build leaves out, and why (#761 PR D).

Pure over the catalog's last ``statute_chapters`` / ``code_chapters`` and the staged snapshot.
Absence is how a dataset retracts, and the publisher's shrink gate passes anything under 10%, so
a chapter may leave only for a reason the source gives (spec § How the gates apply; CR 57).

**Fails the build**, so nothing publishes:

- ``lost``: no page of it that read is held any more, and nothing current says it left the code:
  its title's digest lists it, or can't say; or the snapshot is older than the published one, or
  its code stages none. Only a raw store that lost its wires does that.

**Warns**, for one night: the version published after it no longer has the chapter.

- ``leftover``: its title's digest stopped naming it, or heads it as formerly codified. A chapter
  that left the code does this, and so would a digest that looks whole and isn't.
- ``title-unlisted``: its whole title left the root listing: titles seldom go.
- ``unconfirmed``: its title's listing stopped naming it, and the title's digest can't say whether
  it is still law (missing, cut short, a row unread, none of the title's chapters listed and not
  all of them accounted for), or the snapshot is older than the published
  one.
- ``emptied``: built, but it had sections and its page now has no row of any kind.
- ``older``: the staged snapshot's currency date is before the published one's. One row, no
  chapter: sections the newer one added go too, with no chapter missing.
- ``unread``: the catalog lists a version whose file is gone, so nothing could be compared. One
  row, no chapter.

**Counted**: ``unlisted``, how a chapter properly leaves: its title's listing and its digest both
stopped naming it.

**Warned elsewhere**, the row is context: ``absent`` (``ocr_digests_absent``) and
``never-parsed`` (``ocr_chapters_never_parsed``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from usa_wa_adapter_legislature.ocrfiles.snapshot import VERDICT_LEFTOVER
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
EMPTIED = "emptied"
OLDER = "older"
UNREAD = "unread"

Row = dict[str, Any]


def gone_rows(
    dataset: str,
    published: PublishedRows | None,
    titles: Sequence[Mapping[str, Any]],
    chapters: Sequence[Mapping[str, Any]],
    fetched: Sequence[Mapping[str, Any]],
) -> list[Row]:
    """One row per chapter of ``published`` that the staged ``titles`` and ``chapters`` of the
    same code don't build whole, and one for a version older or unread; none before ``dataset``
    was ever published. ``fetched`` is ``stg_raw_fetches``: the pages the store still holds."""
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
    staged = _Staged.of(published.rows, titles, chapters, fetched)
    rows = [row(None, None, OLDER)] if staged.older else []
    for was in published.rows:
        reason = staged.reason(was)
        if reason is not None:
            rows.append(row(was["chapter_key"], was["title_key"], reason))
    return rows


@dataclass(frozen=True)
class _Staged:
    """One code's staged snapshot, asked about published chapters."""

    titles: Mapping[str, Mapping[str, Any]]
    chapters: Mapping[str, Mapping[str, Any]]
    #: (source, resource id) of every resource with a page held, in a run whose manifest is
    #: there to say so (``stg_raw_fetches`` has no URL without it): staging reads no other.
    held: frozenset[tuple[str, str]]
    #: Whether the snapshot's currency date is before the published version's.
    older: bool

    @classmethod
    def of(
        cls,
        published: Sequence[Mapping[str, str]],
        titles: Sequence[Mapping[str, Any]],
        chapters: Sequence[Mapping[str, Any]],
        fetched: Sequence[Mapping[str, Any]],
    ) -> _Staged:
        stands = max((str(t["currency_date"]) for t in titles), default=None)
        stood = max((was["currency_date"] for was in published), default="")
        return cls(
            titles={t["title_key"]: t for t in titles},
            chapters={c["chapter_key"]: c for c in chapters},
            held=frozenset(
                (f["source"], f["resource_id"]) for f in fetched if f["url"] is not None
            ),
            older=stands is not None and stands < stood,
        )

    def reason(self, was: Mapping[str, str]) -> str | None:
        """Why a published chapter isn't built, or is built empty; ``None`` when it is whole."""
        if not self.titles:
            return LOST
        chapter = self.chapters.get(was["chapter_key"])
        if chapter is not None and chapter["status"] in BUILT:
            emptied = int(was["section_count"]) > 0 and chapter["digest_rows"] == 0
            return EMPTIED if emptied else None
        left = self._left(was, chapter)
        if not left and (was["source"], was["resource_id"]) not in self.held:
            return LOST
        if chapter is not None:
            return chapter["status"]
        if was["title_key"] not in self.titles and not self.older:
            return TITLE_UNLISTED
        return UNLISTED if left else UNCONFIRMED

    def _left(self, was: Mapping[str, str], chapter: Mapping[str, Any] | None) -> bool:
        """Whether a snapshot no older than the published one says the chapter left the code: its
        whole title left the root listing, or its title's digest can say, and doesn't list it as
        current. A leftover is that by its own rule."""
        if self.older:
            return False
        title = self.titles.get(was["title_key"])
        if title is None or (chapter is not None and chapter["status"] == VERDICT_LEFTOVER):
            return True
        if chapter is None:
            listed = was["chapter"] in (title["unlisted_chapters"] or "").split()
        else:
            listed = chapter["listed_current"]
        return title["digest_decides"] and not listed
