"""The receipt (#748, #670): what one job has confirmed off the host, for another to act on.

The nightly backup holds the only key to the buckets, so nothing else can ask what is in
them. It writes the answer to a local file, ``<receipts dir>/<name>.json``: the bucket's
name, every run whose manifest is there, and beside each run any object of it that is not.
**A run absent from the receipt is unconfirmed**, whatever of it the bucket holds.

**The writer and the reader are different users, and the reader trusts nothing.** The
directory (``USA_WA_RECEIPTS_DIR``) is root's, writable by the writer's group and readable
by all. Whoever holds the writer's user could leave a link there to a file only the reader
may open, so :func:`read_receipt` follows no link, waits on no pipe, and takes no document
of another shape. It raises rather than guess: a caller keeps the last receipt it could read.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

RECEIPTS_DIR_ENV = "USA_WA_RECEIPTS_DIR"
_DEFAULT_DIR = "/var/lib/usa-wa-receipts"

#: The text store's receipt, in that directory.
TEXT_RECEIPT = "text.json"
#: The published datasets' (#670): the dataset is the source, and a version of it the run.
#: Only versions still on this host are named, so it names fewer once they are pruned.
DATASETS_RECEIPT = "datasets.json"

#: The document's shape. A reader refuses any other.
VERSION = 1
#: Far past any real receipt: a run is about 30 bytes, and one with nothing missing is most.
MAX_BYTES = 16 * 1024 * 1024

_BUCKET_RE = re.compile(r"[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]")
_SHA_RE = re.compile(r"[0-9a-f]{64}")


class BadReceipt(ValueError):
    """The file is there but is not a receipt this code can act on."""


@dataclass(frozen=True)
class StoreReceipt:
    """What a bucket is confirmed to hold of one content-addressed store."""

    bucket: str
    #: When the receipt was written, ISO 8601 UTC.
    written_at: str
    #: Distinct objects confirmed, over every run named. For people: it can rise while a run
    #: drops out, so a reader compares two receipts run by run.
    objects: int
    #: ``source -> run id -> the sha256 of each object the run names that is not there``.
    runs: dict[str, dict[str, list[str]]]


def get_receipts_dir() -> Path:
    """Where receipts are kept: ``USA_WA_RECEIPTS_DIR``, by default outside ``/home``."""
    return Path(os.environ.get(RECEIPTS_DIR_ENV, _DEFAULT_DIR))


def write_receipt(path: Path, receipt: StoreReceipt) -> None:
    """Replace ``path`` whole, by rename: a reader sees the last receipt or this one."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(json.dumps({"version": VERSION, **asdict(receipt)}, indent=1) + "\n")
        tmp.chmod(0o644)  # the reader is another user, whatever this one's umask
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def unwritable(path: Path) -> str | None:
    """Why a receipt could not be written at ``path``, for a dry run that writes none."""
    if os.access(path.parent, os.W_OK | os.X_OK):
        return None
    return f"{path.parent} is missing, or not writable by this user"


def read_receipt(path: Path) -> StoreReceipt:
    """The receipt at ``path``. ``FileNotFoundError`` when there is none, and
    :class:`BadReceipt` when what is there is not a plain file holding one."""
    try:
        document = json.loads(_read_plain(path))
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, BadReceipt):
            raise
        raise BadReceipt(f"{path}: not JSON: {type(exc).__name__}") from exc
    if not _well_formed(document):
        raise BadReceipt(f"{path}: not a version {VERSION} receipt")
    return StoreReceipt(
        bucket=document["bucket"],
        written_at=document["written_at"],
        objects=document["objects"],
        runs=document["runs"],
    )


def _read_plain(path: Path) -> bytes:
    """The bytes of ``path`` itself: a regular file under no other name, of a sane size."""
    try:
        # O_NONBLOCK: opening a pipe would otherwise wait for a writer that never comes.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise BadReceipt(f"{path}: not a plain file this user can read: {exc.strerror}") from exc
    try:
        info = os.fstat(fd)
        # No name left is a receipt replaced since it was opened, and as good as ever.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise BadReceipt(f"{path}: not a plain file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            body = handle.read(MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(body) > MAX_BYTES:
        raise BadReceipt(f"{path}: more than {MAX_BYTES} bytes")
    return body


def _well_formed(document: Any) -> bool:
    if not isinstance(document, dict) or document.get("version") != VERSION:
        return False
    bucket, objects = document.get("bucket"), document.get("objects")
    return (
        isinstance(bucket, str)
        and bool(_BUCKET_RE.fullmatch(bucket))
        and isinstance(document.get("written_at"), str)
        and type(objects) is int
        and objects >= 0
        and _well_formed_runs(document.get("runs"))
    )


def _well_formed_runs(runs: Any) -> bool:
    return isinstance(runs, dict) and all(
        isinstance(by_run, dict)
        and all(
            isinstance(missing, list)
            and all(isinstance(sha, str) and _SHA_RE.fullmatch(sha) for sha in missing)
            for missing in by_run.values()
        )
        for by_run in runs.values()
    )
