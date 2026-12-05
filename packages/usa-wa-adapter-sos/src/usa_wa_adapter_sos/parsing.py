"""Offline archived-wire parsers (#307): the #302 pipeline's SOS parse seam.

Re-exports the results source's pure offline decoder so `usa_wa_pipeline` staging
depends on *parsing* without importing the `transport` module (the layer contract).
The filings decoder left with its source (#333).
"""

from usa_wa_adapter_sos.results.transport import parse_legislative_results

__all__ = ["parse_legislative_results"]
