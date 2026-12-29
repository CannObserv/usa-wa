"""Shared reader for the ``deploy/`` apt origin guards (#497, #820).

Not a test module, like ``systemd_units``: ``test_tailscale_apt_pin`` and
``test_gh_apt_origin`` both read their files through it.
"""

from pathlib import Path


def stanzas(path: Path) -> list[dict[str, str]]:
    """The file's stanzas as apt reads them: blank-line separated, ``#`` comments dropped."""
    found, current = [], {}
    for line in path.read_text().splitlines() + [""]:
        if line.startswith("#"):
            continue
        if not line.strip():
            if current:
                found.append(current)
            current = {}
            continue
        key, value = line.split(":", 1)
        current[key.strip()] = value.strip()
    return found
