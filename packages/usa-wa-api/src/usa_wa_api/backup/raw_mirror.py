"""The raw-store half of the #434 backup: a create-only mirror of the #304 store.

The raw store is the input every dataset is rebuilt from, and it is not
re-harvestable — sources drift and disappear, which is why it is archival (#54).
Its shape suits a create-only bucket exactly: objects are named by their sha256 and
never rewritten, and a run manifest lands once, by rename, after its objects.

- **What is mirrored:** ``<source>/objects/<aa>/<sha256>`` and
  ``<source>/runs/<run_id>.json``, under ``raw/`` in the bucket at the same relative
  path. Not ``latest.json`` — a mutable index no create-only object could follow,
  which a restore rebuilds from the manifests (``RawStore.rebuild_latest``) — and
  not the dot-files: temp files mid-rename, locks, the sweep's and the export's
  cursors. **Anything else is a failure** (:func:`unrecognized_files`): a layout the
  mirror does not know would otherwise stop being backed up without a word.
- **What is uploaded:** each night, whatever the bucket does not already list. An
  object is hashed first and refused if its bytes no longer match its name: that is
  the integrity sweep's finding, and copying it would launder it.
- **No host in the path.** The objects are content-addressed and the run ids carry
  a random suffix, so one mirror serves any host; a new host's first run finds
  everything already there.

**The text store (#748) shares the layout and the way back**, not the way up:
:func:`scan` and :func:`fetch_mirror` take a :class:`Layout`, and
:mod:`usa_wa_api.backup.text_upload` does its own uploading.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from google.api_core.exceptions import NotFound

from clearinghouse_core.rawstore import RawStore
from clearinghouse_core.textstore import TextStore
from usa_wa_api.backup.gcs import (
    LIST_TIMEOUT_SECONDS,
    UPLOAD_TIMEOUT_SECONDS,
    BackupError,
    create_object,
    list_names,
    sha256_file,
)

RAW_PREFIX = "raw"
TEXT_PREFIX = "text"

SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_SOURCE_RE = re.compile(r"^[a-z0-9_]+$")
_RUN_RE = re.compile(r"^[A-Za-z0-9_-]+\.json$")


@dataclass(frozen=True)
class Layout:
    """One store and its mirror. The bucket holds every object as the bytes its name
    hashes; ``suffix`` is what the file on disk is called beyond that name, for a store
    that keeps them some other way."""

    prefix: str
    store_class: type[RawStore]
    suffix: str = ""

    def mirrored_parts(self, parts: tuple[str, ...]) -> tuple[str, ...]:
        """A local path's place in the bucket. A path without the suffix an object should
        carry gets a name no object has, and so is reported as outside the layout."""
        if len(parts) != 4 or not self.suffix:
            return parts
        name = parts[3]
        bare = name.removesuffix(self.suffix)
        return (*parts[:3], bare if bare != name else f"{name} (no {self.suffix})")


RAW = Layout(RAW_PREFIX, RawStore)
TEXT = Layout(TEXT_PREFIX, TextStore, suffix=".gz")


@dataclass
class MirrorResult:
    """One mirror pass, counted."""

    local: int = 0
    present: int = 0
    uploaded: int = 0
    unchanged: int = 0
    planned: int = 0
    remote_only: int = 0
    mismatched: list[str] = field(default_factory=list)
    unrecognized: list[str] = field(default_factory=list)


@dataclass
class FetchResult:
    """One fetch of the mirror back to disk, counted."""

    fetched: int = 0
    bytes: int = 0
    latest_entries: dict[str, int] = field(default_factory=dict)


def _is_object(parts: tuple[str, ...]) -> bool:
    """``<source>/objects/<aa>/<sha256>``."""
    return (
        len(parts) == 4
        and parts[1] == "objects"
        and bool(SHA_RE.match(parts[3]))
        and parts[2] == parts[3][:2]
    )


def _is_manifest(parts: tuple[str, ...]) -> bool:
    """``<source>/runs/<run_id>.json``."""
    return len(parts) == 3 and parts[1] == "runs" and bool(_RUN_RE.match(parts[2]))


def _mirrored(parts: tuple[str, ...]) -> bool:
    return (
        bool(parts)
        and bool(_SOURCE_RE.match(parts[0]))
        and (_is_object(parts) or _is_manifest(parts))
    )


def _excluded(parts: tuple[str, ...]) -> bool:
    """Deliberately not mirrored: any dot-named path (temp files, locks, cursors) and
    each source's ``latest.json``, which a restore rebuilds."""
    return any(part.startswith(".") for part in parts) or (
        len(parts) == 2 and parts[1] == "latest.json"
    )


def _is_manifest_path(root: Path, path: Path) -> bool:
    parts = path.relative_to(root).parts
    return len(parts) == 3 and parts[1] == "runs"


def _manifests(root: Path) -> list[Path]:
    """Every ``<source>/runs/*`` entry — listed first, see :func:`scan`."""
    return list(root.glob("*/runs/*"))


def _others(root: Path) -> list[Path]:
    """Every other entry under ``root``, listed after the manifests."""
    return [path for path in root.rglob("*") if not _is_manifest_path(root, path)]


def scan(root: Path, layout: Layout = RAW) -> tuple[dict[str, Path], list[str]]:
    """One walk of the store: every mirrorable file by the object name it is mirrored
    to, and every file that is neither mirrored nor deliberately excluded.

    **Manifests are listed first.** A run's manifest lands, by rename, only after its
    objects, so every manifest this walk sees has its objects on disk by the time the
    second pass lists them. Listed the other way round, a run landing between the
    passes would put its manifest in the bucket a night before its objects.
    """
    if not root.is_dir():
        return {}, []
    files: dict[str, Path] = {}
    stray: list[str] = []
    for path in [*_manifests(root), *_others(root)]:
        if path.is_dir() and not path.is_symlink():
            continue
        parts = path.relative_to(root).parts
        if _excluded(parts):
            continue
        there = layout.mirrored_parts(parts)
        if path.is_symlink() or not _mirrored(there):
            stray.append("/".join(parts))
        else:
            files["/".join((layout.prefix, *there))] = path
    return dict(sorted(files.items())), sorted(stray)


def local_inventory(root: Path) -> dict[str, Path]:
    """Every mirrorable file under ``root``, by the object name it is mirrored to."""
    return scan(root)[0]


def unrecognized_files(root: Path) -> list[str]:
    """Every file under ``root`` that is neither mirrored nor deliberately excluded,
    relative to ``root``."""
    return scan(root)[1]


def mirror(
    client: Any, bucket: str, root: Path, *, host: str, dry_run: bool = False
) -> MirrorResult:
    """Upload every local file the bucket does not list yet; never delete, never
    overwrite. ``dry_run`` hashes and plans but uploads nothing."""
    result = MirrorResult()
    local, result.unrecognized = scan(root)
    remote = list_names(client, bucket, f"{RAW_PREFIX}/")
    result.local = len(local)
    result.remote_only = len(remote - local.keys())
    for key, path in local.items():
        if key in remote:
            result.present += 1
            continue
        digest = sha256_file(path)
        if "/objects/" in key and digest != path.name:
            result.mismatched.append(key)
            continue
        if dry_run:
            result.planned += 1
            continue
        content_type = "application/json" if key.endswith(".json") else "application/octet-stream"
        outcome = create_object(
            client,
            bucket,
            key,
            path,
            sha256=digest,
            metadata={"source_host": host},
            content_type=content_type,
        )
        setattr(result, outcome, getattr(result, outcome) + 1)
    return result


def private_dir(dest: Path) -> None:
    """Create ``dest`` 0700, or accept an existing one only if it is this user's own,
    a real directory, and closed to everyone else.

    A restore runs as root and writes what it fetched: a directory another user
    made first would let them read it, or plant a link for root to write through.
    """
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = dest.lstat()
    if not stat.S_ISDIR(st.st_mode):
        raise BackupError(f"{dest} is not a directory; refusing it")
    if st.st_uid != os.geteuid():
        raise BackupError(f"{dest} is owned by uid {st.st_uid}, not this user; refusing it")
    if st.st_mode & 0o077:
        raise BackupError(
            f"{dest} is not private (mode {stat.S_IMODE(st.st_mode):o}); "
            "use a new directory, or chmod 700 it"
        )


def _write_new(path: Path, blob: Any) -> None:
    """Download ``blob`` to ``path``, created ``O_EXCL | O_NOFOLLOW`` at 0600."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            blob.download_to_file(handle, timeout=UPLOAD_TIMEOUT_SECONDS)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def fetch_mirror(client: Any, bucket: str, dest: Path, *, layout: Layout = RAW) -> FetchResult:
    """Bring the whole mirror back into ``dest``, an empty private directory, and
    rebuild each source's ``latest.json``.

    Every object must hash to its name and every manifest to its recorded sha256;
    the first that does not stops the fetch, since a store restored around a bad
    object is a store whose integrity sweep fails the first night. An object is stored
    as ``layout``'s store keeps it, which for the text store means compressed again.
    """
    private_dir(dest)
    if any(dest.iterdir()):
        raise BackupError(
            f"{dest} is not empty; restore the {layout.prefix} store into a new directory"
        )
    result = FetchResult()
    sources: set[str] = set()
    blobs = client.list_blobs(bucket, prefix=f"{layout.prefix}/", timeout=LIST_TIMEOUT_SECONDS)
    for blob in blobs:
        parts = PurePosixPath(blob.name).parts[1:]
        if not _mirrored(tuple(parts)):
            raise BackupError(
                f"{blob.name} is outside the {layout.prefix} mirror's layout; refusing it"
            )
        path = dest.joinpath(*parts)
        try:
            _write_new(path, blob)
        except NotFound as exc:
            raise BackupError(f"gs://{bucket}/{blob.name} vanished mid-fetch") from exc
        digest = sha256_file(path)
        if _is_object(tuple(parts)) and digest != parts[-1]:
            raise BackupError(f"{blob.name} does not hash to its name ({digest})")
        recorded = (blob.metadata or {}).get("sha256")
        if recorded != digest:
            raise BackupError(f"{blob.name}: sha256 {digest} is not the recorded {recorded}")
        sources.add(parts[0])
        result.fetched += 1
        result.bytes += path.stat().st_size
        if layout.suffix and _is_object(tuple(parts)):
            layout.store_class(dest, parts[0]).put_object(path.read_bytes())
            path.unlink()
    if not result.fetched:
        raise BackupError(f"no {layout.prefix} objects under gs://{bucket}/{layout.prefix}/")
    for source in sorted(sources):
        result.latest_entries[source] = layout.store_class(dest, source).rebuild_latest()
    return result
