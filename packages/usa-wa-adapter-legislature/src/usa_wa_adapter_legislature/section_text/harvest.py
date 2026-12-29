"""The section-text harvest (#762): the WAC's own listings → its section files → ``text/``.

    python -m usa_wa_adapter_legislature.section_text.harvest
        [--max-requests N] [--budget-minutes M] [--root PATH] [--text-root PATH]

**One planner** (:mod:`.plan`), for the first full copy and for every publication after it: what
the two stores hold is the plan, so a run stopped anywhere goes on where it stopped. The titles'
listings are the nightly refresh's (:mod:`~usa_wa_adapter_legislature.ocrfiles.raw_harvest`); this
asks for the chapters' listings, kept beside them in ``raw/``, and the sections' pages, kept in the
text store. Each chapter is visited once a run:

1. chapters whose directory's date moved: what a publication changed, before it can change again;
2. chapters listed already with pages still due;
3. chapters never listed: the first copy;
4. every other chapter, once a publication, to check the dates tell the whole truth
   (``changed_unmoved`` names each chapter where they didn't).

**Timing** (``usa-wa-section-text.timer``, 02:00 UTC). The WAC's files change on the second and
fourth Wednesdays, by day in Olympia; the refresh lists the titles the next morning at 08:00 UTC,
and this asks that evening. Nothing is lost by the wait: a file stands until the next publication.

**Politeness.** The client, its one-a-second limiter and its lock are ``ocrfiles``', so one job at
a time asks the host. No run takes the UTC day past :data:`DAILY_CAP` requests, listings and
retries counted, apart from the index's cap and the bill text's. It neither starts nor goes on
while the pipeline or the nightly bill text is running or due within :data:`GUARD_MARGIN`.

**What a page, a 404 and a failure are worth** is :class:`~.text_capture.FileCapture`'s to say. A
page must also be served to its end. A listing answered 404, or empty, is reported once
and asked for every run while its title names it; the run isn't ``complete`` until it answers.

Exit ``0``: done, or paused at a cap, the budget or the guard. Exit ``4``
(:data:`~clearinghouse_core.job.EXIT_DEGRADED`): a page or a listing failed or was found gone, a
listing named a file that doesn't read, no index is held, the lock stayed held, or the run was
refused at its start. Exit ``1``: bad arguments or a crash.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import httpx

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import (
    PROVENANCE_FETCHED,
    PROVENANCE_KEY,
    RawStore,
    get_raw_root,
)
from clearinghouse_core.textstore import TextStore, get_text_root
from usa_wa_adapter_legislature.bill_text.harvest import NIGHTLY_SERVICE, NIGHTLY_TIMER
from usa_wa_adapter_legislature.bill_text.plan import (
    ATTEMPT_OK,
    LIST_FETCHED_AT_KEY,
    LISTED_DOCUMENT_KEY,
    Ask,
    TextState,
    is_failing,
    is_lagging,
    is_settled_absent,
    plan,
)
from usa_wa_adapter_legislature.committee_actions.passes import Paused, RunRoller
from usa_wa_adapter_legislature.committee_actions.raw_backfill import pipeline_conflict
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, OcrCode
from usa_wa_adapter_legislature.ocrfiles.digest import parse_digest
from usa_wa_adapter_legislature.ocrfiles.listing import UnreadableListing, parse_listing
from usa_wa_adapter_legislature.ocrfiles.raw_harvest import lock_path
from usa_wa_adapter_legislature.ocrfiles.resources import chapter_digest_id
from usa_wa_adapter_legislature.ocrfiles.snapshot import (
    ABSENT_KEY,
    ATTEMPT_ERR,
    ATTEMPT_UNREADABLE,
    LISTED_MODIFIED_KEY,
    MODE_KEY,
    REQUESTS_KEY,
    UNREADABLE_KEY,
    CodeState,
    attempt_from_entry,
    whole,
)
from usa_wa_adapter_legislature.ocrfiles.transport import (
    OcrFetched,
    OcrFilesClient,
    RequestLimitReached,
)
from usa_wa_adapter_legislature.section_text.plan import (
    LIST_MOVED,
    LIST_NEW,
    LIST_SWEEP,
    ChapterFiles,
    ListedChapter,
    ListedSection,
    chapter_files,
    is_gone,
    listed_chapters,
    why_list,
)
from usa_wa_adapter_legislature.text_capture import (
    CHUNK,
    MAX_FAILURES_IN_A_ROW,
    CaptureCounts,
    FileCapture,
    is_404,
    request_limit,
    under_host_lock,
)

logger = get_logger(__name__)

#: Stable ledger identity (#178).
JOB_SLUG = "section-text-harvest"

#: What this harvest's entries in the raw store say asked for them.
MODE_SECTION_TEXT = "section-text"

#: Requests a UTC day, listings and pages together. The first copy is about 54,600: a week.
DAILY_CAP = 8000
#: Minutes per run. Eight thousand requests take about 140.
DEFAULT_BUDGET_MINUTES = 150.0

#: How long before the pipeline or the nightly bill text this stops.
GUARD_MARGIN = timedelta(minutes=15)

#: Names shown in a summary, at most.
_SHOWN = 20

#: The order chapters are visited in: by why they are listed, those with pages due after the moved.
_PAGES_DUE = "pages due"
_ORDER = {LIST_MOVED: 0, _PAGES_DUE: 1, LIST_NEW: 2, LIST_SWEEP: 3}

_sleep = asyncio.sleep


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class SectionCounts(CaptureCounts):
    """What a run did, and how much of the code is held after it."""

    chapters: int = 0
    #: Titles whose listing the refresh doesn't hold: their chapters are unknown.
    titles_unlisted: list[str] = field(default_factory=list)
    #: Chapters whose listing is due that this run didn't get.
    chapters_unlisted: int = 0
    #: Listings fetched this run, by why.
    listings: dict[str, int] = field(default_factory=dict)
    listing_errors: int = 0
    listing_error_ids: list[str] = field(default_factory=list)
    #: Directories their title names that were gone or empty this run.
    listings_absent: list[str] = field(default_factory=list)
    #: Those not gone when last asked for, the only ones that degrade the run.
    listings_absent_new: int = 0
    #: Chapters whose files differ from the last listing while the directory's date stood still.
    changed_unmoved: list[str] = field(default_factory=list)
    #: Files whose names don't read, in the listings fetched this run.
    unread: int = 0
    #: Those the chapter's last listing didn't name, the only ones that degrade the run.
    unread_new: list[str] = field(default_factory=list)
    #: Sections the digest lists as current with no file, in the chapters listed this run.
    no_file: int = 0
    no_file_ids: list[str] = field(default_factory=list)
    #: Sections with a file, in every chapter's newest listing.
    sections: int = 0
    #: Those with a copy held.
    captured: int = 0
    lagging: int = 0
    failing: int = 0
    absent_settled: int = 0
    #: Pages due that this run didn't get.
    outstanding: int = 0

    @property
    def degraded(self) -> bool:
        """A failure the operator should hear about."""
        return bool(
            self.errors
            or self.absent
            or self.listing_errors
            or self.listings_absent_new
            or self.unread_new
            or self.titles_unlisted
        )


@dataclass
class SectionHarvestSummary:
    """One run."""

    max_requests: int
    daily_cap: int = DAILY_CAP
    #: The day's requests before this run.
    daily_used: int = 0
    requests: int = 0
    paused: str | None = None
    #: Every section with a file is held as it is now listed.
    complete: bool = False
    #: Whether the refresh holds the listings this reads.
    index_held: bool = False
    counts: SectionCounts = field(default_factory=SectionCounts)

    @property
    def degraded(self) -> bool:
        """A failure the operator should hear about."""
        return not self.index_held or self.counts.degraded


class _Harvest(FileCapture[ListedSection]):
    """One run over the file server, under the lock."""

    event = "section_text"

    def __init__(
        self,
        raw: RawStore,
        text: TextStore,
        client: OcrFilesClient,
        *,
        index: CodeState,
        summary: SectionHarvestSummary,
        **capture: Any,
    ) -> None:
        super().__init__(text, client, **capture)
        self.index = index
        self.summary = summary
        self.counts = summary.counts
        #: Apart from the pages': a server may list its directories and serve no file.
        self._listing_failures = 0
        self.listings = RunRoller(raw, every=CHUNK, guard=capture["guard"], clock=capture["clock"])

    def _extra(self, document: ListedSection) -> dict[str, Any]:
        """What every entry says of the listing's line that led to it."""
        return {
            LISTED_MODIFIED_KEY: document.modified.isoformat(),
            LISTED_DOCUMENT_KEY: {
                "cite": document.cite,
                "chapter": document.chapter,
                "name": document.name,
                "size": document.size,
            },
            LIST_FETCHED_AT_KEY: document.list_fetched_at,
        }

    def _not_a_file(self, fetched: OcrFetched) -> str | None:
        """As for any file; and a section's page closes its ``html``."""
        wrong = super()._not_a_file(fetched)
        if wrong is None and not whole(fetched.wire):
            return "a page cut short"
        return wrong

    # -- a chapter's listing ------------------------------------------------------------------

    async def _list(self, chapter: ListedChapter, why: str) -> None:
        """List ``chapter``'s directory and record the answer: read, gone, or a failure."""
        self._check()
        history = self.index.history(chapter.resource_id).attempts
        gone = is_gone(self.index, chapter)
        known = gone or (bool(history) and history[-1].status in (ATTEMPT_ERR, ATTEMPT_UNREADABLE))
        extra: dict[str, Any] = {
            MODE_KEY: MODE_SECTION_TEXT,
            LISTED_MODIFIED_KEY: chapter.modified.isoformat(),
            LIST_FETCHED_AT_KEY: chapter.list_fetched_at,
        }
        before, fetched = self.client.requests, None
        try:
            fetched = await self.client.get(chapter.url)
            extra[PROVENANCE_KEY] = PROVENANCE_FETCHED
            if not parse_listing(fetched.wire or b"", chapter.url):
                extra |= {ABSENT_KEY: True, "error": "the directory is empty"}
        except RequestLimitReached as exc:
            extra |= {REQUESTS_KEY: self.client.requests - before}
            self._record_listing(chapter, None, {**extra, "error": f"paused partway: {exc}"})
            raise Paused(self.limit_reason) from exc
        except UnreadableListing as exc:
            extra |= {UNREADABLE_KEY: True, "error": str(exc)}
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            extra["error"] = f"{type(exc).__name__}: {exc}"
            if is_404(exc):
                extra[ABSENT_KEY] = True
        extra[REQUESTS_KEY] = self.client.requests - before
        if "error" not in extra:
            held = chapter_files(self.index, chapter)
            self._record_listing(chapter, fetched, extra)
            self._note_listing(chapter, why, held)
            self._listing_failures = 0
            self.listings.tick()
            return
        logger.warning(
            "section_text_listing_failed",
            extra={"resource_id": chapter.resource_id, "detail": extra["error"]},
        )
        self._record_listing(chapter, fetched, extra)
        if extra.get(ABSENT_KEY):
            self._show_name(self.counts.listings_absent, chapter.resource_id)
            self.counts.listings_absent_new += not gone
        else:
            self.counts.listing_errors += 1
            self._show_name(self.counts.listing_error_ids, chapter.resource_id)
        self._listing_failures += not known
        if not known and self._listing_failures >= MAX_FAILURES_IN_A_ROW:
            raise Paused(f"{self._listing_failures} fetches in a row failed")
        self.listings.tick()

    def _record_listing(
        self, chapter: ListedChapter, fetched: OcrFetched | None, extra: dict[str, Any]
    ) -> None:
        """Record one answer in the open manifest and in the index the plan reads."""
        fetch = self.listings.run.record(
            chapter.resource_id,
            fetched.wire if fetched is not None else None,
            url=chapter.url,
            status="err" if "error" in extra else "ok",
            content_type=fetched.content_type if fetched is not None else None,
            fetched_at=self.now(),
            extra=extra,
        )
        self.index.add(
            attempt_from_entry(
                {
                    **extra,
                    "resource_id": fetch.resource_id,
                    "status": fetch.status,
                    "fetched_at": fetch.fetched_at,
                    "sha256": fetch.sha256,
                    "url": fetch.url,
                }
            )
        )

    def _note_listing(self, chapter: ListedChapter, why: str, held: ChapterFiles) -> None:
        """Count what a listing just recorded says that the one ``held`` before it didn't."""
        counts, files = self.counts, chapter_files(self.index, chapter)
        counts.listings[why] = counts.listings.get(why, 0) + 1
        if why == LIST_SWEEP and set(files.sections) != set(held.sections):
            counts.changed_unmoved.append(chapter.chapter)
            logger.warning("section_text_changed_unmoved", extra={"chapter": chapter.chapter})
        counts.unread += len(files.unread)
        for name in sorted(set(files.unread) - set(held.unread)):
            self._show_name(counts.unread_new, f"{chapter.chapter}: {name}")
            logger.warning(
                "section_text_name_unread", extra={"chapter": chapter.chapter, "file": name}
            )
        digest = self.index.history(chapter_digest_id(chapter.code, chapter.chapter)).newest_ok
        if digest is not None:
            current = parse_digest(self.index.wire(digest), self.index.code.label).current
            with_file = {section.cite for section in files.sections}
            for cite in dict.fromkeys(row.cite for row in current):
                if cite not in with_file:
                    counts.no_file += 1
                    self._show_name(counts.no_file_ids, cite)

    @staticmethod
    def _show_name(names: list[str], name: str) -> None:
        if len(names) < _SHOWN:
            names.append(name)

    # -- the plan -----------------------------------------------------------------------------

    def _due(self, chapter: ListedChapter) -> list[Ask[ListedSection]]:
        """The pages of ``chapter``'s newest listing to ask for now."""
        return plan(
            chapter_files(self.index, chapter).sections,
            self.state.attempts,
            self.now(),
            up_days=self.state.up_days,
            missing=self.state.missing,
        )

    async def run(self, chapters: list[ListedChapter]) -> None:
        """Visit every chapter with something due, most urgent first."""
        visits = []
        for chapter in chapters:
            why = why_list(self.index, chapter)
            if why == LIST_MOVED or why == LIST_NEW:
                visits.append((_ORDER[why], chapter, why))
            elif self._due(chapter):
                visits.append((_ORDER[_PAGES_DUE], chapter, why))
            elif why is not None:
                visits.append((_ORDER[why], chapter, why))
        visits.sort(key=lambda visit: visit[0])  # stable: the code's own order within each
        for _order, chapter, why in visits:
            if why is not None:
                await self._list(chapter, why)
            for ask in self._due(chapter):
                if self.folder_is_missing(ask.document):
                    break  # left for the next run
                self._check()
                await self._ask(ask, self.counts)

    def tally(self, chapters: list[ListedChapter]) -> None:
        """How much of the code is held, and what is left to do."""
        counts = self.counts
        counts.chapters = len(chapters)
        for chapter in chapters:
            counts.chapters_unlisted += why_list(self.index, chapter) is not None
            sections = chapter_files(self.index, chapter).sections
            counts.sections += len(sections)
            for section in sections:
                tries = self.state.of(section)
                counts.captured += any(a.kind == ATTEMPT_OK for a in tries)
                counts.lagging += is_lagging(section, tries)
                counts.failing += is_failing(section, tries)
                counts.absent_settled += is_settled_absent(section, tries)
            counts.outstanding += len(self._due(chapter))
        self.summary.complete = not (
            counts.degraded or counts.chapters_unlisted or counts.outstanding or counts.failing
        )

    def close(self) -> None:
        """Close both stores' open manifests."""
        self.listings.close()
        self.roller.close()


async def harvest_sections(
    raw_root: Path | str,
    text_root: Path | str,
    *,
    code: OcrCode = CODE,
    max_requests: int | None = None,
    budget_minutes: float | None = None,
    daily_cap: int = DAILY_CAP,
    guard: Callable[[], str | None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = _utc_now,
) -> SectionHarvestSummary:
    """Bring ``code``'s section text up to date with its listings, until done or something pauses
    the run. The caller holds the host's lock."""
    raw, text = RawStore(raw_root, code.slug), TextStore(text_root, code.slug)
    cap = daily_cap if max_requests is None else max_requests
    minutes = DEFAULT_BUDGET_MINUTES if budget_minutes is None else budget_minutes
    deadline = clock() + minutes * 60
    index, state = CodeState.load(raw, code), TextState.load(text)
    today = now().astimezone(UTC).date().isoformat()
    used = state.requests_on(today) + index.chapter_listing_requests_on(today)
    summary = SectionHarvestSummary(max_requests=cap, daily_cap=daily_cap, daily_used=used)
    listed = listed_chapters(index)
    if listed is None:
        summary.paused = f"no index of the {code.label} is held"
        logger.warning("section_text_no_index", extra={"code": code.cite})
        return summary
    summary.index_held = True
    chapters, summary.counts.titles_unlisted = listed
    limit, reason = request_limit(cap, daily_cap, used)
    async with OcrFilesClient(limit=limit) as client:
        run = _Harvest(
            raw,
            text,
            client,
            index=index,
            summary=summary,
            state=state,
            limit_reason=reason,
            over_budget=lambda: (
                f"the {minutes:g}-minute budget is spent" if clock() >= deadline else None
            ),
            guard=guard,
            clock=clock,
            now=now,
        )
        try:
            await run.run(chapters)
        except Paused as paused:
            summary.paused = str(paused)
        finally:
            run.close()
            summary.requests = client.requests
        run.tally(chapters)
    counts = summary.counts
    logger.info(
        "section_text_harvest_complete",
        extra={
            "requests": summary.requests,
            "daily_used": summary.daily_used,
            "paused": summary.paused,
            "complete": summary.complete,
            "sections": counts.sections,
            "captured": counts.captured,
            "chapters_unlisted": counts.chapters_unlisted,
            "store": str(text.root),
        },
    )
    return summary


# --- the job ----------------------------------------------------------------------------------


def _conflict() -> str | None:
    """Why the harvest must not ask now: the pipeline or the nightly bill text is running or due."""
    at = _utc_now()
    return pipeline_conflict(at, margin=GUARD_MARGIN) or pipeline_conflict(
        at, margin=GUARD_MARGIN, service=NIGHTLY_SERVICE, timer=NIGHTLY_TIMER
    )


async def _harvest_job(ctx: JobContext) -> JobResult:
    args = ctx.args
    raw_root = Path(args.root) if args.root else get_raw_root()
    text_root = Path(args.text_root) if args.text_root else get_text_root()
    if (reason := _conflict()) is not None:
        logger.warning("section_text_refused", extra={"reason": reason})
        return JobResult.degraded({"refused": reason})
    summary = await under_host_lock(
        lock_path(raw_root),
        partial(
            harvest_sections,
            raw_root,
            text_root,
            max_requests=args.max_requests,
            budget_minutes=args.budget_minutes,
            guard=_conflict,
            now=_utc_now,
        ),
        now=_utc_now,
        sleep=_sleep,
    )
    if summary is None:
        detail = {"skipped": "another job holds the file server's lock"}
        logger.warning("section_text_lock_held", extra=detail)
        return JobResult.degraded(detail)
    return JobResult.degraded(summary) if summary.degraded else JobResult.ok(summary)


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help=f"Stop, resumable, after this many requests; never past the day's {DAILY_CAP}.",
    )
    parser.add_argument(
        "--budget-minutes",
        type=float,
        default=None,
        help=(
            "Stop, resumable, once this many minutes have passed (default "
            f"{DEFAULT_BUDGET_MINUTES:g})."
        ),
    )
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--text-root", default=None, help="Text store root (default USA_WA_TEXT_ROOT)."
    )


def main(argv: list[str] | None = None) -> int:
    """Harvest the WAC's section text into the text store.

    Exit ``0`` done or paused · ``1`` bad arguments or a crash · ``4``
    (:data:`~clearinghouse_core.job.EXIT_DEGRADED`) something the operator should hear about.
    """
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.section_text.harvest",
        description=(
            "Keep the text of every WAC section as served (#762): the first full copy, then what "
            "each publication changes."
        ),
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
