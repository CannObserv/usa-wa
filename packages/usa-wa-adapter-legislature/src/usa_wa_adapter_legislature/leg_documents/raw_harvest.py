"""Directories and day-one journals raw harvest (#648): every edition and issue into raw/.

    python -m usa_wa_adapter_legislature.leg_documents.raw_harvest [--feed directory|journal]
        [--journal-year YYYY ...] [--url URL ...] [--refetch] [--root PATH] [--pause-seconds S]

Phase A only: no parse, no staging, no published change but ``stg_raw_fetches``' rows. Two
feeds, each its own source (:mod:`~usa_wa_adapter_legislature.leg_documents.coverage`),
discovered by shape (:mod:`~usa_wa_adapter_legislature.leg_documents.discovery`):

- **directory:** the legislator-directories page, every edition (70 in 2026, 1929-2025-26).
- **journal:** each chamber's daily-journal page → its year pages → the day-one journal, for
  the biennium-opening years from 2025 through this year (:func:`default_journal_years`).

**Every edition and issue is its own resource**
(:func:`~usa_wa_adapter_legislature.leg_documents.resources.resource_id`), so a re-issue can
never overwrite what it revises.

**Conditional on the href.** The site serves no ``ETag`` or ``Last-Modified``, and every
re-issue mints a new media key, so a run GETs the index pages and only the hrefs the store
hasn't recorded. A quiet month is five index GETs (two more each biennium from 2027) and writes
nothing: no run manifest is opened unless something is new. Held bytes under a new key are
recorded once under their existing resource id (``rekeyed``), so the next run knows the new URL.
``--refetch`` GETs every href anyway and compares digests: the audit for bytes replaced in
place, which the site has not been seen to do.

**Stated URLs** (``--url``) are for an issue the index no longer lists but the site still
serves: ``sj_25_001`` was issued three times and ``hj_25_001`` twice, and the index lists only
the newest. They are fetched like any other (``provenance: fetched``, ``route: stated-url``),
and must have a feed's own shape. A document the site no longer serves goes through
:func:`clearinghouse_core.rawstore.ingest_operator_file` instead.

**The monthly re-check** (``usa-wa-leg-documents-recheck.timer``) is this module, bare:

- **Exit 0:** quiet, or something new archived. New editions and issues are expected news,
  logged (``leg_documents_new_resource``) and counted, never alerted. A wanted year whose
  day one isn't posted yet (2027 before the session) is ``pending``, also exit 0.
- **Exit 4:** an operator condition: an index page or a document we can't fetch or read
  (``unreadable``), or a feed whose discovery finds nothing although the store holds what it
  found before (``vanished``). Each feed is contained, so the other still runs.

**Why not** :func:`~clearinghouse_core.rawstore.record_fetch`: it opens a run eagerly, can't
dedupe by digest across URLs, and flattens every failure into one ``err`` entry.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from clearinghouse_core.job import EXIT_CONFIG, JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import (
    PROVENANCE_FETCHED,
    PROVENANCE_KEY,
    RawRun,
    RawStore,
    get_raw_root,
)
from usa_wa_adapter_legislature.leg_documents.coverage import (
    DIRECTORY,
    FEED_BY_CODE,
    FEEDS,
    JOURNAL_FLOOR_YEAR,
    Feed,
)
from usa_wa_adapter_legislature.leg_documents.discovery import (
    canonical_url,
    day_one_journals,
    directory_documents,
    journal_stem_year,
    journal_year_pages,
    stated_feed,
)
from usa_wa_adapter_legislature.leg_documents.resources import (
    document_stem,
    parse_resource_id,
    resource_id,
)
from usa_wa_adapter_legislature.leg_documents.transport import LegDocumentsClient
from usa_wa_adapter_legislature.roster_pdf.transport import (
    DEFAULT_LEG_MIN_REQUEST_INTERVAL,
    configure_leg_rate_limit,
)

logger = get_logger(__name__)

#: Stable ledger identity (#178).
JOB_SLUG = "leg-documents-raw-harvest"

#: How a document's href reached the run.
ROUTE_INDEX = "index"
ROUTE_STATED_URL = "stated-url"

_PDF_MAGIC = b"%PDF-"


def _today() -> date:
    """Today in UTC: the journal years' clock."""
    return datetime.now(UTC).date()


def default_journal_years(today: date) -> list[int]:
    """The biennium-opening (odd) years from :data:`JOURNAL_FLOOR_YEAR` through ``today``."""
    return [y for y in range(JOURNAL_FLOOR_YEAR, today.year + 1) if y % 2 == 1]


@dataclass(frozen=True)
class _Candidate:
    """One href to archive, before it is fetched."""

    url: str
    stem: str
    route: str
    extra: dict = field(default_factory=dict)


@dataclass
class _Known:
    """What the store already holds for one feed."""

    urls: set[str] = field(default_factory=set)
    #: stem → sha256 → resource id.
    by_stem: dict[str, dict[str, str]] = field(default_factory=dict)
    #: The stems discovery (not a stated URL) found before: the "vanished" baseline.
    indexed: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, store: RawStore, feed: Feed) -> _Known:
        known = cls()
        for path in store.manifest_paths():
            for entry in json.loads(path.read_text())["entries"]:
                rid = entry["resource_id"]
                if entry["status"] != "ok" or not rid.startswith(feed.resource_prefix):
                    continue
                stem = parse_resource_id(rid).stem
                if entry.get("route") == ROUTE_INDEX:
                    known.indexed.add(stem)
                known.add(stem, entry["sha256"], rid, entry["url"], entry.get("href"))
        return known

    def add(self, stem: str, sha256: str, rid: str, *urls: str | None) -> None:
        self.by_stem.setdefault(stem, {})[sha256] = rid
        self.urls.update(u for u in urls if u)

    @property
    def held(self) -> int:
        return sum(len(shas) for shas in self.by_stem.values())


@dataclass
class LegDocumentsSummary:
    """One run, per feed, in the sibling harvests' counter vocabulary.

    ``feeds[code]`` carries ``discovered``, ``new`` (archived this run, or would have been on
    a dry run), ``rekeyed`` (held bytes at a new URL), ``unchanged``, ``held``, ``unreadable``
    (why, or ``None``), ``vanished`` and, for the journals, ``pending`` (``<year>:<chamber
    page>`` with no day one posted yet).
    """

    today: str
    dry_run: bool = False
    refetch: bool = False
    feeds: dict[str, dict] = field(default_factory=dict)
    new_resources: list[str] = field(default_factory=list)

    @property
    def degraded(self) -> bool:
        """An operator condition: a feed unreadable or vanished."""
        return any(o["unreadable"] or o["vanished"] for o in self.feeds.values())


def _outcome(known: _Known) -> dict:
    return {
        "discovered": 0,
        "new": 0,
        "rekeyed": 0,
        "unchanged": 0,
        "held": known.held,
        "unreadable": None,
        "vanished": False,
        "pending": [],
    }


def _expected(feed: Feed, indexed: set[str], years: Sequence[int]) -> bool:
    """Whether discovery found, before, something this run asked for again (CR 2): any held
    edition for the directories, a held day one of a requested year for the journals."""
    if feed.code == DIRECTORY.code:
        return bool(indexed)
    wanted = {year % 100 for year in years}
    return any(journal_stem_year(stem) in wanted for stem in indexed)


def _note_unreadable(outcome: dict, feed: Feed, reason: str) -> None:
    """Every failure named, not only the last (the caucus harvest's CR 8)."""
    outcome["unreadable"] = "; ".join(filter(None, (outcome["unreadable"], reason)))
    logger.warning("leg_documents_unreadable", extra={"feed": feed.code, "detail": reason})


#: Records one unreadable page against the feed and returns nothing.
_Note = Callable[[str], None]


async def _page(client: LegDocumentsClient, url: str, note: _Note) -> str | None:
    """One index page's text, or ``None`` after noting why it couldn't be fetched."""
    try:
        return (await client.get(url)).text
    except httpx.HTTPError as exc:
        note(f"{url}: {type(exc).__name__}: {exc}")
        return None


async def _directories(client: LegDocumentsClient, feed: Feed, note: _Note) -> list[_Candidate]:
    candidates = []
    for index_url in feed.index_urls:
        text = await _page(client, index_url, note)
        try:
            docs = directory_documents(text, index_url) if text is not None else []
        except ValueError as exc:  # UnreadableIndex: the page's shape is gone
            note(f"{index_url}: {type(exc).__name__}: {exc}")
            continue
        candidates += [
            _Candidate(d.url, d.stem, ROUTE_INDEX, {"index_url": index_url, "label": d.label})
            for d in docs
        ]
    return candidates


async def _journals(
    client: LegDocumentsClient, feed: Feed, years: Sequence[int], note: _Note, pending: list[str]
) -> list[_Candidate]:
    """Each chamber page, then each requested year's page. A page that fails is noted and
    skipped; the rest still count (CR 3)."""
    candidates = []
    for chamber_url in feed.index_urls:
        chamber = urlsplit(chamber_url).path.rstrip("/").rsplit("/", 1)[-1]
        text = await _page(client, chamber_url, note)
        if text is None:
            continue
        try:
            pages = journal_year_pages(text, chamber_url)
        except ValueError as exc:  # UnreadableIndex
            note(f"{chamber_url}: {type(exc).__name__}: {exc}")
            continue
        for year in years:
            year_url = pages.get(year)
            docs = []
            if year_url is not None:
                year_text = await _page(client, year_url, note)
                if year_text is None:
                    continue
                docs = day_one_journals(year_text, year_url, year)
            if not docs:
                pending.append(f"{year}:{chamber}")
            candidates += [
                _Candidate(doc.url, doc.stem, ROUTE_INDEX, {"index_url": year_url}) for doc in docs
            ]
    return candidates


async def _harvest_feed(
    root: Path,
    feed: Feed,
    client: LegDocumentsClient,
    summary: LegDocumentsSummary,
    *,
    years: Sequence[int],
    stated: Sequence[str],
) -> None:
    """Discover, fetch and archive one feed's new editions or issues. Never raises for weather."""
    store = RawStore(root, feed.slug)
    known = _Known.load(store, feed)
    outcome = summary.feeds[feed.code] = _outcome(known)

    def note(reason: str) -> None:
        _note_unreadable(outcome, feed, reason)

    if feed.code == DIRECTORY.code:
        candidates = await _directories(client, feed, note)
    else:
        candidates = await _journals(client, feed, years, note, outcome["pending"])
    # A page we couldn't read already alerts; vanished is "every page read, nothing found".
    if not candidates and not outcome["unreadable"] and _expected(feed, known.indexed, years):
        outcome["vanished"] = True
        logger.warning("leg_documents_vanished", extra={"feed": feed.code, "held": known.held})
    outcome["discovered"] = len(candidates)
    candidates += [_Candidate(url, document_stem(url), ROUTE_STATED_URL) for url in stated]
    run: RawRun | None = None
    try:
        for candidate in candidates:
            run = await _archive(store, run, feed, candidate, known, client, summary, outcome)
    finally:
        if run is not None:
            run.close()
    outcome["held"] = known.held


async def _archive(
    store: RawStore,
    run: RawRun | None,
    feed: Feed,
    candidate: _Candidate,
    known: _Known,
    client: LegDocumentsClient,
    summary: LegDocumentsSummary,
    outcome: dict,
) -> RawRun | None:
    """Fetch one candidate and record it if it's new; returns the run, opened lazily."""
    if not summary.refetch and candidate.url in known.urls:
        outcome["unchanged"] += 1
        return run
    try:
        fetched = await client.get(candidate.url)
    except httpx.HTTPError as exc:
        _note_unreadable(outcome, feed, f"{candidate.url}: {type(exc).__name__}: {exc}")
        return run
    if not fetched.wire.startswith(_PDF_MAGIC):
        _note_unreadable(outcome, feed, f"{candidate.url}: not a PDF ({fetched.content_type})")
        return run
    held = known.by_stem.get(candidate.stem, {})
    if fetched.sha256 in held:
        if candidate.url in known.urls:
            outcome["unchanged"] += 1
            return run
        rid, counter = held[fetched.sha256], "rekeyed"
    else:
        rid, counter = resource_id(feed.resource_prefix, candidate.stem, fetched.sha256), "new"
        summary.new_resources.append(rid)
    if not summary.dry_run:
        if run is None:
            run = store.open_run()
        extra = {PROVENANCE_KEY: PROVENANCE_FETCHED, "route": candidate.route}
        extra.update({k: v for k, v in candidate.extra.items() if v})
        if fetched.url != candidate.url:
            extra["href"] = candidate.url
        run.record(
            rid, fetched.wire, url=fetched.url, content_type=fetched.content_type, extra=extra
        )
    known.add(candidate.stem, fetched.sha256, rid, fetched.url, candidate.url)
    outcome[counter] += 1
    logger.info(
        "leg_documents_new_resource" if counter == "new" else "leg_documents_rekeyed",
        extra={
            "feed": feed.code,
            "resource_id": rid,
            "url": fetched.url,
            "sha256": fetched.sha256,
            "dry_run": summary.dry_run,
        },
    )
    return run


def _stated_by_feed(stated_urls: Iterable[str], feeds: Sequence[Feed]) -> dict[str, list[str]]:
    """Each stated URL under its feed's code; ``ValueError`` for one no selected feed takes."""
    selected = {f.code for f in feeds}
    by_feed: dict[str, list[str]] = {f.code: [] for f in feeds}
    for url in stated_urls:
        code = stated_feed(url)
        if code not in selected:
            raise ValueError(f"{url!r} belongs to the {code} feed, which this run doesn't visit")
        by_feed[code].append(canonical_url(url))
    return by_feed


async def harvest_leg_documents_raw(
    root: Path | str,
    *,
    feeds: Sequence[Feed] = FEEDS,
    journal_years: Sequence[int] | None = None,
    stated_urls: Iterable[str] = (),
    today: date | None = None,
    dry_run: bool = False,
    refetch: bool = False,
) -> LegDocumentsSummary:
    """Archive every new edition and issue of ``feeds``. Idempotent.

    Raises ``ValueError``, before any request, for a stated URL no selected feed takes.
    """
    root = Path(root)
    today = today or _today()
    stated = _stated_by_feed(stated_urls, feeds)
    years = list(journal_years) if journal_years else default_journal_years(today)
    summary = LegDocumentsSummary(today=today.isoformat(), dry_run=dry_run, refetch=refetch)
    async with LegDocumentsClient() as client:
        for feed in feeds:
            await _harvest_feed(root, feed, client, summary, years=years, stated=stated[feed.code])
    logger.info(
        "leg_documents_harvest_complete",
        extra={
            "new_resources": len(summary.new_resources),
            "dry_run": dry_run,
            # Absolute: the default root is cwd-relative (the roster harvest's CR 1).
            "store": str(root.resolve()),
        },
    )
    return summary


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--feed",
        action="append",
        choices=sorted(FEED_BY_CODE),
        help="A feed to visit (repeatable; default both).",
    )
    parser.add_argument(
        "--journal-year",
        action="append",
        type=int,
        help=(
            "A year whose day-one journals to archive (repeatable; default the odd years from "
            f"{JOURNAL_FLOOR_YEAR} through this year)."
        ),
    )
    parser.add_argument(
        "--url",
        action="append",
        default=[],
        help=(
            "A leg.wa.gov directory edition or day-one journal to fetch although no index lists "
            "it: an earlier issue the site still serves (repeatable)."
        ),
    )
    parser.add_argument(
        "--refetch",
        action="store_true",
        help="GET every href, recorded or not, and compare digests (an audit; default: new hrefs).",
    )
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--pause-seconds",
        type=float,
        default=None,
        help=(
            "min interval between leg.wa.gov requests (sets the host limiter the roster harvest "
            "shares); unset leaves the value seeded from USA_WA_LEG_MIN_REQUEST_INTERVAL "
            f"(default {DEFAULT_LEG_MIN_REQUEST_INTERVAL}) in place"
        ),
    )


async def _harvest_job(ctx: JobContext) -> JobResult:
    """The re-check, a backfill, or stated URLs. Degraded on an operator condition only."""
    args = ctx.args
    # Only when the operator asked (#169): the default must not overwrite the env's value.
    if args.pause_seconds is not None:
        configure_leg_rate_limit(args.pause_seconds)
    feeds = tuple(FEED_BY_CODE[code] for code in args.feed) if args.feed else FEEDS
    try:
        summary = await harvest_leg_documents_raw(
            Path(args.root) if args.root else get_raw_root(),
            feeds=feeds,
            journal_years=args.journal_year,
            stated_urls=args.url,
            today=_today(),
            dry_run=ctx.dry_run,
            refetch=args.refetch,
        )
    except ValueError as exc:
        logger.error("leg_documents_config_error", extra={"detail": str(exc)})
        return JobResult.failed({"error": str(exc)}, exit_code=EXIT_CONFIG)
    return JobResult.degraded(summary) if summary.degraded else JobResult.ok(summary)


def main(argv: list[str] | None = None) -> int:
    """Archive the directories and day-one journals into the raw store.

    Exit ``0`` clean, new editions included · ``1`` failed · ``2`` config (a ``--url`` no
    selected feed takes) · ``4`` (:data:`~clearinghouse_core.job.EXIT_DEGRADED`) a feed
    unreadable or vanished.
    """
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.leg_documents.raw_harvest",
        description=(
            "Archive the Legislature's telephone directories and day-one journals, every "
            "edition and issue, into the raw file store (#648)."
        ),
        extra_args=_add_args,
        dry_run_help="discover and fetch, write nothing",
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
