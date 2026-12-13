"""A caucus Committee-on-Committees proposal → its proposed officers (#676): pure readers.

What each caucus names before the session, read from the bytes #647 archived. The proposed
roles are built from these rows (``usa_wa_pipeline.conformed.projected``); this module only
reads what a document prints.

**Two shapes, each read by its shape, never by an exact upstream string** (ARCHITECTURE.md):

- **a slate** (the House Democrats' site post and its email copy, 2026-12-07): a committee
  line, then one line per officer, ``<honorific> <first> <surname> (<party>-<city>), <title>``
  — opening with the honorific, which prose naming a member in the same shape does not. The
  committee is the line just before an officer line that is not one itself. Whatever
  else the page prints (navigation, prose, a footer) has neither shape and is passed over;
- **a table** (the Senate Democrats' PDF): a committee line with a size note, a column
  header (``Member Position``), then ``<surname>[, <initial>.] <title>`` rows. The committee
  is the line just before a column header. A line inside a block that reads as no row is
  refused and named (``line_unplaced``), never dropped.

A title is read by 650a's reader (:func:`~usa_wa_adapter_legislature.committee_actions.
officers.classify_position`), with one addition: the Senate Democrats print a title's
qualifier after a slash (``Vice Chair/Operating``) where CAS prints a comma. A plain
``Member`` is no officer and is not returned; a title outside the officer vocabulary is
returned refused (``title_unrecognized``) so the build can name it.

A per-member announcement (``Rep. X … has been elected to chair …``) prints prose, not either
shape, and reads as no rows: it is no revision of the proposal.
"""

from __future__ import annotations

import email
import email.policy
import html
import io
import re
from dataclasses import dataclass

import pdfplumber

from clearinghouse_domain_legislative.membership_types import MEMBERSHIP_PRINCIPAL
from usa_wa_adapter_legislature.committee_actions.officers import (
    Title,
    UnrecognizedTitle,
    classify_position,
)
from usa_wa_adapter_legislature.role_keys import qualifier_slug
from usa_wa_common.names import fold_token

REFUSAL_TITLE_UNRECOGNIZED = "title_unrecognized"
REFUSAL_LINE_UNPLACED = "line_unplaced"

#: Curated: the honorifics a slate prints before a name, folded. ``-elect`` marks a member-elect.
#: An honorific nobody has seen is read as part of the name, and the name join refuses it.
HONORIFICS = frozenset(
    {
        "rep",
        "repelect",
        "representative",
        "representativeelect",
        "sen",
        "senelect",
        "senator",
        "senatorelect",
        "speaker",
    }
)

#: Curated: the words a table's column header is made of (``Member Position``).
_COLUMN_WORDS = frozenset({"member", "members", "position", "title", "name", "senator"})

_SLATE_ROW = re.compile(
    r"^(?P<who>.+?)\s*\(\s*(?P<party>[A-Z])\s*-\s*(?P<city>[^)]+?)\s*\)\s*,\s*(?P<title>.+?)\s*$"
)
_BLOCK_TAG = re.compile(
    r"<\s*(?:br|/?\s*(?:p|div|li|h[1-6]|tr|ul|ol|table|section|article|header|footer|nav|"
    r"blockquote))\b[^>]*>",
    re.IGNORECASE,
)
_SCRIPT = re.compile(r"<\s*(script|style)\b.*?<\s*/\s*\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_EMAIL_HEADER = re.compile(rb"^[A-Za-z][A-Za-z0-9-]*:")
_TRAILING_COMMITTEE = re.compile(r"\s+committee$", re.IGNORECASE)


@dataclass(frozen=True)
class ProposedOfficer:
    """One officer a proposal names, as printed: the committee, the name and the title.

    ``officer_kind`` / ``qualifier`` / ``qualifier_slug`` / ``membership_type`` are the
    title's reading (650a's), ``None`` where ``refusal`` names why it has none. A slate
    prints a first name (``first_name``), an honorific, a party and a city; a table prints a
    surname and, where two members share it, an initial (``initials``). A city is recorded,
    never matched on."""

    committee_name: str
    printed_name: str
    position: str | None
    officer_kind: str | None
    qualifier: str | None = None
    qualifier_slug: str | None = None
    membership_type: str | None = MEMBERSHIP_PRINCIPAL
    refusal: str | None = None
    honorific: str | None = None
    member_elect: bool = False
    first_name: str | None = None
    surname: str | None = None
    initials: str | None = None
    party: str | None = None
    city: str | None = None


def committee_name(line: str) -> str:
    """A committee line → the committee's name: a trailing note in parentheses (the
    table's ``(Current size: …) – remains 5/4``) and a trailing word ``Committee`` dropped."""
    name = " ".join(line.split("(", 1)[0].split()).rstrip(" –-")
    return _TRAILING_COMMITTEE.sub("", name)


def _title(position: str) -> Title:
    """650a's reader, with a slash read as the comma before a qualifier."""
    if "," not in position and "/" in position:
        base, _, qualifier = position.partition("/")
        position = f"{base}, {qualifier}"
    return classify_position(position)


def _reading(position: str) -> dict:
    """The title fields of a row: its reading, or its refusal."""
    try:
        title = _title(position)
    except UnrecognizedTitle:
        return {
            "position": position,
            "officer_kind": None,
            "membership_type": None,
            "refusal": REFUSAL_TITLE_UNRECOGNIZED,
        }
    return {
        "position": position,
        "officer_kind": title.kind,
        "qualifier": title.qualifier,
        "qualifier_slug": qualifier_slug(title.qualifier) if title.qualifier else None,
        "membership_type": title.membership_type,
    }


def _no_officer(position: str) -> bool:
    """A plain member, or a title deliberately no officer (650a's cabinet)."""
    try:
        title = _title(position)
    except UnrecognizedTitle:
        return False
    return title.kind is None


def _split_slate_name(who: str) -> dict:
    tokens = who.split()
    honorific: list[str] = []
    while len(tokens) > 2 and fold_token(tokens[0]) in HONORIFICS:
        honorific.append(tokens.pop(0))
    printed = " ".join(tokens)
    return {
        "printed_name": printed,
        "honorific": " ".join(honorific) or None,
        "member_elect": bool(honorific) and fold_token(honorific[-1]).endswith("elect"),
        "first_name": tokens[0] if len(tokens) > 1 else None,
        "surname": " ".join(tokens[1:]) if len(tokens) > 1 else printed,
    }


def slate_officers(lines: list[str]) -> list[ProposedOfficer]:
    """A slate's lines → its officers, each under the committee line just before its block."""
    out: list[ProposedOfficer] = []
    committee: str | None = None
    previous: str | None = None
    for line in lines:
        match = _SLATE_ROW.match(line)
        if match is None or fold_token(line.split()[0]) not in HONORIFICS:
            previous = line
            continue
        if previous is not None:
            committee, previous = committee_name(previous), None
        if committee is None or _no_officer(match["title"]):
            continue
        out.append(
            ProposedOfficer(
                committee_name=committee,
                party=match["party"],
                city=" ".join(match["city"].split()),
                **_split_slate_name(match["who"]),
                **_reading(" ".join(match["title"].split())),
            )
        )
    return out


def _column_header(line: str) -> bool:
    words = [fold_token(t) for t in line.split()]
    return bool(words) and all(w in _COLUMN_WORDS for w in words)


def _table_row(line: str) -> tuple[str, str] | None:
    """``(printed name, title)`` for the longest title the line ends in, else ``None``."""
    tokens = line.split()
    for cut in range(1, len(tokens)):
        position = " ".join(tokens[cut:])
        try:
            title = _title(position)
        except UnrecognizedTitle:
            continue
        if title.kind is not None or [fold_token(t) for t in tokens[cut:]] == ["member"]:
            return " ".join(tokens[:cut]), position
    return None


def _split_table_name(printed: str) -> dict:
    surname, _, initial = printed.partition(",")
    return {
        "printed_name": printed,
        "surname": surname.strip(),
        "initials": "".join(re.findall(r"[A-Za-z]", initial)) or None,
    }


def table_officers(lines: list[str]) -> list[ProposedOfficer]:
    """A table's lines → its officers, each under the committee line before its column
    header. A line inside a block that reads as no row is refused (``line_unplaced``)."""
    out: list[ProposedOfficer] = []
    committee: str | None = None
    for index, line in enumerate(lines):
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if _column_header(line):
            continue
        if _column_header(following):
            committee = committee_name(line)
            continue
        if committee is None:
            continue
        row = _table_row(line)
        if row is None:
            out.append(
                ProposedOfficer(
                    committee_name=committee,
                    printed_name=" ".join(line.split()),
                    position=None,
                    officer_kind=None,
                    membership_type=None,
                    refusal=REFUSAL_LINE_UNPLACED,
                )
            )
            continue
        printed, position = row
        if _no_officer(position):
            continue
        out.append(
            ProposedOfficer(
                committee_name=committee, **_split_table_name(printed), **_reading(position)
            )
        )
    return out


def html_lines(text: str) -> list[str]:
    """A page's text, one line per block (a paragraph, a ``<br>``), whitespace collapsed."""
    text = _BLOCK_TAG.sub("\n", _SCRIPT.sub(" ", text))
    text = html.unescape(_TAG.sub("", text))
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def pdf_lines(data: bytes) -> list[str]:
    """A PDF's text lines, page by page."""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [
            " ".join(line.split())
            for page in pdf.pages
            for line in (page.extract_text() or "").splitlines()
            if line.strip()
        ]


def _email_html(data: bytes) -> str | None:
    """An archived email's HTML body, or ``None`` if the bytes are no email."""
    if not _EMAIL_HEADER.match(data):
        return None
    message = email.message_from_bytes(data, policy=email.policy.default)
    body = message.get_body(("html",))
    return None if body is None else str(body.get_content())


def read_proposal(data: bytes) -> list[ProposedOfficer]:
    """An archived proposal's bytes → its officers: a PDF as a table, an email or a page
    as a slate."""
    if data.startswith(b"%PDF"):
        return table_officers(pdf_lines(data))
    body = _email_html(data)
    if body is None:
        body = data.decode("utf-8", errors="replace")
    return slate_officers(html_lines(body))
