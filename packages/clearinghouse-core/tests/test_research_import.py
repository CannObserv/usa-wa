"""The research-recording import (#728): a source audit's vcrpy cassettes into the raw store.

Pure file work against ``tmp_path``: cassettes and an ``OVERSIZE.tsv`` written here, a raw
root under ``tmp_path``. No network, no database.
"""

import csv
import hashlib
import json
import socket
from pathlib import Path

import pytest
import yaml

from clearinghouse_core.rawstore import (
    PROVENANCE_KEY,
    PROVENANCE_RESEARCH_RECORDING,
    RawStore,
)
from clearinghouse_core.research_import import (
    OVERSIZE_FIELDS,
    main,
    plan_import,
    read_recorded_response,
)

URL = "https://wslwebservices.leg.wa.gov/LegislationService.asmx"
BODY = '<?xml version="1.0" encoding="utf-8"?><soap:Envelope>é</soap:Envelope>'
WIRE = BODY.encode("utf-8")
SHA = hashlib.sha256(WIRE).hexdigest()
SOURCE = "usa_wa_legislature"


def _cassette(path: Path, body: str | bytes = BODY, *, status: int = 200, count: int = 1) -> Path:
    interaction = {
        "request": {"method": "POST", "uri": URL, "body": "<GetLegislationByYear/>", "headers": {}},
        "response": {
            "status": {"code": status, "message": "OK"},
            "headers": {"Content-Type": ["text/xml; charset=utf-8"]},
            "body": {"string": body},
        },
    }
    path.write_text(yaml.safe_dump({"interactions": [interaction] * count, "version": 1}))
    return path


def _oversize(directory: Path, rows: list[dict]) -> Path:
    path = directory / "OVERSIZE.tsv"
    fields = list(OVERSIZE_FIELDS) + (
        ["resource_id"] if any("resource_id" in r for r in rows) else []
    )
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def _row(name: str = "leg_by_year_1989", **over) -> dict:
    row = {
        "name": name,
        "url": f"{URL}#GetLegislationByYear",
        "status": "200",
        "bytes": str(len(WIRE)),
        "sha256": SHA,
        "fetched_utc": "2026-12-13T22:26:26Z",
    }
    row.update(over)
    return row


@pytest.fixture
def audit(tmp_path) -> tuple[Path, Path]:
    """One recording and its OVERSIZE row: (cassette dir, OVERSIZE.tsv)."""
    cassettes = tmp_path / "cassettes"
    cassettes.mkdir()
    _cassette(cassettes / "leg_by_year_1989.yaml")
    return cassettes, _oversize(tmp_path, [_row()])


class TestReadRecordedResponse:
    def test_a_text_body_is_its_utf8_bytes(self, tmp_path) -> None:
        """vcrpy keeps a decodable body as a str; the wire is its UTF-8 encoding."""
        response = read_recorded_response(_cassette(tmp_path / "a.yaml"))
        assert response.body == WIRE
        assert response.status == 200
        assert response.content_type == "text/xml; charset=utf-8"

    def test_a_binary_body_is_kept_as_bytes(self, tmp_path) -> None:
        response = read_recorded_response(_cassette(tmp_path / "a.yaml", body=b"\x89PNG\x00"))
        assert response.body == b"\x89PNG\x00"

    def test_a_malformed_cassette_is_refused_by_name(self, tmp_path) -> None:
        """CR 2: a refusal, naming the file, not a KeyError traceback."""
        path = tmp_path / "broken.yaml"
        path.write_text(yaml.safe_dump({"interactions": [{"request": {}}], "version": 1}))
        with pytest.raises(ValueError, match="broken.yaml"):
            read_recorded_response(path)

    def test_more_than_one_interaction_is_refused(self, tmp_path) -> None:
        with pytest.raises(ValueError, match="one interaction"):
            read_recorded_response(_cassette(tmp_path / "a.yaml", count=2))


class TestPlanImport:
    def test_a_row_becomes_a_recording_with_its_own_url_and_time(self, audit) -> None:
        cassettes, oversize = audit
        [recording] = plan_import(641, oversize, cassettes)

        assert recording.resource_id == "research:641:leg_by_year_1989"
        assert recording.body == WIRE
        assert recording.url == f"{URL}#GetLegislationByYear"
        assert recording.fetched_at.isoformat() == "2026-12-13T22:26:26+00:00"
        assert recording.expected_sha256 == SHA
        assert recording.content_type == "text/xml; charset=utf-8"

    def test_a_fractional_fetch_time_is_kept(self, tmp_path, audit) -> None:
        cassettes, _ = audit
        oversize = _oversize(tmp_path, [_row(fetched_utc="2026-12-13T22:26:26.306901Z")])
        [recording] = plan_import(641, oversize, cassettes)
        assert recording.fetched_at.microsecond == 306901

    def test_a_non_200_row_is_refused(self, tmp_path, audit) -> None:
        """A harvest stores no body for a non-ok fetch, so neither does the import."""
        cassettes, _ = audit
        oversize = _oversize(tmp_path, [_row(status="503")])
        with pytest.raises(ValueError, match="503"):
            plan_import(641, oversize, cassettes)

    def test_a_non_200_recording_is_refused(self, tmp_path, audit) -> None:
        cassettes, oversize = audit
        _cassette(cassettes / "leg_by_year_1989.yaml", status=500)
        with pytest.raises(ValueError, match="500"):
            plan_import(641, oversize, cassettes)

    def test_a_byte_count_mismatch_is_refused(self, tmp_path, audit) -> None:
        cassettes, _ = audit
        oversize = _oversize(tmp_path, [_row(bytes="1")])
        with pytest.raises(ValueError, match="bytes"):
            plan_import(641, oversize, cassettes)

    def test_a_missing_recording_is_refused(self, tmp_path, audit) -> None:
        cassettes, _ = audit
        oversize = _oversize(tmp_path, [_row(), _row("gone")])
        with pytest.raises(ValueError, match="gone"):
            plan_import(641, oversize, cassettes)

    def test_a_url_the_cassette_did_not_request_is_refused(self, tmp_path, audit) -> None:
        """CR 1: the manifest's url is provenance; the row's must be what was recorded."""
        cassettes, _ = audit
        oversize = _oversize(tmp_path, [_row(url="https://example.org/Other.asmx#GetX")])
        with pytest.raises(ValueError, match="url"):
            plan_import(641, oversize, cassettes)

    def test_a_short_row_is_refused_by_name(self, tmp_path, audit) -> None:
        cassettes, _ = audit
        oversize = tmp_path / "OVERSIZE.tsv"
        oversize.write_text("\t".join(OVERSIZE_FIELDS) + "\nleg_by_year_1989\n")
        with pytest.raises(ValueError, match="leg_by_year_1989"):
            plan_import(641, oversize, cassettes)

    def test_a_stated_resource_id_must_be_the_one_computed(self, tmp_path, audit) -> None:
        cassettes, _ = audit
        oversize = _oversize(tmp_path, [_row(resource_id="research:999:leg_by_year_1989")])
        with pytest.raises(ValueError, match="resource_id"):
            plan_import(641, oversize, cassettes)

    def test_a_matching_stated_resource_id_is_accepted(self, tmp_path, audit) -> None:
        cassettes, _ = audit
        oversize = _oversize(tmp_path, [_row(resource_id="research:641:leg_by_year_1989")])
        assert len(plan_import(641, oversize, cassettes)) == 1


def _argv(tmp_path, audit, *extra: str) -> list[str]:
    cassettes, oversize = audit
    return [
        "--root",
        str(tmp_path / "raw"),
        "--source",
        SOURCE,
        "--issue",
        "641",
        "--oversize",
        str(oversize),
        "--cassettes",
        str(cassettes),
        *extra,
    ]


class TestCli:
    def test_the_import_lands_with_the_recordings_fetch_time(self, tmp_path, audit) -> None:
        assert main(_argv(tmp_path, audit)) == 0

        store = RawStore(tmp_path / "raw", SOURCE)
        [manifest] = store.manifest_paths()
        [entry] = json.loads(manifest.read_text())["entries"]
        assert entry["resource_id"] == "research:641:leg_by_year_1989"
        assert entry["sha256"] == SHA
        assert entry["fetched_at"] == "2026-12-13T22:26:26.000000Z"
        assert entry[PROVENANCE_KEY] == PROVENANCE_RESEARCH_RECORDING
        assert store.object_path(SHA).read_bytes() == WIRE

    def test_a_digest_mismatch_exits_1_and_writes_nothing(self, tmp_path, audit) -> None:
        cassettes, _ = audit
        oversize = _oversize(tmp_path, [_row(sha256="0" * 64)])

        assert main(_argv(tmp_path, (cassettes, oversize))) == 1

        assert not (tmp_path / "raw").exists()

    def test_a_dry_run_verifies_and_writes_nothing(self, tmp_path, audit) -> None:
        assert main(_argv(tmp_path, audit, "--dry-run")) == 0
        assert not (tmp_path / "raw").exists()

    def test_a_rerun_writes_no_second_run(self, tmp_path, audit) -> None:
        assert main(_argv(tmp_path, audit)) == 0
        assert main(_argv(tmp_path, audit)) == 0
        assert len(RawStore(tmp_path / "raw", SOURCE).manifest_paths()) == 1

    def test_the_import_makes_no_request(self, tmp_path, audit, monkeypatch) -> None:
        """The acceptance's pin: the bytes come off disk, never off the wire. Every way out of
        the process — a name lookup, a connect — raises here, and the import still lands."""

        def refuse(*args, **kwargs):
            raise AssertionError("the research import opened a network path")

        monkeypatch.setattr(socket, "getaddrinfo", refuse)
        monkeypatch.setattr(socket, "create_connection", refuse)
        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket.socket, "connect_ex", refuse)

        assert main(_argv(tmp_path, audit)) == 0
        assert len(RawStore(tmp_path / "raw", SOURCE).manifest_paths()) == 1
