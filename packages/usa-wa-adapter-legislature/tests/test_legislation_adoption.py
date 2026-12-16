"""Adopting #641's held recordings instead of asking WSL again (#28 C2, step A4).

Each mapping is pinned to the request #641's ledger says was made, so a wrong year or window
cannot cite the wrong bytes under a harvest id."""

import csv
import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from clearinghouse_core.rawstore import (
    ADOPTED_FROM_KEY,
    RawStore,
    Recording,
    ingest_recordings,
    research_resource_id,
)
from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG
from usa_wa_adapter_legislature.legislation.adoption import ADOPTIONS, adopt_held, adoptable
from usa_wa_adapter_legislature.resources import (
    parse_legislation_list_resource_id,
    parse_legislation_since_resource_id,
    parse_legislation_status_resource_id,
)

REPO = Path(__file__).resolve().parents[3]
LEDGER = REPO / "docs/research/cassettes/641/LEDGER.tsv"


def _ledger() -> dict[str, tuple[str, dict]]:
    with LEDGER.open() as fh:
        return {
            r["name"]: (r["op"], json.loads(r["args"])) for r in csv.DictReader(fh, delimiter="\t")
        }


def test_fifty_two_recordings_stand_in_for_a_request() -> None:
    """36 ``ByYear`` lists, the two bulk ``IntroducedSince`` calls, 2025-26's whole status range,
    and the 13 January windows, each exactly a month the backfill would ask."""
    assert len(ADOPTIONS) == 52
    assert len({target for _, target in ADOPTIONS}) == 52


@pytest.mark.parametrize(("name", "target"), ADOPTIONS)
def test_each_adoption_is_the_request_the_ledger_records(name: str, target: str) -> None:
    op, args = _ledger()[name]
    if op == "GetLegislationByYear":
        assert parse_legislation_list_resource_id(target) == int(args["year"])
    elif op == "GetLegislationIntroducedSince":
        assert parse_legislation_since_resource_id(target) == date.fromisoformat(
            args["sinceDate"][:10]
        )
    else:
        assert op == "GetLegislativeStatusChangesByDateRange"
        assert parse_legislation_status_resource_id(target) == (
            args["biennium"],
            date.fromisoformat(args["beginDate"][:10]),
            date.fromisoformat(args["endDate"][:10]),
        )


def _store_holding(tmp_path, names) -> RawStore:
    store = RawStore(tmp_path, WSL_SOURCE_SLUG)
    recordings = []
    for name in names:
        body = f"<wire>{name}</wire>".encode()
        recordings.append(
            Recording(
                resource_id=research_resource_id(641, name),
                body=body,
                url="https://wslwebservices.leg.wa.gov/LegislationService.asmx",
                fetched_at=datetime(2026, 12, 13, 22, 26, tzinfo=UTC),
                content_type="text/xml",
                expected_sha256=hashlib.sha256(body).hexdigest(),
            )
        )
    ingest_recordings(store, recordings)
    return store


def test_held_recordings_are_adopted_once(tmp_path) -> None:
    store = _store_holding(tmp_path, ["leg_by_year_2023", "leg_by_year_2024"])
    run = store.open_run()
    assert adopt_held(run, store.latest()) == ["legislation-list:2023", "legislation-list:2024"]
    run.close()
    latest = store.latest()
    assert (
        latest["legislation-list:2023"]["sha256"]
        == latest["research:641:leg_by_year_2023"]["sha256"]
    )
    run = store.open_run()
    assert adopt_held(run, store.latest()) == []  # the harvest id is held now


def test_a_harvest_id_already_fetched_is_not_overwritten(tmp_path) -> None:
    store = _store_holding(tmp_path, ["leg_by_year_2023"])
    run = store.open_run()
    run.record("legislation-list:2023", b"<fetched/>", url="live")
    run.close()
    run = store.open_run()
    assert adopt_held(run, store.latest()) == []
    run.close()
    entries = [e for p in store.manifest_paths() for e in json.loads(p.read_text())["entries"]]
    assert not any(e.get(ADOPTED_FROM_KEY) for e in entries)


def test_adoptable_names_only_what_a_run_would_adopt(tmp_path) -> None:
    """So a backfill opens no empty run (a manifest of nothing) on the nights after the first."""
    store = _store_holding(tmp_path, ["leg_by_year_2023"])
    assert adoptable(store.latest()) == [("leg_by_year_2023", "legislation-list:2023")]
    run = store.open_run()
    adopt_held(run, store.latest())
    run.close()
    assert adoptable(store.latest()) == []
