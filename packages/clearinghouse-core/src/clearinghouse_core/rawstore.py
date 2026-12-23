"""Raw-tier file store (#304): content-addressed objects + per-run manifests.

The file successor to the Postgres provenance pair (dropped in #412 PR F), feeding
the #302 pipeline:

- **objects** — pristine wire bodies stored once under their sha256
  (``<root>/<source>/objects/<sha[:2]>/<sha>``), immutable, deduplicated. The
  filename *is* the integrity baseline, as ``FetchEvent.content_hash`` was.
- **run manifests** — every fetch of a run recorded in one JSON document
  (``<root>/<source>/runs/<run_id>.json``), written atomically on close, so a
  crashed harvest leaves stray objects at worst, never a partial ledger.
- **latest.json** — a rebuildable index (resource_id → newest ok fetch) for
  freshness/TTL decisions; only successful fetches advance it.

skip_unchanged parity: a byte-identical re-fetch is recorded in the manifest
(the ledger sees the pull) while the object is stored once. Retention: the
tracked sources are archival (#54) — nothing here deletes; manifests are small
and kept indefinitely.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from clearinghouse_core.logging import get_logger

logger = get_logger(__name__)

RAW_ROOT_ENV = "USA_WA_RAW_ROOT"
_DEFAULT_ROOT = "raw"

#: Manifest-entry key saying how the bytes reached the store (#647). Absent on the entries
#: every harvest before #647 wrote, which were all fetched by our own client.
PROVENANCE_KEY = "provenance"

#: Our client fetched the bytes from the publisher, at the entry's ``url``.
PROVENANCE_FETCHED = "fetched"

#: Our client fetched the bytes from the Internet Archive's copy of the publisher's document:
#: the entry's ``url`` is the Archive's, and the adapter records the original beside it.
PROVENANCE_INTERNET_ARCHIVE = "internet-archive"

#: The bytes were handed over by an operator, not fetched by any client of ours: the entry's
#: ``url`` is where the operator *says* they came from, which nothing here verified.
PROVENANCE_OPERATOR_SUPPLIED = "operator-supplied"

#: A source audit's own client fetched the bytes and recorded them (vcrpy), and the
#: recording was imported later (#728): the entry's ``url`` and ``fetched_at`` are the
#: recording's, not the import's.
PROVENANCE_RESEARCH_RECORDING = "research-recording"

#: Every imported recording's resource id begins with this (#728). No staging model selects
#: it, and a harvest that adopts a recording adds its own id for the same object.
RESEARCH_RESOURCE_PREFIX = "research:"

#: Manifest-entry key naming the recording a harvest adopted (#28): the research id whose
#: object the entry cites under the harvest's own resource id.
ADOPTED_FROM_KEY = "adopted_from"

#: The fields every manifest entry carries. ``extra`` may add keys beside them, never
#: replace one: a forged ``sha256`` or ``url`` would mis-cite the stored bytes (#647 CR 2).
ENTRY_FIELDS = frozenset(
    {"resource_id", "sha256", "bytes", "fetched_at", "url", "status", "content_type"}
)


def get_raw_root() -> Path:
    """The raw store root: ``USA_WA_RAW_ROOT``, defaulting to ``raw/`` under the cwd."""
    return Path(os.environ.get(RAW_ROOT_ENV, _DEFAULT_ROOT))


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True)
class RawFetch:
    """One recorded fetch: the manifest entry, plus whether bytes were newly stored."""

    resource_id: str
    sha256: str | None
    bytes: int
    fetched_at: str
    url: str
    status: str
    content_type: str | None
    newly_stored: bool


@dataclass
class VerifyResult:
    """Outcome of a :func:`verify_store` pass over manifest-referenced objects."""

    objects_verified: int = 0
    bytes_verified: int = 0
    mismatched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    exhausted_budget: bool = False
    last_key: tuple[str, str] | None = None

    @property
    def clean(self) -> bool:
        """True when the pass found no mismatched and no missing objects."""
        return not self.mismatched and not self.missing


class UnreadableObject(ValueError):
    """A stored object's file can't be turned back into bytes: damage, whatever its name says."""


@dataclass(frozen=True)
class RecordOutcome:
    """What one :func:`record_fetch` did: exactly one of the three shapes —
    a payload landed, the resource was TTL-fresh, or the fetch errored."""

    payload: Any | None
    skipped_fresh: bool
    error: bool


class RawStore:
    """One source's slice of the raw store. Cheap to construct; directories on demand."""

    def __init__(self, root: Path | str, source: str) -> None:
        self.root = Path(root)
        self.source = source
        self.source_dir = self.root / source
        self.objects_dir = self.source_dir / "objects"
        self.runs_dir = self.source_dir / "runs"

    def put_object(self, body: bytes) -> tuple[str, bool]:
        """Store ``body`` under its sha256. Returns ``(sha256, newly_stored)``.

        Deliberately trusts an existing file's name over its bytes: a corrupted
        object on disk is NOT repaired by a later genuine re-fetch — the
        integrity sweep detects the mismatch and repair is a manual act, so a
        tampered store never self-launders under routine harvesting.
        """
        sha = hashlib.sha256(body).hexdigest()
        path = self.object_path(sha)
        if path.exists():
            return sha, False
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_bytes(self._encode(body))
        tmp.replace(path)
        return sha, True

    def object_path(self, sha256: str) -> Path:
        """Sharded on-disk path of the object stored under ``sha256``."""
        return self.objects_dir / sha256[:2] / sha256

    def read_object(self, sha256: str) -> bytes:
        """The bytes stored under ``sha256``, unverified. :class:`UnreadableObject` when the
        file is there but damaged past reading; ``FileNotFoundError`` when it isn't."""
        return self._decode(self.object_path(sha256).read_bytes())

    def _encode(self, body: bytes) -> bytes:
        """``body`` as its object file holds it: here, the bytes themselves
        (:class:`~clearinghouse_core.textstore.TextStore` compresses them)."""
        return body

    def _decode(self, stored: bytes) -> bytes:
        return stored

    def open_run(self, run_id: str | None = None) -> RawRun:
        """Start recording one harvest run (buffered; visible on ``close``)."""
        return RawRun(self, run_id=run_id)

    def manifest_paths(self) -> list[Path]:
        """Every closed run manifest of this source, oldest first."""
        if not self.runs_dir.is_dir():
            return []
        return sorted(self.runs_dir.glob("*.json"))

    @staticmethod
    def read_manifest(path: Path) -> dict:
        """One closed manifest: its run id, its times and its ``entries``."""
        return json.loads(path.read_text())

    def latest(self) -> dict[str, dict]:
        """The resource_id → newest-ok-fetch index. Empty when nothing succeeded yet."""
        path = self.source_dir / "latest.json"
        if not path.is_file():
            return {}
        return json.loads(path.read_text())

    def is_fresh(self, resource_id: str, *, ttl_days: float, now: datetime | None = None) -> bool:
        """True when the newest ok fetch of ``resource_id`` is within ``ttl_days``."""
        entry = self.latest().get(resource_id)
        if entry is None:
            return False
        fetched = datetime.strptime(entry["fetched_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(
            tzinfo=UTC
        )
        now = now or datetime.now(UTC)
        return now - fetched <= timedelta(days=ttl_days)

    def _update_latest(self, entries: list[dict], run_id: str) -> None:
        # Read-modify-write under an exclusive per-source flock: two runs
        # closing concurrently on one source (a live harvest + the #305 export,
        # the overlap ``raw_export`` blessed until #412 PR F) must not clobber
        # each other's entries.
        self.source_dir.mkdir(parents=True, exist_ok=True)
        with open(self.source_dir / ".latest.lock", "w") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                self._update_latest_locked(entries, run_id)
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    def rebuild_latest(self) -> int:
        """Rebuild ``latest.json`` from the run manifests alone; returns its entry count.

        The index is mutable, so the #434 backup mirrors only the objects and the
        manifests, and a restore calls this to bring the index back. It starts from
        nothing — an entry no manifest supports is dropped — and replays every
        manifest oldest first under the same rule a closing run applies, so it
        reproduces the index a store built run by run. (Two runs recording one
        resource at the *same* ``fetched_at`` are the only case where replay order
        could matter; run ids sort by their start second first.)
        """
        self.source_dir.mkdir(parents=True, exist_ok=True)
        with open(self.source_dir / ".latest.lock", "w") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                latest: dict[str, dict] = {}
                for manifest in self.manifest_paths():
                    document = json.loads(manifest.read_text())
                    _merge_latest(latest, document["entries"], document["run_id"])
                self._write_latest(latest)
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)
        return len(latest)

    def _update_latest_locked(self, entries: list[dict], run_id: str) -> None:
        latest = self.latest()
        _merge_latest(latest, entries, run_id)
        self._write_latest(latest)

    def _write_latest(self, latest: dict[str, dict]) -> None:
        path = self.source_dir / "latest.json"
        tmp = path.with_name(f".latest.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(latest, indent=2, sort_keys=True) + "\n")
        tmp.replace(path)


def _merge_latest(latest: dict[str, dict], entries: list[dict], run_id: str) -> None:
    """Advance ``latest`` by one run's entries: ok fetches only, newest ``fetched_at`` wins."""
    for entry in entries:
        if entry["status"] != "ok":
            continue
        current = latest.get(entry["resource_id"])
        if current is not None and current["fetched_at"] >= entry["fetched_at"]:
            # A later run recording an older fetch (the #305 corpus export)
            # must not regress the index past the live harvest.
            continue
        latest[entry["resource_id"]] = {
            "sha256": entry["sha256"],
            "fetched_at": entry["fetched_at"],
            "run_id": run_id,
        }


class RawRun:
    """Recorder for one harvest run. Entries buffer in memory; :meth:`close` is the
    single write that makes the run visible (temp file + rename)."""

    def __init__(self, store: RawStore, *, run_id: str | None = None) -> None:
        self.store = store
        self.run_id = run_id or (
            datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + f"-{secrets.token_hex(3)}"
        )
        self.started_at = _utc_iso(datetime.now(UTC))
        self._entries: list[dict] = []

    @property
    def manifest_path(self) -> Path:
        return self.store.runs_dir / f"{self.run_id}.json"

    @property
    def recorded(self) -> int:
        """Entries recorded so far: none are in the store until :meth:`close`."""
        return len(self._entries)

    def record(
        self,
        resource_id: str,
        body: bytes | None,
        *,
        url: str,
        status: str = "ok",
        content_type: str | None = None,
        fetched_at: datetime | None = None,
        extra: dict | None = None,
    ) -> RawFetch:
        """Record one fetch; stores ``body`` when present. ``status`` mirrors the
        FetchEvent vocabulary (``ok`` | ``err`` | ``skipped``); ``extra`` merges
        additional keys into the manifest entry (e.g. the retired #305 export's
        ``unbaselined`` marker)."""
        sha: str | None = None
        newly = False
        size = 0
        if body is not None:
            sha, newly = self.store.put_object(body)
            size = len(body)
        fetch = RawFetch(
            resource_id=resource_id,
            sha256=sha,
            bytes=size,
            fetched_at=_utc_iso(fetched_at or datetime.now(UTC)),
            url=url,
            status=status,
            content_type=content_type,
            newly_stored=newly,
        )
        self._entries.append(
            {
                "resource_id": fetch.resource_id,
                "sha256": fetch.sha256,
                "bytes": fetch.bytes,
                "fetched_at": fetch.fetched_at,
                "url": fetch.url,
                "status": fetch.status,
                "content_type": fetch.content_type,
                **(extra or {}),
            }
        )
        return fetch

    def close(self) -> Path:
        """Write the manifest atomically and update ``latest.json``."""
        self.store.runs_dir.mkdir(parents=True, exist_ok=True)
        document = {
            "source": self.store.source,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "closed_at": _utc_iso(datetime.now(UTC)),
            "entries": self._entries,
        }
        path = self.manifest_path
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(document, indent=2) + "\n")
        tmp.replace(path)
        self.store._update_latest(self._entries, self.run_id)
        return path


#: A ``urn:<nid>:<nss>`` (RFC 8141), the stated name of a document no web address reaches.
_URN = re.compile(r"^urn:[a-z0-9][a-z0-9-]{0,31}:\S+$", re.IGNORECASE)


def _check_handover(stated_url: str, extra: dict | None) -> str:
    """What the caller states about a handed-over file, checked before a byte is read."""
    clashes = sorted(ENTRY_FIELDS & set(extra or {}))
    if clashes:
        raise ValueError(f"extra may not replace the entry's own fields: {clashes}")
    url = stated_url.strip()
    if url.lower().startswith(("http://", "https://")) or _URN.match(url):
        return url
    raise ValueError(f"stated_url must be an http(s) address or a urn:, got {stated_url!r}")


def ingest_operator_file(
    store: RawStore,
    resource_id: str,
    path: Path | str,
    *,
    stated_url: str,
    content_type: str | None = None,
    expected_sha256: str | None = None,
    extra: dict | None = None,
) -> RawFetch:
    """Archive a file an operator supplied as ``resource_id``, in a one-entry run (#647).

    The path for a document whose publisher refuses automated clients (a 403, a JavaScript
    challenge) and which we will not fetch by impersonating a browser: a person downloads it
    and hands it over. It lands exactly as a fetch would — the bytes under their sha256 first,
    then a manifest that becomes visible on close — so ``latest.json``, staging and the
    integrity sweep cannot tell the routes apart except by the entry's
    :data:`PROVENANCE_KEY`, which is always :data:`PROVENANCE_OPERATOR_SUPPLIED` here
    (``extra`` cannot relabel it).

    ``stated_url`` is recorded as the entry's ``url``: where the operator says the bytes came
    from, not where they were read. It is an ``http(s)`` address, or a ``urn:`` for a document
    that has none, such as an email (#704). The local path is never recorded — it is the
    operator's machine, and manifests publish through ``stg_raw_fetches``. ``expected_sha256``,
    when the file came with a digest, is checked before anything is written.

    Raises ``ValueError``, writing nothing, on an empty file, a stated URL that is neither,
    a digest mismatch, or an ``extra`` key naming one of the entry's own
    :data:`ENTRY_FIELDS`. The caller owns the resource id: an adapter
    computes the one its own fetch would have used.
    """
    _check_handover(stated_url, extra)
    return ingest_operator_bytes(
        store,
        resource_id,
        Path(path).read_bytes(),
        stated_url=stated_url,
        content_type=content_type,
        expected_sha256=expected_sha256,
        extra=extra,
    )


def ingest_operator_bytes(
    store: RawStore,
    resource_id: str,
    body: bytes,
    *,
    stated_url: str,
    content_type: str | None = None,
    expected_sha256: str | None = None,
    extra: dict | None = None,
) -> RawFetch:
    """:func:`ingest_operator_file` for bytes an adapter derived from a handed-over file.

    For an email reduced to the headers its signatures cover (#704), so the reduction
    needs no temporary file. The same checks, the same provenance, the same one-entry run.
    """
    url = _check_handover(stated_url, extra)
    if not body:
        raise ValueError(f"{resource_id}: the operator-supplied file is empty")
    actual = hashlib.sha256(body).hexdigest()
    if expected_sha256 is not None and expected_sha256.strip().lower() != actual:
        raise ValueError(
            f"{resource_id}: the file's sha256 is {actual}, not the stated {expected_sha256}"
        )
    run = store.open_run()
    fetch = run.record(
        resource_id,
        body,
        url=url,
        content_type=content_type,
        extra={**(extra or {}), PROVENANCE_KEY: PROVENANCE_OPERATOR_SUPPLIED},
    )
    run.close()
    return fetch


def research_resource_id(issue: int | str, name: str) -> str:
    """The resource id of one research recording: ``research:<issue>:<cassette name>``."""
    return f"{RESEARCH_RESOURCE_PREFIX}{issue}:{name}"


@dataclass(frozen=True)
class Recording:
    """One recorded response, read off disk, to be imported as :func:`ingest_recordings` does."""

    resource_id: str
    body: bytes
    url: str
    fetched_at: datetime
    content_type: str | None
    expected_sha256: str


@dataclass
class RecordingImport:
    """What one :func:`ingest_recordings` call did (or, on a dry run, would do)."""

    imported: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    bytes: int = 0


def _check_recording(recording: Recording, held: dict | None) -> bool:
    """Refuse a recording the store must not take; ``True`` when it is already held."""
    rid = recording.resource_id
    if not rid.startswith(RESEARCH_RESOURCE_PREFIX):
        raise ValueError(f"{rid}: a recording's id must begin {RESEARCH_RESOURCE_PREFIX!r}")
    if not recording.url.lower().startswith(("http://", "https://")):
        raise ValueError(f"{rid}: the recorded url must be http(s), got {recording.url!r}")
    if recording.fetched_at.tzinfo is None:
        raise ValueError(f"{rid}: fetched_at has no time zone")
    if not recording.body:
        raise ValueError(f"{rid}: the recorded body is empty")
    actual = hashlib.sha256(recording.body).hexdigest()
    if recording.expected_sha256.strip().lower() != actual:
        raise ValueError(
            f"{rid}: the body's sha256 is {actual}, not the recorded {recording.expected_sha256}"
        )
    if held is None:
        return False
    if held["sha256"] != actual:
        raise ValueError(f"{rid}: already imported with sha256 {held['sha256']}, not {actual}")
    return True


def ingest_recordings(
    store: RawStore, recordings: list[Recording], *, dry_run: bool = False
) -> RecordingImport:
    """Import a source audit's recorded responses into ``store``, in one run (#728).

    A recording is evidence a client of ours already fetched, so the raw store keeps it as the
    recording of record: the bytes under their sha256, an entry carrying the recording's own
    ``url`` and ``fetched_at`` (never the import time) and :data:`PROVENANCE_RESEARCH_RECORDING`.
    The ids live under :data:`RESEARCH_RESOURCE_PREFIX`; a harvest that adopts one records its
    own id against the same object, which content addressing makes free.

    Every recording is checked before the first byte is written, so a refusal leaves the store
    as it was: ``ValueError`` on an id outside the prefix or given twice, a non-http(s) url, a
    naive ``fetched_at``, an empty body, a digest mismatch, or an id already imported with
    other bytes. An id already imported with the same bytes is skipped (listed in
    ``already``), so a re-run writes nothing. ``dry_run`` makes every check and writes nothing.
    No request is made: the bytes are the caller's.
    """
    held = store.latest()
    seen: set[str] = set()
    fresh: list[Recording] = []
    result = RecordingImport()
    for recording in recordings:
        if recording.resource_id in seen:
            raise ValueError(f"{recording.resource_id}: given twice in one import")
        seen.add(recording.resource_id)
        if _check_recording(recording, held.get(recording.resource_id)):
            result.already.append(recording.resource_id)
        else:
            fresh.append(recording)
    result.imported = [r.resource_id for r in fresh]
    result.bytes = sum(len(r.body) for r in fresh)
    if dry_run or not fresh:
        return result
    run = store.open_run()
    for recording in fresh:
        run.record(
            recording.resource_id,
            recording.body,
            url=recording.url,
            content_type=recording.content_type,
            fetched_at=recording.fetched_at,
            extra={PROVENANCE_KEY: PROVENANCE_RESEARCH_RECORDING},
        )
    run.close()
    return result


def adopt_recording(run: RawRun, research_id: str, resource_id: str) -> RawFetch:
    """Cite an imported recording under a harvest's own ``resource_id``, instead of asking the
    publisher for the same bytes again (#28; #728's import made the recording).

    The entry carries the recording's ``url``, ``content_type`` and ``fetched_at`` (when our
    client fetched the bytes, not now), :data:`PROVENANCE_RESEARCH_RECORDING`, and
    :data:`ADOPTED_FROM_KEY`. Content addressing makes it free: the object is already stored.
    Its bytes are re-read and checked against their name first, so a corrupted object is
    refused rather than cited again.

    ``ValueError`` on an adoption outside the rule: ``research_id`` not a recording or not
    held, or ``resource_id`` itself under :data:`RESEARCH_RESOURCE_PREFIX`. The entry joins
    ``run``'s manifest when the caller closes it."""
    store = run.store
    if not research_id.startswith(RESEARCH_RESOURCE_PREFIX):
        raise ValueError(f"{research_id}: only a research recording is adopted")
    if resource_id.startswith(RESEARCH_RESOURCE_PREFIX):
        raise ValueError(f"{resource_id}: an adoption names the harvest's own id")
    held = store.latest().get(research_id)
    if held is None:
        raise ValueError(f"{research_id}: no such recording in the store")
    manifest = json.loads((store.runs_dir / f"{held['run_id']}.json").read_text())
    [entry] = [
        e
        for e in manifest["entries"]
        if e["resource_id"] == research_id and e["sha256"] == held["sha256"]
    ]
    body = store.read_object(held["sha256"])
    if hashlib.sha256(body).hexdigest() != held["sha256"]:
        raise ValueError(f"{research_id}: the held object's bytes do not match its sha256")
    return run.record(
        resource_id,
        body,
        url=entry["url"],
        content_type=entry["content_type"],
        fetched_at=datetime.strptime(entry["fetched_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(
            tzinfo=UTC
        ),
        extra={PROVENANCE_KEY: PROVENANCE_RESEARCH_RECORDING, ADOPTED_FROM_KEY: research_id},
    )


async def record_fetch(
    run: RawRun,
    store: RawStore,
    resource_id: str,
    url: str,
    fetcher: Callable[[], Awaitable[Any]],
    counters: dict[str, int],
    ttl_days: float,
    *,
    log_event: str,
) -> RecordOutcome:
    """The shared Phase-A loop body: TTL fresh-skip, fetch, per-resource error
    containment, dedup-aware record. One implementation for every harvester —
    the three hand-rolled copies diverged (#302 CR).

    ``counters`` must carry ``fetched``/``unchanged``/``skipped_fresh``/``errors``.
    ``fetcher`` returns an adapter fetch object exposing ``.wire`` (bytes) and
    optionally ``.content_type`` and ``.url``. A non-``None`` ``.url`` replaces
    ``url`` in the record: a fetcher that found its wire somewhere other than
    where the caller pointed it (#575) says where. A skipped or failed fetch has
    no payload, so its record keeps ``url``, where the attempt began. An error
    is contained: recorded ``err``, logged under ``log_event``, counted — never
    raised.

    One exception: a payload with ``wire=None`` raises ``ValueError``. That is a
    broken transport contract, not per-resource weather (CR 44), so a caller
    wraps it in :class:`~clearinghouse_core.job.JobFailure` to keep its counters
    on the failed run (#331).
    """
    if ttl_days and store.is_fresh(resource_id, ttl_days=ttl_days):
        run.record(resource_id, None, url=url, status="skipped")
        counters["skipped_fresh"] += 1
        return RecordOutcome(payload=None, skipped_fresh=True, error=False)
    try:
        payload = await fetcher()
    except Exception:
        logger.exception(log_event, extra={"resource_id": resource_id})
        run.record(resource_id, None, url=url, status="err")
        counters["errors"] += 1
        return RecordOutcome(payload=None, skipped_fresh=False, error=True)
    if payload.wire is None:
        # A broken transport contract, not per-resource weather (CR 44):
        # recording it "ok" would write a null-sha latest entry that TTL then
        # honors — a resource with no stored bytes becoming "fresh".
        raise ValueError(f"fetcher for {resource_id!r} returned a payload with wire=None")
    recorded = run.record(
        resource_id,
        payload.wire,
        url=getattr(payload, "url", None) or url,
        content_type=getattr(payload, "content_type", None),
    )
    counters["fetched"] += 1
    if not recorded.newly_stored:
        counters["unchanged"] += 1
    return RecordOutcome(payload=payload, skipped_fresh=False, error=False)


def verify_store(
    root: Path | str,
    source: str | None = None,
    *,
    byte_budget: int | None = None,
    after: tuple[str, str] | None = None,
    store_class: type[RawStore] = RawStore,
) -> VerifyResult:
    """Re-hash every manifest-referenced object against its name.

    A mismatch is corruption or tamper (the #54 posture); a missing object is a
    manifest pointing at bytes that are gone. ``byte_budget`` bounds one pass
    (the sweep's rolling-slice idiom); ``exhausted_budget`` says the pass was
    partial, not that the store is clean. ``after`` resumes strictly past a
    ``(source, sha)`` key from an earlier pass's ``last_key`` — the caller owns
    persisting the cursor and wrapping at the tail. ``store_class`` is how the objects are
    read (#748: :class:`~clearinghouse_core.textstore.TextStore`); budgets count the bytes
    hashed, not the bytes on disk.
    """
    root = Path(root)
    sources = [source] if source else sorted(p.name for p in root.iterdir() if p.is_dir())
    result = VerifyResult()
    expected: dict[tuple[str, str], int] = {}
    for src in sources:
        store = store_class(root, src)
        for manifest_path in store.manifest_paths():
            manifest = json.loads(manifest_path.read_text())
            for entry in manifest["entries"]:
                if entry["sha256"]:
                    expected[(src, entry["sha256"])] = entry["bytes"]
    for (src, sha), _size in sorted(expected.items()):
        if after is not None and (src, sha) <= after:
            continue
        if byte_budget is not None and result.bytes_verified >= byte_budget:
            result.exhausted_budget = True
            break
        result.last_key = (src, sha)
        store = store_class(root, src)
        if not store.object_path(sha).is_file():
            result.missing.append(sha)
            continue
        try:
            body = store.read_object(sha)
        except UnreadableObject:
            result.mismatched.append(sha)
            result.objects_verified += 1
            continue
        if hashlib.sha256(body).hexdigest() != sha:
            result.mismatched.append(sha)
        result.objects_verified += 1
        result.bytes_verified += len(body)
    return result
