"""Committee officer titles from ``CommitteeActionService`` signatures (#650): pure parsing.

Each executive action's reports carry ``Signatures[]`` — ``MemberId, Name, Position,
PositionSort`` — and a ``Position`` other than ``Member`` names a committee officer: chair,
vice chair, ranking (minority) member or assistant ranking member, sometimes qualified after a
comma (``Vice Chair, Operating``; #643 § CAS).

**Never an exact upstream string** (ARCHITECTURE.md). The House prints ``Ranking Minority
Member`` and the later Senate ``Ranking Member``; a title is read by its words, case, spacing
and punctuation ignored. **Never a guess either:** a title with a word outside the four's
vocabulary (``Co-Chair``) raises :class:`UnrecognizedTitle`, for the caller to refuse and name.
``PositionSort`` is never read: an ordering, not a title.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_RANKING_MEMBER,
    KIND_COMMITTEE_VICE_CHAIR,
)

_CHAIR_WORDS = frozenset({"chair", "chairman", "chairwoman", "chairperson"})
_RANKING_WORDS = frozenset({"ranking", "minority", "member"})


class UnrecognizedTitle(ValueError):
    """A signer's ``Position`` that names no officer title this module knows."""


@dataclass(frozen=True)
class Title:
    """A classified ``Position``: the officer span kind (``None`` for a plain member) and the
    qualifier as the source prints it, spacing collapsed (``None`` when it has none)."""

    kind: str | None
    qualifier: str | None


def _kind(words: list[str]) -> str | None:
    vocabulary = set(words)
    if words == ["member"]:
        return None
    if "assistant" in vocabulary and "ranking" in vocabulary:
        if vocabulary <= _RANKING_WORDS | {"assistant"}:
            return KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER
    elif "ranking" in vocabulary:
        if vocabulary <= _RANKING_WORDS:
            return KIND_COMMITTEE_RANKING_MEMBER
    elif "vice" in vocabulary:
        if vocabulary - {"vice"} and vocabulary - {"vice"} <= _CHAIR_WORDS:
            return KIND_COMMITTEE_VICE_CHAIR
    elif len(words) == 1 and vocabulary <= _CHAIR_WORDS:
        return KIND_COMMITTEE_CHAIR
    raise UnrecognizedTitle(" ".join(words))


def classify_position(position: str | None) -> Title:
    """A signature's ``Position`` → :class:`Title`; :class:`UnrecognizedTitle` if it names
    nothing known. The base title is what precedes the first comma; the rest is the qualifier.
    """
    base, _, rest = (position or "").partition(",")
    words = re.findall(r"[a-z]+", base.lower())
    try:
        kind = _kind(words)
    except UnrecognizedTitle:
        raise UnrecognizedTitle(repr(position)) from None
    qualifier = " ".join(rest.split()) or None
    if kind is None and qualifier is not None:
        raise UnrecognizedTitle(repr(position))
    return Title(kind=kind, qualifier=qualifier)


def _children(block: Any, name: str) -> list[dict[str, Any]]:
    """zeep renders one child as a dict and several as a list; an absent block is none."""
    inner = block.get(name) if isinstance(block, dict) else None
    if inner is None:
        return []
    return [inner] if isinstance(inner, dict) else list(inner)


def signatures(action: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Every signature on every report (majority, minority, without recommendation) of one
    ``CommitteeAction``. The minority's officers sign ``DNP`` or ``w/oRec`` reports, so all of
    them are read."""
    for recommendation in _children(
        action.get("CommitteeRecommendations"), "CommitteeRecommendation"
    ):
        yield from _children(recommendation.get("Signatures"), "Signature")
