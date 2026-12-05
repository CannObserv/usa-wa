"""Per-package pytest fixtures — WSL cassette infrastructure.

The default test tier runs cassettes in ``record_mode='none'``: any unmatched
HTTP request causes a hard error so live WSL is never silently contacted.
Re-recording is a deliberate one-shot dev workflow (see package README).
"""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest
import vcr

from usa_wa_adapter_legislature.caucus.transport import (
    configure_caucus_backoff,
    configure_caucus_rate_limit,
)
from usa_wa_adapter_legislature.roster_pdf.transport import configure_leg_rate_limit
from usa_wa_adapter_legislature.transport import configure_wsl_rate_limit

CASSETTE_DIR = Path(__file__).parent / "cassettes"


@pytest.fixture(autouse=True)
def _no_courtesy_rate_limits() -> None:
    """Disable the package's courtesy limiters — WSL (#77), ``leg.wa.gov`` (#236) and the
    caucus hosts (#647) — so a cassette-replayed SOAP call or a respx-mocked GET never incurs
    the production inter-request sleep.

    Lives here, not at the workspace root (#185). CR #77 hoisted it up on the theory
    that a WSL-cassette test could appear in any package; none did — this is the only
    package whose tests construct a real ``WSLClient`` (the PM sidecar's CLI tests, deleted
    at #314, patched the seam with fakes). Hoisted, it forced every Layer-1
    ``clearinghouse-core`` test to import the Layer-3 SOAP transport, which is what kept the
    unit tier impossible.
    If another package ever drives a live-shaped ``WSLClient``, give it the same
    autouse fixture rather than moving this one back up.
    """
    configure_wsl_rate_limit(0.0)
    configure_leg_rate_limit(0.0)
    configure_caucus_rate_limit(0.0)
    # The caucus transport's retry backoff (#647 CR 9) is a sleep too: no retries here.
    configure_caucus_backoff(())


@pytest.fixture
def wsl_vcr() -> vcr.VCR:
    """A pre-configured VCR instance pointed at the package's cassette dir.

    ``record_mode='none'`` means an unmatched request raises rather than
    silently going live. Body matching is **off** because zeep's SOAP envelope
    serialization is not byte-stable across runs (namespace prefixes shuffle).
    Path matching is sufficient — each cassette is tied to a single SOAP
    operation by its endpoint path.
    """
    return vcr.VCR(
        cassette_library_dir=str(CASSETTE_DIR),
        record_mode="none",
        match_on=["method", "scheme", "host", "port", "path"],
        decode_compressed_response=True,
    )


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse every socket and name lookup for the test's duration (#563) — stronger than a
    cassette's ``record_mode='none'``, which guards only the HTTP layer vcr patches.

    Sync tests only. An async test that runs first builds the session event loop under this
    fixture, and the loop's own ``socketpair`` is refused. Every test, async included, already
    runs under the root's default-tier lookup guard (#684, ``conftest_network.py``); this is the
    stricter socket-level variant on top of it."""

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("network blocked by test (#563)")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture(scope="session")
def roster_pdf_bytes() -> bytes:
    """The roster-PDF fixture (#225): the source's **front-matter page plus** its District 2
    pages, font-subset for size.

    A real excerpt rather than a synthetic document — the parser exists to survive this
    publisher's actual layout quirks, so a hand-built PDF would test the wrong thing. The front
    matter carries the edition's own ``Revision Date``, which the adapter verifies the archive
    key against (CR finding 1); without it that path could only be tested against a mock.
    """
    return (Path(__file__).parent / "fixtures" / "roster_pdf_d2.pdf").read_bytes()


@pytest.fixture(scope="session")
def roster_page_104_bytes() -> bytes:
    """Page 104 of the 2025-06-05 edition: District 31, whose Senate and House blocks share one
    page. The chamber divider case (#233) — a page-level chamber read puts the House rows in the
    Senate."""
    return (Path(__file__).parent / "fixtures" / "roster_pdf_d31_split.pdf").read_bytes()


@pytest.fixture(scope="session")
def full_pages(roster_page_104_bytes: bytes):
    from usa_wa_adapter_legislature.roster_pdf.extraction import extract_pages

    return extract_pages(roster_page_104_bytes)
