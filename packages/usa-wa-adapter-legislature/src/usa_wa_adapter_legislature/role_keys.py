"""Deterministic ``source_id`` keys for the WSL-derived Roles (#412).

A party's Member Role, a committee's Member Role, and a committee's officer Roles (#650).
Pure strings, read by the #302 pipeline's ``roles`` model; the Postgres member normalizer
minted identical keys until #412 PR F. They moved out of
``usa_wa_adapter_legislature.normalize.members`` because that module was the Postgres write
path, which PR F deleted. The seat keys live in :mod:`usa_wa_common.seats`.
"""

from __future__ import annotations

import re

from clearinghouse_domain_legislative.span_kinds import (
    KIND_PRESIDENT,
    OFFICER_KINDS,
    PROJECTED_OFFICER_KINDS,
)
from usa_wa_common.orgs import PROVISIONAL_COMMITTEES, STRUCTURAL_ORGS


def party_role_source_id(slug: str) -> str:
    """Deterministic ``source_id`` for a party's ``Member`` Role (one per party Org)."""
    return f"party-role:{slug}"


def committee_member_role_source_id(committee_source_id: str) -> str:
    """Deterministic ``source_id`` for a committee's ``Member`` Role (one per committee)."""
    return f"committee-member-role:{committee_source_id}"


def qualifier_slug(qualifier: str) -> str:
    """An officer title's qualifier (``Operating``, ``Early Learning & K-12``) → its key form.

    Folds case, spacing and punctuation only (``&`` reads as ``and``), never a word: a
    respelling keys the same role, and a different word (``Capital`` against ``Capital
    Budget``) is a different title, so a different role (#650)."""
    if not re.search(r"[A-Za-z0-9]", qualifier):
        raise ValueError(f"qualifier {qualifier!r} has no letters or digits to key on")
    return re.sub(r"[^a-z0-9]+", "-", qualifier.lower().replace("&", " and ")).strip("-")


def _require_committee_id(committee_source_id: str) -> str:
    """The id, if an officer span may sit on it: a WSL ``Id``, or a declared provisional
    committee's (#722). Neither holds a hyphen, so a discriminator splits at its first."""
    if not committee_source_id.isdigit() and committee_source_id not in PROVISIONAL_COMMITTEES:
        raise ValueError(
            f"committee id {committee_source_id!r} is neither numeric nor a declared "
            "provisional committee"
        )
    return committee_source_id


def committee_officer_span_discriminator(committee_source_id: str, slug: str | None) -> str:
    """An officer span's discriminator: the committee's WSL ``Id``, then ``-<qualifier slug>``
    when the title has one (``4024-operating``). The id holds no hyphen, so the parse splits
    at the first; any other id is refused rather than made ambiguous."""
    _require_committee_id(committee_source_id)
    return committee_source_id if slug is None else f"{committee_source_id}-{slug}"


def parse_committee_officer_span_discriminator(discriminator: str) -> tuple[str, str | None]:
    """``4024-operating`` → ``("4024", "operating")``; ``902`` → ``("902", None)``."""
    committee_source_id, _, slug = discriminator.partition("-")
    return _require_committee_id(committee_source_id), slug or None


def committee_officer_role_source_id(kind: str, discriminator: str) -> str:
    """Deterministic ``source_id`` for a committee officer Role (#650): the span kind names the
    title, the discriminator the committee and qualifier — ``committee-chair-role:902``,
    ``committee-vice-chair-role:4024:operating``. A projected officer (#676) keys the same
    way under its own kind: ``committee-chair-elect-role:31649``."""
    if kind not in OFFICER_KINDS + PROJECTED_OFFICER_KINDS:
        raise ValueError(
            f"{kind!r} is not a committee officer kind {OFFICER_KINDS + PROJECTED_OFFICER_KINDS}"
        )
    committee_source_id, slug = parse_committee_officer_span_discriminator(discriminator)
    key = f"{kind}-role:{committee_source_id}"
    return key if slug is None else f"{key}:{slug}"


#: The chamber officer kinds (#479): a title held on a chamber org, not a committee.
CHAMBER_OFFICER_KINDS = (KIND_PRESIDENT,)


def chamber_officer_role_source_id(kind: str, org_source_id: str) -> str:
    """Deterministic ``source_id`` for a chamber officer Role (#479): the span kind names the
    office, the discriminator the chamber org it sits on — ``president-role:usa_wa_senate``,
    the shipped ``<kind>-role:<org source id>`` shape (#231). The kind must be a declared
    chamber officer and the org a structural chamber, or the key names a role nothing else
    does."""
    if kind not in CHAMBER_OFFICER_KINDS:
        raise ValueError(f"{kind!r} is not a chamber officer kind {CHAMBER_OFFICER_KINDS}")
    org = STRUCTURAL_ORGS.get(org_source_id)
    if org is None or org.org_type != "chamber":
        raise ValueError(f"{org_source_id!r} is not a structural chamber org")
    return f"{kind}-role:{org_source_id}"
