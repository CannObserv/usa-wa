"""The published datasets' part of the nightly backup (#670): every version of
``data/datasets/`` to the backup bucket, create-only, and one version back again.

The publisher (:mod:`usa_wa_pipeline.publish`) keeps every version it ever minted. This gives
that history its copy off the host, so that a later pruner may delete here what is proven
there. In the bucket, each dataset is laid out like a raw-store source::

    datasets/<name>/objects/<aa>/<sha256>      one object per distinct file
    datasets/<name>/versions/<version>.json    that version's datapackage.json, byte for byte

The manifest names every file with its sha256, so the two rebuild a version exactly, and a
file that many versions share by hard link is one object.

**The receipt licenses a delete, so a name in the bucket is not enough.** A version is
confirmed only when each of its files here hashes to what its manifest says, nothing else is
in its directory, and Google's own MD5 of each object, and of the manifest, is the MD5 of the
file here. The bucket is listed before the uploads and again after them, and the receipt is
written from each listing, never from an upload's own word. It names only versions on this
host.

**One damaged version holds back only itself**, and is reported every night. What the publisher
has not listed yet is passed over: ``.tmp-*``, and a version newer than its dataset's catalog
entry (or than the catalog, for a dataset with none), which a crash or a publish in progress
left. Once that dataset mints again nothing tells such a version from a listed one, and it goes
up. It is complete either way: the publisher renames a directory into place only when it is
finished.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from google.api_core.exceptions import NotFound

from clearinghouse_core.logging import get_logger
from clearinghouse_core.receipt import StoreReceipt, unwritable, write_receipt
from usa_wa_api.backup.gcs import (
    LIST_TIMEOUT_SECONDS,
    BackupError,
    create_object,
    iso,
    list_checksums,
    list_names,
    sha256_file,
)
from usa_wa_api.backup.raw_mirror import private_dir, write_new

logger = get_logger(__name__)

DATASETS_PREFIX = "datasets"
#: Immutable, kept for good and almost never read (owner's D4, 2026-12-24).
STORAGE_CLASS = "ARCHIVE"
MANIFEST = "datapackage.json"
CATALOG = "catalog.json"

_NAME_RE = re.compile(r"[a-z0-9_]+")
#: A publisher version directory: ``v<YYYYMMDDTHHMMSSZ>-<hex>``.
_VERSION_RE = re.compile(r"v\d{8}T\d{6}Z-[0-9a-f]+")
_FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_HASH_RE = re.compile(r"sha256:([0-9a-f]{64})")


@dataclass
class DatasetResult:
    """One upload pass, counted. ``local`` counts distinct objects and manifests alike."""

    versions: int = 0
    local: int = 0
    present: int = 0
    uploaded: int = 0
    unchanged: int = 0
    planned: int = 0
    left: int = 0
    remote_only: int = 0
    confirmed_versions: int = 0
    confirmed_objects: int = 0
    #: Versions that disappeared while the pass ran: a pruner's, not damage.
    vanished: int = 0
    #: Versions newer than their dataset's catalog entry, passed over.
    uncatalogued: list[str] = field(default_factory=list)
    #: Files here that are damaged, missing or in no manifest. Each holds back its version.
    refused: list[str] = field(default_factory=list)
    #: Objects the bucket holds under the right name with other bytes.
    conflicts: list[str] = field(default_factory=list)
    unrecognized: list[str] = field(default_factory=list)
    receipt_error: str | None = None
    #: The failure that ended the pass; ``None`` when it ran its course.
    stopped_by: str | None = None


@dataclass
class FetchedVersion:
    """One version read back."""

    path: str
    files: int = 0
    bytes: int = 0


class _Digest(NamedTuple):
    sha256: str
    md5: str  # base64, as the bucket gives it


class _Upload(NamedTuple):
    key: str
    path: Path
    digest: _Digest


@dataclass(frozen=True)
class _Version:
    """One whole version here: every file checked against its manifest."""

    name: str
    version: str
    directory: Path
    generated_at: str
    #: Its files, then its manifest: the order they go up in.
    uploads: tuple[_Upload, ...]


def _manifest_key(name: str, version: str) -> str:
    return f"{DATASETS_PREFIX}/{name}/versions/{version}.json"


def _object_key(name: str, sha: str) -> str:
    return f"{DATASETS_PREFIX}/{name}/objects/{sha[:2]}/{sha}"


def _digest(body: Iterable[bytes]) -> _Digest:
    sha, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
    for chunk in body:
        sha.update(chunk)
        md5.update(chunk)
    return _Digest(sha.hexdigest(), base64.b64encode(md5.digest()).decode())


def _parse_manifest(body: bytes, name: str, version: str) -> tuple[str, dict[str, str]]:
    """``generated_at``, and each file's name and sha256. Raises ``ValueError`` on a manifest
    that is damaged or another version's."""
    try:
        package = json.loads(body)
        if (package["name"], package["version"]) != (name, version):
            raise ValueError("another version's manifest")
        stamp, resources = package["generated_at"], package["resources"]
        files = {r["path"]: _HASH_RE.fullmatch(r["hash"]) for r in resources}
        if (
            not isinstance(stamp, str)
            or not files
            or len(files) != len(resources)
            or not all(files.values())
            or not all(_FILE_RE.fullmatch(path) and path != MANIFEST for path in files)
        ):
            raise ValueError("not a version's manifest")
    except (KeyError, TypeError, RecursionError) as exc:
        raise ValueError(f"not a version's manifest: {type(exc).__name__}") from exc
    return stamp, {path: match[1] for path, match in files.items() if match}


def _catalogued(root: Path) -> tuple[str, dict[str, str]]:
    """When the catalog was last written, and when each listed dataset's latest version was
    minted."""
    try:
        catalog = json.loads((root / CATALOG).read_text())
        listed = {entry["name"]: entry["generated_at"] for entry in catalog["datasets"]}
        return catalog["checked_at"], listed
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise BackupError(f"{root / CATALOG} can't be read: {type(exc).__name__}: {exc}") from exc


class _Tree:
    """The published tree, read once: whole versions, and what is wrong with the rest."""

    def __init__(self, root: Path, result: DatasetResult) -> None:
        self.root, self.result = root, result
        self.versions: list[_Version] = []
        self._digests: dict[tuple[int, int], _Digest] = {}  # by inode: links share one
        # First: a publish that finishes while this runs then reads as newer, and waits.
        checked_at, listed = _catalogued(root)
        for name, version, directory in self._directories():
            try:
                # No entry: delisted, so older than the catalog, or not listed yet.
                newest = listed.get(name, checked_at)
                found = self._read(name, version, directory, newest)
            except FileNotFoundError:
                if directory.exists():
                    raise
                result.vanished += 1
                continue
            if found is not None:
                self.versions.append(found)
        self.versions.sort(key=lambda v: (v.generated_at, v.name, v.version))

    def _directories(self) -> Iterable[tuple[str, str, Path]]:
        """Every version directory. Anything else that is not the publisher's own working
        file is reported."""
        for dataset in sorted(self.root.iterdir()):
            if dataset.name.startswith(".") or dataset.name == CATALOG:
                continue
            if not _is_dir(dataset) or not _NAME_RE.fullmatch(dataset.name):
                self.result.unrecognized.append(dataset.name)
                continue
            for version in sorted(dataset.iterdir()):
                if version.name.startswith("."):
                    continue
                if not _is_dir(version) or not _VERSION_RE.fullmatch(version.name):
                    if os.path.lexists(version):  # else it was pruned since the listing
                        self.result.unrecognized.append(f"{dataset.name}/{version.name}")
                    continue
                yield dataset.name, version.name, version

    def _read(self, name: str, version: str, directory: Path, newest: str) -> _Version | None:
        """The version, or ``None`` when it is refused, or passed over as later than
        ``newest``. ``FileNotFoundError`` only if its directory is gone."""
        where = f"{name}/{version}"
        manifest = directory / MANIFEST
        try:
            if not _is_file(manifest):
                raise ValueError("not a plain file")
            body = manifest.read_bytes()
            generated_at, files = _parse_manifest(body, name, version)
        except (OSError, ValueError):
            if not directory.exists():
                raise FileNotFoundError(directory) from None
            self.result.refused.append(f"{where}/{MANIFEST}")
            return None
        if generated_at > newest:
            self.result.uncatalogued.append(where)
            return None
        refused = sorted({path.name for path in directory.iterdir()} - {MANIFEST, *files})
        uploads = []
        for path, sha in files.items():
            digest = self._digest_of(directory / path)
            if digest is None or digest.sha256 != sha:
                refused.append(path)
            else:
                uploads.append(_Upload(_object_key(name, sha), directory / path, digest))
        if not directory.exists():
            raise FileNotFoundError(directory)
        if refused:
            self.result.refused += [f"{where}/{path}" for path in refused]
            return None
        uploads.append(_Upload(_manifest_key(name, version), manifest, _digest([body])))
        return _Version(name, version, directory, generated_at, tuple(uploads))

    def _digest_of(self, path: Path) -> _Digest | None:
        """The digests of a plain file; ``None`` when it can't be read as one."""
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                return None
            inode = (info.st_dev, info.st_ino)
            if inode not in self._digests:
                with path.open("rb") as handle:
                    self._digests[inode] = _digest(iter(lambda: handle.read(1024 * 1024), b""))
            return self._digests[inode]
        except OSError:
            return None


def _is_dir(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _is_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def upload_datasets(
    client: Any,
    bucket: str,
    root: Path,
    *,
    receipt_path: Path,
    host: str,
    out_of_time: Callable[[], bool],
    dry_run: bool = False,
) -> DatasetResult:
    """One pass over ``root``, oldest version first, each version's files and then its
    manifest, until ``out_of_time``. The receipt at ``receipt_path`` is written before the
    first upload and after the last. ``dry_run`` hashes and plans but writes nothing.

    Raises :class:`BackupError` when the tree has no readable catalog. An upload that fails
    past the SDK's own retries ends the pass, which still reports what it did.
    """
    result = DatasetResult()
    tree = _Tree(root, result)
    held = list_checksums(client, bucket, f"{DATASETS_PREFIX}/")
    here = {upload.key for version in tree.versions for upload in version.uploads}
    result.versions = len(tree.versions)
    result.local = len(here)
    result.present = len(here & held.keys())
    result.remote_only = len(held.keys() - here)
    gone: set[Path] = set()

    def confirm() -> None:
        """Write the receipt from ``held``: the bucket as last listed."""
        runs: dict[str, dict[str, list[str]]] = {}
        objects: set[str] = set()
        conflicts: dict[str, None] = {}  # ordered, each once
        for version in tree.versions:
            wrong = [
                u.key for u in version.uploads if u.key in held and held[u.key] != u.digest.md5
            ]
            conflicts.update(dict.fromkeys(wrong))
            if not wrong and all(upload.key in held for upload in version.uploads):
                runs.setdefault(version.name, {})[version.version] = []
                objects.update(upload.key for upload in version.uploads[:-1])
        result.conflicts = list(conflicts)
        result.confirmed_versions = sum(map(len, runs.values()))
        result.confirmed_objects = len(objects)
        if dry_run:
            result.receipt_error = unwritable(receipt_path)
            return
        receipt = StoreReceipt(
            bucket=bucket, written_at=iso(datetime.now(UTC)), objects=len(objects), runs=runs
        )
        try:
            write_receipt(receipt_path, receipt)
            result.receipt_error = None
        except OSError as exc:
            result.receipt_error = str(exc)

    confirm()
    sent: set[str] = set()
    try:
        for version in tree.versions:
            for upload in version.uploads:
                if upload.key in held or upload.key in sent or version.directory in gone:
                    continue
                if out_of_time():
                    break
                if dry_run:
                    result.planned += 1
                elif not _send(client, bucket, upload, version, host=host, result=result):
                    gone.add(version.directory)
                    continue
                sent.add(upload.key)
            else:
                continue
            break
    except Exception as exc:
        logger.exception("backup_datasets_upload_stopped")
        result.stopped_by = f"{type(exc).__name__}: {exc}"
    result.vanished += len(gone)
    result.left = len(
        {
            upload.key
            for version in tree.versions
            if version.directory not in gone
            for upload in version.uploads
        }
        - held.keys()
        - sent
    )
    if sent and not dry_run:
        try:
            held = list_checksums(client, bucket, f"{DATASETS_PREFIX}/")
            confirm()
        except Exception as exc:  # the receipt written before the uploads stands
            logger.exception("backup_datasets_confirm_failed")
            result.stopped_by = result.stopped_by or f"{type(exc).__name__}: {exc}"
    return result


def _send(
    client: Any,
    bucket: str,
    upload: _Upload,
    version: _Version,
    *,
    host: str,
    result: DatasetResult,
) -> bool:
    """Upload one file; ``False`` when its version has been deleted from this host since."""
    try:
        outcome = create_object(
            client,
            bucket,
            upload.key,
            upload.path,
            sha256=upload.digest.sha256,
            metadata={"source_host": host},
            content_type="application/json" if upload.path.name == MANIFEST else "text/csv",
            storage_class=STORAGE_CLASS,
        )
    except FileNotFoundError:
        if version.directory.exists():
            raise
        return False
    setattr(result, outcome, getattr(result, outcome) + 1)
    return True


def list_versions(client: Any, bucket: str, name: str | None) -> list[str]:
    """Every ``NAME/VERSION`` whose manifest the bucket holds, of one dataset or of all."""
    if name is not None and not _NAME_RE.fullmatch(name):
        raise BackupError(f"{name!r} is not a dataset's name")
    prefix = f"{DATASETS_PREFIX}/{name}/versions/" if name else f"{DATASETS_PREFIX}/"
    parts = (PurePosixPath(key).parts for key in list_names(client, bucket, prefix))
    return sorted(
        f"{key[1]}/{key[3].removesuffix('.json')}"
        for key in parts
        if len(key) == 4 and key[2] == "versions"
    )


def fetch_version(client: Any, bucket: str, which: str, dest: Path) -> FetchedVersion:
    """Bring ``NAME/VERSION`` back as ``dest/<name>/<version>/``, every file proven: the
    manifest by its recorded sha256, the rest by the manifest. ``dest`` may already hold
    others; it must be private (:func:`~usa_wa_api.backup.raw_mirror.private_dir`). A version
    appears there whole or not at all."""
    name, _, version = which.partition("/")
    if not _NAME_RE.fullmatch(name) or not _VERSION_RE.fullmatch(version):
        raise BackupError(f"{which!r} is not a NAME/VERSION (--list-datasets shows them)")
    private_dir(dest)
    final = dest / name / version
    if final.exists():
        raise BackupError(f"{final} already exists; refusing to write over it")
    key = _manifest_key(name, version)
    manifest = client.bucket(bucket).get_blob(key, timeout=LIST_TIMEOUT_SECONDS)
    if manifest is None:
        raise BackupError(f"gs://{bucket}/{key} not found")
    partial = dest / f".partial-{secrets.token_hex(4)}"
    try:
        write_new(partial / MANIFEST, manifest)
        body = (partial / MANIFEST).read_bytes()
        recorded, digest = (manifest.metadata or {}).get("sha256"), _digest([body]).sha256
        if recorded != digest:
            raise BackupError(f"{key}: sha256 {digest} is not the recorded {recorded}")
        try:
            _, files = _parse_manifest(body, name, version)
        except ValueError as exc:
            raise BackupError(f"{key}: {exc}") from exc
        fetched = FetchedVersion(path=str(final), files=1, bytes=len(body))
        for path, sha in files.items():
            object_key = _object_key(name, sha)
            try:
                write_new(partial / path, client.bucket(bucket).blob(object_key))
            except NotFound as exc:
                raise BackupError(f"gs://{bucket}/{object_key} not found") from exc
            if (actual := sha256_file(partial / path)) != sha:
                raise BackupError(f"{object_key}: sha256 {actual} is not its name")
            fetched.files += 1
            fetched.bytes += (partial / path).stat().st_size
        final.parent.mkdir(mode=0o700, exist_ok=True)
        partial.rename(final)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return fetched
