"""Pin docs/COMMANDS.md § VCR cassettes against the cassettes it governs (#643 CR 3).

The policy was prose only: "Ceiling: 256 K per file", "one request per file", and for
the research recordings #643 added, cookies and auth headers stripped. Nothing failed
when a recording broke any of them, so the next audit could commit a 1 MB PDF or an
origin's session cookie and stay green.

Scope: the ceiling binds every cassette, the package test cassettes and the research
recordings alike. One-interaction binds the research recordings only. No-credential-header
binds both, except the seven WSL test cassettes recorded before #643 (``LEGACY_COOKIE``):
they still carry a ``Set-Cookie`` (session cookies, harmless) and are cleaned at their next
re-record, not here. A test cassette added since (#649 onward) is held to the rule.

Pure file parse: no network, no DB.
"""

import csv
from pathlib import Path

import yaml

from clearinghouse_core.rawstore import research_resource_id

REPO = Path(__file__).resolve().parents[2]
CEILING = 256 * 1024
TEST_CASSETTES = sorted(REPO.glob("packages/*/tests/cassettes/*.yaml"))
RESEARCH_CASSETTES = sorted(REPO.glob("docs/research/cassettes/*/*.yaml"))
OVERSIZE = sorted(REPO.glob("docs/research/cassettes/*/OVERSIZE.tsv"))
#: The columns of an ``OVERSIZE.tsv``: #643's six, then the raw resource id its body is
#: imported under (#728), empty where the body was lost before the import existed.
OVERSIZE_COLUMNS = ["name", "url", "status", "bytes", "sha256", "fetched_utc", "resource_id"]
#: The audits whose every oversize body was imported (#728). #333, #643 and #644 lost theirs.
IMPORTED_AUDITS = frozenset({"641", "719", "748"})
#: A header whose name contains one of these carries a credential.
CREDENTIAL_HEADER_PARTS = ("cookie", "authorization")
#: The test cassettes recorded before #643's rule; each leaves this list at its re-record.
LEGACY_COOKIE = frozenset(
    {
        "committee_meeting_service_get_committee_meetings_2024-01-16.yaml",
        "committee_service_get_active_committees_2025-26.yaml",
        "committee_service_get_committee_members_house_appropriations_2013-14.yaml",
        "committee_service_get_committee_members_missing.yaml",
        "committee_service_get_committee_members_senate_ways_and_means_2013-14.yaml",
        "committee_service_get_committees_2023-24.yaml",
        "sponsor_service_get_sponsors_2025-26.yaml",
    }
)


def oversize(path: Path) -> bool:
    """Whether ``path`` passes the 256 K-per-file ceiling."""
    return path.stat().st_size > CEILING


def interactions(path: Path) -> list[dict]:
    """The recorded interactions of a vcrpy cassette."""
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    return yaml.load(path.read_text(encoding="utf-8"), Loader=loader)["interactions"]


def credential_headers(path: Path) -> list[str]:
    """Every request or response header in ``path`` that carries a credential."""
    found = []
    for interaction in interactions(path):
        for side in ("request", "response"):
            for name in interaction[side]["headers"]:
                if any(part in name.lower() for part in CREDENTIAL_HEADER_PARTS):
                    found.append(f"{side}:{name}")
    return found


def _write(path: Path, headers: dict, body: str = "ok", count: int = 1) -> Path:
    one = {
        "request": {"method": "GET", "uri": "https://example.test/", "body": None, "headers": {}},
        "response": {
            "status": {"code": 200, "message": "OK"},
            "headers": headers,
            "body": {"string": body},
        },
    }
    path.write_text(yaml.safe_dump({"interactions": [one] * count, "version": 1}))
    return path


def test_the_globs_find_both_kinds() -> None:
    assert len(TEST_CASSETTES) >= 10
    assert len(RESEARCH_CASSETTES) >= 79


def test_every_cassette_is_under_the_ceiling() -> None:
    over = [
        f"{p.relative_to(REPO)} ({p.stat().st_size} bytes)"
        for p in TEST_CASSETTES + RESEARCH_CASSETTES
        if oversize(p)
    ]
    assert over == [], (
        "over the 256 K ceiling: narrow the request, or (research) record its digest in "
        f"OVERSIZE.tsv instead: {over}"
    )


def test_every_research_recording_is_one_request() -> None:
    many = [p.name for p in RESEARCH_CASSETTES if len(interactions(p)) != 1]
    assert many == []


def test_no_research_recording_keeps_a_credential_header() -> None:
    kept = {p.name: h for p in RESEARCH_CASSETTES if (h := credential_headers(p))}
    assert kept == {}


def test_no_new_test_cassette_keeps_a_credential_header() -> None:
    kept = {
        p.name: h
        for p in TEST_CASSETTES
        if p.name not in LEGACY_COOKIE and (h := credential_headers(p))
    }
    assert kept == {}


def test_the_legacy_list_names_only_cassettes_that_still_need_it() -> None:
    """A re-recorded legacy cassette drops off the list, so the list only ever shrinks."""
    names = {p.name: p for p in TEST_CASSETTES}
    stale = sorted(n for n in LEGACY_COOKIE if n not in names or not credential_headers(names[n]))
    assert stale == []


def test_the_ceiling_check_has_teeth(tmp_path: Path) -> None:
    assert oversize(_write(tmp_path / "big.yaml", {}, body="x" * (CEILING + 1)))
    assert not oversize(_write(tmp_path / "small.yaml", {}))


def test_the_credential_check_has_teeth(tmp_path: Path) -> None:
    archived = _write(tmp_path / "ia.yaml", {"x-archive-orig-set-cookie": ["a=b"]})
    assert credential_headers(archived) == ["response:x-archive-orig-set-cookie"]
    assert credential_headers(_write(tmp_path / "clean.yaml", {"content-type": ["x"]})) == []


def test_the_interaction_count_has_teeth(tmp_path: Path) -> None:
    assert len(interactions(_write(tmp_path / "two.yaml", {}, count=2))) == 2


def _oversize_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        return list(reader.fieldnames or []), list(reader)


def test_every_oversize_list_names_its_raw_resource_id() -> None:
    """#728: an oversize body is imported into the raw store, not dropped, and its row says
    under which id. The id is the import's own (``research:<issue>:<name>``) or empty."""
    assert len(OVERSIZE) >= 4
    for path in OVERSIZE:
        issue = path.parent.name
        columns, rows = _oversize_rows(path)
        assert columns == OVERSIZE_COLUMNS, path
        for row in rows:
            expected = research_resource_id(issue, row["name"])
            if issue in IMPORTED_AUDITS:
                assert row["resource_id"] == expected, (issue, row["name"])
            else:
                assert row["resource_id"] in ("", expected), (issue, row["name"])
