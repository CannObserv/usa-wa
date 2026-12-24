"""Fakes and fixtures shared by the #434 backup and restore tests.

The command-line half of the doubles: ``FakeRunner`` stands in for ``subprocess.run``
across ``pg_dump``, ``pg_restore`` and ``psql``, shaped on their real output (the
db-tier ``test_backup_rehearsal`` checks the parsers against the real binaries);
``harvest`` lands one raw-store run, ``harvest_text`` one text-store
run, ``publish_version`` one published dataset version. The bucket's doubles are
``gcs_fakes``.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from clearinghouse_core.rawstore import RawStore
from clearinghouse_core.textstore import TextStore
from usa_wa_api.backup.dump import REQUIRED_TABLES

TOC_HEADER = """\
;
; Archive created at 2026-09-26 23:11:13 UTC
;     dbname: usa_wa
;     TOC Entries: 499
;     Compression: gzip
;     Format: CUSTOM
;     Dumped from database version: 16.14 (Ubuntu 16.14-0ubuntu0.24.04.1)
;     Dumped by pg_dump version: 16.14 (Ubuntu 16.14-0ubuntu0.24.04.1)
;
; Selected TOC Entries:
;
11; 2615 2275505 SCHEMA - registry usa_wa_owner
"""


def toc_with(tables) -> str:
    """A ``pg_restore --list`` listing carrying a data section for each table."""
    lines = [
        f"{4000 + i}; 0 {20000 + i} TABLE DATA {t.split('.')[0]} {t.split('.')[1]} usa_wa_owner"
        for i, t in enumerate(tables)
    ]
    return TOC_HEADER + "\n".join(lines) + "\n"


def data_sql(rows: dict[str, int]) -> str:
    """A ``pg_restore --data-only`` script with ``rows[table]`` COPY rows per table."""
    out = ["--\n-- PostgreSQL database dump\n--\n", "SET statement_timeout = 0;\n"]
    for table, count in rows.items():
        out.append(f"COPY {table} (id, kind) FROM stdin;\n")
        out.extend(f"row-{n}\tperson\n" for n in range(count))
        out.append("\\.\n\n")
    return "".join(out)


FULL = {table: 3 for table in REQUIRED_TABLES} | {"public.alembic_version": 1}


class FakeRunner:
    """Stands in for ``subprocess.run`` across pg_dump, pg_restore and psql."""

    def __init__(
        self,
        *,
        toc: str | None = None,
        data: str | None = None,
        head: str = "abc123\n",
        fail: str | None = None,
    ) -> None:
        self.toc = toc if toc is not None else toc_with(FULL)
        self.data = data if data is not None else data_sql(FULL)
        self.head = head
        self.fail = fail
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        tool = argv[0]
        if "--list" in argv:
            step = "list"
        elif "--data-only" in argv:
            step = "data"
        else:
            step = tool
        if self.fail == step:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr=f"{step}: boom\n")
        if step == "pg_dump":
            kwargs["stdout"].write(b"PGDMP-archive-bytes")
            return subprocess.CompletedProcess(argv, 0, stderr=b"")
        if step == "list":
            return subprocess.CompletedProcess(argv, 0, stdout=self.toc, stderr="")
        if step == "data":
            kwargs["stdout"].write(self.data.encode())
            return subprocess.CompletedProcess(argv, 0, stderr=b"")
        if step == "psql":
            return subprocess.CompletedProcess(argv, 0, stdout=self.head, stderr="")
        raise AssertionError(f"unexpected command {argv}")


def harvest(root, source: str, bodies: dict[str, bytes]) -> RawStore:
    """One closed run recording ``bodies`` under ``source``."""
    store = RawStore(root, source)
    run = store.open_run()
    for resource, body in bodies.items():
        run.record(
            resource, body, url=f"urn:{resource}", fetched_at=datetime(2026, 9, 1, tzinfo=UTC)
        )
    run.close()
    return store


def harvest_text(root, bodies: dict[str, bytes], *, run_id: str) -> TextStore:
    """One closed bill-text run recording ``bodies``, under a run id that sorts as given."""
    store = TextStore(root, "usa_wa_bill_text")
    run = store.open_run(run_id)
    for resource, body in bodies.items():
        run.record(
            resource, body, url=f"urn:{resource}", fetched_at=datetime(2026, 12, 23, tzinfo=UTC)
        )
    run.close()
    return store


def publish_version(
    root: Path,
    name: str,
    version: str,
    files: dict[str, bytes],
    *,
    listed: bool = True,
    linked_from: str | None = None,
) -> Path:
    """One version of ``name`` as the publisher leaves it, and its catalog entry unless
    ``listed`` is false: a crash between the two. A file whose bytes ``linked_from`` already
    holds is hard-linked to that version's, as an unchanged partition is.

    ``version`` is ``v<YYYYMMDDTHHMMSSZ>-<hex>``; ``generated_at`` is its stamp."""
    directory = root / name / version
    directory.mkdir(parents=True)
    for path, body in files.items():
        held = root / name / linked_from / path if linked_from else None
        if held is not None and held.is_file() and held.read_bytes() == body:
            os.link(held, directory / path)
        else:
            (directory / path).write_bytes(body)
    stamp = datetime.strptime(version[1:17], "%Y%m%dT%H%M%SZ")
    generated_at = stamp.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    package = {
        "name": name,
        "version": version,
        "generated_at": generated_at,
        "resources": [
            {
                "path": path,
                "hash": f"sha256:{hashlib.sha256(body).hexdigest()}",
                "bytes": len(body),
                "rows": body.count(b"\n"),
            }
            for path, body in files.items()
        ],
    }
    (directory / "datapackage.json").write_text(json.dumps(package, indent=2) + "\n")
    if listed:
        catalog = root / "catalog.json"
        entries = json.loads(catalog.read_text())["datasets"] if catalog.exists() else []
        entries = [entry for entry in entries if entry["name"] != name]
        entries.append({"name": name, "latest_version": version, "generated_at": generated_at})
        checked_at = max(entry["generated_at"] for entry in entries)
        catalog.write_text(json.dumps({"checked_at": checked_at, "datasets": entries}))
    return directory
