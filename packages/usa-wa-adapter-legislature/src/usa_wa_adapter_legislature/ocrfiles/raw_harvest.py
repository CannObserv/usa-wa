"""The OCR Phase A harvest (#761): the paced backfill and the nightly refresh, into raw/.

    python -m usa_wa_adapter_legislature.ocrfiles.raw_harvest [--mode refresh|backfill]
        [--code rcw|wac ...] [--max-requests N] [--budget-minutes M] [--root PATH]
        [--pause-seconds S]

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
  capped to fit the nightly's 30-minute bound (brief review, item 4).

**Each code is one mode's at a time** (brief review, item 5; review finding 3): the backfill's
until a run finds the code's snapshot complete and leaves its marker
(:func:`backfill_marker`), the refresh's after. The mode a code isn't with only probes it, so
the two never add up past the approved per-night cap. A lost marker comes back with the next
run that finds the code complete.

**Recorded entry by entry, never through** :func:`~clearinghouse_core.rawstore.record_fetch`:
it carries no ``extra``, and the validators live there (spec § Validators and 304s). A 200
records the bytes with ``etag``/``last_modified`` and the ``listed_modified`` its listing
showed; a 304 records ``skipped`` with ``not_modified``; a failure records ``err`` and is asked
again next run. A digest the server answers 404 for is ``absent`` (``err`` with ``absent``):
the run that finds it is degraded, and it is settled until the next publication (review
finding 2). A probe is conditional only when the held publish-info wire reads (finding 1), and
a listing that names nothing is unreadable (finding 4). No resource is asked twice in one
run. Manifests close every :data:`CHUNK` entries, so a crash loses little.

**One job on the host at a time.** The refresh and the backfill share one ``flock``
(:func:`lock_path`). A refresh that finds it held skips (exit 0, logged); a backfill fails.

Exit ``0``: complete, paused at its cap, or the code is the other mode's. Exit ``4``
(:data:`~clearinghouse_core.job.EXIT_DEGRADED`): a probe failed or was unreadable, a listing was
unreadable, or a fetch failed (each is asked again next run), or a digest was found absent.
Exit ``1``: a backfill found the lock held, or a crash.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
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
    LISTED_MODIFIED_KEY,
    NOT_MODIFIED_KEY,
    Anchor,
    Attempt,
    CodeState,
)
from usa_wa_adapter_legislature.ocrfiles.transport import (
    DEFAULT_OCRFILES_MIN_REQUEST_INTERVAL,
    FETCHED_NOT_MODIFIED,
    OcrFetched,
    OcrFilesClient,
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

#: The codes whose directory dates are proven a change signal: two currency changes whose sweep
#: found no changed digest the listing dates missed (spec § Harvest and refresh). Empty until
#: measured; a later change adds a code beside its coverage claim.
PROVEN_DIRECTORY_DATES: frozenset[str] = frozenset()

#: Entries per manifest: a crash loses at most this many records (the objects stay).
CHUNK = 200

#: The ``flock`` the refresh and the backfill share, in the statute store's directory.
LOCK_NAME = ".ocrfiles.lock"

#: In each code's store directory once a run finds its snapshot complete: the code is the
#: refresh's from then on.
MARKER_NAME = ".backfill-complete.json"

PROBE_OK = "ok"
PROBE_NOT_MODIFIED = "not-modified"
PROBE_FAILED = "failed"
PROBE_UNREADABLE = "unreadable"

DEFERRED_TO_BACKFILL = "the backfill is outstanding"
DEFERRED_TO_REFRESH = "the backfill is complete: the refresh's"

_NEED_NEW = "new"
_NEED_CONFIRM = "confirm"


def lock_path(root: Path | str) -> Path:
    """The one lock both modes take."""
    return RawStore(root, STATUTE.slug).source_dir / LOCK_NAME


def backfill_marker(root: Path | str, code: OcrCode) -> Path:
    """The file that hands ``code`` from the backfill to the refresh."""
    return RawStore(root, code.slug).source_dir / MARKER_NAME


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class _CapReached(Exception):
    """The run's request cap is spent: stop, resumable."""


@dataclass
class OcrHarvestSummary:
    """One run. ``codes[cite]`` carries the probe's answer, the currency, the counters, and
    whether the code's snapshot at its current publication is ``complete``."""

    mode: str
    max_requests: int
    requests: int = 0
    paused: str | None = None
    lock_held: bool = False
    codes: dict[str, dict] = field(default_factory=dict)

    @property
    def degraded(self) -> bool:
        """A probe failed or unreadable, a listing unreadable, a fetch failed, or a digest
        found absent."""
        return any(
            out["probe"] in (PROBE_FAILED, PROBE_UNREADABLE)
            or out["unreadable"]
            or out["errors"]
            or out["absent"]
            for out in self.codes.values()
        )


def _outcome() -> dict[str, Any]:
    return {
        "probe": None,
        "currency_date": None,
        "wsr_issue": None,
        "anchor_at": None,
        "deferred": None,
        "fetched": 0,
        "new": 0,
        "not_modified": 0,
        "errors": 0,
        "error_ids": [],
        "unreadable": [],
        "absent": [],
        "absent_held": [],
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
        max_requests: int,
        out: dict[str, Any],
        over_budget: Callable[[], str | None],
    ) -> None:
        self.code = code
        self.client = client
        self.max_requests = max_requests
        self.over_budget = over_budget
        self.out = out
        self.store = RawStore(root, code.slug)
        self.state = CodeState.load(self.store, code)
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
    ) -> OcrFetched | None:
        """GET one resource and record the answer; ``None`` when it failed. With
        ``absent_ok`` (a digest), a 404 is recorded ``absent`` rather than failed."""
        if self.client.requests >= self.max_requests:
            raise _CapReached(f"the {self.max_requests}-request cap is spent")
        if (spent := self.over_budget()) is not None:
            raise _CapReached(spent)
        self.asked.add(rid)
        held = self.state.history(rid).newest_ok if conditional else None
        try:
            fetched = await self.client.get(
                url,
                etag=held.etag if held else None,
                last_modified=held.last_modified if held else None,
            )
        except (httpx.HTTPError, ValueError) as exc:
            detail = f"{type(exc).__name__}: {exc}"
            if absent_ok and _is_404(exc):
                logger.warning("ocrfiles_absent", extra={"resource_id": rid, "url": url})
                extra = {"error": detail, ABSENT_KEY: True}
                self._record(rid, None, url=url, status="err", listed=listed, extra=extra)
                self.out["absent"].append(rid)
                return None
            logger.warning("ocrfiles_fetch_failed", extra={"resource_id": rid, "detail": detail})
            self._record(rid, None, url=url, status="err", listed=listed, extra={"error": detail})
            self.out["errors"] += 1
            self.out["error_ids"].append(rid)
            return None
        extra = {PROVENANCE_KEY: PROVENANCE_FETCHED, **fetched.validators}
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
        fetch = self.recorder.run().record(
            rid, wire, url=url, status=status, content_type=content_type, extra=extra
        )
        kind = {"ok": ATTEMPT_OK, "skipped": ATTEMPT_NOT_MODIFIED, "err": ATTEMPT_ERR}[status]
        if extra.get(ABSENT_KEY):
            kind = ATTEMPT_ABSENT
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
        return entries if self._names_something(rid, entries) else None

    def _names_something(self, rid: str, entries: list[ListingEntry]) -> bool:
        resource = parse_resource_id(rid)
        if resource.kind == KIND_ROOT:
            return bool(root_titles(entries, self.code.label))
        if resource.kind == KIND_TITLE:
            contents = title_contents(entries, self.code.label, resource.number)
            return contents.digest is not None or bool(contents.chapters)
        return True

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
        if history.absent_since(anchor.at):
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

    # -- the plan ---------------------------------------------------------------------------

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
            self.out["chapters"] += len(contents.chapters)
            pairs = [(chapter_digest_id(cite, c), e) for c, e in contents.chapters]
            if contents.digest is not None:
                pairs.append((title_digest_id(cite, title), contents.digest))
            outstanding += sum(self._need(r, e.modified, anchor) is not None for r, e in pairs)
            self.out["absent_held"] += [
                r for r, _ in pairs if self.state.history(r).absent_since(anchor.at)
            ]
        self.out["outstanding"] = outstanding
        self.out["complete"] = outstanding == 0
        if self.out["complete"]:
            self._mark(anchor)

    @property
    def marker(self) -> Path:
        """This code's :func:`backfill_marker`."""
        return self.store.source_dir / MARKER_NAME

    def _mark(self, anchor: Anchor) -> None:
        """Hand the code to the refresh, once (written whole, then renamed into place)."""
        if self.marker.exists():
            return
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        body = {"anchor_at": anchor.at, "completed_at": _now()}
        partial = self.marker.with_suffix(".partial")
        partial.write_text(json.dumps(body, indent=2) + "\n")
        os.replace(partial, self.marker)
        logger.info("ocrfiles_backfill_complete", extra={"code": self.code.cite, **body})

    def close(self) -> None:
        self.recorder.close()


async def harvest_ocrfiles_raw(
    root: Path | str,
    *,
    mode: str = MODE_REFRESH,
    codes: Sequence[OcrCode] = OCR_CODES,
    max_requests: int | None = None,
    budget_minutes: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> OcrHarvestSummary:
    """Probe every code, then fetch what each lacks, until done or the cap or the budget is
    spent."""
    root = Path(root)
    cap = DEFAULT_MAX_REQUESTS[mode] if max_requests is None else max_requests
    minutes = DEFAULT_BUDGET_MINUTES[mode] if budget_minutes is None else budget_minutes
    deadline = clock() + minutes * 60

    def over_budget() -> str | None:
        return f"the {minutes:g}-minute budget is spent" if clock() >= deadline else None

    summary = OcrHarvestSummary(mode=mode, max_requests=cap)
    async with OcrFilesClient() as client:
        harvests = [
            _CodeHarvest(
                root,
                code,
                client,
                max_requests=cap,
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
                marked = harvest.marker.exists()
                if mode == MODE_REFRESH and not marked:
                    harvest.out["deferred"] = DEFERRED_TO_BACKFILL
                    continue
                if mode == MODE_BACKFILL and marked:
                    harvest.out["deferred"] = DEFERRED_TO_REFRESH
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
            "paused": summary.paused,
            "outstanding": {c: o["outstanding"] for c, o in summary.codes.items()},
            "store": str(root.resolve()),
        },
    )
    return summary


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
