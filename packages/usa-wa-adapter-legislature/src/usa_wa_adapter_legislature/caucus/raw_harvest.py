"""Caucus Committee-on-Committees raw harvest (#647): every proposal and revision into raw/.

    python -m usa_wa_adapter_legislature.caucus.raw_harvest [--caucus CODE ...]
        [--root PATH] [--pause-seconds S]
    python -m usa_wa_adapter_legislature.caucus.raw_harvest --caucus src \\
        --from-file PATH --source-url URL [--sha256 HEX] [--seen-on YYYY-MM-DD] [--root PATH]
    python -m usa_wa_adapter_legislature.caucus.raw_harvest --caucus hdc \\
        --from-email PATH --arc-key-file PATH [--seen-on YYYY-MM-DD] [--root PATH]

Phase A only. It writes no parse, no staging and no published change: the proposed
(``-elect``) roles are a later child's build. Each caucus is its own source
(:mod:`~usa_wa_adapter_legislature.caucus.coverage`), discovered by shape
(:mod:`~usa_wa_adapter_legislature.caucus.discovery`) and read through one transport:

- **SDC:** its media library. The PDF is re-fetched each run, so a revision made in place is
  seen.
- **HDC:** its RSS feed, walked back to the window. Each chair announcement is fetched once.
- **SRC, HRC:** the Internet Archive's CDX listing, one upload folder at a time, in the
  order of :mod:`~usa_wa_adapter_legislature.caucus.archive_turns`. Each capture digest is
  fetched once, and their own sites are never requested.

**Every revision is its own dated resource.** A document's digest that the store already
holds, by any route, writes nothing. New bytes mint a new
:func:`~usa_wa_adapter_legislature.caucus.resources.coc_resource_id`, so a revision can
never overwrite what it revises. A run with nothing new opens no run manifest at all: the
re-check is silent in ``raw/`` and in ``stg_raw_fetches`` unless something changed.

**The daily re-check** (``usa-wa-caucus-coc-recheck.timer``) is this module with no
arguments. Three outcomes:

- **Exit 0:** a new revision. That's expected news, so it's logged
  (``caucus_coc_new_revision``) and counted, never alerted.
- **Exit 4:** an operator condition. Either a caucus whose discovery finds nothing although
  the store already holds what discovery found before (``vanished``), or an index or
  document that can't be read (``unreadable``). Each caucus is contained, so the others still
  run.
- **Exit 0 on a busy Archive, until a folder is stale** (#816). An Archive caucus (SRC, HRC)
  alerts when an upload folder has gone too long without a good read (``stale``):
  :data:`~usa_wa_adapter_legislature.caucus.archive_turns.ALERT_AFTER_DAYS` days, or for a
  closed month's, which is asked weekly, as many past its turn. Short of that a busy answer
  is logged and counted (``alert_deferred``). The days are read from this job's own finished
  runs in the ledger. No ledger, no days: an unread folder alerts at once. Anything else
  unreadable (a 403, a listing that isn't JSON), and any caucus read from its own site,
  alerts at once.
- **Exit 4 past day one:** the cycle is closed. The timer is then retired, or
  :data:`~usa_wa_adapter_legislature.caucus.resources.CURRENT_CYCLE` rolled, by a person.
  This end date is deliberate.

**The operator-supplied path** (``--from-file``) is for a document whose site refuses us.
The bytes go in under the id an HTTP fetch of ``--source-url`` would have produced, through
:func:`clearinghouse_core.rawstore.ingest_operator_file`, which records
``provenance: operator-supplied``. ``--seen-on`` dates the revision (default today), and
``--sha256``, when the file came with one, is checked first.

**The operator-supplied email** (``--from-email``, #704) is for a slate a caucus sent only as
a media-list email. It is checked by its ARC chain under a recorded key
(:mod:`~usa_wa_adapter_legislature.caucus.signed_email`), and the body must link to
``--caucus``'s site and no other caucus's. It is archived reduced to its signed headers, as
``message/rfc822``, under ``email/<sha256(Message-ID)[:16]>``. Its ``url`` is a ``urn:`` naming
that digest: the Message-ID itself is per recipient. Its entry says ``stage: proposed``: the
officers a caucus names are projected, until the chamber's vote on day one.

**Why not** :func:`~clearinghouse_core.rawstore.record_fetch`: it opens no run lazily, it
can't dedupe by digest across routes, and it flattens every failure into one ``err`` entry,
where this job tells "unreadable" apart from "vanished".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from clearinghouse_core.job import EXIT_CONFIG, LEDGER_ENV, JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import (
    PROVENANCE_FETCHED,
    PROVENANCE_INTERNET_ARCHIVE,
    PROVENANCE_KEY,
    PROVENANCE_OPERATOR_SUPPLIED,
    RawStore,
    get_raw_root,
    ingest_operator_bytes,
    ingest_operator_file,
)
from clearinghouse_core.runs import recent_counters
from usa_wa_adapter_legislature.caucus.archive_turns import (
    ALERT_AFTER_DAYS,
    BUSY,
    NOT_ASKED,
    READ,
    REFUSED,
    Folder,
    FolderHistory,
    folder_history,
    is_live,
    turns,
)
from usa_wa_adapter_legislature.caucus.coverage import (
    CAUCUS_BY_CODE,
    CAUCUSES,
    ROUTE_INTERNET_ARCHIVE,
    ROUTE_WP_FEED,
    ROUTE_WP_MEDIA,
    Caucus,
)
from usa_wa_adapter_legislature.caucus.discovery import (
    UnreadableIndex,
    cdx_documents,
    feed_items,
    hdc_posts,
    ia_snapshot_url,
    media_documents,
)
from usa_wa_adapter_legislature.caucus.resources import (
    COC_RESOURCE_PREFIX,
    CURRENT_CYCLE,
    CaptureCycle,
    coc_resource_id,
    document_path,
)
from usa_wa_adapter_legislature.caucus.signed_email import (
    VerifiedEmail,
    verify_legislature_email,
)
from usa_wa_adapter_legislature.caucus.transport import (
    DEFAULT_CAUCUS_MIN_REQUEST_INTERVAL,
    ArchiveBusy,
    CaucusClient,
    Fetched,
    configure_caucus_rate_limit,
    is_transient,
)

logger = get_logger(__name__)

#: Stable ledger identity (#178).
JOB_SLUG = "caucus-coc-raw-harvest"

#: The feed walk's bound. ~10 items a page and about one e-clip per weekday put the window's
#: start ~10 pages back by day one, so 40 pages not reaching it means the feed changed shape.
MAX_FEED_PAGES = 40

#: The media listing's bound, at 100 uploads a page inside a ten-week window.
MAX_MEDIA_PAGES = 10

#: The Internet Archive's capture index.
CDX_URL = "https://web.archive.org/cdx/search/cdx"

#: How many of the job's finished runs to read the folders' history from: weeks of re-checks,
#: with the operator file and email runs between them.
HISTORY_RUNS = 30

_UPLOAD_FOLDER = re.compile(r"/uploads/(?P<label>\d{4}/\d{2})/")

_IA_ORIGINAL = re.compile(r"^/web/\d{1,14}(?:[a-z]{2}_)?/(?P<original>.+)$")


def _today() -> date:
    """Today in UTC: the default first-seen date, and the cycle's clock."""
    return datetime.now(UTC).date()


@dataclass(frozen=True)
class _Candidate:
    """One document revision discovery points at, before it is fetched."""

    fetch_url: str
    document: str
    provenance: str
    #: The first-seen date when discovery knows it (an Archive capture); else the fetch date.
    seen_on: date | None = None
    extra: dict = field(default_factory=dict)
    #: A press release is fetched once: its HTML carries per-request noise.
    fetch_once: bool = False
    #: An Archive capture's own digest, so a known capture is never fetched again.
    ia_digest: str | None = None


@dataclass
class _Known:
    """What the store already holds for one caucus and cycle."""

    digests: dict[str, set[str]] = field(default_factory=dict)
    resource_ids: dict[tuple[str, str], str] = field(default_factory=dict)
    ia_digests: set[str] = field(default_factory=set)
    #: Revisions that discovery (not an operator) put there: the "vanished" baseline.
    discovered: int = 0
    #: The upload folders (``2026/12``) those sit in.
    discovered_in: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, store: RawStore, biennium: str) -> _Known:
        prefix = f"{COC_RESOURCE_PREFIX}{biennium}:"
        known = cls()
        for path in store.manifest_paths():
            for entry in json.loads(path.read_text())["entries"]:
                rid = entry["resource_id"]
                if entry["status"] != "ok" or not rid.startswith(prefix):
                    continue
                document = rid[len(prefix) :].split(":", 2)[2]
                known.add(document, entry["sha256"], entry.get("ia_digest"), rid)
                if entry.get(PROVENANCE_KEY) != PROVENANCE_OPERATOR_SUPPLIED:
                    known.discovered += 1
                    if folder := _UPLOAD_FOLDER.search(f"/{document}"):
                        known.discovered_in.add(folder["label"])
        return known

    def add(self, document: str, sha256: str, ia_digest: str | None, resource_id: str) -> None:
        self.digests.setdefault(document, set()).add(sha256)
        self.resource_ids[(document, sha256)] = resource_id
        if ia_digest:
            self.ia_digests.add(ia_digest)

    @property
    def held(self) -> int:
        return sum(len(shas) for shas in self.digests.values())


@dataclass
class CaucusHarvestSummary:
    """One run, per caucus, in the sibling harvests' counter vocabulary.

    ``caucuses[code]`` carries ``discovered`` (documents discovery pointed at),
    ``new_revisions`` (archived this run, or would have been on a dry run), ``unchanged``,
    ``held`` (revisions the store holds for the cycle), ``unreadable`` (why, or ``None``)
    and ``vanished``. For SRC and HRC (#816), ``folders`` says what the run did with each
    upload folder due (``read``, ``busy``, ``refused`` or ``not_asked``), ``days_unread``
    is the age of the oldest live folder's last good read (0 when this run read them all,
    ``None`` when the history isn't known), ``stale`` is an alert on that age, and
    ``alert_deferred`` a busy answer short of one.
    """

    biennium: str
    today: str
    dry_run: bool = False
    cycle_closed: bool = False
    #: The store written, absolute: a run into another one is no good read of this one's.
    root: str | None = None
    caucuses: dict[str, dict] = field(default_factory=dict)
    new_revisions: list[str] = field(default_factory=list)

    @property
    def degraded(self) -> bool:
        """An operator condition: a closed cycle, a caucus vanished or stale, or one
        unreadable whose alert isn't deferred."""
        return self.cycle_closed or any(
            outcome["vanished"]
            or outcome["stale"]
            or (outcome["unreadable"] and not outcome["alert_deferred"])
            for outcome in self.caucuses.values()
        )


def _json(fetched: Fetched, what: str) -> object:
    try:
        return json.loads(fetched.wire)
    except ValueError as exc:
        raise UnreadableIndex(f"{what} is not JSON") from exc


async def _wp_media(
    client: CaucusClient, caucus: Caucus, cycle: CaptureCycle, today: date
) -> list[_Candidate]:
    """SDC: the committee-shaped PDFs uploaded in the window, from the media library."""
    documents = []
    for page in range(1, MAX_MEDIA_PAGES + 1):
        fetched = await client.get(
            f"{caucus.site}/wp-json/wp/v2/media",
            params={
                "mime_type": "application/pdf",
                "after": f"{cycle.opens.isoformat()}T00:00:00",
                "per_page": 100,
                "page": page,
                "orderby": "date",
                "order": "desc",
                "_fields": "id,date,date_gmt,title,source_url,mime_type",
            },
        )
        documents += media_documents(_json(fetched, "the media listing"), cycle)
        try:
            total = int(fetched.headers.get("x-wp-totalpages", "1"))
        except ValueError as exc:
            raise UnreadableIndex("the media listing's page count is not a number") from exc
        if page >= total:
            break
    else:
        raise UnreadableIndex(f"the media listing runs past {MAX_MEDIA_PAGES} pages")
    return [
        _Candidate(
            fetch_url=doc.url,
            document=document_path(doc.url),
            provenance=PROVENANCE_FETCHED,
            extra={"published": doc.published.isoformat()},
        )
        for doc in documents
    ]


async def _wp_feed(
    client: CaucusClient, caucus: Caucus, cycle: CaptureCycle, today: date
) -> list[_Candidate]:
    """HDC: the chair announcements in the window, walking the feed back to its start."""
    found: dict[str, _Candidate] = {}
    for page in range(1, MAX_FEED_PAGES + 1):
        fetched = await client.get(
            f"{caucus.site}/feed/",
            params={"paged": page} if page > 1 else None,
            missing_ok=page > 1,
        )
        if fetched is None:
            break  # past the feed's last page
        matches, reached_start = hdc_posts(feed_items(fetched.text), cycle)
        for post in matches:
            found.setdefault(
                post.url,
                _Candidate(
                    fetch_url=post.url,
                    document=document_path(post.url),
                    provenance=PROVENANCE_FETCHED,
                    extra={"published": post.published.isoformat()},
                    fetch_once=True,
                ),
            )
        if reached_start:
            break
    else:
        raise UnreadableIndex(
            f"the feed did not reach {cycle.opens.isoformat()} in {MAX_FEED_PAGES} pages"
        )
    return list(found.values())


async def _internet_archive(
    client: CaucusClient, caucus: Caucus, cycle: CaptureCycle, folder: Folder
) -> list[_Candidate]:
    """SRC, HRC: the committee-shaped uploads of one month that the Archive has captured.

    Both sites are WordPress, which files every upload under
    ``wp-content/uploads/<yyyy>/<mm>/``. The host-wide prefix outran the Archive's 60 s
    gateway three times running on HRC's first prod run (2026-12-01), while a single
    month's folder answered in 10-50 s. A ``from=`` date bound is no faster (measured
    2026-12-29, ``docs/research/cassettes/816/``).
    """
    fetched = await client.get(
        CDX_URL,
        params=[
            ("url", f"{caucus.host}/wp-content/uploads/{folder.label}/"),
            ("matchType", "prefix"),
            ("filter", "mimetype:application/pdf"),
            ("filter", "statuscode:200"),
            ("output", "json"),
            ("fl", "timestamp,original,statuscode,mimetype,digest"),
            ("limit", "5000"),
        ],
    )
    return [
        _Candidate(
            fetch_url=ia_snapshot_url(copy),
            document=document_path(copy.original),
            provenance=PROVENANCE_INTERNET_ARCHIVE,
            seen_on=copy.captured_on,
            extra={
                "original_url": copy.original,
                "ia_timestamp": copy.timestamp,
                "ia_digest": copy.ia_digest,
            },
            ia_digest=copy.ia_digest,
        )
        for copy in cdx_documents(_json(fetched, "the CDX listing"), cycle)
    ]


_Discover = Callable[[CaucusClient, Caucus, CaptureCycle, date], Awaitable[list[_Candidate]]]

_DISCOVERY: dict[str, _Discover] = {
    ROUTE_WP_MEDIA: _wp_media,
    ROUTE_WP_FEED: _wp_feed,
}


def _outcome(known: _Known) -> dict:
    return {
        "discovered": 0,
        "new_revisions": 0,
        "unchanged": 0,
        "held": known.held,
        "unreadable": None,
        "vanished": False,
        "folders": {},
        "days_unread": None,
        "stale": False,
        "alert_deferred": False,
    }


def _unreadable(outcome: dict, caucus: Caucus, reason: str, url: str | None = None) -> None:
    """Record one failure. Every failure is named, not only the last (CR 8)."""
    outcome["unreadable"] = "; ".join(filter(None, (outcome["unreadable"], reason)))
    where = {"url": url} if url else {}
    logger.warning(
        "caucus_coc_unreadable", extra={"caucus": caucus.code, **where, "detail": reason}
    )


def _vanished(outcome: dict, caucus: Caucus, known: _Known, cycle: CaptureCycle) -> None:
    outcome["vanished"] = True
    logger.warning(
        "caucus_coc_vanished",
        extra={"caucus": caucus.code, "held": known.held, "biennium": cycle.biennium},
    )


@dataclass
class _Visit:
    """One caucus in one run: its store, what that holds, and its outcome so far."""

    caucus: Caucus
    store: RawStore
    known: _Known
    outcome: dict

    @classmethod
    def start(
        cls, root: Path, caucus: Caucus, cycle: CaptureCycle, summary: CaucusHarvestSummary
    ) -> _Visit:
        store = RawStore(root, caucus.slug)
        known = _Known.load(store, cycle.biennium)
        outcome = summary.caucuses[caucus.code] = _outcome(known)
        return cls(caucus, store, known, outcome)


async def _archive(
    visit: _Visit,
    candidates: list[_Candidate],
    cycle: CaptureCycle,
    today: date,
    client: CaucusClient,
    summary: CaucusHarvestSummary,
) -> list[httpx.HTTPError]:
    """Fetch and archive each candidate the store doesn't hold. Returns the fetches that
    failed, each recorded as ``unreadable``: never raises for weather."""
    caucus, known, outcome = visit.caucus, visit.known, visit.outcome
    outcome["discovered"] += len(candidates)
    failures: list[httpx.HTTPError] = []
    run = None
    try:
        for candidate in candidates:
            if (candidate.fetch_once and candidate.document in known.digests) or (
                candidate.ia_digest and candidate.ia_digest in known.ia_digests
            ):
                outcome["unchanged"] += 1
                continue
            try:
                fetched = await client.get(candidate.fetch_url)
            except httpx.HTTPError as exc:
                failures.append(exc)
                reason = f"{candidate.fetch_url}: {type(exc).__name__}: {exc}"
                _unreadable(outcome, caucus, reason, url=candidate.fetch_url)
                continue
            if fetched.sha256 in known.digests.get(candidate.document, ()):
                outcome["unchanged"] += 1
                continue
            resource_id = coc_resource_id(
                cycle.biennium, candidate.seen_on or today, fetched.sha256, candidate.document
            )
            if not summary.dry_run:
                if run is None:
                    run = visit.store.open_run()
                extra = {PROVENANCE_KEY: candidate.provenance, **candidate.extra}
                if fetched.headers.get("last-modified"):
                    extra["last_modified"] = fetched.headers["last-modified"]
                run.record(
                    resource_id,
                    fetched.wire,
                    url=fetched.url,
                    content_type=fetched.content_type,
                    extra=extra,
                )
            known.add(candidate.document, fetched.sha256, candidate.ia_digest, resource_id)
            outcome["new_revisions"] += 1
            summary.new_revisions.append(resource_id)
            logger.info(
                "caucus_coc_new_revision",
                extra={
                    "caucus": caucus.code,
                    "resource_id": resource_id,
                    "url": fetched.url,
                    "sha256": fetched.sha256,
                    "dry_run": summary.dry_run,
                },
            )
    finally:
        if run is not None:
            run.close()
    outcome["held"] = known.held
    return failures


async def _harvest_site(
    visit: _Visit,
    cycle: CaptureCycle,
    today: date,
    client: CaucusClient,
    summary: CaucusHarvestSummary,
) -> None:
    """SDC, HDC: discover, fetch and archive from the caucus's own site."""
    caucus, known, outcome = visit.caucus, visit.known, visit.outcome
    try:
        candidates = await _DISCOVERY[caucus.route](client, caucus, cycle, today)
    except (ValueError, httpx.HTTPError) as exc:
        # ValueError covers UnreadableIndex and an index entry naming no document (CR 1):
        # either way the index can't be read, and the other caucuses must still run.
        _unreadable(outcome, caucus, f"{type(exc).__name__}: {exc}")
        return
    if not candidates and known.discovered:
        _vanished(outcome, caucus, known, cycle)
    await _archive(visit, candidates, cycle, today, client, summary)


async def _harvest_folder(
    visit: _Visit,
    folder: Folder,
    cycle: CaptureCycle,
    today: date,
    client: CaucusClient,
    summary: CaucusHarvestSummary,
) -> str:
    """Read one Archive folder and archive its finds before the next folder is asked, so a
    later failure can't cost them (#816). Returns what became of the folder: ``read`` only
    when its listing and every find in it are in hand."""
    try:
        candidates = await _internet_archive(client, visit.caucus, cycle, folder)
    except ArchiveBusy:
        return NOT_ASKED
    except (ValueError, httpx.HTTPError) as exc:
        reason = f"{folder.label}: {type(exc).__name__}: {exc}"
        _unreadable(visit.outcome, visit.caucus, reason)
        return BUSY if is_transient(exc) else REFUSED
    failures = await _archive(visit, candidates, cycle, today, client, summary)
    if not failures:
        return READ
    return BUSY if all(is_transient(exc) for exc in failures) else REFUSED


def _judge(visit: _Visit, cycle: CaptureCycle, today: date, known: FolderHistory | None) -> None:
    """Settle an Archive caucus once its folders are done: vanished, stale or deferred."""
    caucus, outcome = visit.caucus, visit.outcome
    states = {
        Folder(caucus.code, *map(int, label.split("/"))): state
        for label, state in outcome["folders"].items()
    }
    read = {folder.label for folder, state in states.items() if state == READ}
    if not outcome["discovered"] and read & visit.known.discovered_in:
        _vanished(outcome, caucus, visit.known, cycle)
    unread = [folder for folder, state in states.items() if state != READ]
    live = [folder for folder in unread if is_live(folder, today)]
    if known is None:
        # No history, no age: an unread folder alerts, never the other way.
        outcome["stale"] = bool(unread)
        outcome["days_unread"] = None if unread else 0
    else:
        outcome["days_unread"] = max((known.days_unread(f, today) for f in live), default=0)
        stale = [folder for folder in unread if known.is_stale(folder, today)]
        outcome["stale"] = bool(stale)
        unread = stale or unread
    outcome["alert_deferred"] = (
        bool(outcome["unreadable"]) and not outcome["stale"] and REFUSED not in states.values()
    )
    if outcome["stale"]:
        _log_stale(caucus, unread, today, known)
    elif outcome["alert_deferred"]:
        logger.info(
            "caucus_coc_alert_deferred",
            extra={
                "caucus": caucus.code,
                "days_unread": outcome["days_unread"],
                "alert_after_days": ALERT_AFTER_DAYS,
            },
        )


def _log_stale(
    caucus: Caucus, unread: list[Folder], today: date, known: FolderHistory | None
) -> None:
    """The alert itself. An ERROR, and ``unread`` and ``action`` first, each short enough to
    print whole: the failure email's subject is the first ERROR's first two fields (#656)."""
    oldest = max(unread, key=lambda f: known.days_unread(f, today) if known else 0)
    last = known.read.get(oldest) if known else None
    since = f"since {last.isoformat()}" if last else "yet" if known else "(history unknown)"
    logger.error(
        "caucus_coc_archive_stale",
        extra={
            "unread": f"Internet Archive: no {caucus.code} {oldest.label} {since}",
            "action": f"get it by browser, --caucus {caucus.code} --from-file",
            "caucus": caucus.code,
            "folders": [folder.label for folder in unread],
            "runbook": "docs/COMMANDS-CAUCUS.md",
        },
    )


async def _harvest_archive(
    visits: list[_Visit],
    cycle: CaptureCycle,
    today: date,
    client: CaucusClient,
    summary: CaucusHarvestSummary,
    known: FolderHistory | None,
) -> None:
    """SRC, HRC: every upload folder due, across both caucuses, in the order of
    :func:`~usa_wa_adapter_legislature.caucus.archive_turns.turns`."""
    by_code = {visit.caucus.code: visit for visit in visits}
    for folder in turns(by_code, cycle, today, known or FolderHistory()):
        visit = by_code[folder.code]
        visit.outcome["folders"][folder.label] = await _harvest_folder(
            visit, folder, cycle, today, client, summary
        )
    for visit in visits:
        _judge(visit, cycle, today, known)


async def harvest_caucus_raw(
    root: Path | str,
    *,
    caucuses: Iterable[Caucus] = CAUCUSES,
    cycle: CaptureCycle = CURRENT_CYCLE,
    today: date | None = None,
    dry_run: bool = False,
    history: Sequence[Mapping] | None = None,
) -> CaucusHarvestSummary:
    """Archive every new revision of each caucus's proposal for ``cycle``. Idempotent.

    ``history`` is this job's finished runs' counters, newest first
    (:func:`clearinghouse_core.runs.recent_counters`): when each Archive folder was last read
    and asked. ``None`` means unknown, and then an unread folder is an alert (#816)."""
    root = Path(root)
    today = today or _today()
    summary = CaucusHarvestSummary(
        biennium=cycle.biennium,
        today=today.isoformat(),
        dry_run=dry_run,
        root=str(root.resolve()),
    )
    if not cycle.recheck_open(today):
        summary.cycle_closed = True
        logger.warning(
            "caucus_coc_cycle_closed",
            extra={"biennium": cycle.biennium, "day_one": cycle.day_one.isoformat()},
        )
        return summary
    async with CaucusClient() as session:
        visits = [_Visit.start(root, caucus, cycle, summary) for caucus in caucuses]
        archive = [v for v in visits if v.caucus.route == ROUTE_INTERNET_ARCHIVE]
        for visit in visits:
            if visit not in archive:
                await _harvest_site(visit, cycle, today, session, summary)
        codes = [visit.caucus.code for visit in archive]
        known = (
            None if history is None else folder_history(history, codes, cycle, root=summary.root)
        )
        await _harvest_archive(archive, cycle, today, session, summary, known)
    logger.info(
        "caucus_coc_harvest_complete",
        extra={
            "biennium": cycle.biennium,
            "new_revisions": len(summary.new_revisions),
            "dry_run": dry_run,
            # Absolute: the default root is cwd-relative (the roster harvest's CR 1).
            "store": summary.root,
        },
    )
    return summary


@dataclass(frozen=True)
class CaucusFileResult:
    """What one operator-supplied file did."""

    caucus: str
    resource_id: str
    sha256: str
    unchanged: bool
    dry_run: bool


def _stated_host(source_url: str) -> str:
    parts = urlsplit(source_url.strip())
    host = parts.hostname or ""
    if host in {"web.archive.org", "web-beta.archive.org"}:
        snapshot = _IA_ORIGINAL.match(parts.path)
        if snapshot:
            host = urlsplit(snapshot["original"]).hostname or ""
    return host.removeprefix("www.")


def _sniff(body: bytes) -> str | None:
    if body.startswith(b"%PDF-"):
        return "application/pdf"
    if body.lstrip()[:1] == b"<":
        return "text/html"
    return None


def ingest_caucus_file(
    root: Path | str,
    *,
    caucus: Caucus,
    path: Path | str,
    source_url: str,
    seen_on: date | None = None,
    expected_sha256: str | None = None,
    today: date | None = None,
    dry_run: bool = False,
    cycle: CaptureCycle = CURRENT_CYCLE,
) -> CaucusFileResult:
    """Archive a caucus document an operator handed over, under the id a fetch would use.

    ``source_url`` must be on the caucus's own site, or an Archive copy of a URL there: a
    file stated against another caucus's site is refused before anything is read into the
    store. Bytes the store already holds for that document write nothing. Raises
    ``ValueError`` (nothing written) on a host mismatch, an empty file, a digest mismatch or
    a ``seen_on`` after today.
    """
    host = _stated_host(source_url)
    if host != caucus.host:
        raise ValueError(f"{source_url!r} is not on {caucus.host} ({caucus.code})")
    body = Path(path).read_bytes()
    if not body:
        raise ValueError(f"{path}: the file is empty")
    sha = hashlib.sha256(body).hexdigest()
    if expected_sha256 is not None and expected_sha256.strip().lower() != sha:
        raise ValueError(f"the file's sha256 is {sha}, not the stated {expected_sha256}")
    document = document_path(source_url)
    store = RawStore(root, caucus.slug)
    known = _Known.load(store, cycle.biennium)
    if sha in known.digests.get(document, ()):
        return CaucusFileResult(
            caucus.code, known.resource_ids[(document, sha)], sha, unchanged=True, dry_run=dry_run
        )
    today = today or _today()
    if seen_on is not None and seen_on > today:
        # CR 3: the role build reads this date as when the proposal stood.
        raise ValueError(f"seen_on {seen_on} is after today, {today}")
    resource_id = coc_resource_id(cycle.biennium, seen_on or today, sha, document)
    if not dry_run:
        ingest_operator_file(
            store,
            resource_id,
            path,
            stated_url=source_url,
            content_type=_sniff(body),
            expected_sha256=sha,
        )
    logger.info(
        "caucus_coc_operator_file",
        extra={
            "caucus": caucus.code,
            "resource_id": resource_id,
            "sha256": sha,
            "dry_run": dry_run,
        },
    )
    return CaucusFileResult(caucus.code, resource_id, sha, unchanged=False, dry_run=dry_run)


#: An email's stated name: a digest of its Message-ID, which is per recipient (#704).
EMAIL_URN_PREFIX = "urn:usa-wa:message-id-sha256:"

#: What every caucus document in this store is: officers proposed before the chamber votes.
STAGE_PROPOSED = "proposed"


def _links_to(host: str, linked: str) -> bool:
    return linked == host or linked.endswith(f".{host}")


def _check_caucus(caucus: Caucus, email: VerifiedEmail) -> None:
    """The body, unchanged since the legislature sent it, links to this caucus's site and
    to no other caucus's. The list headers can't say: a mailing list replaces them."""
    if not any(_links_to(caucus.host, linked) for linked in email.linked_hosts):
        raise ValueError(f"the message links to no page on {caucus.host} ({caucus.code})")
    others = sorted(
        other.host
        for other in CAUCUSES
        if other is not caucus and any(_links_to(other.host, h) for h in email.linked_hosts)
    )
    if others:
        raise ValueError(f"the message links to {others} as well as {caucus.host}")


def _email_extra(email: VerifiedEmail) -> dict:
    return {
        "stage": STAGE_PROPOSED,
        "email_subject": email.subject,
        "email_date": email.sent_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "email_from_domain": email.from_domain,
        "message_id_sha256": email.message_id_sha256,
        "dkim_domain": email.dkim_domain,
        "dkim_selector": email.dkim_selector,
        "verified_by": "arc",
        "arc_sealer": email.arc_sealer,
        "arc_key": f"{email.arc_selector}._domainkey.{email.arc_sealer}",
        "arc_key_sha256": email.arc_key_sha256,
        "arc_instances": email.arc_instances,
        "govdelivery_accounts": list(email.govdelivery_accounts),
    }


def ingest_caucus_email(
    root: Path | str,
    *,
    caucus: Caucus,
    path: Path | str,
    arc_key_path: Path | str,
    seen_on: date | None = None,
    today: date | None = None,
    dry_run: bool = False,
    cycle: CaptureCycle = CURRENT_CYCLE,
) -> CaucusFileResult:
    """Archive a caucus slate an operator handed over as an email (#704).

    Verified by its ARC chain under the key recorded at ``arc_key_path``, then archived
    reduced to its signed headers. ``seen_on`` defaults to the day it was sent. Raises
    ``ValueError`` (nothing written) on a message that doesn't verify, one that isn't this
    caucus's, or a ``seen_on`` after today. A message the store already holds writes nothing.
    """
    email = verify_legislature_email(Path(path).read_bytes(), Path(arc_key_path).read_bytes())
    _check_caucus(caucus, email)
    sha = hashlib.sha256(email.archived).hexdigest()
    document = f"email/{email.message_id_sha256[:16]}"
    store = RawStore(root, caucus.slug)
    known = _Known.load(store, cycle.biennium)
    if sha in known.digests.get(document, ()):
        return CaucusFileResult(
            caucus.code, known.resource_ids[(document, sha)], sha, unchanged=True, dry_run=dry_run
        )
    today = today or _today()
    seen = seen_on or email.sent_at.date()
    if seen > today:
        raise ValueError(f"seen_on {seen} is after today, {today}")
    resource_id = coc_resource_id(cycle.biennium, seen, sha, document)
    if not dry_run:
        ingest_operator_bytes(
            store,
            resource_id,
            email.archived,
            stated_url=f"{EMAIL_URN_PREFIX}{email.message_id_sha256}",
            content_type="message/rfc822",
            expected_sha256=sha,
            extra=_email_extra(email),
        )
    logger.info(
        "caucus_coc_operator_email",
        extra={
            "caucus": caucus.code,
            "resource_id": resource_id,
            "sha256": sha,
            "dry_run": dry_run,
        },
    )
    return CaucusFileResult(caucus.code, resource_id, sha, unchanged=False, dry_run=dry_run)


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--caucus",
        action="append",
        choices=sorted(CAUCUS_BY_CODE),
        help="A caucus to visit (repeatable; default all four). Exactly one with --from-file.",
    )
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--pause-seconds",
        type=float,
        default=None,
        help=(
            "min interval between two requests to one host (sets the per-host limiters); unset "
            "leaves the value seeded from USA_WA_CAUCUS_MIN_REQUEST_INTERVAL "
            f"(default {DEFAULT_CAUCUS_MIN_REQUEST_INTERVAL})"
        ),
    )
    handover = parser.add_argument_group("operator-supplied file")
    handover.add_argument("--from-file", default=None, help="A document handed over by hand.")
    handover.add_argument(
        "--source-url", default=None, help="Where the file came from: the caucus site's URL."
    )
    handover.add_argument("--sha256", default=None, help="The digest it came with, if any.")
    handover.add_argument(
        "--seen-on",
        type=date.fromisoformat,
        default=None,
        help=(
            "When the document was first seen published, YYYY-MM-DD (default today; for "
            "--from-email, the day it was sent)."
        ),
    )
    mail = parser.add_argument_group("operator-supplied email (#704)")
    mail.add_argument(
        "--from-email",
        default=None,
        help="A slate sent as an email: the original .eml, never a rendering.",
    )
    mail.add_argument(
        "--arc-key-file",
        default=None,
        help="The ARC sealer's DKIM TXT record, recorded once (docs/research/cassettes/704/).",
    )


def _config_error(message: str) -> JobResult:
    logger.error("caucus_coc_config_error", extra={"detail": message})
    return JobResult.failed({"error": message}, exit_code=EXIT_CONFIG)


def _file_job(ctx: JobContext, root: Path) -> JobResult:
    args = ctx.args
    if not args.from_file or not args.source_url or len(args.caucus or ()) != 1:
        return _config_error(
            "--from-file needs --source-url and exactly one --caucus; --source-url, --sha256 "
            "and --seen-on mean nothing without --from-file"
        )
    try:
        result = ingest_caucus_file(
            root,
            caucus=CAUCUS_BY_CODE[args.caucus[0]],
            path=Path(args.from_file),
            source_url=args.source_url,
            seen_on=args.seen_on,
            expected_sha256=args.sha256,
            today=_today(),
            dry_run=ctx.dry_run,
        )
    except (ValueError, OSError) as exc:
        return _config_error(str(exc))
    return JobResult.ok(result)


def _email_job(ctx: JobContext, root: Path) -> JobResult:
    args = ctx.args
    complete = args.from_email and args.arc_key_file and len(args.caucus or ()) == 1
    if not complete or args.from_file or args.source_url or args.sha256:
        return _config_error(
            "--from-email needs --arc-key-file and exactly one --caucus, and takes no "
            "--from-file, --source-url or --sha256"
        )
    try:
        result = ingest_caucus_email(
            root,
            caucus=CAUCUS_BY_CODE[args.caucus[0]],
            path=Path(args.from_email),
            arc_key_path=Path(args.arc_key_file),
            seen_on=args.seen_on,
            today=_today(),
            dry_run=ctx.dry_run,
        )
    except (ValueError, OSError) as exc:
        return _config_error(str(exc))
    return JobResult.ok(result)


async def _harvest_job(ctx: JobContext) -> JobResult:
    """The re-check, or one operator-supplied file or email. Degraded on an operator
    condition only."""
    args = ctx.args
    if args.pause_seconds is not None:
        configure_caucus_rate_limit(args.pause_seconds)
    root = Path(args.root) if args.root else get_raw_root()
    if args.from_email or args.arc_key_file:
        return _email_job(ctx, root)
    if args.from_file or args.source_url or args.sha256 or args.seen_on:
        return _file_job(ctx, root)
    caucuses = tuple(CAUCUS_BY_CODE[code] for code in args.caucus) if args.caucus else CAUCUSES
    summary = await harvest_caucus_raw(
        root,
        caucuses=caucuses,
        today=_today(),
        dry_run=ctx.dry_run,
        history=await _history(ctx),
    )
    return JobResult.degraded(summary) if summary.degraded else JobResult.ok(summary)


async def _history(ctx: JobContext) -> list[dict] | None:
    """This job's own finished runs' counters, newest first, from the ledger (#708).

    ``None`` (no alert deferred) when the ledger is switched off, since its rows are then
    stale, or can't be read. Read in a session of its own: a failed query must not poison
    the job's transaction.
    """
    if os.environ.get(LEDGER_ENV) == "0":
        logger.warning("caucus_coc_history_unknown", extra={"detail": f"{LEDGER_ENV}=0"})
        return None
    try:
        async with ctx.require_session_factory()() as session:
            return await recent_counters(session, JOB_SLUG, limit=HISTORY_RUNS)
    except Exception as exc:  # the ledger is best-effort: unread means alert, never fail
        logger.warning(
            "caucus_coc_history_unknown", extra={"detail": f"{type(exc).__name__}: {exc}"}
        )
        return None


def main(argv: list[str] | None = None) -> int:
    """Archive the caucus proposals into the raw store.

    Exit ``0`` clean, new revisions included · ``1`` failed · ``2`` config (an incomplete or
    refused ``--from-file`` or ``--from-email``) · ``4``
    (:data:`~clearinghouse_core.job.EXIT_DEGRADED`) a caucus unreadable, stale or
    vanished, or the cycle closed.
    """
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.caucus.raw_harvest",
        description=(
            "Archive each caucus's Committee-on-Committees proposal, and every revision, into "
            "the raw file store (#647)."
        ),
        extra_args=_add_args,
        dry_run_help="discover and fetch, write nothing",
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
