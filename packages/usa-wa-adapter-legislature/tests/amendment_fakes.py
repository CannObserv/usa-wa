"""Shared fakes for the amendment harvest tests (#719): ``AmendmentService`` and
``LegislativeDocumentService`` clients whose wires are JSON of their rows."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from zeep.exceptions import Fault


@dataclass(frozen=True)
class Fetched:
    """A fetch's payload, shaped as ``transport.WireFetch``."""

    records: list[dict[str, Any]]
    wire: bytes
    content_type: str = "text/xml"


@dataclass
class FakeWSL:
    """One fake client for both services: ``years`` and ``documents`` answer by argument; an
    argument in ``faults`` raises a SOAP ``Fault``, or a transport error when its operation is in
    ``unreachable``. ``calls`` records every request in order."""

    years: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    documents: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    faults: set[Any] = field(default_factory=set)
    #: The ``Bills`` list's own answers (#748), apart from the amendment list's.
    bills: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    bill_faults: set[str] = field(default_factory=set)
    unreachable: set[str] = field(default_factory=set)
    calls: list[tuple[str, Any]] = field(default_factory=list)

    def _fail(self, op: str, arg: Any) -> None:
        if op in self.unreachable:
            raise ConnectionError(f"{op}({arg}) timed out")
        raise Fault(f"{op}({arg}) faulted")

    def _answer(self, op: str, arg: Any, rows: list[dict[str, Any]]) -> Fetched:
        self.calls.append((op, arg))
        if arg in self.faults:
            self._fail(op, arg)
        return Fetched(rows, json.dumps(rows).encode())

    async def fetch_amendments(self, year: int) -> Fetched:
        return self._answer("GetAmendments", year, self.years.get(year, []))

    async def fetch_amendment_documents(self, biennium: str) -> Fetched:
        return self._answer("GetAllDocumentsByClass", biennium, self.documents.get(biennium, []))

    async def fetch_bill_documents(self, biennium: str) -> Fetched:
        self.calls.append(("GetAllDocumentsByClass:Bills", biennium))
        if biennium in self.bill_faults:
            self._fail("GetAllDocumentsByClass:Bills", biennium)
        rows = self.bills.get(biennium, [])
        return Fetched(rows, json.dumps(rows, default=str).encode())


def amendment(name: str = "1000 AMH SMIT H1.1", **over: Any) -> dict[str, Any]:
    """An ``Amendment`` row as JSON."""
    row = {"Name": name, "BillId": "HB 1000", "FloorNumber": 1, "Agency": "House"}
    row.update(over)
    return row
