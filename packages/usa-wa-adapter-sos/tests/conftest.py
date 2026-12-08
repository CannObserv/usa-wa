"""Per-package pytest fixtures — the SOS courtesy gates and the archive's cassettes.

The results transport's tests drive fixtures and inline wires. The results archive's
transport (#638) replays ``vcrpy`` cassettes in ``record_mode='none'``: two recorded on
2026-12-08 under the owner-approved probe (the landing page and a 304; the originals are in
``docs/research/cassettes/638/``), and one synthetic 200 built from the 304's headers with a
small stdlib workbook (``archive_fakes``), since the real 2.5 MB body is over the 256 K
ceiling. The suite-wide guard (``conftest_network``, #684) refuses any outside lookup.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import vcr

from usa_wa_adapter_sos.archive.transport import configure_site_rate_limit
from usa_wa_adapter_sos.results.transport import configure_results_rate_limit

CASSETTE_DIR = Path(__file__).parent / "cassettes"

#: The request headers that make a fetch conditional.
_CONDITIONAL = ("if-none-match", "if-modified-since")


@pytest.fixture(autouse=True)
def _zero_sos_rate_limit() -> None:
    """Disable the WA SOS courtesy gates so tests never sleep."""
    configure_results_rate_limit(0)
    configure_site_rate_limit(0)


def _conditional_headers(r1, r2) -> None:
    """Match only when both requests send the same validators: a 304 cassette must never
    answer an unconditional GET, nor a 200 one a conditional GET."""
    pick = lambda r: {k: r.headers.get(k) for k in _CONDITIONAL}  # noqa: E731
    assert pick(r1) == pick(r2)


@pytest.fixture
def archive_vcr() -> vcr.VCR:
    """The archive cassettes, replay only. Validators participate in matching."""
    recorder = vcr.VCR(
        cassette_library_dir=str(CASSETTE_DIR),
        record_mode="none",
        match_on=["method", "scheme", "host", "port", "path", "query", "conditional"],
        decode_compressed_response=True,
    )
    recorder.register_matcher("conditional", _conditional_headers)
    return recorder
