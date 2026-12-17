"""The conformed legislation tier (#28): staging + the registry → the five D1 datasets.

A version's identity is the registry's ``bill_version`` ULID, keyed
``usa_wa_legislature:<biennium>:<bill_id>`` (D5): WSL's opaque version id as served, never
parsed. A bill is structural, ``<namespace>:<biennium>:<number>``
(:func:`usa_wa_common.legislation.bill_key`), and is no registry entity.
"""

from __future__ import annotations

from usa_wa_adapter_legislature.coverage import WSL_SOURCE_SLUG

#: The source a version's natural key is asserted under.
BILL_VERSION_SOURCE = WSL_SOURCE_SLUG


def bill_version_natural_key(biennium: str, bill_id: str) -> str:
    """A version's registry natural key (D5)."""
    return f"{BILL_VERSION_SOURCE}:{biennium}:{bill_id}"
