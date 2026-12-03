"""Shared fakes for the ``CommitteeActionService`` harvest tests (#649): a client whose list
wires are JSON of the bill numbers, and a store seeded with a JSON roster."""

import json
from dataclasses import dataclass, field
from datetime import date

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.resources import COMMITTEES_ROSTER_RESOURCE_PREFIX

B = "2025-26"
BEGIN, END = date(2025, 1, 13), date(2026, 12, 31)
COMMITTEES = [
    {"Id": 1, "Agency": "House", "Name": "Agriculture"},
    {"Id": 2, "Agency": "Senate", "Name": "Ways & Means"},
]
#: Committee name → the bills its list reports; 5167 is reported by both, and twice by one.
REPORTED = {"Agriculture": [1001, 5167], "Ways & Means": [5167, 5167, 5002]}


@dataclass
class Wire:
    wire: bytes
    records: list[dict] = field(default_factory=list)
    content_type: str = "text/xml"


class FakeActions:
    """A ``CommitteeActionService`` client: list wires are JSON of the bill numbers, so the
    injected parse (``json.loads``) reads a stored one back exactly as a fetched one."""

    service = "CommitteeActionService"

    def __init__(self, *, fail_lists=(), fail_bills=(), reported=None) -> None:
        self.fail_lists = set(fail_lists)
        self.fail_bills = set(fail_bills)
        self.reported = reported or REPORTED
        self.calls: list[tuple] = []

    async def fetch_legislation_reported_out_of_committee(self, name, agency, begin, end):
        self.calls.append(("list", name, agency, begin, end))
        if name in self.fail_lists:
            raise RuntimeError("soap fault")
        rows = [{"BillNumber": n} for n in self.reported.get(name, [])]
        return Wire(wire=json.dumps(rows).encode(), records=rows)

    async def fetch_committee_executive_actions(self, biennium, bill_number):
        self.calls.append(("actions", biennium, bill_number))
        if bill_number in self.fail_bills:
            raise RuntimeError("soap fault")
        return Wire(wire=f"actions {biennium} {bill_number}".encode())

    def bills_asked(self) -> list[int]:
        return [c[2] for c in self.calls if c[0] == "actions"]


def parse_roster(wire: bytes) -> list[dict]:
    return json.loads(wire)


def seeded_store(tmp_path, *, bienniums=(B,), committees=COMMITTEES) -> RawStore:
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    run = store.open_run()
    for biennium in bienniums:
        run.record(
            f"{COMMITTEES_ROSTER_RESOURCE_PREFIX}{biennium}",
            json.dumps(committees).encode(),
            url="roster",
        )
    run.close()
    return store
