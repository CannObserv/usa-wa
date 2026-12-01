"""Pin docs/COMMANDS.md § VCR cassettes against the cassettes it governs (#643 CR 3).

The policy was prose only: "Ceiling: 256 K per file", "one request per file", and for
the research recordings #643 added, cookies and auth headers stripped. Nothing failed
when a recording broke any of them, so the next audit could commit a 1 MB PDF or an
origin's session cookie and stay green.

Scope: the ceiling binds every cassette, the package test cassettes and the research
recordings alike. One-interaction and no-credential-header bind the research recordings
only. The seven WSL test cassettes still carry a ``Set-Cookie`` (session cookies,
harmless) and are cleaned at their next re-record, not here.

Pure file parse: no network, no DB.
"""

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
CEILING = 256 * 1024
TEST_CASSETTES = sorted(REPO.glob("packages/*/tests/cassettes/*.yaml"))
RESEARCH_CASSETTES = sorted(REPO.glob("docs/research/cassettes/*/*.yaml"))
#: A header whose name contains one of these carries a credential.
CREDENTIAL_HEADER_PARTS = ("cookie", "authorization")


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


def test_the_ceiling_check_has_teeth(tmp_path: Path) -> None:
    assert oversize(_write(tmp_path / "big.yaml", {}, body="x" * (CEILING + 1)))
    assert not oversize(_write(tmp_path / "small.yaml", {}))


def test_the_credential_check_has_teeth(tmp_path: Path) -> None:
    archived = _write(tmp_path / "ia.yaml", {"x-archive-orig-set-cookie": ["a=b"]})
    assert credential_headers(archived) == ["response:x-archive-orig-set-cookie"]
    assert credential_headers(_write(tmp_path / "clean.yaml", {"content-type": ["x"]})) == []


def test_the_interaction_count_has_teeth(tmp_path: Path) -> None:
    assert len(interactions(_write(tmp_path / "two.yaml", {}, count=2))) == 2
