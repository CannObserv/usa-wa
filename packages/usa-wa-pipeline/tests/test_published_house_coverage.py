"""Acceptance (#591, then #140): the archive's 1990–2006 ballots take no House day.

Over the **full current published set**: the latest ``assignments`` version in the
catalog, rebuilt the way the ``assignments`` model builds it (the built duckdb's own
staging tables, the operator events, the person crosswalk). Two rebuilds are compared:
**with** the staged archive (``stg_sos_archive_house``, as the model reads it) and
**without** it, the build as it stood before #140. Four checks:

1. **No House span the build held without the archive is lost.** Every day such a
   ``chamber-house`` tenure holds is still held by the same member in the same seat.
   Read in days: the archive re-keys each tenure it deepens
   (:mod:`usa_wa_pipeline.house_coverage`).
2. **The five successors keep their seats.** These are the mid-biennium successions
   that the back-chain alone seated before the archive. Each successor keeps their
   dates and bases. Each predecessor's tenure in the seat ends, dated, on their
   ``departed`` event, before the seating.
3. **The unpositioned member-bienniums can only fall.** Measured by date overlap
   through 2007-08. The test fails on any move, in either direction, so each move is
   named where the pin changes.
4. **#383's three Era A members are seated** for 1991-92, at the seat the archive gives.

**The ballots** were a fixture of the archive's winners until #140, which stages the
archive itself (the same 879 winners, now through the curated aliases). The precondition
is that the rebuild **from the store's own staging** reproduces the published rows: before
the first nightly that publishes #140 the published rows are the without-archive build, and
from it the with-archive one. A store built before #140 has no ``stg_sos_archive_house``,
and the test skips on it: rebuild the store first.

**Integration tier.** The test reads the published tree (``USA_WA_DATASETS_ROOT``), the
store that built it (``USA_WA_PIPELINE_DB``), and the person crosswalk and operator
events from the production registry. That registry is the one the build read; nothing
else holds the events. The root conftest blocks ``DATABASE_URL`` for the session. This
test reads the DSN the conftest remembered, deliberately, in one ``READ ONLY``
transaction. The store is copied before it is read, so a running nightly holds no lock
against it. The store must be the one that built the catalog's latest
``assignments``: the first check is that the rebuild without the fixture reproduces the
published House rows.
"""

from __future__ import annotations

import asyncio
import csv
import json
import os
import shutil
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from clearinghouse_core.registry import KIND_PERSON
from clearinghouse_core.testing import production_database_url
from usa_wa_pipeline.conformed import house as house_module
from usa_wa_pipeline.conformed.capacity import seat_capacity
from usa_wa_pipeline.conformed.spans import (
    SpanInputs,
    as_of_date,
    assignment_rows,
    build_families,
    current_biennium,
    entity_index,
)
from usa_wa_pipeline.house_coverage import KIND, lost_house_days, unpositioned_member_bienniums
from usa_wa_pipeline.operator_read import operator_event_rows
from usa_wa_pipeline.publish import pipeline_db_path
from usa_wa_pipeline.registry_read import crosswalk_rows
from usa_wa_pipeline.staging_read import STAGING_INPUTS, load_staging

# ``db`` as well as ``integration`` (#185): the test opens its own engine on the production
# registry, so the conftest's fixture sweep cannot see that it needs a database.
pytestmark = [pytest.mark.integration, pytest.mark.db]

#: The archive's last year: unpositioned member-bienniums are counted through it.
THROUGH = "2007-08"

#: (seat, predecessor id, departed, successor id, seated), the operator events of #591.
FIVE = (
    ("ld-3-position-2", "1381", date(2003, 8, 10), "9207", date(2003, 9, 30)),
    ("ld-9-position-2", "4579", date(2007, 11, 1), "13209", date(2007, 11, 26)),
    ("ld-10-position-1", "519", date(2007, 12, 12), "13577", date(2008, 1, 8)),
    ("ld-18-position-1", "10040", date(2007, 10, 31), "9550", date(2007, 11, 29)),
    ("ld-21-position-2", "7240", date(2008, 1, 5), "13546", date(2008, 1, 7)),
)

#: The member-bienniums the fixture ballots leave unpositioned. #591's 30, by date:
#: against the issue's key-based list, Orcutt (2001-02) is out, positioned by his
#: published 2002-01-04 seating. Lovick (2007-08) is in: he departed 2007-01-05,
#: before the term opened, and was never seated in it.
UNPOSITIONED = {
    ("877", "1991-92"): "Carlson (LD 47)",
    ("644", "1991-92"): "Kohl (LD 36)",
    ("1369", "1993-94"): "Backlund (LD 45)",
    ("1408", "1993-94"): "Caver (LD 37)",
    ("1543", "1993-94"): "Cody (LD 11)",
    ("173", "1993-94"): "Hatfield (LD 19)",
    ("1595", "1993-94"): "Regala (LD 27)",
    ("1370", "1993-94"): "Thomas (LD 31)",
    ("1950", "1995-96"): "Keiser (LD 33)",
    ("646", "1995-96"): "Linville (LD 42)",
    ("2112", "1995-96"): "Maxwell (LD 18)",
    ("1949", "1995-96"): "Scheuerman (LD 29)",
    ("406", "1995-96"): "Sommers (LD 6)",
    ("2118", "1995-96"): "Sparks (LD 3)",
    ("1868", "1995-96"): "Sterk (LD 4)",
    ("2296", "1997-98"): "Blalock (LD 33)",
    ("3260", "1997-98"): "Gordon (LD 31)",
    ("2584", "1997-98"): "McCune (LD 33)",
    ("3270", "1997-98"): "Peyton (LD 46)",
    ("3249", "1997-98"): "Schindler (LD 4)",
    ("4563", "1999-00"): "Woods (LD 23)",
    ("1543", "2001-02"): "Cody (LD 34)",
    ("630", "2001-02"): "Dunshee (LD 44)",
    ("3471", "2001-02"): "Edmonds (LD 32)",
    ("3430", "2001-02"): "Holmquist (LD 13)",
    ("1589", "2001-02"): "Lambert (LD 45)",
    ("7672", "2001-02"): "Lysen (LD 34)",
    ("6307", "2001-02"): "Marine (LD 21)",
    ("13544", "2007-08"): "Loomis (LD 44)",
    ("3476", "2007-08"): "Lovick (LD 44)",
}

_DATES = ("valid_from", "valid_to", "valid_from_latest", "valid_to_earliest")


def _published_assignments() -> list[dict[str, Any]]:
    root = Path(os.environ.get("USA_WA_DATASETS_ROOT", "data/datasets"))
    catalog = root / "catalog.json"
    if not catalog.exists():
        pytest.skip(f"no published tree at {root}: set USA_WA_DATASETS_ROOT")
    [entry] = [d for d in json.loads(catalog.read_text())["datasets"] if d["name"] == "assignments"]
    with (root / "assignments" / entry["latest_version"] / "data.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        for field in _DATES:
            row[field] = date.fromisoformat(row[field]) if row[field] else None
    return rows


def _rebuild(staging: dict, events: list, persons: dict) -> list[dict]:
    """The ``assignments`` model's sequence over ``staging``."""
    families = build_families(
        SpanInputs(**staging, events=events),
        current_biennium=current_biennium(),
        as_of=as_of_date(),
    )
    rows, _ = assignment_rows(families, persons, capacity=seat_capacity(staging["roster"]))
    return rows


def _rebuild_without_archive(staging: dict, events: list, persons: dict) -> list[dict]:
    """The build as it stood before #140. The refusal of an empty archive under a corpus
    reaching 1991-92 is lifted for this control alone: that refusal is #140's own guard."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(house_module, "_reaches_the_archive_floor", lambda _rows: False)
        return _rebuild(dict(staging, sos_archive=[]), events, persons)


def _stages_the_archive(store: Path) -> bool:
    con = duckdb.connect(str(store), read_only=True)
    try:
        tables = {name for (name,) in con.execute("show tables").fetchall()}
    finally:
        con.close()
    return STAGING_INPUTS["sos_archive"] in tables


def _registry_reads(database_url: str) -> tuple[list, list]:
    """The operator events and the person crosswalk, in one read-only transaction."""

    async def _read() -> tuple[list, list]:
        engine = create_async_engine(database_url)
        try:
            async with AsyncSession(engine) as session, session.begin():
                await session.execute(text("SET TRANSACTION READ ONLY"))
                return (
                    await operator_event_rows(session),
                    await crosswalk_rows(session, KIND_PERSON),
                )
        finally:
            await engine.dispose()

    return asyncio.run(_read())


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> dict[str, Any]:
    database_url = production_database_url()
    if not database_url:
        pytest.skip("DATABASE_URL not set: the registry and operator events are read from it")
    published = _published_assignments()
    store = pipeline_db_path(None)
    if not store.exists():
        pytest.skip(f"no pipeline store at {store}: set USA_WA_PIPELINE_DB")
    copy = tmp_path_factory.mktemp("store") / "pipeline.duckdb"
    shutil.copyfile(store, copy)
    if not _stages_the_archive(copy):
        pytest.skip(f"the store at {store} predates #140's stg_sos_archive_house: rebuild it")
    staging = load_staging(str(copy))
    assert staging["sos_archive"], "the store stages no archive rows: the raw store lacks it"
    events, crosswalk = _registry_reads(database_url)
    persons = entity_index(crosswalk)
    return {
        "published": published,
        "sponsors": staging["sponsors"],
        "as_built": _rebuild(staging, events, persons),
        "without": _rebuild_without_archive(staging, events, persons),
        "backfilled": _rebuild(staging, events, persons),
    }


def _house(rows: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [r for r in rows if r["span_kind"] == KIND]


def _shape(row: Mapping[str, Any]) -> tuple:
    return (
        row["span_key"],
        row["valid_from"],
        row["valid_to"],
        row["start_basis"],
        row["end_basis"],
        row["valid_from_latest"],
        row["valid_to_earliest"],
    )


def test_the_rebuild_reproduces_the_published_house_rows(built) -> None:
    """The precondition for the rest: the store is the one that built the catalog's
    latest ``assignments``, and this code builds it the same way."""
    published = sorted(_shape(r) for r in _house(built["published"]))
    assert published, "the published assignments hold no House tenure"
    assert sorted(_shape(r) for r in _house(built["as_built"])) == published


def test_no_house_span_held_without_the_archive_is_lost(built) -> None:
    lost = lost_house_days(built["without"], built["backfilled"])
    assert lost == [], [
        f"{row['span_key']} ({row['valid_from']}→{row['valid_to']}) not held from {first}"
        for row, first in lost
    ]


@pytest.mark.parametrize(("seat", "pred", "departed", "succ", "seated"), FIVE)
def test_the_successor_keeps_the_seat_and_the_predecessor_leaves_it_first(
    built, seat: str, pred: str, departed: date, succ: str, seated: date
) -> None:
    def _held(rows: list, member: str) -> list:
        return [
            r for r in _house(rows) if r["member_id"] == member and r["span_discriminator"] == seat
        ]

    [published] = [r for r in _held(built["without"], succ) if r["valid_from"] == seated]
    [kept] = [r for r in _held(built["backfilled"], succ) if r["valid_from"] == seated]
    assert _shape(kept)[1:] == _shape(published)[1:]
    assert kept["start_basis"] == "dated"
    [predecessor] = [r for r in _held(built["backfilled"], pred) if r["valid_to"] == departed]
    assert predecessor["end_basis"] == "dated"
    assert predecessor["valid_to"] < kept["valid_from"]


def test_the_unpositioned_member_bienniums_fall_only_by_name(built) -> None:
    """The count may only fall, and a fall fails too until the pin drops the member by name."""
    now = unpositioned_member_bienniums(built["backfilled"], built["sponsors"], through=THROUGH)
    moved_in = {k: now[k] for k in now.keys() - UNPOSITIONED.keys()}
    moved_out = {k: UNPOSITIONED[k] for k in UNPOSITIONED.keys() - now.keys()}
    assert not moved_in, f"newly unpositioned, a regression: {sorted(moved_in.items())}"
    assert not moved_out, (
        f"newly positioned: verify each, then drop them from UNPOSITIONED and name them "
        f"in the change: {sorted(moved_out.items())}"
    )


#: #383's named Era A beneficiaries: WSL members the members PDF seats in the House who
#: published party roles only, with no House seat, before #140. Each won the 1990 general
#: at this seat (Miller again in 1992).
ERA_A = (
    ("285", "Miller (LD 45)", "ld-45-position-2"),
    ("226", "King (LD 49)", "ld-49-position-1"),
    ("103", "Day (LD 3)", "ld-3-position-1"),
)


@pytest.mark.parametrize(("member", "name", "seat"), ERA_A)
def test_383s_era_a_members_are_seated_from_1991_92(
    built, member: str, name: str, seat: str
) -> None:
    def _seats(rows: list) -> list:
        return [r for r in _house(rows) if r["member_id"] == member]

    assert not _seats(built["without"]), f"{name} held a House seat before the archive"
    [tenure] = _seats(built["backfilled"])
    assert tenure["span_discriminator"] == seat
    assert tenure["span_start_biennium"] == "1991-92"
