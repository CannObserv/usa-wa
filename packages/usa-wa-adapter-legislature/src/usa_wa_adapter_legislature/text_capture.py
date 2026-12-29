"""Capturing listed files into the text store: what the text harvests share (#748, #762).

A harvest says which files are listed; :mod:`.bill_text.plan` says which of them to ask for; and
:class:`FileCapture` asks the file server and records each answer. It holds what a 404 is worth,
when a failure is the server's and when to leave it alone, for every kind of file kept.

- **Every request is recorded**, with the date sent, the answer's validators and the HTTP requests
  it took. A 200 with no ``Last-Modified``, or no bytes, is not a file: ``err``, asked again.
- **A 404 is** ``absent``: the first degrades the run, the second settles it. Before a second 404,
  or the fifth in a row, is believed, the server is asked for a file it is known to hold in the
  same folder (:meth:`FileCapture._server_check`).
- **The change check sends the date and never the** ``ETag``, which this server changes from one
  answer to the next for one unchanged file (#748's audit, finding 8).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

import httpx

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import PROVENANCE_FETCHED, PROVENANCE_KEY
from clearinghouse_core.textstore import TextStore
from usa_wa_adapter_legislature.bill_text.plan import (
    ABSENT_KEY,
    ATTEMPT_OK,
    CUT_SHORT_KEY,
    IF_MODIFIED_SINCE_KEY,
    NOT_MODIFIED_KEY,
    REQUESTS_KEY,
    SERVER_UP_KEY,
    VOUCHED_KEY,
    Ask,
    ListedFile,
    TextState,
    attempt_from_entry,
    has_404,
    is_failing,
    is_settled_absent,
)
from usa_wa_adapter_legislature.committee_actions.passes import Paused, RunRoller
from usa_wa_adapter_legislature.committee_actions.raw_backfill import exclusive_lock
from usa_wa_adapter_legislature.ocrfiles.transport import (
    FETCHED_NOT_MODIFIED,
    OcrFetched,
    OcrFilesClient,
    RequestLimitReached,
)

logger = get_logger(__name__)

#: Failed fetches in a row, retries spent, after which the server is left alone until next run.
MAX_FAILURES_IN_A_ROW = 5

#: Held files asked for, at most, to tell a missing file from a server that finds none.
CHECK_FILES = 3
#: 404s a run takes from one folder that serves it nothing, before leaving the rest of it for the
#: next: the whole folder may be missing, with thousands of files listed in it.
FOLDER_404S = 20
SERVER_CHECK_KEY = "server_check"
CHECK_FINDS = "a file held from the same folder is still served"
CHECK_UP = "nothing else is held from its folder, and the server serves others"
CHECK_LOST = "no file it is known to hold is served either"
CHECK_UNSURE = "no held file could vouch for the server"

#: Entries per manifest: a crash loses at most this many records (the objects stay).
CHUNK = 200

#: How long a harvest waits for the host's lock, and between looks.
LOCK_WAIT = timedelta(minutes=10)
POLL_SECONDS = 30.0

#: Ids listed in a summary, at most: the manifests hold them all.
_SHOWN = 20


class LeftAlone(Paused):
    """The server stopped answering for this capture's files: they wait for the next run. Another
    capture's may still be served."""


@dataclass
class CaptureCounts:
    """What a run did with the files it was given."""

    #: First copies taken this run.
    new: int = 0
    #: Files whose bytes differ from the copy held before.
    changed: int = 0
    #: 200s with the bytes already held.
    unchanged: int = 0
    not_modified: int = 0
    errors: int = 0
    error_ids: list[str] = field(default_factory=list)
    #: 404s this run that aren't settled yet.
    absent: list[str] = field(default_factory=list)
    bytes: int = 0


class FileCapture[F: ListedFile]:
    """One run's requests to the file server, under the host's lock. A harvest subclasses it."""

    #: The prefix of its log events.
    event = "bill_text"

    def __init__(
        self,
        text: TextStore,
        client: OcrFilesClient,
        *,
        state: TextState,
        limit_reason: str,
        over_budget: Callable[[], str | None],
        guard: Callable[[], str | None] | None,
        clock: Callable[[], float],
        now: Callable[[], datetime],
    ) -> None:
        self.text = text
        self.client = client
        self.state = state
        self.limit_reason = limit_reason
        self.over_budget = over_budget
        self.now = now
        self.roller = RunRoller(text, every=CHUNK, guard=guard, clock=clock)
        self._failures = 0
        self._absences = 0
        self._looked = False
        #: This run's 404s from each folder since it last served a file.
        self._missing: Counter[str] = Counter()

    def _extra(self, document: F) -> dict[str, Any]:
        """What every entry says of the listing that led to it."""
        raise NotImplementedError

    def folder_is_missing(self, document: F) -> bool:
        """Whether the rest of the file's folder is left for the next run."""
        return self._missing[_folder(document)] >= FOLDER_404S

    def _check(self) -> None:
        """Raise :class:`Paused` when the run may ask nothing more."""
        if self.client.limit is not None and self.client.requests >= self.client.limit:
            raise Paused(self.limit_reason)
        if (spent := self.over_budget()) is not None:
            raise Paused(spent)

    async def _ask(self, ask: Ask[F], counts: CaptureCounts) -> None:
        """GET one document and record the answer."""
        document = ask.document
        before = self.client.requests
        extra = self._extra(document)
        if ask.if_modified_since is not None:
            extra[IF_MODIFIED_SINCE_KEY] = ask.if_modified_since
        try:
            fetched = await self.client.get(document.url, last_modified=ask.if_modified_since)
        except RequestLimitReached as exc:
            self._cut_short(document, extra, before, exc)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            extra[REQUESTS_KEY] = self.client.requests - before
            extra["error"] = f"{type(exc).__name__}: {exc}"
            if is_404(exc):
                await self._not_found(document, extra, counts, before)
                return
            await self._failed(document, None, extra, counts)
            return
        extra[REQUESTS_KEY] = self.client.requests - before
        extra[PROVENANCE_KEY] = PROVENANCE_FETCHED
        extra.update(fetched.validators)
        if fetched.status == FETCHED_NOT_MODIFIED:
            extra[NOT_MODIFIED_KEY] = True
            counts.not_modified += 1
            self._record(document, fetched, "skipped", extra)
        elif wrong := self._not_a_file(fetched):
            extra["error"] = wrong
            await self._failed(document, fetched, extra, counts)
            return
        else:
            self._count_version(document, fetched, extra, counts)
        self._failures = self._absences = 0
        self._missing[_folder(document)] = 0
        self.roller.tick()

    def _cut_short(
        self, document: F, extra: dict[str, Any], before: int, exc: Exception
    ) -> NoReturn:
        """The cap was spent partway through: a pause, recorded for the day's count."""
        extra[REQUESTS_KEY] = self.client.requests - before
        extra["error"] = f"paused partway: {exc}"
        extra[CUT_SHORT_KEY] = True
        self._record(document, None, "err", extra)
        raise Paused(self.limit_reason) from exc

    async def _not_found(
        self, document: F, extra: dict[str, Any], counts: CaptureCounts, before: int
    ) -> None:
        """Record a 404 as the file's absence. A repeat, a streak, or a folder about to be left
        for the next run is checked first against files the server is known to hold."""
        self._absences += 1
        self._missing[_folder(document)] += 1
        if (
            has_404(document, self.state.of(document))
            or self._absences >= MAX_FAILURES_IN_A_ROW
            or self._missing[_folder(document)] >= FOLDER_404S
        ):
            try:
                verdict, extra[SERVER_CHECK_KEY] = await self._server_check(document)
            except RequestLimitReached as exc:
                self._cut_short(document, extra, before, exc)
            extra[REQUESTS_KEY] = self.client.requests - before
            if verdict not in (CHECK_FINDS, CHECK_UP):
                extra["error"] += f"; {verdict}"
                await self._failed(document, None, extra, counts, look=verdict != CHECK_LOST)
                if verdict == CHECK_LOST:
                    raise LeftAlone(f"the file server answers 404: {verdict}")
                return
            self._absences = 0
            extra[SERVER_UP_KEY] = True
            extra[VOUCHED_KEY] = verdict == CHECK_FINDS
            if verdict == CHECK_FINDS:
                self._missing[_folder(document)] = 0
        self._failures = 0
        extra[ABSENT_KEY] = True
        self._record(document, None, "err", extra)
        if not is_settled_absent(document, self.state.of(document)):
            self._show(counts.absent, document)
            logger.warning(f"{self.event}_absent", extra={"resource_id": document.resource_id})
        self.roller.tick()

    async def _look_for_an_outage(self, document: F, extra: dict[str, Any]) -> None:
        """Once a run, on a day the server has answered for nothing yet: ask for a file it is
        known to hold, so that a document failing by itself isn't taken for an outage's."""
        self._looked = True
        if self.now().astimezone(UTC).date() in self.state.up_days:
            return
        before = self.client.requests
        try:
            asked = extra.get(SERVER_CHECK_KEY, [])
            verdict, said = await self._ask_held(
                besides={document.url or "", *(a["url"] for a in asked)}
            )
            extra[SERVER_CHECK_KEY] = [*asked, *said]
            extra[SERVER_UP_KEY] = verdict == CHECK_FINDS
        except RequestLimitReached:
            pass  # the cap is spent: the next check pauses the run
        extra[REQUESTS_KEY] += self.client.requests - before

    async def _server_check(self, document: F) -> tuple[str, list[dict[str, str]]]:
        """What a 404 for ``document`` is worth: whether the server still answers for a file held
        from the same folder, or, with none held there, for any it is known to hold. With what it
        said for each one asked."""
        url = document.url or ""
        verdict, said = await self._ask_held(besides={url}, folder=_folder(document))
        if said:
            return verdict, said
        verdict, said = await self._ask_held(besides={url})
        return CHECK_UP if verdict == CHECK_FINDS else verdict, said

    async def _ask_held(
        self, *, besides: Collection[str], folder: str | None = None
    ) -> tuple[str, list[dict[str, str]]]:
        """Ask by date for the newest files held until one is answered for. The budget still
        holds between requests."""
        said, lost = [], 0
        for held in self.state.newest_held(CHECK_FILES, besides=besides, folder=folder):
            if self.over_budget() is not None:
                break
            try:
                fetched = await self.client.get(held.url, last_modified=held.served)
            except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
                lost += is_404(exc)
                said.append({"url": held.url, "answer": f"{type(exc).__name__}: {exc}"})
                continue
            wrong = None if fetched.status == FETCHED_NOT_MODIFIED else self._not_a_file(fetched)
            answer = "304" if fetched.status == FETCHED_NOT_MODIFIED else "200"
            said.append({"url": held.url, "answer": wrong or answer})
            if wrong is None:
                return CHECK_FINDS, said
        return CHECK_LOST if said and lost == len(said) else CHECK_UNSURE, said

    def _count_version(
        self,
        document: F,
        fetched: OcrFetched,
        extra: dict[str, Any],
        counts: CaptureCounts,
    ) -> None:
        """Record a 200's bytes and say whether they are new, changed or the ones held."""
        held = next(
            (a.sha256 for a in reversed(self.state.of(document)) if a.kind == ATTEMPT_OK), None
        )
        sha256 = self._record(document, fetched, "ok", extra)
        counts.bytes += len(fetched.wire or b"")
        if held is None:
            counts.new += 1
        elif held == sha256:
            counts.unchanged += 1
        else:
            counts.changed += 1

    async def _failed(
        self,
        document: F,
        fetched: OcrFetched | None,
        extra: dict[str, Any],
        counts: CaptureCounts,
        *,
        look: bool = True,
    ) -> None:
        """Record a failure; :class:`LeftAlone` once the server has done nothing else for a while.
        A document that failed before says nothing new about the server, so it isn't counted.
        ``look``: whether an outage is still to be told from this document's own trouble."""
        known = is_failing(document, self.state.of(document))
        if look and not self._looked:
            await self._look_for_an_outage(document, extra)
        logger.warning(
            f"{self.event}_fetch_failed",
            extra={"resource_id": document.resource_id, "detail": extra["error"]},
        )
        self._record(document, fetched, "err", extra)
        counts.errors += 1
        self._show(counts.error_ids, document)
        self._failures += not known
        if not known and self._failures >= MAX_FAILURES_IN_A_ROW:
            raise LeftAlone(f"{self._failures} fetches in a row failed")
        self.roller.tick()

    def _not_a_file(self, fetched: OcrFetched) -> str | None:
        """Why a 200 isn't one of the server's files, or ``None``. Every file carries a
        ``Last-Modified``; a page served in one's place doesn't."""
        if not fetched.wire:
            return "a 200 with no bytes"
        if fetched.last_modified is None:
            return "a 200 with no Last-Modified: not a file"
        return None

    @staticmethod
    def _show(ids: list[str], document: ListedFile) -> None:
        if len(ids) < _SHOWN:
            ids.append(document.resource_id)

    def _record(
        self,
        document: F,
        fetched: OcrFetched | None,
        status: str,
        extra: dict[str, Any],
        *,
        url: str | None = None,
    ) -> str | None:
        """Record one answer in the open manifest and in the state the plan reads."""
        at = self.now()
        fetch = self.roller.run.record(
            document.resource_id,
            fetched.wire if fetched is not None else None,
            url=url or document.url or "",
            status=status,
            content_type=fetched.content_type if fetched is not None else None,
            fetched_at=at,
            extra=extra,
        )
        entry = {
            **extra,
            "status": status,
            "fetched_at": fetch.fetched_at,
            "url": fetch.url,
            "sha256": fetch.sha256,
        }
        self.state.add(document.resource_id, attempt_from_entry(entry))
        return fetch.sha256


def _folder(document: ListedFile) -> str:
    """The URL of the server's folder ``document`` is in."""
    return (document.url or "").rpartition("/")[0]


def is_404(exc: Exception) -> bool:
    """Whether a request failed because the server has no such file."""
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404


async def under_host_lock[T](
    path: Path,
    work: Callable[[], Awaitable[T]],
    *,
    now: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]],
) -> T | None:
    """Do ``work`` holding the file server's lock at ``path``, waiting :data:`LOCK_WAIT` for it;
    ``None`` when another job held it all that time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    give_up = now() + LOCK_WAIT
    while True:
        with exclusive_lock(path) as free:
            if free:
                return await work()
        if now() >= give_up:
            return None
        await sleep(POLL_SECONDS)


def request_limit(cap: int, daily_cap: int, used: int, kept: int = 0) -> tuple[int, str]:
    """How many requests a run may send, and what to say when they are spent: its own ``cap``, or
    what the day has left after ``used`` and the ``kept`` it must leave alone."""
    left = max(daily_cap - used - kept, 0)
    if left > cap:
        return cap, f"the {cap}-request cap is spent"
    but = f", but for {kept} kept for the nightly" if kept else ""
    return left, f"the {daily_cap}-request daily cap is spent{but}"
