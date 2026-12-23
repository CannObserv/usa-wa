"""Fakes for the bill and amendment text harvest (#748): WSL's document lists held in a raw
store, and the file server as the audit found it."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.resources import (
    amendment_documents_resource_id,
    bill_documents_resource_id,
)
from usa_wa_common.legislative_calendar import SITE_TZ

ORIGIN = "http://lawfilesext.leg.wa.gov"

#: A list date, as WSL prints it: Pacific wall-clock, no offset.
LISTED = datetime(2026, 12, 18, 10, 58, 22, 797000)


def document(
    name: str = "1000",
    *,
    biennium: str = "2027-28",
    document_class: str = "Bills",
    modified: datetime | None = LISTED,
    **over: Any,
) -> dict[str, Any]:
    """A ``LegislativeDocument`` row as ``parsing`` returns it."""
    folder = "House Bills" if document_class == "Bills" else "House"
    row = {
        "Name": name,
        "ShortFriendlyName": "Original Bill",
        "Biennium": biennium,
        "LongFriendlyName": f"House Bill {name}",
        "Description": None,
        "Type": folder,
        "Class": document_class,
        "HtmUrl": f"{ORIGIN}/biennium/{biennium}/Htm/{document_class}/{folder}/{name}.htm",
        "HtmCreateDate": datetime(2026, 12, 8, 11, 39, 13, 580000),
        "HtmLastModifiedDate": modified,
        "PdfUrl": f"{ORIGIN}/biennium/{biennium}/Pdf/{document_class}/{folder}/{name}.pdf",
        "PdfCreateDate": datetime(2026, 12, 8, 11, 39, 13, 767000),
        "PdfLastModifiedDate": modified,
        "BillId": f"HB {name}",
    }
    row.update(over)
    return row


def list_wire(rows: list[dict[str, Any]]) -> bytes:
    """A ``GetAllDocumentsByClass`` answer in WSL's own envelope, so the real parser reads it."""

    def cell(key: str, value: Any) -> str:
        if value is None:
            return f"<{key} />"
        text = value.isoformat() if isinstance(value, datetime) else str(value)
        text = text.replace("&", "&amp;").replace("<", "&lt;")
        return f"<{key}>{text}</{key}>"

    documents = "".join(
        f"<LegislativeDocument>{''.join(cell(k, v) for k, v in row.items())}</LegislativeDocument>"
        for row in rows
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?><soap:Envelope '
        'xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
        '<GetAllDocumentsByClassResponse xmlns="http://WSLWebServices.leg.wa.gov/">'
        f"<GetAllDocumentsByClassResult>{documents}</GetAllDocumentsByClassResult>"
        "</GetAllDocumentsByClassResponse></soap:Body></soap:Envelope>"
    ).encode()


def hold_list(
    raw_root: Path,
    biennium: str,
    document_class: str,
    rows: list[dict[str, Any]] | None,
    *,
    at: datetime,
) -> None:
    """Record a list in the raw store as the nightly would; ``rows=None`` records its fault."""
    rid = {"Bills": bill_documents_resource_id, "Amendments": amendment_documents_resource_id}[
        document_class
    ](biennium)
    store = RawStore(raw_root, WSL_SOURCE_SLUG)
    taken = {path.stem for path in store.manifest_paths()}
    stamp, n = at.strftime("%Y%m%dT%H%M%S"), 0
    while f"{stamp}-{n:06d}" in taken:
        n += 1
    run = store.open_run(f"{stamp}-{n:06d}")
    if rows is None:
        run.record(rid, None, url="u", status="err", fetched_at=at)
    else:
        run.record(rid, list_wire(rows), url="u", fetched_at=at)
    run.close()


@dataclass
class ServedFile:
    """A file as the server holds it: its bytes and when they last changed (UTC)."""

    body: bytes
    modified: datetime
    status: int = 200
    #: Answers 503 this many times first.
    fail_first: int = 0
    #: Sends a ``Last-Modified``, as every file does.
    dated: bool = True


def served_at(listed: datetime) -> datetime:
    """The server's own time for a file WSL lists as changed at ``listed``."""
    return listed.replace(tzinfo=SITE_TZ).astimezone(UTC).replace(microsecond=0)


@dataclass
class FakeFileServer:
    """``lawfilesext`` for documents: a ``Last-Modified`` it honours, a 304 that repeats none,
    and an ``ETag`` that differs from one answer to the next (audit, finding 8)."""

    files: dict[str, ServedFile] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def serve(self, row: dict[str, Any], body: bytes = b"<html>1</html>", **over: Any) -> None:
        """Serve ``row``'s file, changed when the list says unless ``modified`` says else."""
        modified = over.pop("modified", None) or served_at(row["HtmLastModifiedDate"])
        path = row["HtmUrl"].removeprefix(ORIGIN)
        self.files[path] = ServedFile(body, modified, **over)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.scheme == "https"
        assert "if-none-match" not in request.headers, "the ETag is never sent"
        found = self.files.get(unquote(request.url.raw_path.decode()))
        if found is None:
            return httpx.Response(404, text="<html>Not Found</html>")
        if found.fail_first > 0:
            found.fail_first -= 1
            return httpx.Response(503)
        if found.status != 200:
            return httpx.Response(found.status)
        etag = f'"{len(self.requests):x}:0"'
        since = request.headers.get("if-modified-since")
        if since is not None:
            at = datetime.strptime(since, "%a, %d %b %Y %H:%M:%S GMT").replace(tzinfo=UTC)
            if found.modified <= at:
                return httpx.Response(304, headers={"etag": etag})
        if not found.dated:
            return httpx.Response(200, content=found.body)
        return httpx.Response(
            200,
            content=found.body,
            headers={
                "etag": etag,
                "last-modified": found.modified.strftime("%a, %d %b %Y %H:%M:%S GMT"),
                "content-type": "text/html",
            },
        )

    def paths(self) -> list[str]:
        """Every request's path, decoded, in order."""
        return [unquote(r.url.raw_path.decode()) for r in self.requests]

    def names(self) -> list[str]:
        """Every requested file's name without its suffix, in order."""
        return [p.rsplit("/", 1)[1].removesuffix(".htm") for p in self.paths()]


def entries(store: RawStore) -> list[dict[str, Any]]:
    """Every manifest entry of a store, oldest first by its own time (two runs of one test share
    a wall-clock second, and so their manifests' order)."""
    found = [
        entry
        for path in store.manifest_paths()
        for entry in json.loads(path.read_text())["entries"]
    ]
    return sorted(found, key=lambda entry: entry["fetched_at"])
