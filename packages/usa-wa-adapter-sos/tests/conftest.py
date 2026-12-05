"""Per-package pytest fixtures — the SOS results courtesy gate.

The package records no cassettes since the filings source retired (#333): the results
transport's tests drive fixtures and inline wires, and the suite-wide guard
(``conftest_network``, #684) refuses any outside lookup.
"""

from __future__ import annotations

import pytest

from usa_wa_adapter_sos.results.transport import configure_results_rate_limit


@pytest.fixture(autouse=True)
def _zero_sos_rate_limit() -> None:
    """Disable the WA SOS results courtesy gate so tests never sleep."""
    configure_results_rate_limit(0)
