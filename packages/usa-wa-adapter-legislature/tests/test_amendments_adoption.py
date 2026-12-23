"""Adopting #641's amendment years and #719's document lists instead of asking WSL again.

Each mapping is pinned to the request its audit's ledger records, so a wrong year or biennium
cannot cite the wrong bytes under a harvest id."""

import csv
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from clearinghouse_core.rawstore import RawStore, Recording, ingest_recordings, research_resource_id
from usa_wa_adapter_legislature.amendments.adoption import ADOPTIONS, adopt_held, adoptable
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.resources import (
    parse_amendment_documents_resource_id,
    parse_amendments_resource_id,
    parse_bill_documents_resource_id,
)

REPO = Path(__file__).resolve().parents[3]
LEDGERS = {
    641: REPO / "docs/research/cassettes/641/LEDGER.tsv",
    719: REPO / "docs/research/cassettes/719/WSL_LEDGER.tsv",
}


def _ledger(issue: int) -> dict[str, tuple[str, dict]]:
    with LEDGERS[issue].open() as fh:
        return {
            r["name"]: (r["op"], json.loads(r["args"])) for r in csv.DictReader(fh, delimiter="\t")
        }


def test_twenty_four_years_and_five_document_lists_stand_in_for_a_request() -> None:
    """2003 → 2026 (#641; 2001–2002 answer empty and are not adopted), and #719's 1991-92,
    2001-02 and 2025-26 amendment document lists, with its 2021-22 and 2025-26 bill document
    lists (#748)."""
    assert len(ADOPTIONS) == 29
    assert len({target for _, _, target in ADOPTIONS}) == 29


@pytest.mark.parametrize(("issue", "name", "target"), ADOPTIONS)
def test_each_adoption_is_the_request_the_ledger_records(issue, name, target) -> None:
    op, args = _ledger(issue)[name]
    if op == "GetAmendments":
        assert parse_amendments_resource_id(target) == int(args["year"])
    else:
        assert op == "GetAllDocumentsByClass"
        parse = {
            "Amendments": parse_amendment_documents_resource_id,
            "Bills": parse_bill_documents_resource_id,
        }[args["documentClass"]]
        assert parse(target) == args["biennium"]


def _store_holding(tmp_path, held: list[tuple[int, str]]) -> RawStore:
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    recordings = []
    for issue, name in held:
        body = f"<wire>{name}</wire>".encode()
        recordings.append(
            Recording(
                resource_id=research_resource_id(issue, name),
                body=body,
                url="https://wslwebservices.leg.wa.gov/AmendmentService.asmx",
                fetched_at=datetime(2026, 12, 13, 22, 28, tzinfo=UTC),
                content_type="text/xml",
                expected_sha256=hashlib.sha256(body).hexdigest(),
            )
        )
    ingest_recordings(store, recordings)
    return store


def test_held_recordings_are_adopted_once(tmp_path) -> None:
    store = _store_holding(
        tmp_path, [(641, "amd_get_amendments_2025"), (719, "ldoc_all_2025-26_amendments")]
    )
    run = store.open_run()
    assert adopt_held(run, store.latest()) == ["amendments:2025", "amendment-documents:2025-26"]
    run.close()
    latest = store.latest()
    assert (
        latest["amendments:2025"]["sha256"]
        == latest["research:641:amd_get_amendments_2025"]["sha256"]
    )
    assert adoptable(store.latest()) == []


def test_a_harvest_id_already_fetched_is_not_overwritten(tmp_path) -> None:
    store = _store_holding(tmp_path, [(641, "amd_get_amendments_2025")])
    run = store.open_run()
    run.record("amendments:2025", b"<fetched/>", url="live")
    run.close()
    assert adoptable(store.latest()) == []
