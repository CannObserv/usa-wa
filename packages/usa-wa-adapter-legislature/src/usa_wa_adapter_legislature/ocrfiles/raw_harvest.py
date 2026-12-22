"""The OCR Phase A harvest (#761): the paced backfill and the nightly refresh, into raw/.

    python -m usa_wa_adapter_legislature.ocrfiles.raw_harvest [--mode refresh|backfill]
        [--code rcw|wac ...] [--max-requests N] [--budget-minutes M] [--backfill-limit N]
        [--root PATH] [--pause-seconds S]

**One planner, two modes.** Both read what the raw store holds
(:class:`~usa_wa_adapter_legislature.ocrfiles.snapshot.CodeState`) and ask only for what it
lacks, in the spec's order (§ Harvest and refresh):

1. **every code's publish-info**, first and conditional: a 304 on a quiet day. Both codes are
   probed before anything else, so a cap never starves a probe;
2. then per code, against the current publication (its *anchor*: the first fetch of the
   publish-info wire's bytes): the **root listing**, then **every title listing**, then
   **every title digest**, then **every chapter digest**.

A listing is asked again once the anchor has moved past it (listings carry no validators, so
always in full). A digest is asked when it was never fetched (unconditionally), or when nothing
has confirmed it since the anchor (conditionally, with the held wire's validators): **until a
code's directory dates are proven** (:data:`PROVEN_DIRECTORY_DATES`), that is the sweep of every
digest that completes a snapshot at a currency change. Once proven, a digest whose listing date
hasn't moved since it was last confirmed needs no request. Each sweep's results are counted
against the listing dates, the measurement that proves them (``sweep`` in the summary).

- **backfill** (``usa-wa-ocrfiles-backfill.timer``, ``--max-requests 1600``): the bulk. Resumable,
  since the store is the plan.
- **refresh** (the nightly stage, the default, ``--max-requests 600``): the same planner,
  capped to fit the nightly's 30-minute bound (brief review, item 4). It only probes while
  the backfill unit runs or pauses (it asked anything within :data:`BACKFILL_RETIRED_HOURS`,
  read from each entry's ``mode``), so the two never share a day and a skipped run or a pause
  is no hand-over (review rounds 3 and 4); and while a code's backfill is outstanding (no root
  that reads, or more than :data:`BACKFILL_LIMIT` resources never fetched): the bulk is the
  backfill unit's (brief review, item 5). Outstanding before the backfill ever ran is the
  wait for its window; outstanding after it retired is ``stranded``, and degrades the run:
  re-enable the timer.

**One day's cap over both** (review finding 3): no run takes the UTC day's requests to the
host, both codes and both modes together, past :data:`DAILY_CAP`, the approved per-night cap,
probes included. The day's count is read from the manifests, so a restored store keeps it. The
nightly's refresh (08:00 UTC) and the backfill (12:15 UTC) share one day.

**Recorded entry by entry, never through** :func:`~clearinghouse_core.rawstore.record_fetch`:
it carries no ``extra``, and the validators live there (spec § Validators and 304s). A 200
records the bytes with ``etag``/``last_modified`` and the ``listed_modified`` its listing
showed; a 304 records ``skipped`` with ``not_modified``; a failure records ``err`` and is asked
again next run. A digest the server answers 404 for is ``absent`` (``err`` with ``absent``):
every run that finds it is degraded, and a second, in a later run, settles it until the next
publication (review finding 2; one answer could be a burst over a whole subtree). A probe is
conditional only when the held publish-info wire reads (finding 1). A root listing naming no
title is unreadable; a title listing naming nothing is too, until the same bytes come twice
since the anchor: a title with nothing in it, ``empty_titles`` (finding 4). No resource is
asked twice in one run. Manifests close every :data:`CHUNK` entries, so a crash loses little.

**One job on the host at a time.** The refresh and the backfill share one ``flock``
(:func:`lock_path`). A refresh that finds it held skips (exit 0, logged); a backfill fails.

Exit ``0``: complete, paused at a cap or the budget, or deferred to the backfill. Exit ``4``
(:data:`~clearinghouse_core.job.EXIT_DEGRADED`): a probe failed or was unreadable, a listing was
unreadable, or a fetch failed (each is asked again next run), or a digest was found absent.
Exit ``1``: a backfill found the lock held, or a crash.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import (
    PROVENANCE_FETCHED,
    PROVENANCE_KEY,
    RawRun,
    RawStore,
    get_raw_root,
)
from usa_wa_adapter_legislature.committee_actions.raw_backfill import exclusive_lock
from usa_wa_adapter_legislature.ocrfiles.coverage import (
    OCR_CODE_BY_CITE,
    OCR_CODES,
    STATUTE,
    OcrCode,
)
from usa_wa_adapter_legislature.ocrfiles.digest import parse_digest
from usa_wa_adapter_legislature.ocrfiles.listing import (
    ListingEntry,
    TitleContents,
    UnreadableListing,
    digest_url,
    parse_listing,
    root_titles,
    title_contents,
)
from usa_wa_adapter_legislature.ocrfiles.publish_info import (
    UnreadablePublishInfo,
    parse_publish_info,
)
from usa_wa_adapter_legislature.ocrfiles.resources import (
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
from usa_wa_adapter_legislature.ocrfiles.snapshot import (
    ABSENT_KEY,
    ATTEMPT_ABSENT,
    ATTEMPT_ERR,
    ATTEMPT_NOT_MODIFIED,
    ATTEMPT_OK,
    ATTEMPT_UNREADABLE,
    LISTED_MODIFIED_KEY,
    MODE_KEY,
    NOT_MODIFIED_KEY,
    REQUESTS_KEY,
    UNREADABLE_KEY,
    Anchor,
    Attempt,
    CodeState,
    History,
)
from usa_wa_adapter_legislature.ocrfiles.transport import (
    DEFAULT_OCRFILES_MIN_REQUEST_INTERVAL,
    FETCHED_NOT_MODIFIED,
    OcrFetched,
    OcrFilesClient,
    RequestLimitReached,
    configure_ocrfiles_rate_limit,
)

logger = get_logger(__name__)

#: Stable ledger identity (#178), both modes: each run's counters name its ``mode``.
JOB_SLUG = "ocrfiles-raw-harvest"

MODE_REFRESH = "refresh"
MODE_BACKFILL = "backfill"

#: Requests per run. The backfill's is the approved per-night cap (2026-12-22); the refresh's
#: keeps the nightly inside its ``TimeoutStartSec=1800`` (~11 minutes at a second apiece).
DEFAULT_MAX_REQUESTS = {MODE_REFRESH: 600, MODE_BACKFILL: 1600}

#: Minutes per run, the other bound. The refresh's keeps the nightly (about 7 minutes, bounded
#: at 30) clear even when transient retries (30 s, then 90 s each) slow the host; the
#: backfill's fits its unit's TimeoutStartSec.
DEFAULT_BUDGET_MINUTES = {MODE_REFRESH: 12.0, MODE_BACKFILL: 50.0}

#: Requests a UTC day to the host, both codes and both modes: the approved per-night cap
#: (2026-12-22). Each run takes at most what the day has left.
DAILY_CAP = 1600

#: More resources never fetched than this is a backfill's worth, left to the backfill unit; a
#: handful (the chapters a publication adds) is the refresh's.
BACKFILL_LIMIT = 100

#: Hours since the backfill unit last asked anything after which it counts as retired, and the
#: refresh takes over: ten days, past a skipped run or a pause (the 01-08 to 01-14 freeze is
#: seven), at the cost of a ten-day wait once the timer is disabled (review round 4).
BACKFILL_RETIRED_HOURS = 240

#: 404s in a row, in separate runs since the anchor, that settle a digest absent for its
#: publication.
ABSENT_SETTLES = 2

#: The codes whose directory dates are proven a change signal: two currency changes whose sweep
#: found no changed digest the listing dates missed (spec § Harvest and refresh). Empty until
#: measured; a later change adds a code beside its coverage claim.
PROVEN_DIRECTORY_DATES: frozenset[str] = frozenset()

#: Entries per manifest: a crash loses at most this many records (the objects stay).
CHUNK = 50

#: The ``flock`` the refresh and the backfill share, in the statute store's directory.
LOCK_NAME = ".ocrfiles.lock"

PROBE_OK = "ok"
PROBE_NOT_MODIFIED = "not-modified"
PROBE_FAILED = "failed"
PROBE_UNREADABLE = "unreadable"

DEFERRED_TO_BACKFILL = "the backfill is outstanding"
DEFERRED_BACKFILL_RUNNING = "the backfill is running"

_NEED_NEW = "new"
_NEED_CONFIRM = "confirm"


def lock_path(root: Path | str) -> Path:
    """The one lock both modes take."""
    return RawStore(root, STATUTE.slug).source_dir / LOCK_NAME


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _stamp(at: datetime) -> str:
    """A manifest's ``fetched_at`` form, for comparing against one."""
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class _CapReached(Exception):
    """The run's request cap is spent: stop, resumable."""


@dataclass
class OcrHarvestSummary:
    """One run. ``codes[cite]`` carries the probe's answer, the currency, the counters, and
    whether the code's snapshot at its current publication is ``complete``."""

    mode: str
    max_requests: int
    daily_cap: int = DAILY_CAP
    #: The day's requests before this run, both codes.
    daily_used: int = 0
    requests: int = 0
    paused: str | None = None
    lock_held: bool = False
    codes: dict[str, dict] = field(default_factory=dict)

    @property
    def degraded(self) -> bool:
        """A probe failed or unreadable, a listing unreadable, a fetch failed, a digest found
        absent, a digest whose newest answer doesn't read, or a code stranded."""
        return any(
            out["probe"] in (PROBE_FAILED, PROBE_UNREADABLE)
            or out["unreadable"]
            or out["errors"]
            or out["absent"]
            or out["unparsed"]
            or out["stranded"]
            for out in self.codes.values()
        )


def _outcome() -> dict[str, Any]:
    return {
        "probe": None,
        "currency_date": None,
        "wsr_issue": None,
        "anchor_at": None,
        "deferred": None,
        "stranded": False,
        "fetched": 0,
        "new": 0,
        "not_modified": 0,
        "errors": 0,
        "error_ids": [],
        "unreadable": [],
        "absent": [],
        "absent_held": [],
        "unparsed": [],
        "empty_titles": [],
        "titles": 0,
        "chapters": 0,
        "outstanding": None,
        "complete": False,
        "sweep": {"changed_listed": 0, "changed_unlisted": 0, "unchanged_moved": 0, "unchanged": 0},
    }


class _Recorder:
    """One code's manifests, opened lazily and closed every :data:`CHUNK` entries."""

    def __init__(self, store: RawStore) -> None:
        self.store = store
        self._run: RawRun | None = None
        self._count = 0

    def run(self) -> RawRun:
        if self._run is None:
            self._run = self.store.open_run()
        self._count += 1
        return self._run

    def roll(self) -> None:
        if self._count >= CHUNK:
            self.close()

    def close(self) -> None:
        if self._run is not None:
            self._run.close()
            self._run = None
            self._count = 0


class _CodeHarvest:
    """One code's run: the probe, then the planner's requests in order."""

    def __init__(
        self,
        root: Path,
        code: OcrCode,
        client: OcrFilesClient,
        *,
        mode: str,
        state: CodeState,
        limit_reason: str,
        recorded_at: Callable[[], datetime] | None,
        out: dict[str, Any],
        over_budget: Callable[[], str | None],
    ) -> None:
        self.code = code
        self.client = client
        self.mode = mode
        #: Why the client's limit is what it is: the day's cap or the run's.
        self.limit_reason = limit_reason
        self.recorded_at = recorded_at
        self.over_budget = over_budget
        self.out = out
        self.store = RawStore(root, code.slug)
        self.state = state
        self.recorder = _Recorder(self.store)
        #: Resources asked this run: none is asked twice.
        self.asked: set[str] = set()

    # -- requests ---------------------------------------------------------------------------

    async def _get(
        self,
        rid: str,
        url: str,
        *,
        listed: str | None,
        conditional: bool,
        absent_ok: bool = False,
        check: Callable[[bytes], str | None] | None = None,
    ) -> OcrFetched | None:
        """GET one resource and record the answer, with the requests it took; ``None`` when it
        failed. With ``absent_ok`` (a digest), a 404 is recorded ``absent`` rather than failed;
        a 200 that ``check`` finds wrong is recorded ``err``, its bytes kept, and unreadable."""
        limit = self.client.limit
        if limit is not None and self.client.requests >= limit:
            raise _CapReached(self.limit_reason)
        if (spent := self.over_budget()) is not None:
            raise _CapReached(spent)
        self.asked.add(rid)
        held = self.state.history(rid).newest_ok if conditional else None
        before = self.client.requests
        try:
            fetched = await self.client.get(
                url,
                etag=held.etag if held else None,
                last_modified=held.last_modified if held else None,
            )
        except RequestLimitReached as exc:  # mid-retry: a pause, recorded for the day's count
            extra = {
                "error": f"paused mid-retry: {exc}",
                REQUESTS_KEY: self.client.requests - before,
            }
            self._record(rid, None, url=url, status="err", listed=listed, extra=extra)
            raise _CapReached(self.limit_reason) from exc
        except (httpx.HTTPError, ValueError) as exc:
            detail = f"{type(exc).__name__}: {exc}"
            sent = self.client.requests - before
            if absent_ok and _is_404(exc):
                logger.warning("ocrfiles_absent", extra={"resource_id": rid, "url": url})
                extra = {"error": detail, ABSENT_KEY: True, REQUESTS_KEY: sent}
                self._record(rid, None, url=url, status="err", listed=listed, extra=extra)
                self.out["absent"].append(rid)
                return None
            logger.warning("ocrfiles_fetch_failed", extra={"resource_id": rid, "detail": detail})
            extra = {"error": detail, REQUESTS_KEY: sent}
            self._record(rid, None, url=url, status="err", listed=listed, extra=extra)
            self.out["errors"] += 1
            self.out["error_ids"].append(rid)
            return None
        extra = {
            PROVENANCE_KEY: PROVENANCE_FETCHED,
            REQUESTS_KEY: self.client.requests - before,
            **fetched.validators,
        }
        wrong = check(fetched.wire) if check and fetched.status != FETCHED_NOT_MODIFIED else None
        if wrong is not None:
            logger.warning("ocrfiles_unreadable", extra={"resource_id": rid, "detail": wrong})
            extra["error"] = wrong
            extra[UNREADABLE_KEY] = True
            self._record(
                rid, fetched.wire, url=fetched.url, status="err", listed=listed, extra=extra
            )
            self.out["unreadable"].append(f"{rid}: {wrong} ({fetched.url})")
            return None
        if fetched.status == FETCHED_NOT_MODIFIED:
            extra[NOT_MODIFIED_KEY] = True
            self._record(rid, None, url=fetched.url, status="skipped", listed=listed, extra=extra)
            self.out["not_modified"] += 1
        else:
            self._record(
                rid,
                fetched.wire,
                url=fetched.url,
                status="ok",
                listed=listed,
                extra=extra,
                content_type=fetched.content_type,
            )
            self.out["fetched"] += 1
        return fetched

    def _record(
        self,
        rid: str,
        wire: bytes | None,
        *,
        url: str,
        status: str,
        listed: str | None,
        extra: dict[str, Any],
        content_type: str | None = None,
    ) -> None:
        if listed is not None:
            extra[LISTED_MODIFIED_KEY] = listed
        extra[MODE_KEY] = self.mode
        fetch = self.recorder.run().record(
            rid,
            wire,
            url=url,
            status=status,
            content_type=content_type,
            extra=extra,
            fetched_at=self.recorded_at() if self.recorded_at else None,
        )
        kind = {"ok": ATTEMPT_OK, "skipped": ATTEMPT_NOT_MODIFIED, "err": ATTEMPT_ERR}[status]
        if extra.get(ABSENT_KEY):
            kind = ATTEMPT_ABSENT
        elif extra.get(UNREADABLE_KEY):
            kind = ATTEMPT_UNREADABLE
        self.state.add(
            Attempt(
                resource_id=rid,
                fetched_at=fetch.fetched_at,
                status=kind,
                sha256=fetch.sha256,
                url=url,
                etag=extra.get("etag"),
                last_modified=extra.get("last_modified"),
                listed_modified=listed,
                mode=self.mode,
            )
        )
        self.recorder.roll()

    # -- the probe --------------------------------------------------------------------------

    async def probe(self) -> Anchor | None:
        """The publish-info's conditional GET; the anchor it leaves, or ``None``."""
        rid = publish_id(self.code.cite)
        fetched = await self._get(
            rid, self.code.publish_url, listed=None, conditional=self._held_publish_reads(rid)
        )
        if fetched is None:
            self.out["probe"] = PROBE_FAILED
            return None
        if fetched.status == FETCHED_NOT_MODIFIED:
            self.out["probe"] = PROBE_NOT_MODIFIED
        else:
            try:
                parse_publish_info(fetched.wire or b"")
            except UnreadablePublishInfo as exc:
                self.out["probe"] = PROBE_UNREADABLE
                self.out["unreadable"].append(f"{rid}: {exc}")
                logger.warning(
                    "ocrfiles_unreadable", extra={"resource_id": rid, "detail": str(exc)}
                )
                return None
            self.out["probe"] = PROBE_OK
        anchor = self.state.anchor()
        if anchor is not None:
            self.out["anchor_at"] = anchor.at
            self.out["currency_date"] = anchor.info.currency_date.isoformat()
            self.out["wsr_issue"] = anchor.info.wsr_issue
        return anchor

    def _held_publish_reads(self, rid: str) -> bool:
        """Whether the held publish-info wire reads. Its validators would answer the same
        unreadable bytes with a quiet 304 (review finding 1), so only then is the probe
        conditional."""
        held = self.state.history(rid).newest_ok
        if held is None:
            return False
        try:
            parse_publish_info(self.state.wire(held))
        except UnreadablePublishInfo:
            return False
        return True

    # -- listings ---------------------------------------------------------------------------

    def _held_listing(self, rid: str, since: str | None) -> list[ListingEntry] | None:
        """The newest ok listing wire (fetched at or after ``since``, when given), read; ``None``
        when there is none, the newest doesn't read as a listing, or it names nothing: a root
        without a title, a title without a digest or a chapter (review finding 4)."""
        held = self.state.history(rid).newest_ok
        if held is None or (since is not None and held.fetched_at < since):
            return None
        try:
            entries = parse_listing(self.state.wire(held), held.url)
        except UnreadableListing:
            return None
        return entries if self._names_something(rid, entries, since) else None

    def _newest_readable_listing(self, rid: str) -> list[ListingEntry] | None:
        """The newest ok listing wire that reads and names something, at any time: one error
        page doesn't hand a code back to the backfill (review round 3)."""
        for attempt in reversed(self.state.history(rid).attempts):
            if attempt.status != ATTEMPT_OK:
                continue
            try:
                entries = parse_listing(self.state.wire(attempt), attempt.url)
            except UnreadableListing:
                continue
            if self._names_something(rid, entries, None):
                return entries
        return None

    def _names_something(self, rid: str, entries: list[ListingEntry], since: str | None) -> bool:
        """A root names a title; a title a digest or a chapter, or said it has none twice."""
        resource = parse_resource_id(rid)
        if resource.kind == KIND_ROOT:
            return bool(root_titles(entries, self.code.label))
        if resource.kind == KIND_TITLE:
            contents = title_contents(entries, self.code.label, resource.number)
            if contents.digest is not None or contents.chapters:
                return True
            return self._said_twice(rid, since)
        return True

    def _said_twice(self, rid: str, since: str | None) -> bool:
        """Whether the two newest ok wires (the newest fetched since ``since``) are the same
        bytes: the same empty listing twice is a title with nothing in it, and stays one at
        the next publication (review round 5); a blink empty after chapters is not (rounds 6
        and 7: only the newest two answers decide)."""
        oks = [a for a in self.state.history(rid).attempts if a.status == ATTEMPT_OK]
        if len(oks) < 2 or (since is not None and oks[-1].fetched_at < since):
            return False
        return oks[-1].sha256 == oks[-2].sha256

    async def _listing(
        self, rid: str, url: str, anchor: Anchor, *, listed: str | None
    ) -> list[ListingEntry] | None:
        """The listing as of ``anchor``: held, or fetched now."""
        entries = self._held_listing(rid, anchor.at)
        if entries is not None or rid in self.asked:
            return entries
        if await self._get(rid, url, listed=listed, conditional=False) is None:
            return None
        entries = self._held_listing(rid, anchor.at)
        if entries is None:
            self.out["unreadable"].append(
                f"{rid}: not a directory listing, or one naming nothing ({url})"
            )
            logger.warning("ocrfiles_unreadable", extra={"resource_id": rid, "url": url})
        return entries

    # -- digests ----------------------------------------------------------------------------

    def _need(self, rid: str, listed: str, anchor: Anchor) -> str | None:
        history = self.state.history(rid)
        if _settled(history, anchor.at):
            return None
        if history.newest_ok is None:
            return _NEED_NEW
        if history.confirmed_since(anchor.at):
            return None
        confirmed = history.newest_confirmation
        if self.code.cite in PROVEN_DIRECTORY_DATES and confirmed.listed_modified == listed:
            return None
        return _NEED_CONFIRM

    async def _digest(self, rid: str, entry: ListingEntry, anchor: Anchor) -> None:
        need = self._need(rid, entry.modified, anchor)
        if need is None or rid in self.asked:
            return
        history = self.state.history(rid)
        before = history.newest_ok
        was_listed = history.newest_confirmation.listed_modified if before else None
        fetched = await self._get(
            rid,
            digest_url(entry),
            listed=entry.modified,
            conditional=need == _NEED_CONFIRM,
            absent_ok=True,
            check=self._not_a_digest,
        )
        if fetched is None:
            return
        if need == _NEED_NEW:
            self.out["new"] += 1
            return
        changed = self.state.history(rid).newest_ok.sha256 != before.sha256
        moved = was_listed != entry.modified
        if changed:
            key = "changed_listed" if moved else "changed_unlisted"
        else:
            key = "unchanged_moved" if moved else "unchanged"
        self.out["sweep"][key] += 1
        if changed and not moved:
            logger.info("ocrfiles_changed_unlisted", extra={"resource_id": rid})

    def _not_a_digest(self, wire: bytes) -> str | None:
        """Why a 200 is no digest (an error page served whole), or ``None`` (review round 5)."""
        return None if parse_digest(wire, self.code.label).readable else "not a digest"

    # -- the plan ---------------------------------------------------------------------------

    def never_fetched(self) -> int | None:
        """Resources the newest listings name that were never fetched; ``None`` when the root
        never was."""
        cite, label = self.code.cite, self.code.label
        root = self._newest_readable_listing(root_id(cite))
        if root is None:
            return None
        count = 0
        for title, _entry in root_titles(root, label):
            entries = self._newest_readable_listing(title_listing_id(cite, title))
            if entries is None:
                count += 1
                continue
            contents = title_contents(entries, label, title)
            rids = [chapter_digest_id(cite, c) for c, _ in contents.chapters]
            if contents.digest is not None:
                rids.append(title_digest_id(cite, title))
            count += sum(self._never_fetched(r) for r in rids)
        return count

    def _never_fetched(self, rid: str) -> bool:
        """No ok wire, not settled absent (review round 5), and not fallen back (rounds 8 to
        11: one unreadable answer is no fetch)."""
        history = self.state.history(rid)
        return (
            history.newest_ok is None
            and not _settled(history, "")
            and not _fell_back(rid, history, "")
        )

    async def work(self, anchor: Anchor) -> None:
        """Root, title listings, title digests, then chapter digests, as of ``anchor``."""
        cite, label = self.code.cite, self.code.label
        root = await self._listing(root_id(cite), self.code.root_url, anchor, listed=None)
        if root is None:
            return
        listings: dict[str, TitleContents] = {}
        for title, entry in root_titles(root, label):
            rid = title_listing_id(cite, title)
            entries = await self._listing(rid, entry.href, anchor, listed=entry.modified)
            if entries is not None:
                listings[title] = title_contents(entries, label, title)
        for title, contents in listings.items():
            if contents.digest is not None:
                await self._digest(title_digest_id(cite, title), contents.digest, anchor)
        for contents in listings.values():
            for chapter, entry in contents.chapters:
                await self._digest(chapter_digest_id(cite, chapter), entry, anchor)

    def tally(self, anchor: Anchor | None) -> None:
        """What stands between the current publication and a complete snapshot."""
        if anchor is None:
            return
        cite, label = self.code.cite, self.code.label
        root = self._held_listing(root_id(cite), anchor.at)
        if root is None:
            self.out["outstanding"] = None
            return
        outstanding = 0
        titles = root_titles(root, label)
        self.out["titles"] = len(titles)
        for title, _entry in titles:
            entries = self._held_listing(title_listing_id(cite, title), anchor.at)
            if entries is None:
                outstanding += 1
                continue
            contents = title_contents(entries, label, title)
            if contents.digest is None and not contents.chapters:
                self.out["empty_titles"].append(title)
            self.out["chapters"] += len(contents.chapters)
            pairs = [(chapter_digest_id(cite, c), e) for c, e in contents.chapters]
            if contents.digest is not None:
                pairs.append((title_digest_id(cite, title), contents.digest))
            for r, e in pairs:
                history = self.state.history(r)
                if _answers_unread(history, anchor.at):
                    self.out["unparsed"].append(r)  # loud, asked or not (review round 10)
                if self._need(r, e.modified, anchor) is None:
                    continue
                if not _fell_back(r, history, anchor.at):
                    outstanding += 1
            self.out["absent_held"] += [
                r for r, _ in pairs if _settled(self.state.history(r), anchor.at)
            ]
        self.out["outstanding"] = outstanding
        self.out["complete"] = outstanding == 0

    def close(self) -> None:
        self.recorder.close()


async def harvest_ocrfiles_raw(
    root: Path | str,
    *,
    mode: str = MODE_REFRESH,
    codes: Sequence[OcrCode] = OCR_CODES,
    max_requests: int | None = None,
    budget_minutes: float | None = None,
    backfill_limit: int = BACKFILL_LIMIT,
    daily_cap: int = DAILY_CAP,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = _utc_now,
    recorded_at: Callable[[], datetime] | None = None,
) -> OcrHarvestSummary:
    """Probe every code, then fetch what each lacks, until done or a cap or the budget is
    spent."""
    root = Path(root)
    cap = DEFAULT_MAX_REQUESTS[mode] if max_requests is None else max_requests
    minutes = DEFAULT_BUDGET_MINUTES[mode] if budget_minutes is None else budget_minutes
    deadline = clock() + minutes * 60

    def over_budget() -> str | None:
        return f"the {minutes:g}-minute budget is spent" if clock() >= deadline else None

    at = now()
    states = {c.cite: CodeState.load(RawStore(root, c.slug), c) for c in OCR_CODES}
    used = sum(state.requests_on(at.date().isoformat()) for state in states.values())
    backfilled = max(
        (b for state in states.values() if (b := state.newest_by(MODE_BACKFILL))), default=None
    )
    backfill_running = backfilled is not None and backfilled >= _stamp(
        at - timedelta(hours=BACKFILL_RETIRED_HOURS)
    )
    summary = OcrHarvestSummary(mode=mode, max_requests=cap, daily_cap=daily_cap, daily_used=used)
    daily_left = max(daily_cap - used, 0)
    if daily_left <= cap:
        limit, reason = daily_left, f"the {daily_cap}-request daily cap is spent"
    else:
        limit, reason = cap, f"the {cap}-request cap is spent"
    async with OcrFilesClient(limit=limit) as client:
        harvests = [
            _CodeHarvest(
                root,
                code,
                client,
                mode=mode,
                state=states[code.cite],
                limit_reason=reason,
                recorded_at=recorded_at,
                out=summary.codes.setdefault(code.cite, _outcome()),
                over_budget=over_budget,
            )
            for code in codes
        ]
        anchors: dict[str, Anchor | None] = {}
        try:
            for harvest in harvests:
                anchors[harvest.code.cite] = await harvest.probe()
            for harvest in harvests:
                anchor = anchors[harvest.code.cite]
                if anchor is None:
                    continue
                if mode == MODE_REFRESH and _defer(
                    harvest, backfill_limit, backfilled, backfill_running
                ):
                    continue
                await harvest.work(anchor)
        except _CapReached as reached:
            summary.paused = str(reached)
        finally:
            for harvest in harvests:
                harvest.close()
        for harvest in harvests:
            harvest.tally(anchors.get(harvest.code.cite))
        summary.requests = client.requests
    logger.info(
        "ocrfiles_harvest_complete",
        extra={
            "mode": mode,
            "requests": summary.requests,
            "daily_used": summary.daily_used,
            "paused": summary.paused,
            "outstanding": {c: o["outstanding"] for c, o in summary.codes.items()},
            "store": str(root.resolve()),
        },
    )
    return summary


def _defer(
    harvest: _CodeHarvest, limit: int, backfilled: str | None, backfill_running: bool
) -> bool:
    """Whether the refresh leaves ``harvest``'s code to the backfill unit (only probes it)."""
    out = harvest.out
    if backfill_running:
        out["deferred"] = DEFERRED_BACKFILL_RUNNING
        return True
    pending = harvest.never_fetched()
    if pending is not None and pending <= limit:
        return False
    out["deferred"] = DEFERRED_TO_BACKFILL
    if backfilled is not None:  # it ran, and is idle: nothing will take this code
        out["stranded"] = True
        logger.warning(
            "ocrfiles_stranded",
            extra={
                "code": harvest.code.cite,
                "never_fetched": pending,
                "backfill_last_asked": backfilled,
                "remedy": "sudo systemctl enable --now usa-wa-ocrfiles-backfill.timer",
            },
        )
    return True


def _settled(history: History, at: str) -> bool:
    """A digest answered 404 :data:`ABSENT_SETTLES` runs in a row since ``at``: settled absent
    for the publication, listed rather than asked again. An answer that reads as no digest
    never settles (review round 7): it is asked again, and degrades, every run, and after two
    holds no snapshot incomplete (:func:`_fell_back`)."""
    return history.absences_since(at) >= ABSENT_SETTLES


def _answers_unread(history: History, at: str) -> bool:
    """Whether the newest answer since ``at`` (failures aside) read as no digest: listed
    ``unparsed``, and the run degraded, whether this run asked it or not (review round 10)."""
    newest = next((a for a in reversed(history.attempts) if a.status != ATTEMPT_ERR), None)
    return newest is not None and newest.status == ATTEMPT_UNREADABLE and newest.fetched_at >= at


def _fell_back(rid: str, history: History, at: str) -> bool:
    """The spec's rule (§ How the gates apply: parse failures never hold the rest): a chapter
    digest whose newest answer since ``at`` reads as no digest, as answers did on
    :data:`ABSENT_SETTLES` UTC days, holds the snapshot incomplete no longer. Staging uses its
    newest wire that parses, or leaves a chapter that never parsed out. One day's outage could
    be a maintenance page, so it takes two days; a title digest never falls back, by the
    spec's letter (review rounds 7 to 11)."""
    return (
        parse_resource_id(rid).kind == KIND_DIGEST
        and _answers_unread(history, at)
        and history.unreadable_days_since(at) >= ABSENT_SETTLES
    )


def _is_404(exc: Exception) -> bool:
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--mode",
        choices=(MODE_REFRESH, MODE_BACKFILL),
        default=MODE_REFRESH,
        help="refresh (the nightly stage, default) or backfill (the paced unit).",
    )
    parser.add_argument(
        "--code",
        action="append",
        choices=sorted(OCR_CODE_BY_CITE),
        help="A code to visit (repeatable; default both).",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help=(
            "Stop, resumable, after this many requests (default "
            f"{DEFAULT_MAX_REQUESTS[MODE_REFRESH]} refresh, {DEFAULT_MAX_REQUESTS[MODE_BACKFILL]} "
            "backfill)."
        ),
    )
    parser.add_argument(
        "--budget-minutes",
        type=float,
        default=None,
        help=(
            "Stop, resumable, once this many minutes have passed (default "
            f"{DEFAULT_BUDGET_MINUTES[MODE_REFRESH]:g} refresh, "
            f"{DEFAULT_BUDGET_MINUTES[MODE_BACKFILL]:g} backfill)."
        ),
    )
    parser.add_argument(
        "--backfill-limit",
        type=int,
        default=BACKFILL_LIMIT,
        help="refresh only: defer a code with more than this many resources never fetched.",
    )
    parser.add_argument("--root", default=None, help="Raw store root (default USA_WA_RAW_ROOT).")
    parser.add_argument(
        "--pause-seconds",
        type=float,
        default=None,
        help=(
            "min interval between lawfilesext requests, never below 1 s; unset leaves "
            "USA_WA_OCRFILES_MIN_REQUEST_INTERVAL "
            f"(default {DEFAULT_OCRFILES_MIN_REQUEST_INTERVAL}) in place"
        ),
    )


async def _harvest_job(ctx: JobContext) -> JobResult:
    args = ctx.args
    # Only when the operator asked (#169): the default must not overwrite the env's value.
    if args.pause_seconds is not None:
        configure_ocrfiles_rate_limit(args.pause_seconds)
    root = Path(args.root) if args.root else get_raw_root()
    codes = tuple(OCR_CODE_BY_CITE[c] for c in args.code) if args.code else OCR_CODES
    path = lock_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(path) as free:
        if not free:
            detail = {"mode": args.mode, "skipped": "another ocrfiles job holds the lock"}
            logger.warning("ocrfiles_lock_held", extra=detail)
            if args.mode == MODE_BACKFILL:
                return JobResult.failed(detail)
            return JobResult.ok({**detail, "lock_held": True})
        summary = await harvest_ocrfiles_raw(
            root,
            mode=args.mode,
            codes=codes,
            max_requests=args.max_requests,
            budget_minutes=args.budget_minutes,
            backfill_limit=args.backfill_limit,
        )
    return JobResult.degraded(summary) if summary.degraded else JobResult.ok(summary)


def main(argv: list[str] | None = None) -> int:
    """Harvest the RCW and the WAC's index wires into the raw store.

    Exit ``0`` complete, paused or the other mode's · ``1`` a backfill found the lock held, or a
    crash · ``4`` (:data:`~clearinghouse_core.job.EXIT_DEGRADED`) a probe, listing or fetch
    failed, or a digest was found absent.
    """
    return run_job(
        JOB_SLUG,
        _harvest_job,
        argv=argv,
        prog="python -m usa_wa_adapter_legislature.ocrfiles.raw_harvest",
        description=(
            "Harvest the Code Reviser's RCW and WAC listings, digests and publish-info into the "
            "raw file store (#761): the nightly refresh, or the paced backfill."
        ),
        extra_args=_add_args,
        dry_run=False,
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
