"""Committee officer titles from ``CommitteeActionService`` signatures (#650): pure parsing.

Each executive action's reports carry ``Signatures[]`` — ``MemberId, Name, Position,
PositionSort`` — and a ``Position`` other than ``Member`` names a committee officer: chair,
vice chair, ranking (minority) member or assistant ranking member, sometimes qualified after a
comma (``Vice Chair, Operating``; #643 § CAS).

**Never an exact upstream string** (ARCHITECTURE.md). The House prints ``Ranking Minority
Member`` and the later Senate ``Ranking Member``; a title is read by its words, case, spacing
and punctuation ignored. **Never a guess either:** a title with a word outside the four's
vocabulary raises :class:`UnrecognizedTitle`, for the caller to refuse and name. The day-one
Journals (#675) are read by the same reader; they abbreviate ``Asst.``, which it expands.

**The titles the first full build refused** (23 of 1,835 officer-bienniums; owner,
2026-12-03): a numbered vice chair and a co-chair are qualified titles (``1st``, ``Co``), each
its own role; ``Acting Chair`` is the chair held ``acting``; ``Capital Budget Chair`` reads its
curated prefix as the qualifier; a budget ``Cabinet`` is excluded, no officer.
``PositionSort`` is never read: an ordering, not a title.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from clearinghouse_domain_legislative.membership_types import (
    MEMBERSHIP_ACTING,
    MEMBERSHIP_PRINCIPAL,
)
from clearinghouse_domain_legislative.span_kinds import (
    KIND_COMMITTEE_ASSISTANT_RANKING_MEMBER,
    KIND_COMMITTEE_CHAIR,
    KIND_COMMITTEE_RANKING_MEMBER,
    KIND_COMMITTEE_VICE_CHAIR,
)

_CHAIR_WORDS = frozenset({"chair", "chairman", "chairwoman", "chairperson"})
_RANKING_WORDS = frozenset({"ranking", "minority", "member"})
#: A numbered vice chair (``1st Vice Chair``, 2019-22): the number is the title's qualifier.
_ORDINAL = re.compile(r"^(?:\d+(?:st|nd|rd|th)|first|second|third)$")
#: Curated, not general: the words a source has printed BEFORE ``Chair`` as the title's
#: qualifier (``Capital Budget Chair``, Senate Ways & Means 2013-14). Any other prefix —
#: ``Former Chair``, ``Operating Chair`` — is refused until someone decides how to read it.
PREFIX_QUALIFIERS = frozenset({("capital", "budget")})
#: Words that name a caucus body rather than a committee title (``Budget Leadership
#: Cabinet``, ``Capital Budget Cabinet``): excluded by decision, never an officer.
_NON_OFFICER_WORDS = frozenset({"cabinet"})
#: Abbreviations a source prints for a title word (``Asst. Ranking Member``, the day-one
#: Journals, #675). Curated: an abbreviation nobody has seen is a word nobody recognizes.
_ABBREVIATIONS = {"asst": "assistant"}


class UnrecognizedTitle(ValueError):
    """A signer's ``Position`` that names no officer title this module knows."""


@dataclass(frozen=True)
class Title:
    """A classified ``Position``.

    ``kind`` is the officer span kind (``None`` when no officer); ``qualifier`` the title's
    qualifier as the source prints it, spacing collapsed — after the first comma
    (``Vice Chair, Operating``) or before the title (``1st``, ``Co``, ``Capital Budget``);
    ``membership_type`` how the title is held (``acting`` for an ``Acting Chair``); and
    ``excluded`` marks a title that is deliberately no officer (a budget cabinet), as
    against a plain member."""

    kind: str | None
    qualifier: str | None
    membership_type: str = MEMBERSHIP_PRINCIPAL
    excluded: bool = False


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


def _prefixed(tokens: list[str]) -> tuple[str, str] | None:
    """``(kind, qualifier)`` for a title qualified BEFORE it, else ``None``."""
    words = [t.lower() for t in tokens]
    if len(words) == 3 and _ORDINAL.match(words[0]) and words[1] == "vice":
        if words[2] in _CHAIR_WORDS:
            return KIND_COMMITTEE_VICE_CHAIR, tokens[0]
    if len(words) == 2 and words[0] == "co" and words[1] in _CHAIR_WORDS:
        return KIND_COMMITTEE_CHAIR, tokens[0]
    if len(words) == 3 and words[:2] == ["vice", "co"] and words[2] in _CHAIR_WORDS:
        return KIND_COMMITTEE_VICE_CHAIR, tokens[1]
    if tuple(words[:-1]) in PREFIX_QUALIFIERS and words[-1] in _CHAIR_WORDS:
        return KIND_COMMITTEE_CHAIR, " ".join(tokens[:-1])
    return None


def classify_position(position: str | None) -> Title:
    """A signature's ``Position`` → :class:`Title`; :class:`UnrecognizedTitle` if it names
    nothing known. The base title is what precedes the first comma; the rest is the qualifier.
    A leading ``Acting`` holds the title acting. A qualifier before the title (a number, ``Co``,
    a curated prefix) and one after it at once is refused: never seen, never guessed."""
    base, _, rest = (position or "").partition(",")
    tokens = re.findall(r"[A-Za-z0-9]+", base)
    membership = MEMBERSHIP_PRINCIPAL
    if tokens and tokens[0].lower() == "acting":
        tokens, membership = tokens[1:], MEMBERSHIP_ACTING
    words = [_ABBREVIATIONS.get(t.lower(), t.lower()) for t in tokens]
    suffix = " ".join(rest.split()) or None
    if set(words) & _NON_OFFICER_WORDS and not set(words) & (_CHAIR_WORDS | {"ranking"}):
        if membership == MEMBERSHIP_PRINCIPAL:
            return Title(kind=None, qualifier=None, excluded=True)
    prefixed = _prefixed(tokens)
    if prefixed is not None:
        if suffix is not None:
            raise UnrecognizedTitle(repr(position))
        return Title(kind=prefixed[0], qualifier=prefixed[1], membership_type=membership)
    try:
        kind = _kind(words)
    except UnrecognizedTitle:
        raise UnrecognizedTitle(repr(position)) from None
    if kind is None and (suffix is not None or membership != MEMBERSHIP_PRINCIPAL):
        raise UnrecognizedTitle(repr(position))
    return Title(kind=kind, qualifier=suffix, membership_type=membership)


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
