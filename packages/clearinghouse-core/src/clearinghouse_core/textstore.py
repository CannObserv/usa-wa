"""The text store (#748): the raw store's layout, its objects compressed on disk.

``text/`` (``USA_WA_TEXT_ROOT``) is a second root beside ``raw/``, for document text a service
preserves in bulk::

    text/<source>/objects/<aa>/<sha256>.gz     one file per distinct body
    text/<source>/runs/<run_id>.json           what each run asked for and got
    text/<source>/latest.json                  rebuildable index

**The address is the SHA-256 of the bytes as served**, never of the compressed file, so a name
means the same here, in a bucket holding the body uncompressed, and in a published row. The
bytes are never decoded: some of what is kept isn't UTF-8.

Why not ``raw/``: every raw object is mirrored into the database backup's bucket and every raw
fetch is a row of ``stg_raw_fetches``, neither of which should grow by a row per document.

:class:`TextStore` *is* a :class:`~clearinghouse_core.rawstore.RawStore` in everything but the
object's file: runs, manifests, the index and its lock are inherited, and
:func:`~clearinghouse_core.rawstore.verify_store` takes the class to read through.
"""

from __future__ import annotations

import gzip
import os
import zlib
from pathlib import Path

from clearinghouse_core.rawstore import RawStore, UnreadableObject

TEXT_ROOT_ENV = "USA_WA_TEXT_ROOT"
_DEFAULT_ROOT = "text"


def get_text_root() -> Path:
    """The text store root: ``USA_WA_TEXT_ROOT``, defaulting to ``text/`` under the cwd."""
    return Path(os.environ.get(TEXT_ROOT_ENV, _DEFAULT_ROOT))


class TextStore(RawStore):
    """One source's slice of the text store: :class:`RawStore`, its objects gzipped."""

    def object_path(self, sha256: str) -> Path:
        """Sharded on-disk path of the compressed object holding ``sha256``'s bytes."""
        return self.objects_dir / sha256[:2] / f"{sha256}.gz"

    def _encode(self, body: bytes) -> bytes:
        # mtime=0: the same body always compresses to the same file.
        return gzip.compress(body, mtime=0)

    def _decode(self, stored: bytes) -> bytes:
        try:
            body = gzip.decompress(stored)
        except (OSError, EOFError, zlib.error) as exc:
            raise UnreadableObject(f"{type(exc).__name__}: {exc}") from exc
        if not stored:  # gzip reads an empty file as an empty body
            raise UnreadableObject("the compressed file is empty")
        return body
