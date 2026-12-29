"""What the raw store says about one code (#761, spec § Snapshots). Pure over the manifests.

Shared by the harvest (what to fetch next, and its tally) and by staging (which complete
snapshot to build): both read :meth:`CodeState.assess`, so the two can't disagree on what is
complete. It imports no transport, so the pipeline may import it (the import-linter ban).

**Attempts, not just ``latest``.** ``latest.json`` holds only each resource's newest *ok*
fetch, but the harvest also needs the 304s (they confirm a held wire unchanged) and the
validators each ok wire came with. So every manifest entry of the code's store is read into a
per-resource history, oldest first:

- ``ok``: a 200; its manifest ``extra`` carries ``etag`` and ``last_modified`` where the
  server sent them;
- ``not-modified``: a 304, recorded ``skipped`` with ``extra.not_modified`` (spec § Validators
  and 304s), which keeps the previous body as the newest ok wire;
- ``err``: a failed fetch;
- ``absent``: a digest its listing named that the server answered 404 for, recorded ``err``
  with ``extra.absent`` (review finding 2). It confirms no held wire; the harvest settles a
  resource for its publication on a second one (:meth:`History.absences_since`), and staging
  leaves that chapter out, unless its title's digest still lists it as current: then its newest
  wire stands in (PR D);
- ``unreadable``: a 200 that read as no digest, or a chapter's cut short (:func:`whole`),
  recorded ``err`` with its bytes and ``extra.unreadable`` (review round 5). It
  confirms no held wire and never settles, but the server answered: it ends a run
  of 404s (round 8). By the spec (§ How the gates apply) parse failures never
  hold the rest: the harvest counts a chapter answered so on two UTC days since
  the anchor answered for completeness (rounds 10 and 11), and staging uses its newest wire
  that parses.

A digest's or listing's entry also carries ``listed_modified``: the directory date its listing
showed when it was fetched, which the directory-date check compares (spec § Harvest and
refresh). Anything else (a TTL skip) is no attempt.

**The anchor.** A snapshot opens at the first ok fetch of a publish-info wire that says another
publication than the one before (its currency date, WSR issue; review round 5: other bytes
saying the same one open nothing); every digest fetched or confirmed at or after it belongs to
it. An ``ETag`` that moves over identical bytes opens nothing (brief review, item 10), and an
unreadable publish-info wire never anchors.

**Leftover chapters.** The file server keeps the directory of a chapter that left the code, so
a listing alone doesn't say a chapter is in it. **A chapter its title's digest doesn't name is
not in the code** (operator, 2026-12-22, #761 PR C): it is :data:`VERDICT_LEFTOVER`, never
asked, built from nothing and counted (:meth:`CodeState.leftovers` says when the digest may
decide). So is one the digest names only among the chapters formerly codified in its title,
under a heading of its own: 133 of the WAC's (2026-12-24).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from html import unescape
from pathlib import Path

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import OcrCode
from usa_wa_adapter_legislature.ocrfiles.digest import Digest, parse_digest
from usa_wa_adapter_legislature.ocrfiles.listing import (
    ListingEntry,
    TitleContents,
    UnreadableListing,
    parse_listing,
    root_titles,
    title_contents,
)
from usa_wa_adapter_legislature.ocrfiles.publish_info import (
    PublishInfo,
    UnreadablePublishInfo,
    parse_publish_info,
)
from usa_wa_adapter_legislature.ocrfiles.resources import (
    KIND_CHAPTER,
    KIND_DIGEST,
    KIND_ROOT,
    KIND_TITLE,
    chapter_digest_id,
    parse_resource_id,
    publish_id,
    root_id,
    title_digest_id,
    title_listing_id,
)

ATTEMPT_OK = "ok"
ATTEMPT_NOT_MODIFIED = "not-modified"
ATTEMPT_ERR = "err"
ATTEMPT_ABSENT = "absent"
ATTEMPT_UNREADABLE = "unreadable"

#: The manifest ``extra`` keys the harvest writes.
NOT_MODIFIED_KEY = "not_modified"
ETAG_KEY = "etag"
LAST_MODIFIED_KEY = "last_modified"
LISTED_MODIFIED_KEY = "listed_modified"
#: HTTP requests one entry took, retries included (absent: one). The daily cap sums them.
REQUESTS_KEY = "requests"
#: Which harvest mode asked (``refresh`` or ``backfill``): the refresh reads whether the
#: backfill unit is running from it (review round 3).
MODE_KEY = "mode"
ABSENT_KEY = "absent"
UNREADABLE_KEY = "unreadable"

#: 404s in a row, in separate runs since the anchor, that settle a digest absent for its
#: publication; and the UTC days of answers that don't read after which a chapter falls back.
ABSENT_SETTLES = 2

#: The codes whose directory dates are proven a change signal: two currency changes whose sweep
#: found no changed digest the listing dates missed (spec § Harvest and refresh). Empty until
#: measured; a later change adds a code beside its coverage claim.
PROVEN_DIRECTORY_DATES: frozenset[str] = frozenset()

#: What a digest still needs as of an anchor: a first fetch, or a confirmation.
NEED_NEW = "new"
NEED_CONFIRM = "confirm"

#: A listed digest's verdict as of an anchor (:meth:`CodeState.assess`).
#: Confirmed since the anchor (or, once directory dates are proven, its listing date unmoved).
VERDICT_CURRENT = "current"
#: A chapter whose newest answer doesn't read, as answers didn't on two UTC days, or that was
#: answered 404 in two runs, or left out of its title's listing, while its title's digest still
#: lists it as current: its newest wire that parses stands in, from the publication that last
#: confirmed it.
VERDICT_FELL_BACK = "fell-back"
#: The same, for a chapter with no wire that ever parsed: left out of the snapshot.
VERDICT_NEVER_PARSED = "never-parsed"
#: Answered 404 in two runs since the anchor, with no wire that may stand in: left out.
VERDICT_ABSENT = "absent"
#: A chapter its title's digest doesn't name, or heads as formerly codified: a directory left
#: behind, not in the code.
VERDICT_LEFTOVER = "leftover"
#: None of the above: the snapshot isn't complete.
VERDICT_OUTSTANDING = "outstanding"


#: A hyphen, or a dash that stands for one in a WAC cite.
_DASH = "[-\u2010-\u2015]"
_TAG = re.compile(r"<[^>]*>")


@dataclass(frozen=True)
class Attempt:
    """One recorded fetch of one resource."""

    resource_id: str
    fetched_at: str
    status: str
    sha256: str | None
    url: str
    etag: str | None = None
    last_modified: str | None = None
    listed_modified: str | None = None
    mode: str | None = None
    requests: int = 1


@dataclass
class History:
    """One resource's attempts, oldest first."""

    attempts: list[Attempt] = field(default_factory=list)

    @property
    def newest_ok(self) -> Attempt | None:
        """The newest 200: the held wire, and the validators that describe it."""
        return next((a for a in reversed(self.attempts) if a.status == ATTEMPT_OK), None)

    @property
    def newest_confirmation(self) -> Attempt | None:
        """The newest attempt that showed the held wire current: a 200 or a 304."""
        return next(
            (a for a in reversed(self.attempts) if a.status in (ATTEMPT_OK, ATTEMPT_NOT_MODIFIED)),
            None,
        )

    def confirmed_since(self, at: str) -> bool:
        """Whether a 200 or a 304 landed at or after ``at`` (a manifest timestamp)."""
        newest = self.newest_confirmation
        return newest is not None and newest.fetched_at >= at

    def absences_since(self, at: str) -> int:
        """The 404s in a row, newest first and failures aside, landed at or after ``at``."""
        count = 0
        for attempt in reversed(self.attempts):
            if attempt.status == ATTEMPT_ERR:
                continue
            if attempt.status != ATTEMPT_ABSENT or attempt.fetched_at < at:
                break
            count += 1
        return count

    def unreadables_since(self, at: str) -> int:
        """The answers that read as no digest landed at or after ``at``."""
        return sum(a.status == ATTEMPT_UNREADABLE and a.fetched_at >= at for a in self.attempts)

    def unreadable_days_since(self, at: str) -> int:
        """The UTC days on which an answer that read as no digest landed, at or after ``at``:
        one day's outage is one, whichever runs it met (review round 11)."""
        return len(
            {
                a.fetched_at[:10]
                for a in self.attempts
                if a.status == ATTEMPT_UNREADABLE and a.fetched_at >= at
            }
        )


@dataclass(frozen=True)
class Anchor:
    """A publication: the first fetch of a publish-info wire's bytes, and what they say."""

    at: str
    sha256: str
    info: PublishInfo


def settled(history: History, at: str) -> bool:
    """A digest answered 404 :data:`ABSENT_SETTLES` runs in a row since ``at``: settled absent
    for the publication, listed rather than asked again. An answer that reads as no digest
    never settles (review round 7): it is asked again, and degrades, every run, and after two
    days holds no snapshot incomplete (:func:`fell_back`)."""
    return history.absences_since(at) >= ABSENT_SETTLES


def answers_unread(history: History, at: str) -> bool:
    """Whether the newest answer since ``at`` (failures aside) read as no digest: listed
    ``unparsed``, and the run degraded, whether this run asked it or not (review round 10)."""
    newest = next((a for a in reversed(history.attempts) if a.status != ATTEMPT_ERR), None)
    return newest is not None and newest.status == ATTEMPT_UNREADABLE and newest.fetched_at >= at


def fell_back(resource_id: str, history: History, at: str) -> bool:
    """The spec's rule (§ How the gates apply: parse failures never hold the rest): a chapter
    digest whose newest answer since ``at`` reads as no digest, as answers did on
    :data:`ABSENT_SETTLES` UTC days, holds the snapshot incomplete no longer. Staging uses its
    newest wire that parses, or leaves a chapter that never parsed out. One day's outage could
    be a maintenance page, so it takes two days; a title digest never falls back, by the
    spec's letter (review rounds 7 to 11)."""
    return (
        parse_resource_id(resource_id).kind == KIND_DIGEST
        and answers_unread(history, at)
        and history.unreadable_days_since(at) >= ABSENT_SETTLES
    )


def names_chapter(wire: bytes, chapter: str) -> bool:
    """Whether a title digest's page names ``chapter`` anywhere in its text, however it spaces
    the number or draws its dash: a row the parser didn't keep, a heading or a note counts (the
    listing then decides, and trouble stays loud)."""
    return _names(unescape(_TAG.sub(" ", wire.decode("utf-8", errors="replace"))), chapter)


def _names(text: str, chapter: str) -> bool:
    spelled = r"\s*".join(_DASH if c == "-" else re.escape(c) for c in chapter)
    return re.search(rf"(?<![\w.-]){spelled}(?!\w|[.-]\w)", text, re.IGNORECASE) is not None


def whole(wire: bytes) -> bool:
    """Whether a page was served to its end: every digest held closes its ``html``."""
    return wire.rstrip().lower().endswith(b"</html>")


@dataclass(frozen=True)
class Member:
    """One digest a snapshot's listings name: a chapter's, or a title's (``chapter`` None)."""

    resource_id: str
    title: str
    chapter: str | None
    verdict: str
    #: Its newest answer since the anchor read as no digest: loud, whatever the verdict.
    unparsed: bool
    #: Answered 404 in two runs since the anchor, whether an older wire stands in or not.
    settled_absent: bool
    #: Whether its title's digest lists it as current law (a chapter's; :meth:`CodeState.assess`).
    listed_current: bool
    #: The wire to build from (current or fell back): the newest that parses.
    wire: Attempt | None
    #: The publication that wire belongs to: the snapshot's own unless it fell back, then the
    #: one that last confirmed it (the owner's stamping, 2026-12-22).
    wire_anchor: Anchor | None


def _leftover(resource_id: str, title: str, chapter: str) -> Member:
    """A chapter not in the code: whatever its digest once answered, nothing is built from it
    and nothing about it is loud."""
    return Member(
        resource_id=resource_id,
        title=title,
        chapter=chapter,
        verdict=VERDICT_LEFTOVER,
        unparsed=False,
        settled_absent=False,
        listed_current=False,
        wire=None,
        wire_anchor=None,
    )


@dataclass
class Assessment:
    """A code's snapshot at one publication: what its listings name and how each stands."""

    anchor: Anchor
    #: Whether a root listing fetched since the anchor reads; no count without one.
    root_held: bool = False
    titles: list[tuple[str, ListingEntry]] = field(default_factory=list)
    #: Each title whose listing since the anchor reads.
    contents: dict[str, TitleContents] = field(default_factory=dict)
    members: list[Member] = field(default_factory=list)
    #: Titles whose listing said, twice, that they hold nothing (review finding 4).
    empty_titles: list[str] = field(default_factory=list)
    #: By title, the chapters its digest lists as current and its listing doesn't name (PR D):
    #: nothing to fetch, so they hold nothing incomplete, and staging makes them loud. One whose
    #: page is held falls back to it.
    unlisted: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: The titles whose digest says which chapters are in the code: it may decide, its every row
    #: read and no note, and it lists one of the listing's own, or none because all left
    #: (:meth:`CodeState._says_all`). Elsewhere its silence about a chapter means nothing (PR D
    #: review).
    decided: set[str] = field(default_factory=set)

    @property
    def outstanding(self) -> int | None:
        """Title listings not held since the anchor, plus outstanding digests; ``None`` with no
        root listing."""
        if not self.root_held:
            return None
        missing = sum(title not in self.contents for title, _entry in self.titles)
        return missing + sum(m.verdict == VERDICT_OUTSTANDING for m in self.members)

    @property
    def complete(self) -> bool:
        """Spec § Snapshots: every listed title and chapter answered since the anchor, the
        leftovers aside."""
        return self.outstanding == 0

    @property
    def chapters(self) -> int:
        """Chapters the held title listings name, the leftovers aside."""
        return sum(m.chapter is not None and m.verdict != VERDICT_LEFTOVER for m in self.members)

    @property
    def leftover(self) -> list[str]:
        """Chapter digests listed for a chapter that isn't in the code."""
        return [m.resource_id for m in self.members if m.verdict == VERDICT_LEFTOVER]

    @property
    def unparsed(self) -> list[str]:
        """Digests whose newest answer since the anchor doesn't read."""
        return [m.resource_id for m in self.members if m.unparsed]

    @property
    def absent_held(self) -> list[str]:
        """Digests settled absent for the publication, those an older wire stands in for too."""
        return [m.resource_id for m in self.members if m.settled_absent]

    def member(self, resource_id: str) -> Member:
        """One member, by resource id."""
        return next(m for m in self.members if m.resource_id == resource_id)


def attempt_from_entry(entry: dict) -> Attempt | None:
    """A manifest entry as an :class:`Attempt`; ``None`` for one that asked nothing."""
    status = entry.get("status")
    if status == "ok" and entry.get("sha256"):
        kind = ATTEMPT_OK
    elif status == "skipped" and entry.get(NOT_MODIFIED_KEY):
        kind = ATTEMPT_NOT_MODIFIED
    elif status == "err":
        kind = ATTEMPT_ERR
        if entry.get(ABSENT_KEY):
            kind = ATTEMPT_ABSENT
        elif entry.get(UNREADABLE_KEY):
            kind = ATTEMPT_UNREADABLE
    else:
        return None
    return Attempt(
        resource_id=entry["resource_id"],
        fetched_at=entry["fetched_at"],
        status=kind,
        sha256=entry.get("sha256") if kind == ATTEMPT_OK else None,
        url=entry.get("url", ""),
        etag=entry.get(ETAG_KEY),
        last_modified=entry.get(LAST_MODIFIED_KEY),
        listed_modified=entry.get(LISTED_MODIFIED_KEY),
        mode=entry.get(MODE_KEY),
        requests=int(entry.get(REQUESTS_KEY) or 1),
    )


class CodeState:
    """Every attempt the store holds for one code's resources, by resource id."""

    def __init__(self, store: RawStore, code: OcrCode) -> None:
        self.store = store
        self.code = code
        self._histories: dict[str, History] = {}
        self._anchors: list[Anchor] | None = None

    @classmethod
    def load(cls, store: RawStore, code: OcrCode, paths: Sequence[Path] | None = None) -> CodeState:
        """Read every closed manifest of ``store`` (or just ``paths``: a set pinned for one
        build). A half-written one contributes nothing."""
        state = cls(store, code)
        prefix = f"{code.cite}-"
        attempts = []
        for path in store.manifest_paths() if paths is None else paths:
            try:
                entries = json.loads(path.read_text())["entries"]
            except (json.JSONDecodeError, KeyError):
                continue
            for entry in entries:
                if not str(entry.get("resource_id", "")).startswith(prefix):
                    continue
                attempt = attempt_from_entry(entry)
                if attempt is not None:
                    attempts.append(attempt)
        for attempt in sorted(attempts, key=lambda a: a.fetched_at):
            state.add(attempt)
        return state

    def add(self, attempt: Attempt) -> None:
        """Note one attempt as the newest of its resource (the harvest, as it records)."""
        self._histories.setdefault(attempt.resource_id, History()).attempts.append(attempt)
        if attempt.resource_id == publish_id(self.code.cite):
            self._anchors = None

    def until(self, at: str) -> CodeState:
        """The store as it stood just before ``at``: an older publication's window, since a
        wire belongs to the newest publish-info wire fetched before it (spec § Snapshots)."""
        view = CodeState(self.store, self.code)
        for history in self._histories.values():
            for attempt in history.attempts:
                if attempt.fetched_at < at:
                    view.add(attempt)
        return view

    def history(self, resource_id: str) -> History:
        """The resource's attempts; empty when it was never asked."""
        return self._histories.get(resource_id, History())

    def resource_ids(self) -> set[str]:
        """Every resource with an attempt."""
        return set(self._histories)

    def requests_on(self, day: str) -> int:
        """Requests this code's store recorded on a UTC ``day`` (``YYYY-MM-DD``): every attempt
        is one, whatever it answered. The section-text harvest's are not the index's to count
        (:meth:`chapter_listing_requests_on`)."""
        return self._requests_on(day, chapter_listings=False)

    def chapter_listing_requests_on(self, day: str) -> int:
        """The same, for the chapter listings: the section-text harvest's requests (#762), which
        have a day's cap of their own."""
        return self._requests_on(day, chapter_listings=True)

    def _requests_on(self, day: str, *, chapter_listings: bool) -> int:
        prefix = f"{self.code.cite}-{KIND_CHAPTER}:"
        return sum(
            attempt.requests
            for rid, history in self._histories.items()
            if rid.startswith(prefix) == chapter_listings
            for attempt in history.attempts
            if attempt.fetched_at.startswith(day)
        )

    def newest_by(self, mode: str) -> str | None:
        """When the newest attempt ``mode`` made was, or ``None`` if it never asked."""
        return max(
            (
                attempt.fetched_at
                for history in self._histories.values()
                for attempt in history.attempts
                if attempt.mode == mode
            ),
            default=None,
        )

    def wire(self, attempt: Attempt) -> bytes:
        """The bytes an ok attempt stored."""
        if attempt.sha256 is None:
            raise ValueError(f"{attempt.resource_id}: a {attempt.status} attempt holds no wire")
        return self.store.object_path(attempt.sha256).read_bytes()

    def anchors(self) -> list[Anchor]:
        """Every publication the store saw, oldest first (spec § History: every one is kept)."""
        if self._anchors is None:
            self._anchors = self._read_anchors()
        return list(self._anchors)

    def _read_anchors(self) -> list[Anchor]:
        anchors: list[Anchor] = []
        for attempt in self.history(publish_id(self.code.cite)).attempts:
            if attempt.status != ATTEMPT_OK or attempt.sha256 is None:
                continue
            if anchors and anchors[-1].sha256 == attempt.sha256:
                continue
            try:
                info = parse_publish_info(self.wire(attempt))
            except UnreadablePublishInfo:
                continue
            if anchors and anchors[-1].info == info:  # other bytes, the same publication
                continue
            anchors.append(Anchor(at=attempt.fetched_at, sha256=attempt.sha256, info=info))
        return anchors

    def anchor(self) -> Anchor | None:
        """The current publication: the newest anchor, or ``None`` before any."""
        anchors = self.anchors()
        return anchors[-1] if anchors else None

    def anchor_at(self, at: str) -> Anchor | None:
        """The publication a fetch at ``at`` belongs to: the newest anchor at or before it."""
        return next((a for a in reversed(self.anchors()) if a.at <= at), None)

    # -- listings ---------------------------------------------------------------------------

    def held_listing(self, resource_id: str, since: str | None) -> list[ListingEntry] | None:
        """The newest ok listing wire (fetched at or after ``since``, when given), read; ``None``
        when there is none, the newest doesn't read as a listing, or it names nothing: a root
        without a title, a title without a digest or a chapter (review finding 4)."""
        held = self.history(resource_id).newest_ok
        if held is None or (since is not None and held.fetched_at < since):
            return None
        try:
            entries = parse_listing(self.wire(held), held.url)
        except UnreadableListing:
            return None
        return entries if self._names_something(resource_id, entries, since) else None

    def newest_readable_listing(self, resource_id: str) -> list[ListingEntry] | None:
        """The newest ok listing wire that reads and names something, at any time: one error
        page doesn't hand a code back to the backfill (review round 3)."""
        read = self.newest_listing(resource_id)
        return None if read is None else read[1]

    def newest_listing(
        self, resource_id: str, by: str | None = None
    ) -> tuple[Attempt, list[ListingEntry]] | None:
        """That listing and the attempt it came from, fetched no later than ``by``."""
        for attempt in reversed(self.history(resource_id).attempts):
            if attempt.status != ATTEMPT_OK or (by is not None and attempt.fetched_at > by):
                continue
            try:
                entries = parse_listing(self.wire(attempt), attempt.url)
            except UnreadableListing:
                continue
            if self._names_something(resource_id, entries, None):
                return attempt, entries
        return None

    def _names_something(
        self, resource_id: str, entries: list[ListingEntry], since: str | None
    ) -> bool:
        """A root names a title; a title a digest or a chapter, or said it has none twice."""
        resource = parse_resource_id(resource_id)
        if resource.kind == KIND_ROOT:
            return bool(root_titles(entries, self.code.label))
        if resource.kind == KIND_TITLE:
            contents = title_contents(entries, self.code.label, resource.number)
            if contents.digest is not None or contents.chapters:
                return True
            return self._said_twice(resource_id, since)
        return True

    def _said_twice(self, resource_id: str, since: str | None) -> bool:
        """Whether the two newest ok wires (the newest fetched since ``since``) are the same
        bytes: the same empty listing twice is a title with nothing in it, and stays one at
        the next publication (review round 5); a blink empty after chapters is not (rounds 6
        and 7: only the newest two answers decide)."""
        oks = [a for a in self.history(resource_id).attempts if a.status == ATTEMPT_OK]
        if len(oks) < 2 or (since is not None and oks[-1].fetched_at < since):
            return False
        return oks[-1].sha256 == oks[-2].sha256

    # -- digests ----------------------------------------------------------------------------

    def need(self, resource_id: str, listed: str, anchor: Anchor) -> str | None:
        """What a digest its listing dates ``listed`` still needs as of ``anchor``:
        :data:`NEED_NEW`, :data:`NEED_CONFIRM`, or ``None`` (settled absent, confirmed since
        the anchor, or, once the code's directory dates are proven, its date unmoved)."""
        return self._need(resource_id, listed, anchor.at)

    def _need(self, resource_id: str, listed: str, at: str) -> str | None:
        history = self.history(resource_id)
        if settled(history, at):
            return None
        if history.newest_ok is None:
            return NEED_NEW
        if history.confirmed_since(at):
            return None
        confirmed = history.newest_confirmation
        if self.code.cite in PROVEN_DIRECTORY_DATES and confirmed.listed_modified == listed:
            return None
        return NEED_CONFIRM

    def _deciding_digest(
        self, title: str, contents: TitleContents, at: str
    ) -> tuple[bytes, Digest] | None:
        """The title's digest, where it may say which chapters are in the code: current as of
        ``at``, that title's own, and served whole (:func:`whole`); else ``None``."""
        rid = title_digest_id(self.code.cite, title)
        history = self.history(rid)
        if contents.digest is None or history.newest_ok is None:
            return None
        if settled(history, at) or self._need(rid, contents.digest.modified, at) is not None:
            return None
        wire = self.wire(history.newest_ok)
        digest = parse_digest(wire, self.code.label)
        return (wire, digest) if digest.cite == title and whole(wire) else None

    def leftovers(self, title: str, contents: TitleContents, at: str) -> frozenset[str]:
        """The listed chapters of ``title`` that its digest says are not in the code (module
        docstring), so neither asked nor built.

        The digest decides only when it is current as of ``at`` (the anchor, or when the
        listing was fetched: an older digest can't name a newer listing's new chapters), is
        that title's own, and was served whole (:func:`whole`): one cut short reads as a
        digest but must not take its title's chapters out of the law. Otherwise the listing
        decides. It says so two ways:

        - **It heads the chapter as formerly codified**, and names it nowhere above that block,
          in a row that read or not: a number used again is in the code. That is said outright,
          so it holds for a directory newer than the page (eight, by up to 66 minutes,
          2026-12-24). A page that lists none of the title's chapters is believed only where it
          heads every one of them (98, 170, 465): else its list may be what's missing.
        - **It names the chapter nowhere.** Silence counts only on a page whose list names at
          least one listed chapter (a caption alone doesn't), and never on a chapter whose
          directory is newer than the page: the server may write a new chapter first."""
        return self._unnamed(self._deciding_digest(title, contents, at), contents)

    @staticmethod
    def _unnamed(decides: tuple[bytes, Digest] | None, contents: TitleContents) -> frozenset[str]:
        """:meth:`leftovers`, of a digest that may decide."""
        if decides is None:
            return frozenset()
        wire, digest = decides
        chapters = {chapter for chapter, _entry in contents.chapters}
        listed = {chapter for chapter in chapters if _names(digest.listed_text, chapter)}
        former = chapters.intersection(digest.formerly_codified) - listed
        if not listed:
            return frozenset(former) if former == chapters else frozenset()
        written = contents.digest.modified
        silent = {
            chapter
            for chapter, entry in contents.chapters
            if chapter not in listed | former
            and entry.modified <= written
            and not names_chapter(wire, chapter)
        }
        return frozenset(former | silent)

    @staticmethod
    def _says_all(digest: Digest, listed: set[str], leftovers: frozenset[str]) -> bool:
        """Whether a digest that may decide says which chapters its title has: every row above
        its dispositions read, none of them a note, and it lists one of the directory's own; or
        it lists none, but prints what left, and no chapter of the directory's is unaccounted for
        (98, 170, 465, and 49 titles whose directories list no chapter, 2026-12-24)."""
        if digest.unread or digest.notes:
            return False
        if any(row.cite in listed for row in digest.current):
            return True
        printed = digest.formerly_codified or digest.retired
        return not digest.current and bool(printed) and listed <= leftovers

    def known_leftovers(self, title: str) -> frozenset[str]:
        """The leftovers of ``title`` as of its newest held digest, judged against the listing
        read before it: a newer listing's new chapters are none of them, and neither that
        listing nor an error page served for it makes the old ones news (PR C review)."""
        confirmed = self.history(title_digest_id(self.code.cite, title)).newest_confirmation
        if confirmed is None:
            return frozenset()
        read = self.newest_listing(title_listing_id(self.code.cite, title), confirmed.fetched_at)
        if read is None:
            return frozenset()
        listing, entries = read
        contents = title_contents(entries, self.code.label, title)
        return self.leftovers(title, contents, listing.fetched_at)

    def _member(
        self,
        resource_id: str,
        title: str,
        chapter: str | None,
        entry: ListingEntry,
        anchor: Anchor,
        *,
        listed_current: bool = False,
    ) -> Member:
        """A listed digest's standing as of ``anchor``. ``listed_current``: its title's digest
        lists it as current law, on which a chapter answered 404 keeps its older page. Stricter
        than the leftovers' "names it anywhere": a ``Repealed.`` row, or one that fits no shape,
        never puts an old page back into the published code (PR D)."""
        history = self.history(resource_id)
        wire, wire_anchor = history.newest_ok, None
        gone = settled(history, anchor.at)
        if gone:
            stands_in = listed_current and wire is not None
            verdict = VERDICT_FELL_BACK if stands_in else VERDICT_ABSENT
        elif self.need(resource_id, entry.modified, anchor) is None:
            verdict = VERDICT_CURRENT
        elif not fell_back(resource_id, history, anchor.at):
            verdict = VERDICT_OUTSTANDING
        else:
            verdict = VERDICT_NEVER_PARSED if wire is None else VERDICT_FELL_BACK
        if verdict == VERDICT_CURRENT:
            wire_anchor = anchor
        elif verdict == VERDICT_FELL_BACK:
            wire_anchor = self.anchor_at(history.newest_confirmation.fetched_at)
        else:
            wire = None
        return Member(
            resource_id=resource_id,
            title=title,
            chapter=chapter,
            verdict=verdict,
            unparsed=answers_unread(history, anchor.at),
            settled_absent=gone,
            listed_current=listed_current,
            wire=wire,
            wire_anchor=wire_anchor,
        )

    def _undirected(self, title: str, chapter: str) -> Member | None:
        """A chapter the title's digest lists as current and its listing doesn't name: its newest
        page stands in, as for one answered 404; ``None`` with none held (PR D review)."""
        rid = chapter_digest_id(self.code.cite, chapter)
        history = self.history(rid)
        if history.newest_ok is None:
            return None
        return Member(
            resource_id=rid,
            title=title,
            chapter=chapter,
            verdict=VERDICT_FELL_BACK,
            unparsed=False,
            settled_absent=False,
            listed_current=True,
            wire=history.newest_ok,
            wire_anchor=self.anchor_at(history.newest_confirmation.fetched_at),
        )

    # -- the snapshot -----------------------------------------------------------------------

    def assess(self, anchor: Anchor) -> Assessment:
        """The snapshot at ``anchor``, from the listings held since it (spec § Snapshots): the
        harvest's tally and staging's choice of snapshot both read it."""
        cite, label = self.code.cite, self.code.label
        assessment = Assessment(anchor=anchor)
        root = self.held_listing(root_id(cite), anchor.at)
        if root is None:
            return assessment
        assessment.root_held = True
        assessment.titles = root_titles(root, label)
        for title, _entry in assessment.titles:
            entries = self.held_listing(title_listing_id(cite, title), anchor.at)
            if entries is None:
                continue
            contents = title_contents(entries, label, title)
            assessment.contents[title] = contents
            if contents.digest is None and not contents.chapters:
                assessment.empty_titles.append(title)
            decides = self._deciding_digest(title, contents, anchor.at)
            current = {} if decides is None else {row.cite: None for row in decides[1].current}
            listed = {chapter for chapter, _entry in contents.chapters}
            leftovers = self._unnamed(decides, contents)
            if decides is not None and self._says_all(decides[1], listed, leftovers):
                assessment.decided.add(title)
            for chapter, entry in contents.chapters:
                rid = chapter_digest_id(cite, chapter)
                if chapter in leftovers:
                    member = _leftover(rid, title, chapter)
                else:
                    member = self._member(
                        rid, title, chapter, entry, anchor, listed_current=chapter in current
                    )
                assessment.members.append(member)
            unlisted = tuple(chapter for chapter in current if chapter not in listed)
            if unlisted:
                assessment.unlisted[title] = unlisted
                held = (self._undirected(title, chapter) for chapter in unlisted)
                assessment.members += [member for member in held if member is not None]
            if contents.digest is not None:
                rid = title_digest_id(cite, title)
                assessment.members.append(self._member(rid, title, None, contents.digest, anchor))
        return assessment

    def newest_complete(self) -> Assessment | None:
        """The newest publication whose snapshot is complete, each judged on the wires of its
        own window; ``None`` before any (spec § Snapshots: the previous one stands until the
        next completes)."""
        anchors = self.anchors()
        for index in range(len(anchors) - 1, -1, -1):
            later = anchors[index + 1] if index + 1 < len(anchors) else None
            view = self if later is None else self.until(later.at)
            assessment = view.assess(anchors[index])
            if assessment.complete:
                return assessment
        return None
