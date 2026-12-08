"""Transport for the SOS election results archive (#638): the landing page, then the workbook.

Filled in below.
"""

from __future__ import annotations

#: The archive's landing page on the SOS site. The workbook's href is resolved from it on
#: every run, never stored as a constant: its path carries the upload month (``2026-04``),
#: so a re-upload moves it (#585).
ARCHIVE_LANDING_URL = (
    "https://www.sos.wa.gov/elections/data-research/election-data-and-maps/"
    "election-results-and-voters-pamphlets/washington-state-election-results-archive"
)
