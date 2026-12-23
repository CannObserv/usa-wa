"""Resource ids and file URLs for preserved text (#748). Pure strings.

``bill-text:<biennium>:<class>:<name>`` — the three that identify a document in every list held
(audit, finding 4). The name is WSL's own, spaces and all: 145 of 52,300 hold a double space.
The URL is never part of the id: a file is renamed when a resolution gains its title.
"""

from __future__ import annotations

from urllib.parse import quote

from usa_wa_adapter_legislature.ocrfiles.resources import HOST, https_url

TEXT_RESOURCE_PREFIX = "bill-text:"


def text_id(biennium: str, document_class: str, name: str) -> str:
    """Build ``bill-text:<biennium>:<class>:<name>``."""
    return f"{TEXT_RESOURCE_PREFIX}{biennium}:{document_class}:{name}"


def parse_text_id(rid: str) -> tuple[str, str, str]:
    """Recover ``(biennium, class, name)``; a name may hold a colon."""
    parts = rid.removeprefix(TEXT_RESOURCE_PREFIX).split(":", 2)
    if not rid.startswith(TEXT_RESOURCE_PREFIX) or len(parts) != 3 or not all(parts):
        raise ValueError(f"not a text resource id: {rid!r}")
    return parts[0], parts[1], parts[2]


def file_url(listed: str) -> str:
    """The URL to request for a file WSL lists at ``listed``: https, its path percent-encoded.

    WSL prints file names raw. A ``#`` in one (18 amendments of 1991-92) would otherwise start
    a fragment, and everything after it would never be sent. ``ValueError`` off the file server.
    """
    for scheme in ("http://", "https://"):
        if listed.startswith(f"{scheme}{HOST}/"):
            path = listed.removeprefix(f"{scheme}{HOST}")
            return https_url(f"https://{HOST}{quote(path)}")
    raise ValueError(f"not a {HOST} file: {listed!r}")
