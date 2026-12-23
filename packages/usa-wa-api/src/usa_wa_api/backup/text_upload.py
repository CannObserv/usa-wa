"""The text store's part of the nightly backup (#748): ``text/`` to its own bucket.

The text store (:mod:`clearinghouse_core.textstore`) goes up by the raw mirror's rules —
create-only, hashed first, a mismatch refused — with three differences:

- **Uncompressed.** ``text/<source>/objects/<aa>/<sha256>`` holds the bytes its name hashes,
  so a reader can check one knowing nothing of how this host stores it.
- **Run by run, oldest first: a run's objects, then its manifest.** A manifest in the bucket
  means the pass that sent it had already dealt with every object it names, so a backlog is
  confirmed run by run. Objects no closed run names go last: a crashed harvest's, perhaps the
  only copy of a text since replaced.
- **In a time budget.** What is left waits for the next night, counted.

**The receipt** (:mod:`clearinghouse_core.receipt`) says what the bucket is confirmed to
hold. It is worked out from the bucket's own listing, never from an earlier receipt, and
written before the first upload and after every run that sent something. So a pass that stops
anywhere confirms what it finished, and a rebuilt host gets a full one from its first pass.

**One bad file holds back only itself.** An object that is missing, unreadable or no longer
matches its name is refused, reported every night, and named beside its runs in the receipt.
The repair is by hand: move the file out of the store, and the harvest fetches it again.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from clearinghouse_core.logging import get_logger
from clearinghouse_core.rawstore import UnreadableObject
from clearinghouse_core.receipt import StoreReceipt, write_receipt
from clearinghouse_core.textstore import TextStore
from usa_wa_api.backup.gcs import LIST_TIMEOUT_SECONDS, create_object, iso, list_names
from usa_wa_api.backup.raw_mirror import SHA_RE, TEXT, scan

logger = get_logger(__name__)


@dataclass
class TextResult:
    """One upload pass, counted. ``local`` counts objects and manifests alike."""

    local: int = 0
    present: int = 0
    uploaded: int = 0
    unchanged: int = 0
    planned: int = 0
    left: int = 0
    remote_only: int = 0
    confirmed_objects: int = 0
    refused: list[str] = field(default_factory=list)
    unrecognized: list[str] = field(default_factory=list)
    receipt_error: str | None = None
    #: The upload failure that ended the pass; ``None`` when it ran its course.
    stopped_by: str | None = None


@dataclass(frozen=True)
class _Run:
    """One closed run: its manifest's name in the bucket, and its objects' names."""

    source: str
    run_id: str
    manifest: str
    objects: tuple[str, ...]


def _read_run(key: str, manifest: bytes) -> _Run:
    """The run whose ``manifest`` goes by ``key``. Raises on one that is damaged."""
    _, source, _, name = PurePosixPath(key).parts
    shas = {entry["sha256"] for entry in json.loads(manifest)["entries"]} - {None}
    if bad := [sha for sha in shas if not SHA_RE.fullmatch(sha)]:
        raise ValueError(f"{key}: not a sha256: {bad[0]!r}")
    prefix = f"{TEXT.prefix}/{source}/objects"
    return _Run(
        source=source,
        run_id=name.removesuffix(".json"),
        manifest=key,
        objects=tuple(f"{prefix}/{sha[:2]}/{sha}" for sha in sorted(shas)),
    )


class _Pass:
    """One pass: what is here, what the bucket holds so far, and what was refused."""

    def __init__(self, client: Any, bucket: str, root: Path, *, workdir: Path, host: str) -> None:
        self.client, self.bucket, self.root = client, bucket, root
        self.workdir, self.host = workdir, host
        self.files, unrecognized = scan(root, TEXT)
        self.held = list_names(client, bucket, f"{TEXT.prefix}/")
        self.refused: dict[str, None] = {}  # ordered, each once
        self.result = TextResult(
            local=len(self.files),
            present=len(self.files.keys() & self.held),
            remote_only=len(self.held - self.files.keys()),
            unrecognized=unrecognized,
        )
        self.digests: dict[str, str] = {}  # each manifest, as it was when read
        self.runs = self._read_runs()

    def _read_runs(self) -> list[_Run]:
        """Every readable run, oldest first. A damaged manifest is refused here. If the bucket
        holds a copy, that one speaks for the run; if not, its objects go up as text no run
        names."""
        runs = []
        for key, path in self.files.items():
            if "/runs/" not in key:
                continue
            try:
                manifest = path.read_bytes()
                runs.append(_read_run(key, manifest))
                self.digests[key] = hashlib.sha256(manifest).hexdigest()
            except (OSError, ValueError, KeyError, TypeError):
                self.refused[key] = None
                if (run := self._remote_run(key)) is not None:
                    runs.append(run)
        return sorted(runs, key=lambda run: (run.run_id, run.source))

    def _remote_run(self, key: str) -> _Run | None:
        """The run by the bucket's copy of its manifest; ``None`` without a readable one."""
        if key not in self.held:
            return None
        manifest = io.BytesIO()
        blob = self.client.bucket(self.bucket).blob(key)
        try:
            blob.download_to_file(manifest, timeout=LIST_TIMEOUT_SECONDS)
            return _read_run(key, manifest.getvalue())
        except Exception:  # whatever it is, it is this one run's trouble
            logger.exception("backup_text_manifest_unreadable", extra={"key": key})
            return None

    def loose(self) -> list[str]:
        """The objects here that no readable run names."""
        named = {key for run in self.runs for key in run.objects}
        return [key for key in self.files if "/objects/" in key and key not in named]

    def waiting(self, keys: Iterable[str]) -> list[str]:
        """Those of ``keys`` neither in the bucket nor refused."""
        return [key for key in keys if key not in self.held and key not in self.refused]

    def body(self, key: str) -> bytes | None:
        """The bytes to send as ``key``; ``None`` when the file here can't supply them."""
        path = self.files.get(key)
        if path is None:
            return None
        try:
            if "/runs/" in key:
                body, sha = path.read_bytes(), self.digests[key]
            else:
                _, source, _, _, sha = PurePosixPath(key).parts
                body = TextStore(self.root, source).read_object(sha)
        except (OSError, UnreadableObject):
            return None
        return body if hashlib.sha256(body).hexdigest() == sha else None

    def send(self, key: str, *, dry_run: bool) -> None:
        """Upload one file, or refuse it."""
        body = self.body(key)
        if body is None:
            self.refused[key] = None
            return
        if dry_run:
            self.held.add(key)
            self.result.planned += 1
            return
        staged = self.workdir / "text-upload"
        staged.write_bytes(body)
        try:
            outcome = create_object(
                self.client,
                self.bucket,
                key,
                staged,
                sha256=hashlib.sha256(body).hexdigest(),
                metadata={"source_host": self.host},
                content_type=(
                    "application/json" if key.endswith(".json") else "application/octet-stream"
                ),
            )
        finally:
            staged.unlink()
        self.held.add(key)
        setattr(self.result, outcome, getattr(self.result, outcome) + 1)

    def receipt(self) -> StoreReceipt:
        """What the bucket holds of the runs here, as of now."""
        runs: dict[str, dict[str, list[str]]] = {}
        confirmed: set[str] = set()
        for run in self.runs:
            if run.manifest not in self.held:
                continue
            here = self.held.intersection(run.objects)
            confirmed |= here
            runs.setdefault(run.source, {})[run.run_id] = [
                PurePosixPath(key).name for key in run.objects if key not in here
            ]
        return StoreReceipt(
            bucket=self.bucket,
            written_at=iso(datetime.now(UTC)),
            objects=len(confirmed),
            runs=runs,
        )


def upload_text(
    client: Any,
    bucket: str,
    root: Path,
    *,
    receipt_path: Path,
    workdir: Path,
    host: str,
    out_of_time: Callable[[], bool],
    dry_run: bool = False,
) -> TextResult:
    """One pass over ``root``: send what the bucket lacks until ``out_of_time``, keeping the
    receipt at ``receipt_path`` in step. ``dry_run`` hashes and plans but writes nothing,
    here or there.

    A receipt that can't be written is reported, never a reason to stop: the text off the
    host matters more. An upload that fails past the SDK's own retries (two minutes) ends the
    pass, which still reports what it did and what it refused; the next night starts there.
    """
    work = _Pass(client, bucket, root, workdir=workdir, host=host)

    def write() -> None:
        receipt = work.receipt()
        work.result.confirmed_objects = receipt.objects
        try:
            write_receipt(receipt_path, receipt)
            work.result.receipt_error = None
        except OSError as exc:
            work.result.receipt_error = str(exc)

    if dry_run:
        work.result.receipt_error = _unwritable(receipt_path)
    else:
        write()
    for batch in [*((*run.objects, run.manifest) for run in work.runs), work.loose()]:
        todo = work.waiting(batch)
        try:
            for key in todo:
                if out_of_time():
                    break
                work.send(key, dry_run=dry_run)
        except Exception as exc:
            logger.exception("backup_text_upload_stopped")
            work.result.stopped_by = f"{type(exc).__name__}: {exc}"
        if todo and not dry_run:
            write()
        if work.waiting(batch):
            break
    work.result.refused = list(work.refused)
    work.result.left = len(work.waiting(work.files))
    return work.result


def _unwritable(receipt_path: Path) -> str | None:
    """Why a receipt could not be written there, for a dry run that writes none."""
    if os.access(receipt_path.parent, os.W_OK | os.X_OK):
        return None
    return f"{receipt_path.parent} is missing, or not writable by this user"
