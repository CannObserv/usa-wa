"""PDC + SOS staging row-builders (#307). Parsers injected, as in the WSL suite."""

from datetime import datetime

import duckdb

from clearinghouse_core.rawstore import RawStore
from usa_wa_pipeline.frames import typed_relation
from usa_wa_pipeline.staging import pdc, sos


def _store(tmp_path, slug: str, resources: dict[str, bytes]) -> RawStore:
    store = RawStore(tmp_path, slug)
    run = store.open_run()
    for rid, body in resources.items():
        run.record(rid, body, url="u")
    run.close()
    return store


def test_pdc_winner_rows_carry_chamber_and_year_from_resource(tmp_path) -> None:
    store = _store(
        tmp_path, "usa_wa_pdc", {"house-winners:2024": b"h", "senate-winners:2022": b"s"}
    )

    def parse(wire: bytes):
        return [
            {
                "person_id": "7710",
                "filer_id": "WHITD--123",
                "filer_name": "WHITFIELD DANA",
                "party": "DEMOCRAT",
                "legislative_district": "14",
                "office": "STATE REPRESENTATIVE",
                "general_election_status": "Won in general",
                "candidacy_id": "99",
            }
        ]

    rows = pdc.winner_rows(store, parse_house=parse, parse_senate=parse)
    assert {(r["chamber"], r["election_year"]) for r in rows} == {
        ("house", 2024),
        ("senate", 2022),
    }
    row = rows[0]
    assert row["person_id"] == "7710"
    assert row["filer_id"] == "WHITD--123"
    assert row["legislative_district"] == "14"


def test_sos_result_rows(tmp_path) -> None:
    store = _store(tmp_path, "usa_wa_sos_results", {"sos-legresults:20241105": b"w"})

    def parse(wire: bytes):
        return [
            {
                "Race": "Legislative District 14 - State Representative Pos. 1",
                "Candidate": "Dana Whitfield",
                "Party": "(Prefers Democratic Party)",
                "Votes": "26583",
                "PercentageOfTotalVotes": "58.05",
                "JurisdictionName": "Legislative",
            }
        ]

    [row] = sos.result_rows(store, parse=parse)
    assert row["election_date"] == "20241105"
    assert row["race"].endswith("Pos. 1")
    assert row["candidate"] == "Dana Whitfield"
    assert row["votes"] == "26583"


def test_empty_stores_yield_no_rows(tmp_path) -> None:
    assert pdc.winner_rows(RawStore(tmp_path, "usa_wa_pdc")) == []
    assert sos.result_rows(RawStore(tmp_path, "usa_wa_sos_results")) == []


def _election_run(store: RawStore, when: str, body: bytes | None) -> None:
    run = store.open_run(run_id=when)
    run.record(
        "sos-election:20261103",
        body,
        url="u",
        status="ok" if body is not None else "err",
        fetched_at=datetime.fromisoformat(when),
    )
    run.close()


def test_sos_election_rows_one_per_distinct_wire_at_its_first_fetch(tmp_path) -> None:
    """#600: certification is the first wire whose isOfficialResults is true, so every
    distinct election JSON is a row, dated by when it first appeared."""
    store = RawStore(tmp_path, "usa_wa_sos_results")
    provisional = b'{"isOfficialResults": false, "lastUpdated": "2026-11-24T20:40:00Z"}'
    official = b'{"isOfficialResults": true, "lastUpdated": "2026-12-04T17:00:00Z"}'
    _election_run(store, "2026-11-25T08:05:00+00:00", provisional)
    _election_run(store, "2026-11-26T08:05:00+00:00", provisional)  # unchanged
    _election_run(store, "2026-12-05T08:05:00+00:00", official)
    _election_run(store, "2026-12-06T08:05:00+00:00", None)  # an error
    _election_run(store, "2026-12-07T08:05:00+00:00", b"<html>not json</html>")

    rows = sorted(sos.election_rows(store), key=lambda r: r["fetched_at"])
    assert [(r["fetched_at"][:10], r["is_official_results"]) for r in rows] == [
        ("2026-11-25", False),
        ("2026-12-05", True),
        ("2026-12-07", None),  # a body that isn't the JSON asserts nothing
    ]
    assert rows[1]["election_date"] == "20261103"
    assert rows[1]["last_updated"] == "2026-12-04T17:00:00Z"
    assert rows[1]["sha256"] == store.put_object(official)[0]
    assert rows[1]["resource_id"] == "sos-election:20261103"
    assert set(rows[0]) == set(sos.ELECTION_SCHEMA)


def _archive_row(year: int, candidate: str = "Nancy Rust") -> dict:
    return {
        "election_year": year,
        "ld": 1,
        "position": "1",
        "candidate": candidate,
        "party": "Democratic",
        "votes": 18999,
    }


def test_archive_house_rows_keep_the_wsl_era_generals(tmp_path) -> None:
    """#140: the archive's House generals that seat a WSL biennium, and no others. The
    earlier generals are verified (#585) but wait on a pre-WSL build."""
    store = _store(tmp_path, "usa_wa_sos_results_archive", {"sos-results-archive:workbook": b"w"})

    def parse(wire: bytes):
        assert wire == b"w"
        return [_archive_row(1988), _archive_row(1990), _archive_row(2006), _archive_row(2008)]

    rows = sos.archive_house_rows(store, parse=parse)
    assert [r["election_year"] for r in rows] == [1990, 2006]
    assert rows[0] == {
        **_archive_row(1990),
        "source": "usa_wa_sos_results_archive",
        "resource_id": "sos-results-archive:workbook",
    }
    assert set(rows[0]) == set(sos.ARCHIVE_HOUSE_SCHEMA)


def test_the_archive_years_run_from_the_wsl_floors_general_to_the_claims_ceiling() -> None:
    """Derived, not literal: the general that seats ``GetSponsors``' 1991-92 floor, through
    the ``house_general`` claim's last year."""
    assert sos.ARCHIVE_HOUSE_YEARS == (1990, 2006)


def test_an_empty_archive_store_stages_nothing(tmp_path) -> None:
    assert sos.archive_house_rows(RawStore(tmp_path, "usa_wa_sos_results_archive")) == []


def test_archive_house_rows_type_under_their_declared_schema(tmp_path) -> None:
    """The model binds the rows through ``typed_relation``, which refuses a converting cast:
    the declared types must be the ones the values infer."""
    store = _store(tmp_path, "usa_wa_sos_results_archive", {"sos-results-archive:workbook": b"w"})
    rows = sos.archive_house_rows(store, parse=lambda _wire: [_archive_row(1990)])
    relation = typed_relation(duckdb.connect(), rows, sos.ARCHIVE_HOUSE_SCHEMA)
    assert relation.fetchall()[0][:2] == (1990, 1)
