"""A built-looking pipeline duckdb for the jobs that rebuild spans from staging.

The registrar (#655) and ``registry_coverage`` both read the ten staging tables the
``assignments`` model refs and rebuild both span families from them, so a fixture
must hold them in their real staged shape: a bare ``member_id`` column no longer
stands in for ``stg_wsl_sponsors``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import duckdb
import pandas as pd

from usa_wa_pipeline.staging.caucus import CAUCUS_OFFICER_SCHEMA
from usa_wa_pipeline.staging.directory import DIRECTORY_OFFICER_SCHEMA
from usa_wa_pipeline.staging.journal import JOURNAL_OFFICER_SCHEMA
from usa_wa_pipeline.staging.journal_presiding import PRESIDING_SCHEMA
from usa_wa_pipeline.staging.legislation import LEGISLATION_SCHEMA
from usa_wa_pipeline.staging.roster import ROSTER_OFFICER_SCHEMA, ROSTER_SCHEMA
from usa_wa_pipeline.staging.sos import ARCHIVE_HOUSE_SCHEMA, ELECTION_SCHEMA, RESULT_SCHEMA
from usa_wa_pipeline.staging.wsl import (
    COMMITTEE_MEMBER_SCHEMA,
    COMMITTEE_OFFICER_SCHEMA,
    COMMITTEE_SCHEMA,
    FIRST_SEEN_SCHEMA,
    SPONSOR_SCHEMA,
)

#: The biennium every fake row sits in: the current one on the suite's dates.
CURRENT = "2025-26"


def sponsor_row(member_id: str = "100", **over: Any) -> dict[str, Any]:
    """One staged WSL sponsor: a 2025-26 Democratic senator for LD 14."""
    row = {
        "biennium": CURRENT,
        "member_id": member_id,
        "agency": "Senate",
        "name": "Dana Whitfield",
        "long_name": "Senator Whitfield",
        "first_name": "Dana",
        "last_name": "Whitfield",
        "party": "D",
        "district": "14",
    }
    row.update(over)
    return row


def roster_row(name: str = "Wilbur Cranston", *, order: int = 1, **over: Any) -> dict[str, Any]:
    """A pre-1991 stranger to the sponsor corpus: keeps the roster tier present
    (the builder refuses an empty one under sponsors) and mints one roster identity."""
    row = {
        "district": 30,
        "chamber": "house",
        "year": 1925,
        "order": order,
        "name": name,
        "party_token": "R",
        "annotation": None,
    }
    row.update(over)
    return row


def ballot_row() -> dict[str, Any]:
    """One staged SOS result row, from a general no fake sponsor ran in."""
    return {
        "election_date": "20081104",
        "race": "Legislative District 41 - State Representative Pos. 1",
        "candidate": "Chris Vance",
        "party": "(Prefers Republican Party)",
        "votes": "30000",
    }


def archive_row() -> dict[str, Any]:
    """One staged results-archive candidacy (#140), from a general no fake sponsor ran in."""
    return {
        "election_year": 1990,
        "ld": 41,
        "position": "1",
        "candidate": "Chris Vance",
        "party": "Republican",
        "votes": 30000,
    }


def _create(
    con: duckdb.DuckDBPyConnection,
    table: str,
    schema: Mapping[str, str],
    rows: Iterable[Mapping[str, Any]],
) -> None:
    columns = ", ".join(f'"{name}" {type_}' for name, type_ in schema.items())
    con.execute(f"create table {table} ({columns})")
    rows = list(rows)
    if rows:
        con.register(
            "frame", pd.DataFrame([{name: row.get(name) for name in schema} for row in rows])
        )
        con.execute(f"insert into {table} select * from frame")
        con.unregister("frame")


def write_staging_db(
    db_path: str,
    *,
    sponsors: Iterable[Mapping[str, Any]] = (),
    roster: Iterable[Mapping[str, Any]] = (),
    sos: Iterable[Mapping[str, Any]] = (),
    archive: Iterable[Mapping[str, Any]] = (),
    committees: Iterable[Mapping[str, Any]] = (),
    roster_officers: Iterable[Mapping[str, Any]] = (),
    legislation: Iterable[Mapping[str, Any]] = (),
) -> str:
    """Write the fourteen staging tables the span build reads into ``db_path``, plus the
    staged legislation versions the registrar's ``bill_version`` pass reads (#28)."""
    con = duckdb.connect(db_path)
    try:
        for table, schema, rows in (
            ("stg_wsl_sponsors", SPONSOR_SCHEMA, sponsors),
            ("stg_wsl_committee_members", COMMITTEE_MEMBER_SCHEMA, ()),
            ("stg_roster_members", ROSTER_SCHEMA, roster),
            ("stg_sos_results", RESULT_SCHEMA, sos),
            ("stg_sos_archive_house", ARCHIVE_HOUSE_SCHEMA, archive),
            ("stg_wsl_first_seen", FIRST_SEEN_SCHEMA, ()),
            ("stg_sos_election", ELECTION_SCHEMA, ()),
            ("stg_wsl_committee_officers", COMMITTEE_OFFICER_SCHEMA, ()),
            ("stg_wsl_committees", COMMITTEE_SCHEMA, committees),
            ("stg_journal_committee_officers", JOURNAL_OFFICER_SCHEMA, ()),
            ("stg_directory_committee_officers", DIRECTORY_OFFICER_SCHEMA, ()),
            ("stg_roster_officers", ROSTER_OFFICER_SCHEMA, roster_officers),
            ("stg_journal_presiding_officers", PRESIDING_SCHEMA, ()),
            ("stg_caucus_committee_officers", CAUCUS_OFFICER_SCHEMA, ()),
            ("stg_wsl_legislation", LEGISLATION_SCHEMA, legislation),
        ):
            _create(con, table, schema, rows)
    finally:
        con.close()
    return db_path
