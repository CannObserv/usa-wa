"""The results archive's resource id (#638), shared by the raw harvest and the #140 staging
model that reads it (``stg_sos_archive_house``).

One resource: the archive is one workbook. Its key names the document, not its years or its
upload month, so a re-upload lands as a new sha256 of the same resource.
"""

from __future__ import annotations

#: The workbook's resource id in ``raw/usa_wa_sos_results_archive/``.
ARCHIVE_RESOURCE_ID = "sos-results-archive:workbook"
