"""Shared fakes for the legislation harvest tests (#28): a ``LegislationService`` client whose
wires are JSON of its rows, and JSON parsers that read a stored wire back as the fetch saw it."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.legislation.passes import Parsers


def version(
    bill_id: str,
    number: int,
    biennium: str,
    *,
    type_: str = "B",
    sub: int = 0,
    eng: int = 0,
    introduced: str | None = None,
) -> dict[str, Any]:
    """A ``Legislation``/``LegislationInfo`` row as JSON: ``IntroducedDate`` an ISO string, or
    ``0001-01-01`` (the sentinel) when absent."""
    return {
        "Biennium": biennium,
        "BillId": bill_id,
        "BillNumber": number,
        "SubstituteVersion": sub,
        "EngrossedVersion": eng,
        "ShortLegislationType": {"ShortLegislationType": type_},
        "IntroducedDate": introduced or "0001-01-01",
    }


def status(bill_id: str, day: str) -> dict[str, Any]:
    return {"BillId": bill_id, "HistoryLine": "x", "ActionDate": day}


def _rows(wire: bytes) -> list[dict[str, Any]]:
    rows = json.loads(wire) if wire else []
    for row in rows:
        if isinstance(row.get("IntroducedDate"), str):
            row["IntroducedDate"] = datetime.fromisoformat(row["IntroducedDate"])
    return rows


#: The parse seam over JSON wires.
JSON_PARSERS = Parsers(
    by_year=_rows,
    legislation=_rows,
    introduced_since=_rows,
    prefiled=_rows,
    status=_rows,
)


@dataclass
class Wire:
    wire: bytes
    records: list[dict] = field(default_factory=list)
    content_type: str = "text/xml"


def _wire(rows: list[dict]) -> Wire:
    """As the transport answers: the wire, and its rows as the parse reads them."""
    wire = json.dumps(rows).encode()
    return Wire(wire=wire, records=_rows(wire))


class FakeLegislation:
    """A ``LegislationService`` client. ``fail`` names calls (``("sponsors", bill_id)``,
    ``("legislation", number)``, ``("list", year)``) that raise instead of answering."""

    service = "LegislationService"

    def __init__(
        self,
        *,
        by_year: dict[int, list[dict]] | None = None,
        records: dict[tuple[str, int], list[dict]] | None = None,
        since: list[dict] | None = None,
        prefiled: list[dict] | None = None,
        status: list[dict] | None = None,
        fail: tuple = (),
    ) -> None:
        self.by_year = by_year or {}
        self.records = records or {}
        self.since = since or []
        self.prefiled = prefiled or []
        self.status = status or []
        self.fail = set(fail)
        self.calls: list[tuple] = []

    def _call(self, *key: Any) -> None:
        self.calls.append(key)
        if key[:1] + key[-1:] in self.fail or key in self.fail:
            raise RuntimeError("soap fault")

    async def fetch_legislation_types(self) -> Wire:
        self._call("types")
        return _wire([{"ShortLegislationType": "B"}])

    async def fetch_legislation_by_year(self, year: int) -> Wire:
        self._call("list", year)
        return _wire(self.by_year.get(year, []))

    async def fetch_legislation(self, biennium: str, number: int) -> Wire:
        self._call("legislation", biennium, number)
        return _wire(self.records.get((biennium, number), []))

    async def fetch_legislation_introduced_since(self, since: date) -> Wire:
        self._call("since", since)
        return _wire(self.since)

    async def fetch_prefiled_legislation(self) -> Wire:
        self._call("prefiled")
        return _wire(self.prefiled)

    async def fetch_legislative_status_changes(self, biennium: str, begin: date, end: date) -> Wire:
        self._call("status", biennium, begin, end)
        return _wire(self.status)

    async def fetch_bill_sponsors(self, biennium: str, bill_id: str) -> Wire:
        self._call("sponsors", biennium, bill_id)
        return _wire([{"Id": 1, "Type": "Primary", "Order": 0}])

    def asked(self, kind: str) -> list[tuple]:
        return [call[1:] for call in self.calls if call[0] == kind]


def store_at(tmp_path) -> RawStore:
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    store.source_dir.mkdir(parents=True, exist_ok=True)
    return store


def held(
    store: RawStore, entries: dict[str, list[dict] | bytes], *, fetched_at: datetime | None = None
) -> None:
    """Land ``resource id → rows`` (as JSON) in one run, as an earlier harvest would have."""
    run = store.open_run()
    for resource_id, rows in entries.items():
        body = rows if isinstance(rows, bytes) else json.dumps(rows).encode()
        run.record(resource_id, body, url="held", fetched_at=fetched_at)
    run.close()
