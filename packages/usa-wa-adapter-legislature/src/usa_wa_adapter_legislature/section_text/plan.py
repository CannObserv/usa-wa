"""Which chapters to list, and which of their sections to ask for (#762). Pure over the stores.

**Three listings lead to a section's page.** A title's names its chapters, each with its
directory's date; the nightly refresh (:mod:`~usa_wa_adapter_legislature.ocrfiles.raw_harvest`)
holds those. A chapter's names its section files, each with its own date: that one is this
harvest's to ask for (:func:`why_list`). Which pages to ask for is then
:func:`~usa_wa_adapter_legislature.bill_text.plan.plan`'s, as for a bill: new, or listed with
another date than the copy held.

**A chapter is listed** when it never was (:data:`LIST_NEW`), when its directory's date moved
(:data:`LIST_MOVED`), and once in every publication whatever its date (:data:`LIST_SWEEP`), until
the dates are proven to move with every change
(:data:`~usa_wa_adapter_legislature.ocrfiles.snapshot.PROVEN_DIRECTORY_DATES`).

**Every date is kept as Pacific wall-clock**, read at the offset the server printed it with
(:func:`~usa_wa_adapter_legislature.ocrfiles.listing.listed_at`). Compared as printed, all 52,000
sections would look changed when the clocks change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from usa_wa_adapter_legislature.ocrfiles.listing import (
    ListingEntry,
    chapter_contents,
    listed_at,
    root_titles,
    title_contents,
)
from usa_wa_adapter_legislature.ocrfiles.resources import (
    chapter_listing_id,
    root_id,
    section_id,
    title_listing_id,
)
from usa_wa_adapter_legislature.ocrfiles.snapshot import (
    PROVEN_DIRECTORY_DATES,
    CodeState,
)
from usa_wa_common.legislative_calendar import SITE_TZ

#: Why a chapter's directory is listed.
LIST_NEW = "new"
LIST_MOVED = "moved"
LIST_SWEEP = "sweep"


def site_time(modified: str, fetched_at: str) -> datetime:
    """A printed listing time as Pacific wall-clock, with no offset: the form
    :class:`~usa_wa_adapter_legislature.bill_text.plan.ListedFile` dates a file in."""
    return listed_at(modified, fetched_at).astimezone(SITE_TZ).replace(tzinfo=None)


@dataclass(frozen=True)
class ListedChapter:
    """One chapter's directory, as its title's listing names it."""

    code: str
    chapter: str
    url: str
    #: The directory's date: Pacific wall-clock.
    modified: datetime
    #: When the title's listing was fetched.
    list_fetched_at: str

    @property
    def resource_id(self) -> str:
        """Its listing's id in the raw store."""
        return chapter_listing_id(self.code, self.chapter)


@dataclass(frozen=True)
class ListedSection:
    """One section's file, as its chapter's listing names it."""

    code: str
    chapter: str
    cite: str
    url: str
    #: Pacific wall-clock, to the minute.
    modified: datetime
    name: str = field(compare=False)
    size: int | None = field(compare=False)
    #: When the chapter's listing was fetched.
    list_fetched_at: str = field(compare=False)

    @classmethod
    def from_entry(
        cls, code: str, chapter: str, cite: str, entry: ListingEntry, fetched_at: str
    ) -> ListedSection:
        """Read a chapter listing's line, printed at ``fetched_at``."""
        return cls(
            code=code,
            chapter=chapter,
            cite=cite,
            url=entry.href,
            modified=site_time(entry.modified, fetched_at),
            name=entry.name,
            size=entry.size,
            list_fetched_at=fetched_at,
        )

    @property
    def resource_id(self) -> str:
        """Its page's id in the text store."""
        return section_id(self.code, self.cite)


@dataclass(frozen=True)
class ChapterFiles:
    """A chapter's newest listing that read: its sections, and the names that didn't read."""

    sections: tuple[ListedSection, ...] = ()
    unread: tuple[str, ...] = ()


def listed_chapters(state: CodeState) -> tuple[list[ListedChapter], list[str]] | None:
    """Every chapter in the code, from the newest listings that read, and the titles with none;
    ``None`` with no root listing held. A directory left behind by a chapter that left the code is
    none of them (:meth:`CodeState.known_leftovers`)."""
    cite, label = state.code.cite, state.code.label
    root = state.newest_readable_listing(root_id(cite))
    if root is None:
        return None
    chapters, unlisted = [], []
    for title, _entry in root_titles(root, label):
        read = state.newest_listing(title_listing_id(cite, title))
        if read is None:
            unlisted.append(title)
            continue
        listing, entries = read
        leftovers = state.known_leftovers(title)
        chapters += [
            ListedChapter(
                code=cite,
                chapter=chapter,
                url=entry.href,
                modified=site_time(entry.modified, listing.fetched_at),
                list_fetched_at=listing.fetched_at,
            )
            for chapter, entry in title_contents(entries, label, title).chapters
            if chapter not in leftovers
        ]
    return chapters, unlisted


def why_list(state: CodeState, chapter: ListedChapter) -> str | None:
    """Why ``chapter``'s directory should be listed now, or ``None``. One found gone
    (:func:`is_gone`) is asked for every run while its title still names it: what it holds is
    overwritten at the next publication, so a server's bad night must not be believed."""
    held = state.history(chapter.resource_id).newest_ok
    if held is None:
        return LIST_NEW
    if held.listed_modified != chapter.modified.isoformat():
        return LIST_MOVED
    anchor = state.anchor()
    if (
        chapter.code not in PROVEN_DIRECTORY_DATES
        and anchor is not None
        and held.fetched_at < anchor.at <= chapter.list_fetched_at
    ):
        return LIST_SWEEP
    return None


def is_gone(state: CodeState, chapter: ListedChapter) -> bool:
    """Whether ``chapter``'s directory was gone or empty when last asked for, its title listed
    no later."""
    return state.history(chapter.resource_id).absences_since(chapter.list_fetched_at) > 0


def chapter_files(state: CodeState, chapter: ListedChapter) -> ChapterFiles:
    """What ``chapter``'s newest listing names; nothing with none held."""
    read = state.newest_listing(chapter.resource_id)
    if read is None:
        return ChapterFiles()
    listing, entries = read
    contents = chapter_contents(entries, state.code.label, chapter.chapter)
    return ChapterFiles(
        sections=tuple(
            ListedSection.from_entry(chapter.code, chapter.chapter, cite, e, listing.fetched_at)
            for cite, e in contents.sections
        ),
        unread=contents.unread,
    )
