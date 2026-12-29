"""What to ask the file server for (#748, spec § The harvest): WSL's list against what is held.

Pure. :class:`TextState` reads the store's manifests; :func:`ask_for` decides one document and
:func:`plan` a run.

**The list says what changed.** A document's list date (``HtmLastModifiedDate``) is compared
with the date the list showed when it was last asked for, never with the server's
``Last-Modified``: on old files those two disagree (audit, finding 2).

**A new list date is handled only once the server has caught up** (:func:`reached`): the file it
serves is at least as new as the list says, to the minute. A server still serving the older file,
by a 304 or a 200, is *lagging*: asked again on each of the next :data:`RETRIES` runs, then
once a week. A document whose fetch keeps failing is asked for at the same pace, counting only
the days when the server answered for something else: an outage says nothing about one document.

**A 404 is believed the second time.** Two at one list date settle a document as absent until
that date moves, if the server still answers for a file held from the same folder. With none held
there, it takes 404s on :data:`UNVOUCHED_SETTLES` days.

**A text whose file has gone from the store is asked for whole**, whatever the list says: moving
a damaged file out is how it is repaired.
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime, parsedate_to_datetime
from heapq import nlargest
from itertools import takewhile
from typing import Any, Protocol

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.bill_text.resources import file_url, text_id
from usa_wa_common.legislative_calendar import SITE_TZ

#: Manifest-entry keys, beside the store's own.
LISTED_MODIFIED_KEY = "listed_modified"
LISTED_DOCUMENT_KEY = "listed_document"
LIST_FETCHED_AT_KEY = "list_fetched_at"
IF_MODIFIED_SINCE_KEY = "if_modified_since"
LAST_MODIFIED_KEY = "last_modified"
REQUESTS_KEY = "requests"
MODE_KEY = "mode"
NOT_MODIFIED_KEY = "not_modified"
ABSENT_KEY = "absent"
UNREADABLE_KEY = "unreadable"
CUT_SHORT_KEY = "cut_short"
VOUCHED_KEY = "vouched"
SERVER_UP_KEY = "server_up"

#: A 200 whose bytes were kept.
ATTEMPT_OK = "ok"
#: A 304: the held copy is what the server has.
ATTEMPT_NOT_MODIFIED = "not-modified"
#: A 404.
ATTEMPT_ABSENT = "absent"
#: No usable answer: asked again next run.
ATTEMPT_ERR = "err"
#: The run's cap was spent before the server gave an answer: no failure of the document's.
ATTEMPT_CUT_SHORT = "cut-short"
#: Never asked for: the list's row names no file on the server. Recorded once a list date.
ATTEMPT_UNREADABLE = "unreadable"

#: Why a document is asked for, most urgent first.
ASK_NEW = "new"
ASK_CHANGED = "changed"
ASK_LAGGING = "lagging"
_URGENCY = {ASK_NEW: 0, ASK_CHANGED: 1, ASK_LAGGING: 2}

#: Runs that ask a lagging or failing document again before it drops to once a week.
RETRIES = 3
#: "Once a week", less half a day, so a timer's jitter can't stretch it to the eighth night.
RETRY_INTERVAL = timedelta(days=6, hours=12)

#: 404s at one list date that settle a document as absent, when a file held from its folder
#: vouches for the server on the last of them.
ABSENT_SETTLES = 2
#: Days with a 404 that settle it when nothing is held from its folder to vouch.
UNVOUCHED_SETTLES = 7


class ListedFile(Protocol):
    """A file some listing names: all the plan reads of one."""

    @property
    def resource_id(self) -> str:
        """Its id in the text store."""

    @property
    def url(self) -> str | None:
        """The request URL, or ``None`` when the listing gives none."""

    @property
    def modified(self) -> datetime | None:
        """The date it is listed with: Pacific wall-clock, no offset."""


@dataclass(frozen=True)
class ListedDocument:
    """One document as WSL's list names it."""

    biennium: str
    document_class: str
    name: str
    #: The request URL, or ``None`` when the list gives none.
    url: str | None
    #: ``HtmLastModifiedDate``: Pacific wall-clock, no offset, as WSL prints it.
    modified: datetime | None
    #: The list's whole row, JSON-ready: what isn't kept at capture is lost.
    row: dict[str, Any] = field(compare=False, repr=False)
    #: When the list was fetched.
    list_fetched_at: str = field(compare=False)

    @classmethod
    def from_row(cls, row: Mapping[str, Any], *, list_fetched_at: str) -> ListedDocument:
        """Read a ``LegislativeDocument``; ``ValueError`` for a URL off the file server."""
        return cls(
            biennium=row["Biennium"],
            document_class=row["Class"],
            name=row["Name"],
            url=file_url(row["HtmUrl"]) if row["HtmUrl"] else None,
            modified=row["HtmLastModifiedDate"],
            row={k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()},
            list_fetched_at=list_fetched_at,
        )

    @property
    def resource_id(self) -> str:
        return text_id(self.biennium, self.document_class, self.name)


@dataclass(frozen=True, slots=True)
class Attempt:
    """One time a document was asked for, as its manifest entry records it."""

    fetched_at: datetime
    kind: str
    #: The list date it was asked for at.
    listed: datetime | None
    #: The HTTP date of the file the server had: a 200's ``Last-Modified``, or the date a 304
    #: confirmed (this server's 304s carry none).
    served: str | None
    sha256: str | None
    url: str
    requests: int = 1
    #: A 404 while a file held from the same folder was still served.
    vouched: bool = False
    #: The server answered for some file: this one, or one asked for to check on it.
    server_up: bool = False


@dataclass(frozen=True)
class Ask[F: ListedFile]:
    """One document to ask for, why, and the date to send."""

    document: F
    kind: str
    if_modified_since: str | None = None


def http_date(at: datetime) -> str:
    """``at`` as an HTTP header prints it."""
    return format_datetime(at.astimezone(UTC), usegmt=True)


def _minute(at: datetime) -> datetime:
    return at.astimezone(UTC).replace(second=0, microsecond=0)


def _served_minute(served: str | None) -> datetime | None:
    """An HTTP date to the minute, or ``None`` for none or one that doesn't read."""
    try:
        at = parsedate_to_datetime(served) if served else None
    except ValueError:
        return None
    return None if at is None or at.tzinfo is None else _minute(at)


def reached(listed: datetime | None, served: str | None) -> bool:
    """Whether a file served as of ``served`` is at least as new as the list's date, to the
    minute. The hour that repeats each autumn reads as the earlier one."""
    if listed is None:
        return True
    at = _served_minute(served)
    return at is not None and at >= _minute(listed.replace(tzinfo=SITE_TZ, fold=0))


def precedes(listed: datetime | None, served: str | None) -> bool:
    """Whether the list's date is earlier than a copy served as of ``served``, to the minute: a
    file put back, which a request by the copy's date would call unchanged. In the hour that
    repeats each autumn, only if it is earlier read either way."""
    at = _served_minute(served)
    if listed is None or at is None:
        return False
    return _minute(listed.replace(tzinfo=SITE_TZ, fold=1)) < at


def _lagging_tries(document: ListedFile, attempts: Sequence[Attempt]) -> list[Attempt]:
    return [
        a
        for a in attempts
        if a.kind in (ATTEMPT_OK, ATTEMPT_NOT_MODIFIED)
        and a.listed == document.modified
        and not reached(a.listed, a.served)
    ]


def _failed_tries(document: ListedFile, attempts: Sequence[Attempt]) -> list[Attempt]:
    """The failures at this list date since the server last answered, newest first."""
    answered = (a for a in reversed(attempts) if a.kind != ATTEMPT_CUT_SHORT)
    return list(
        takewhile(lambda a: a.kind == ATTEMPT_ERR and a.listed == document.modified, answered)
    )


def _rests(tries: int, last: Attempt, now: datetime) -> bool:
    """Whether a document tried ``tries`` times without success waits for its weekly turn."""
    return tries > RETRIES and now - last.fetched_at < RETRY_INTERVAL


def _newest_ok(attempts: Sequence[Attempt]) -> Attempt | None:
    return next((a for a in reversed(attempts) if a.kind == ATTEMPT_OK), None)


def is_handled(document: ListedFile, attempts: Sequence[Attempt]) -> bool:
    """Whether the held copy is the file the list describes."""
    newest = next(
        (a for a in reversed(attempts) if a.kind in (ATTEMPT_OK, ATTEMPT_NOT_MODIFIED)), None
    )
    return (
        newest is not None
        and newest.listed == document.modified
        and reached(newest.listed, newest.served)
    )


def _absences(document: ListedFile, attempts: Sequence[Attempt]) -> list[Attempt]:
    """The 404s at this list date since the server last had the file."""
    since = takewhile(
        lambda a: a.kind not in (ATTEMPT_OK, ATTEMPT_NOT_MODIFIED), reversed(attempts)
    )
    found = [a for a in since if a.kind == ATTEMPT_ABSENT and a.listed == document.modified]
    return found[::-1]


def is_settled_absent(document: ListedFile, attempts: Sequence[Attempt]) -> bool:
    """Whether the server has answered 404 often enough at this list date to be believed."""
    absent = _absences(document, attempts)
    if not absent:
        return False
    if absent[-1].vouched and len(absent) >= ABSENT_SETTLES:
        return True
    return len({a.fetched_at.date() for a in absent}) >= UNVOUCHED_SETTLES


def is_lagging(document: ListedFile, attempts: Sequence[Attempt]) -> bool:
    """Whether the server still serves an older file than the list describes."""
    return bool(_lagging_tries(document, attempts)) and not is_handled(document, attempts)


def is_failing(document: ListedFile, attempts: Sequence[Attempt]) -> bool:
    """Whether the last fetch at this list date got no usable answer."""
    return bool(_failed_tries(document, attempts))


def is_known_unreadable(document: ListedFile, attempts: Sequence[Attempt]) -> bool:
    """Whether this row was recorded as naming no file, at this list date."""
    return any(a.kind == ATTEMPT_UNREADABLE and a.listed == document.modified for a in attempts)


def has_404(document: ListedFile, attempts: Sequence[Attempt]) -> bool:
    """Whether the server has already answered 404 for ``document`` at this list date."""
    return bool(_absences(document, attempts))


def ask_for[F: ListedFile](
    document: F,
    attempts: Sequence[Attempt],
    now: datetime,
    *,
    up_days: Container[date] | None = None,
    missing: Container[str] = (),
) -> Ask[F] | None:
    """Whether to ask for ``document`` now, given its attempts, oldest first.

    A failure on a day outside ``up_days`` (:attr:`TextState.up_days`; ``None``: every day)
    doesn't count. ``missing`` names the texts whose file is gone (:attr:`TextState.missing`).
    """
    if document.url is None or is_settled_absent(document, attempts):
        return None
    failed = [
        a
        for a in _failed_tries(document, attempts)
        if up_days is None or a.fetched_at.date() in up_days
    ]
    if failed and _rests(len(failed), failed[0], now):
        return None
    held = _newest_ok(attempts)
    if held is None or held.sha256 in missing:
        return Ask(document, ASK_NEW)
    if is_handled(document, attempts):
        return None
    # A date speaks for the file it came from, and only against a newer one: a renamed file, or
    # one now listed as older than the copy held (put back), is asked for whole.
    same_file = held.url == document.url and not precedes(document.modified, held.served)
    since = held.served if same_file else None
    lagging = _lagging_tries(document, attempts)
    if not lagging:
        return Ask(document, ASK_CHANGED, since)
    if _rests(len(lagging), lagging[-1], now):
        return None
    return Ask(document, ASK_LAGGING, since)


def plan[F: ListedFile](
    documents: Iterable[F],
    attempts: Mapping[str, Sequence[Attempt]],
    now: datetime,
    *,
    up_days: Container[date] | None = None,
    missing: Container[str] = (),
) -> list[Ask[F]]:
    """Every document to ask for, most urgent first: never captured, then changed, then
    lagging; within each, the newest list date first. A document that has answered 404 waits
    behind the others, so that a missing few can't stand in front of the files there are."""
    asks = [
        ask
        for d in documents
        if (
            ask := ask_for(
                d, attempts.get(d.resource_id, ()), now, up_days=up_days, missing=missing
            )
        )
    ]
    asks.sort(key=lambda a: a.document.modified or datetime.min, reverse=True)
    asks.sort(key=lambda a: _URGENCY[a.kind])  # stable: keeps the date order within each
    asks.sort(key=lambda a: has_404(a.document, attempts.get(a.document.resource_id, ())))
    return asks


class TextState:
    """What the text store holds, read from its manifests: every attempt, by document."""

    def __init__(self) -> None:
        self.attempts: dict[str, list[Attempt]] = {}
        #: The UTC days on which the server answered for at least one document.
        self.up_days: set[date] = set()
        #: The newest text of a document, where its file is not in the store.
        self.missing: set[str] = set()

    @classmethod
    def load(cls, store: RawStore) -> TextState:
        """Read every manifest of ``store``, one at a time, keeping only what the plan needs."""
        state = cls()
        for path in store.manifest_paths():
            for entry in store.read_manifest(path)["entries"]:
                state.add(entry["resource_id"], attempt_from_entry(entry))
        for tries in state.attempts.values():
            tries.sort(key=lambda a: a.fetched_at)
            held = _newest_ok(tries)
            if held is not None and not store.object_path(held.sha256).is_file():
                state.missing.add(held.sha256)
        return state

    def add(self, resource_id: str, attempt: Attempt) -> None:
        """Append an attempt, the newest of its document."""
        self.attempts.setdefault(resource_id, []).append(attempt)
        if attempt.server_up:
            self.up_days.add(attempt.fetched_at.date())

    def of(self, document: ListedFile) -> Sequence[Attempt]:
        """``document``'s attempts, oldest first."""
        return self.attempts.get(document.resource_id, ())

    def newest_held(
        self, count: int, *, besides: Container[str], folder: str | None = None
    ) -> list[Attempt]:
        """The ``count`` files the server most recently answered for, newest first: never one
        whose URL is in ``besides``, and only those under the URL ``folder`` when it is given."""
        newest = {}
        for tries in self.attempts.values():
            for a in reversed(tries):
                if a.kind in (ATTEMPT_OK, ATTEMPT_NOT_MODIFIED):
                    if a.url not in besides and folder in (None, a.url.rpartition("/")[0]):
                        newest[a.url] = a
                    break
        return nlargest(count, newest.values(), key=lambda a: a.fetched_at)

    def requests_on(self, day: str) -> int:
        """HTTP requests recorded on a UTC ``day`` (``YYYY-MM-DD``), retries included."""
        return sum(
            a.requests
            for tries in self.attempts.values()
            for a in tries
            if a.fetched_at.date().isoformat() == day
        )


def attempt_from_entry(entry: Mapping[str, Any]) -> Attempt:
    """A manifest entry as an :class:`Attempt`."""
    if entry["status"] == "ok":
        kind = ATTEMPT_OK
    elif entry.get(NOT_MODIFIED_KEY):
        kind = ATTEMPT_NOT_MODIFIED
    elif entry.get(ABSENT_KEY):
        kind = ATTEMPT_ABSENT
    elif entry.get(CUT_SHORT_KEY):
        kind = ATTEMPT_CUT_SHORT
    elif entry.get(UNREADABLE_KEY):
        kind = ATTEMPT_UNREADABLE
    else:
        kind = ATTEMPT_ERR
    listed = entry.get(LISTED_MODIFIED_KEY)
    return Attempt(
        fetched_at=datetime.fromisoformat(entry["fetched_at"]),
        kind=kind,
        listed=datetime.fromisoformat(listed) if listed else None,
        served=entry.get(
            IF_MODIFIED_SINCE_KEY if kind == ATTEMPT_NOT_MODIFIED else LAST_MODIFIED_KEY
        ),
        sha256=entry["sha256"] if kind == ATTEMPT_OK else None,
        url=entry["url"],
        requests=entry.get(REQUESTS_KEY, 1),
        vouched=bool(entry.get(VOUCHED_KEY)),
        server_up=kind in (ATTEMPT_OK, ATTEMPT_NOT_MODIFIED) or bool(entry.get(SERVER_UP_KEY)),
    )
