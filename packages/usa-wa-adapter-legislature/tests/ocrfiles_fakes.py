"""Test helpers for the OCR file-server source (#761): its recordings, read as wires.

The recordings are #754's audit fixtures (``docs/research/cassettes/754/``), copied here as
``cassettes/ocrfiles_<name>.yaml``, one request each. Parser tests read their bodies; transport
and harvest tests replay them through vcrpy (``record_mode='none'``).
"""

from __future__ import annotations

from pathlib import Path

import yaml

CASSETTE_DIR = Path(__file__).parent / "cassettes"


def ocr_recording(name: str) -> dict:
    """The one interaction of ``cassettes/ocrfiles_<name>.yaml``."""
    document = yaml.safe_load((CASSETTE_DIR / f"ocrfiles_{name}.yaml").read_text())
    [interaction] = document["interactions"]
    return interaction


def ocr_wire(name: str) -> bytes:
    """The recorded response body, as the server sent its bytes."""
    body = ocr_recording(name)["response"]["body"]["string"]
    return body.encode() if isinstance(body, str) else body


def ocr_url(name: str) -> str:
    """The recorded request's URL."""
    return ocr_recording(name)["request"]["uri"]


def ocr_header(name: str, header: str) -> str | None:
    """One recorded response header, or ``None``."""
    values = ocr_recording(name)["response"]["headers"].get(header.lower())
    return values[0] if values else None
