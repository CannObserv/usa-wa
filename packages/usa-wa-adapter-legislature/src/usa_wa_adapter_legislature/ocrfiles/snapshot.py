"""What the raw store says about one code (#761, spec § Snapshots). Pure over the manifests.

Shared by the harvest (what to fetch next) and, in PR B, by staging (which complete snapshot
to build). It imports no transport, so the pipeline may import it (the import-linter ban).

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
  builds that chapter from nothing;
- ``unreadable``: a 200 that read as no digest, recorded ``err`` with its bytes and
  ``extra.unreadable`` (review round 5). It confirms no held wire and never settles, but the
  server answered: it ends a run of 404s (round 8). By the spec (§ How the gates apply) parse
  failures never hold the rest: the harvest counts a chapter answered so on two UTC days since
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
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import OcrCode
from usa_wa_adapter_legislature.ocrfiles.publish_info import (
    PublishInfo,
    UnreadablePublishInfo,
    parse_publish_info,
)
from usa_wa_adapter_legislature.ocrfiles.resources import publish_id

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


def _attempt(entry: dict) -> Attempt | None:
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

    @classmethod
    def load(cls, store: RawStore, code: OcrCode) -> CodeState:
        """Read every closed manifest of ``store``. A half-written one contributes nothing."""
        state = cls(store, code)
        prefix = f"{code.cite}-"
        attempts = []
        for path in store.manifest_paths():
            try:
                entries = json.loads(path.read_text())["entries"]
            except (json.JSONDecodeError, KeyError):
                continue
            for entry in entries:
                if not str(entry.get("resource_id", "")).startswith(prefix):
                    continue
                attempt = _attempt(entry)
                if attempt is not None:
                    attempts.append(attempt)
        for attempt in sorted(attempts, key=lambda a: a.fetched_at):
            state.add(attempt)
        return state

    def add(self, attempt: Attempt) -> None:
        """Note one attempt as the newest of its resource (the harvest, as it records)."""
        self._histories.setdefault(attempt.resource_id, History()).attempts.append(attempt)

    def history(self, resource_id: str) -> History:
        """The resource's attempts; empty when it was never asked."""
        return self._histories.get(resource_id, History())

    def resource_ids(self) -> set[str]:
        """Every resource with an attempt."""
        return set(self._histories)

    def requests_on(self, day: str) -> int:
        """Requests this code's store recorded on a UTC ``day`` (``YYYY-MM-DD``): every attempt
        is one, whatever it answered."""
        return sum(
            attempt.requests
            for history in self._histories.values()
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
