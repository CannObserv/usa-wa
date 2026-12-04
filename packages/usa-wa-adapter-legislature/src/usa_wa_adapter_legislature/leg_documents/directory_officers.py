"""A telephone directory edition's committee lists (#678, epic #640): pure parsing.

Each edition of the Legislature's *Telephone Directory and Committee Assignments* prints, per
chamber, the membership of its standing committees, one block a committee::

    Agriculture and Water Resources (7) - Barr, Chair;
    Anderson, Vice Chair; Bailey, Conner, Gaspard, *Hansen,
    Newhouse.
    *-Ranking Democratic Member

**Read by shape, never by an exact upstream string** (ARCHITECTURE.md):

- a **block** opens at ``<name> (<size>)``, a dash after it or not, and its **printed size is
  its checksum**: a block whose names don't number it is refused whole
  (:data:`PROBLEM_SIZE_MISMATCH`). Names are separated by ``;`` and, through about 2002, by
  ``,`` between plain members too. Within a ``;``-separated part, a title closes the name
  before it and whatever follows the title is its qualifier. A head wrapped before its size
  (``Financial Institutions, Economic Development & Trade`` / ``(7) – Mullet, Chair;``) takes
  the one plain line above it as the start of its name;
- an **entry** is a surname, with the initial the edition prints to tell two members apart,
  before the surname (``L. Smith``, through about 2002) or after it (``Wilson, C.``), a
  suffix (``Zellinsky, Sr.``), and a title: inline after the name, or the **legend's** for a
  starred entry (``*Hansen``; OCR reads a star as ``•``). A parenthesised word after a starred
  name qualifies its title (``*Niemi (Appropriations)``); a party tag (``(D)``) is dropped. A
  name the OCR garbled is refused alone (:data:`PROBLEM_ENTRY_UNREADABLE`): its block still
  numbers its size, so the block's other names stand;
- a **list** is the run of blocks under a chamber's heading (a line naming the chamber and
  its committees), in the **year** the line above it prints (``1992 Membership of``): never
  the file's name. A line in no block between two blocks of a list is kept
  (:attr:`DirectoryList.unplaced`), so a block whose head the OCR broke (``Housing (B)``) is
  named rather than lost. Lines after a list's last block are none of it;
- **running heads** are dropped by recurrence, as the Journals' are; a page number, a legend
  line or a heading never joins a block's text.

**The legend is curated per edition and chamber** (#650, :data:`LEGENDS`), never read: the
OCR garbles it (1999: ``*-Ranking tV1illtlril!l Mt'nlhcr``), and its stars mean different
things in each chamber and year. A legend entry is a title, written as :func:`~usa_wa_adapter_
legislature.committee_actions.officers.classify_position` reads it, or :data:`LEGEND_NOTE` for
stars that mark no title (``*** - Lt. Gov. Pritchard is a voting member``). Stars no legend
explains keep their stars as their title, for the caller to refuse: a title is never guessed.

**Only the list pages are read** (#678's cost budget). The whole document is scanned for the
block-head shape with pdfium, which reads text only (all 32 editions in about 7 s), and only
the pages that carry one, and the page after each, are laid out into word lines.

Titles are left as printed, for ``classify_position``; nothing here names a member or a
committee by id. The editions print names only, and the join is the pipeline's.
"""

from __future__ import annotations

import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

import pdfplumber
import pypdfium2

from usa_wa_adapter_legislature.committee_actions.officers import (
    UnrecognizedTitle,
    classify_position,
)
from usa_wa_adapter_legislature.leg_documents.journal_officers import (
    CHAMBER_HOUSE,
    CHAMBER_SENATE,
    PROBLEM_ENTRY_UNREADABLE,
    PROBLEM_SIZE_MISMATCH,
    UNREADABLE_PDF,
    column_lines,
    printed_lines,
    without_running_heads,
)
from usa_wa_adapter_legislature.roster_pdf.normalize import PageWords, Word

__all__ = [
    "LEGENDS",
    "LEGEND_NOTE",
    "OCR_STARS",
    "Legend",
    "StarReadings",
    "PROBLEM_ENTRY_UNREADABLE",
    "PROBLEM_READING_AMBIGUOUS",
    "PROBLEM_SIZE_MISMATCH",
    "DirectoryEdition",
    "DirectoryList",
    "ListedCommittee",
    "ListedEntry",
    "page_columns",
    "read_directory",
    "read_directory_columns",
]

#: A legend entry that marks no title: the stars note something else about the member.
LEGEND_NOTE: Final = "<note>"
#: A block whose printed size both readings of its commas fit, with different names: which
#: one the edition meant is never guessed.
PROBLEM_READING_AMBIGUOUS: Final = "reading_ambiguous"

_RMM = "Ranking Minority Member"
_ARMM = "Assistant Ranking Minority Member"
_ASST_RMM = "Asst. Ranking Minority Member"
_RM = "Ranking Member"
_ASST_RM = "Asst. Ranking Member"

#: A legend: stars → the title they stand for, as ``classify_position`` reads it, or
#: :data:`LEGEND_NOTE`.
Legend = Mapping[int, str]
#: An edition chamber's OCR readings of its stars: the glyphs as read → the stars printed.
StarReadings = Mapping[str, int]

#: 1993 → 2002 Senate: one star ranks, two mark the Lt. Governor (``•• -Lt. Governor Owen is
#: a voting member``), who chairs Rules.
_SENATE_NOTED = {1: _RMM, 2: LEGEND_NOTE}
_HOUSE = {1: _RMM, 2: _ARMM}
_HOUSE_ASST = {1: _RMM, 2: _ASST_RMM}
_SENATE_CAPITAL = {1: _RMM, 2: _ASST_RMM, 3: f"{_RMM}, Capital"}
_SENATE_2019 = {
    1: _RM,
    2: _ASST_RM,
    3: f"{_ASST_RM}, Operating",
    4: f"{_ASST_RM}, Capital",
    5: f"{_ASST_RM}, Environment",
    6: f"{_ASST_RM}, Energy & Technology",
}
#: 2013-14: the list page's own legend stops at ``*** Ranking Minority Member, Capital``, but
#: its blocks use five star counts; the member pages' legend names all five, and it is the one
#: the starred members match (Honeyford ``****``, the Capital Budget Chair CAS signs).
_SENATE_2013 = {
    1: _RMM,
    2: _ASST_RMM,
    3: "Vice Co-Chair",
    4: "Capital Budget Chair",
    5: "Budget Leadership Cabinet",
}
_SENATE_2015 = {
    1: "Minority Ranking Member",
    2: "Minority Asst. Ranking Member",
    3: "Vice Chair, Education Finance",
    4: "Minority Asst. Ranking Member, Operating",
    5: "Minority Asst. Ranking Member, Capital Budget",
}

#: Curated, per edition (the archive's label for it, ``legdir:<edition>:<digest>``) and
#: chamber. Each was read off the edition by eye (#678), never parsed: where the legend prints
#: a party (``Ranking Democratic Member``), the title is written as the ranking minority
#: member it is. Keyed by edition, not by printed year: the 2022 edition heads its House list
#: ``2021 - 2022``. The 1999 → 2001 House, tied, prints co-chairs inline and stars no one.
LEGENDS: dict[str, dict[str, dict[int, str]]] = {
    "1992-telephone-directory": {
        CHAMBER_SENATE: {1: _RMM, 2: _ARMM, 3: LEGEND_NOTE},
        CHAMBER_HOUSE: _HOUSE,
    },
    "1993-telephone-directory": {
        CHAMBER_SENATE: {1: _RMM, 2: _ARMM, 3: LEGEND_NOTE},
        CHAMBER_HOUSE: _HOUSE,
    },
    "1995-telephone-directory": {CHAMBER_SENATE: _SENATE_NOTED, CHAMBER_HOUSE: _HOUSE_ASST},
    "1996-telephone-directory": {CHAMBER_SENATE: _SENATE_NOTED, CHAMBER_HOUSE: _HOUSE_ASST},
    "1997-telephone-directory": {CHAMBER_SENATE: _SENATE_NOTED, CHAMBER_HOUSE: _HOUSE_ASST},
    "1998-telephone-directory": {CHAMBER_SENATE: _SENATE_NOTED, CHAMBER_HOUSE: _HOUSE_ASST},
    "1999-telephone-directory": {CHAMBER_SENATE: _SENATE_NOTED},
    "2000-telephone-directory": {CHAMBER_SENATE: _SENATE_NOTED},
    "2001-telephone-directory": {CHAMBER_SENATE: _SENATE_NOTED},
    "2002-telephone-directory": {CHAMBER_SENATE: _SENATE_NOTED, CHAMBER_HOUSE: {1: _RMM}},
    "2003-telephone-directory": {CHAMBER_SENATE: _SENATE_CAPITAL, CHAMBER_HOUSE: _HOUSE},
    "2004-telephone-directory": {
        CHAMBER_SENATE: {**_SENATE_CAPITAL, 4: f"{_RMM}, Operating"},
        CHAMBER_HOUSE: _HOUSE,
    },
    "2005-telephone-directory-rev": {CHAMBER_SENATE: {1: _RMM}, CHAMBER_HOUSE: _HOUSE_ASST},
    "2006-telephone-directory": {CHAMBER_SENATE: {1: _RMM}, CHAMBER_HOUSE: _HOUSE_ASST},
    "2007-telephone-directory": {CHAMBER_SENATE: {1: _RMM}, CHAMBER_HOUSE: _HOUSE},
    "2008-telephone-directory": {CHAMBER_SENATE: {1: _RMM}, CHAMBER_HOUSE: _HOUSE},
    "2009-telephone-directory": {CHAMBER_SENATE: {1: _RMM}, CHAMBER_HOUSE: _HOUSE},
    "2010-telephone-directory": {CHAMBER_SENATE: {1: _RMM}, CHAMBER_HOUSE: _HOUSE},
    "2011-telephone-directory": {CHAMBER_SENATE: _SENATE_CAPITAL, CHAMBER_HOUSE: _HOUSE},
    "2012-telephone-directory": {CHAMBER_SENATE: _SENATE_CAPITAL, CHAMBER_HOUSE: _HOUSE},
    "2013-telephone-directory": {CHAMBER_SENATE: _SENATE_2013, CHAMBER_HOUSE: _HOUSE},
    "2014-telephone-directory": {CHAMBER_SENATE: _SENATE_2013, CHAMBER_HOUSE: _HOUSE},
    "2015-telephone-directory": {CHAMBER_SENATE: _SENATE_2015, CHAMBER_HOUSE: _HOUSE},
    "2016-telephone-directory-online": {CHAMBER_SENATE: _SENATE_2015, CHAMBER_HOUSE: _HOUSE},
    "2017-telephone-directory": {
        CHAMBER_SENATE: {
            1: _RMM,
            2: _ASST_RMM,
            3: f"{_ASST_RMM}, Operating",
            4: f"{_ASST_RMM}, Capital Budget",
        },
        CHAMBER_HOUSE: _HOUSE,
    },
    "2018-telephone-directory": {
        CHAMBER_SENATE: {1: _RMM, 2: _ASST_RMM},
        CHAMBER_HOUSE: _HOUSE,
    },
    "2019-telephone-directory": {CHAMBER_SENATE: _SENATE_2019, CHAMBER_HOUSE: _HOUSE},
    "2020-telephone-directory": {CHAMBER_SENATE: _SENATE_2019, CHAMBER_HOUSE: _HOUSE},
    "2021-telephone-directory": {CHAMBER_SENATE: _SENATE_2019, CHAMBER_HOUSE: _HOUSE},
    "2022-telephone-directory": {CHAMBER_SENATE: _SENATE_2019, CHAMBER_HOUSE: _HOUSE},
    "2023-telephone-directory-committee-assignments": {
        CHAMBER_SENATE: {
            1: _RM,
            2: _ASST_RM,
            3: f"{_ASST_RM}, Operating",
            4: f"{_ASST_RM}, Capital",
        },
        CHAMBER_HOUSE: _HOUSE_ASST,
    },
    "2025-26-committee-assignment-telephone-directory": {
        CHAMBER_SENATE: {
            1: _RM,
            2: f"{_RM}, Operating",
            3: f"{_RM}, Capital",
            4: _ASST_RM,
            5: f"{_ASST_RM}, Operating",
            6: f"{_ASST_RM}, Capital",
        },
        CHAMBER_HOUSE: _HOUSE_ASST,
    },
}

#: Curated, per edition and chamber: the OCR's reading of a star glyph → the stars printed
#: (#678). Each was measured on the edition's own blocks: a ranking member's stars follow the
#: vice chair, an assistant's follow his, and the legend counts them (the 1993 House prints
#: ``.. -Assistant Ranking Minority Member``). Exact glyphs only, read only where a name
#: starts: a glyph no edition names is a mark on a name, never stars (the 1998 House's
#: ``"Koster``, a plain member after his block's two starred ranking members), and the name
#: is unreadable and says so.
OCR_STARS: dict[str, dict[str, dict[str, int]]] = {
    "1993-telephone-directory": {
        CHAMBER_HOUSE: {"'": 1, '"': 1, '""': 2, "..": 2, "...": 2},
    },
    "1997-telephone-directory": {CHAMBER_HOUSE: {'"': 1, "'*": 2, "~·*": 2}},
    "1998-telephone-directory": {CHAMBER_SENATE: {'"': 1}, CHAMBER_HOUSE: {"..": 2}},
    "2002-telephone-directory": {CHAMBER_HOUSE: {'"': 1, "'": 1}},
    "2004-telephone-directory": {CHAMBER_SENATE: {"'": 1, "'\"": 3}},
}

#: ``<name> (<size>)``, the first names after it or not, a dash between or not (2018's House
#: prints ``Agriculture & Natural Resources (15) Blake, Chair (D);``). OCR reads ``(`` as ``{``.
_HEAD = re.compile(
    r"^(?P<name>.*?)\s*[({]\s?(?P<size>\d{1,2})\s?\)\s*(?:(?:-+|[–—])\s*)?(?P<rest>.*)$"
)
#: The same shape, anywhere on a page of pdfium text: what marks a list page.
_HEAD_ON_PAGE = re.compile(r"[({]\s?\d{1,2}\s?\)")
_YEAR_LINE = re.compile(r"^(?P<year>(?:19|20)\d\d)\b")
_CHAMBER = re.compile(r"\b(house|senate)\b", re.IGNORECASE)
_COMMITTEE_WORD = re.compile(r"\bcomm", re.IGNORECASE)
_STARS = re.compile(r"^[*•]+")
_LEGEND_WORDS = frozenset({"ranking", "minority", "member", "voting", "governor", "chair"})
_PAGE_NUMBER = re.compile(r"^\W*(?:page\W*)?\d{0,3}\W*$", re.IGNORECASE)
_PARENTHESISED = re.compile(r"^(?P<base>.*?)\s*\((?P<inside>[^()]*)\)\s*$")
_PARTY_TAG = re.compile(r"^[A-Z]{1,3}$")
_SURNAME = re.compile(r"^[^\W\d_](?:[^\W\d_]|[ .'’-])*$")
_INITIALS = re.compile(r"^(?:[A-Z]\.?){1,2}$")
_LEADING_INITIAL = re.compile(r"^(?P<initial>[A-Za-z])\.\s*(?P<rest>\S.*)$")
#: An initial whose period the OCR lost (``R Fisher``, 1993 House): one capital, a space,
#: and a capitalised word.
_BARE_INITIAL = re.compile(r"^(?P<initial>[A-Z])\s+(?P<rest>[A-Z]\S*)$")
#: An initial printed after the surname with no comma (``Sheldon T.``, 2001 Senate).
_TRAILING_INITIAL = re.compile(r"^(?P<rest>\S.*?)\s+(?P<initial>[A-Z])\.?$")
_SUFFIXES = frozenset({"sr", "jr", "ii", "iii"})
#: A title fused to its qualifier with no comma (``Vice ChairHigher Education``, 2005;
#: ``Ranking Minority Member Capital``, 2012), or followed by one in parentheses
#: (``Vice Chair (Eastern Washington)``, 1993).
_TITLE_PREFIX = re.compile(
    r"^(?P<title>(?:acting\s+)?(?:vice\s+)?(?:co-?\s?)?chair(?:man|woman|person)?"
    r"|(?:(?:assistant|asst\.?)\s+)?ranking\s+(?:minority\s+)?member)(?P<rest>.*)$",
    re.IGNORECASE,
)
#: Curated: an OCR reading of a title word, measured on an edition, → the word. Exact words
#: only, never a likeness: a reading nobody has seen is a name, and its block misses its size.
OCR_TITLE_WORDS = {
    "chainnan": "Chairman",  # 1995, 1996 House
    "chait": "Chair",  # 1997 House
}
#: A word drawn twice glyph by glyph: four letters or more, each doubled.
_DOUBLED = re.compile(r"^(?:([A-Za-z])\1){4,}")
#: A word that opens a surname and never ends one (``Van De Wege``, wrapped ``Van`` / ``De
#: Wege`` in 2007): a block whose last name ends in one is unfinished, whatever its count.
_PARTICLES = frozenset({"van", "von", "de", "der", "den", "del", "della", "la", "le", "da"})
#: A sub-entry printed between blocks (``Subcommittee on International Relations – Shin,
#: Chair``, 2009 Senate): a dash between spaces, as a head prints before its names.
_SPACED_DASH = re.compile(r"\s[-–—]+\s")
#: A line ending in a page number (``P11gc 18``, ``Pngc '19``: ``Page`` as OCR reads it).
_ENDS_IN_NUMBER = re.compile(r"(?:^|\s)\W*\d+\W*$")
#: How many lines above a chamber heading its year may be printed.
_YEAR_REACH = 3


@dataclass(frozen=True)
class ListedEntry:
    """One name in a committee's block.

    ``printed`` is the name as the edition prints it (``Wilson, C.``, ``L. Smith``);
    ``surname`` and ``initials`` its parts (``None`` where the name is unreadable);
    ``position`` the title — inline, the legend's for a starred entry, the bare stars where
    no legend explains them — and ``None`` for a plain member. ``problem`` is set on an entry
    whose name or title can't be read."""

    printed: str
    surname: str | None
    initials: str | None
    position: str | None
    problem: str | None = None


@dataclass(frozen=True)
class ListedCommittee:
    """One committee's block: its printed name and size, its entries in printed order, and
    why it was refused (``problem``; such a block has no entries)."""

    name: str
    size: int
    entries: tuple[ListedEntry, ...]
    problem: str | None = None


@dataclass(frozen=True)
class DirectoryList:
    """One chamber's list in an edition: the chamber and year its heading prints (``None``
    where it prints neither readably), its blocks, and the lines between blocks that belong
    to none (``unplaced``)."""

    chamber: str | None
    year: int | None
    committees: tuple[ListedCommittee, ...]
    unplaced: tuple[str, ...] = ()


@dataclass(frozen=True)
class DirectoryEdition:
    """What one edition prints: its lists, in printed order."""

    lists: tuple[DirectoryList, ...]


# --- one name ---------------------------------------------------------------------------


@dataclass
class _Raw:
    """One name as read from a block, before the legend: its printed tokens, title tokens
    and the stars and parenthesised word beside it."""

    tokens: list[str]
    stars: int = 0
    paren: str | None = None
    title: list[str] = field(default_factory=list)


def _is_initials(token: str) -> bool:
    return bool(_INITIALS.match(token.replace(" ", "")))


def _is_suffix(token: str) -> bool:
    return token.replace(".", "").strip().lower() in _SUFFIXES


def _ocr_read(token: str) -> str:
    """``token`` with each OCR reading of a title word (:data:`OCR_TITLE_WORDS`) replaced."""
    return re.sub(
        r"[A-Za-z]+", lambda word: OCR_TITLE_WORDS.get(word.group().lower(), word.group()), token
    )


def _title_of(token: str) -> tuple[str, str | None] | None:
    """``(title, qualifier)`` if ``token`` is a title, else ``None``: a title
    ``classify_position`` reads (an excluded one too), or one followed by a qualifier with
    no comma between, bare or in parentheses."""
    text = _ocr_read(_without_party_tag(token))
    try:
        title = classify_position(text)
    except UnrecognizedTitle:
        title = None
    if title is not None and (title.kind is not None or title.excluded):
        return text, None
    fused = _TITLE_PREFIX.match(text)
    rest = fused["rest"].strip() if fused is not None else ""
    if fused is None or not rest or rest[:1].islower():
        return None
    inside = _PARENTHESISED.match(rest)
    if inside is not None and not inside["base"]:
        rest = inside["inside"]
    return fused["title"], " ".join(rest.split())


def _without_party_tag(text: str) -> str:
    found = _PARENTHESISED.match(text)
    if found is not None and _PARTY_TAG.match(found["inside"].strip()):
        return found["base"]
    return text.strip()


def _raw_names(text: str, *, qualified: bool = True) -> list[_Raw]:
    """A block's text → its names in printed order. A ``;`` closes a name; within a part, a
    title closes the name before it; any other comma separates names, but an initial or a
    suffix belongs to the name before it. ``qualified``: whatever follows a title in its part
    qualifies it (``Vice Chair, Operating``), as against starting the next name (``Chair,
    Loveland, Vice Chair``, a comma for a semicolon)."""
    names: list[_Raw] = []
    for part in text.split(";"):
        tokens = [t.strip() for t in part.split(",") if t.strip()]
        current: _Raw | None = None
        for token in tokens:
            if current is not None and current.title and (qualified or _title_of(token)):
                current.title.append(token)  # a second title qualifies the first either way
            elif current is not None and (_is_initials(token) or _is_suffix(token)):
                current.tokens.append(token)
            elif current is not None and (found := _title_of(token)) is not None:
                current.title = [found[0]] + ([found[1]] if found[1] else [])
            else:
                current = _Raw(tokens=[token])
                names.append(current)
    return names


def _star_split(raw: _Raw) -> _Raw:
    """Lift a name's leading stars and trailing parenthesised word off its first token."""
    first = raw.tokens[0]
    stars = _STARS.match(first)
    if stars is not None:
        raw.stars, first = len(stars.group()), first[stars.end() :].strip()
    found = _PARENTHESISED.match(first)
    if found is not None:
        first = found["base"]
        if not _PARTY_TAG.match(found["inside"].strip()):
            raw.paren = " ".join(found["inside"].split())
    raw.tokens[0] = first
    return raw


def _entry(raw: _Raw, legend: Mapping[int, str]) -> ListedEntry:
    raw = _star_split(raw)
    name, rest = raw.tokens[0].replace("\u2013", "-"), raw.tokens[1:]  # 2009 ``Kohl–Welles``
    printed = ", ".join([name, *rest])
    initials: str | None = None
    words = name.split()
    if len(words) > 1 and _is_suffix(words[-1]):
        name = " ".join(words[:-1])  # ``Zellinsky Sr.``: the suffix, its comma lost
    leading = _LEADING_INITIAL.match(name) or _BARE_INITIAL.match(name)
    trailing = _TRAILING_INITIAL.match(name)
    if leading is not None:
        initials, name = leading["initial"].upper(), leading["rest"]
    elif trailing is not None:
        initials, name = trailing["initial"], trailing["rest"]
    if rest and not _is_suffix(rest[0]) and _is_initials(rest[0]):  # ``II``, ``JR``: a suffix
        initials = re.sub(r"[^A-Za-z]", "", rest[0]).upper()
    inline = ", ".join(_without_party_tag(t) for t in raw.title) or None
    position, problem = _position(raw, inline, legend)
    if not _SURNAME.match(name):
        return ListedEntry(printed, None, None, position, PROBLEM_ENTRY_UNREADABLE)
    return ListedEntry(printed, " ".join(name.split()), initials, position, problem)


def _position(
    raw: _Raw, inline: str | None, legend: Mapping[int, str]
) -> tuple[str | None, str | None]:
    """``(title, problem)``: the inline title, or the legend's for the stars."""
    if not raw.stars:
        return inline, None
    starred = legend.get(raw.stars)
    if starred == LEGEND_NOTE:
        return inline, None
    if inline is not None:
        return inline, PROBLEM_ENTRY_UNREADABLE  # stars beside a title: never guessed
    if starred is None:
        return "*" * raw.stars, None
    return (f"{starred}, {raw.paren}" if raw.paren else starred), None


# --- one block ----------------------------------------------------------------------------


def _ends_open(text: str) -> bool:
    return text.rstrip().endswith((",", ";", "-"))


def _closed(text: str) -> str:
    """A block's text with its closing period gone, where it closes one (``Newhouse.``),
    and never an initial's or a suffix's (``Paris, Sr.``)."""
    stripped = text.rstrip(" ·•")
    last = stripped.rsplit(",", 1)[-1].rsplit(";", 1)[-1].strip()
    if stripped.endswith(".") and not (_is_initials(last) or _is_suffix(last)):
        return stripped[:-1]
    return stripped


def _readings(text: str) -> list[list[_Raw]]:
    """A block's text read both ways a comma after a title may mean (:func:`_raw_names`)."""
    closed = _closed(text)
    return [_raw_names(closed, qualified=True), _raw_names(closed, qualified=False)]


def _count(text: str) -> int:
    """The fewest names any reading of the text gives."""
    return min(len(names) for names in _readings(text))


def _complete(text: str, size: int) -> tuple[bool, bool]:
    """``(whole, firmly)``: the block's text is closed and a reading's names number its size
    (a suffix counted or not, :func:`_fits`); ``firmly`` where the qualified reading does.
    Read the other way, a qualifier wrapped mid-line counts as a name (``Vice Chair, Capital
    Budget`` / ``Chair (R);``), so a block whole only that way reads on through a plain line.
    A legend note can't be read here, so a block whose size leaves out a noted member reads
    on to the next head, which ends it all the same."""
    if not text.strip() or _ends_open(text):
        return False, False
    qualified, unqualified = (size in {len(n), len(n) + _suffixes(n)} for n in _readings(text))
    return qualified or unqualified, qualified


def _joined(text: str, line: str) -> str:
    """A block's text with the next printed line: a word broken at a hyphen joins whole."""
    if not text:
        return line.strip()
    if text.endswith("-") and not text.endswith(" -"):
        return f"{text}{line.strip()}"
    return f"{text} {line.strip()}"


@dataclass
class _Block:
    name: str
    size: int
    text: str


# --- the line stream ----------------------------------------------------------------------


def _chamber_of(line: str) -> str | None:
    """The chamber a heading line names: a chamber and its committees, no block."""
    found = _CHAMBER.search(line)
    if found is None or not _COMMITTEE_WORD.search(line) or ";" in line or _HEAD.match(line):
        return None
    return CHAMBER_HOUSE if found.group(1).lower() == "house" else CHAMBER_SENATE


def _is_legend(line: str) -> bool:
    words = {w.lower() for w in re.findall(r"[A-Za-z]+", line)}
    return bool(_STARS.match(line.strip())) and ";" not in line and bool(words & _LEGEND_WORDS)


def _is_furniture(line: str) -> bool:
    """A line that is never a block's text: a heading, a year, a legend, a page number, a
    line with no letter (2021 House ``2222``)."""
    text = line.strip()
    return (
        not re.search(r"[A-Za-z]", text)
        or bool(_PAGE_NUMBER.match(text))
        or _chamber_of(text) is not None
        or bool(_YEAR_LINE.match(text))
        or _is_legend(text)
    )


def _is_name_start(line: str) -> bool:
    """A plain line that may begin a wrapped head's name: no list punctuation in it, no
    sub-entry's dash, and no page number."""
    text = line.strip()
    return (
        bool(re.search(r"[A-Za-z]", text))
        and ";" not in text
        and "*" not in text
        and not text.endswith((".", ","))
        and not _SPACED_DASH.search(text)
        and not _ENDS_IN_NUMBER.search(text)
    )


def _ends_in_particle(text: str) -> bool:
    words = text.rstrip().split()
    return bool(words) and words[-1].lower() in _PARTICLES


def _wrapped_name_of_next_head(block: _Block, lines: Sequence[str], index: int) -> bool:
    """``lines[index]`` begins the next head's name, not this block's text: a plain line
    right above a head that joining would leave the block no more whole."""
    line = lines[index]
    head_follows = index + 1 < len(lines) and bool(_HEAD.match(lines[index + 1].strip()))
    if not (head_follows and _is_name_start(line)) or _ends_open(block.text):
        return False
    return not _complete(_joined(block.text, line), block.size)[0]


@dataclass
class _List:
    chamber: str | None
    year: int | None
    blocks: list[_Block] = field(default_factory=list)
    unplaced: list[str] = field(default_factory=list)


def _block_at(
    lines: Sequence[str], index: int, head: re.Match[str], name_start: str | None
) -> tuple[_Block, int]:
    """The block whose head, ``head``, is ``lines[index]``, and the line after it. It reads
    on to its printed size, past furniture, never past the next head."""
    name = " ".join(f"{name_start or ''} {head['name']}".split())
    block = _Block(name, int(head["size"]), (head["rest"] or "").strip())
    index += 1
    while index < len(lines):
        line = lines[index]
        whole, firmly = _complete(block.text, block.size)
        firmly = firmly and not _ends_in_particle(block.text)
        if firmly or _HEAD.match(line) or _count(block.text) > block.size:
            break
        if _wrapped_name_of_next_head(block, lines, index):
            break
        if _is_furniture(line):
            if whole:
                break
        else:
            block.text = _joined(block.text, line)
        index += 1
    return block, index


def _lists(lines: Sequence[str]) -> list[_List]:
    """The stream → its lists, each block's text not yet read into names."""
    lists: list[_List] = []
    year: tuple[int, int] | None = None  # (the year, the line it was printed on)
    pending: list[str] = []  # plain lines since the current list's last block
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        current = lists[-1] if lists else None
        if (found := _YEAR_LINE.match(line)) and not _HEAD.match(line):
            year = (int(found["year"]), index)
            if current is not None and not current.blocks:
                current.year = year[0]
            index += 1
            continue
        if (chamber := _chamber_of(line)) is not None:
            if current is None or current.chamber != chamber:
                recent = year is not None and index - year[1] <= _YEAR_REACH
                lists.append(_List(chamber, year[0] if recent and year else None))
                pending = []
            index += 1
            continue
        if (head := _HEAD.match(line)) is not None:
            if current is None:
                current = _List(None, None)
                lists.append(current)
            name_start = None
            if pending and _is_name_start(pending[-1]):
                name_start = pending.pop()
            if current.blocks:
                current.unplaced.extend(pending)
            pending = []
            block, index = _block_at(lines, index, head, name_start)
            current.blocks.append(block)
            continue
        if current is not None and not _is_furniture(line):
            pending.append(line)  # before a list's first block too: its head's name start
        index += 1
    return lists


def read_directory_columns(
    columns: Sequence[Sequence[str]],
    *,
    legends: Mapping[str, Legend] | None = None,
    ocr_stars: Mapping[str, StarReadings] | None = None,
) -> DirectoryEdition:
    """A run of an edition's pages, as printed lines column by column → its lists.
    ``legends`` is the edition's, chamber → legend (:data:`LEGENDS`); ``ocr_stars`` its
    chamber → curated OCR readings of stars (:data:`OCR_STARS`)."""
    return DirectoryEdition(_read_run(columns, legends or {}, ocr_stars or {}))


def _read_run(
    columns: Sequence[Sequence[str]],
    legends: Mapping[str, Legend],
    ocr_stars: Mapping[str, StarReadings],
) -> tuple[DirectoryList, ...]:
    lines = without_running_heads(columns)
    read: list[DirectoryList] = []
    for listed in _lists(lines):
        legend = legends.get(listed.chamber, {}) if listed.chamber else {}
        readings = ocr_stars.get(listed.chamber, {}) if listed.chamber else {}
        read.append(
            DirectoryList(
                chamber=listed.chamber,
                year=listed.year,
                committees=tuple(_committee(block, legend, readings) for block in listed.blocks),
                unplaced=tuple(listed.unplaced),
            )
        )
    return tuple(read)


def _suffixes(names: Sequence[_Raw]) -> int:
    return sum(1 for raw in names for token in raw.tokens[1:] if _is_suffix(token))


def _noted(names: Sequence[_Raw], legend: Mapping[int, str]) -> int:
    return sum(1 for raw in names if legend.get(_star_count(raw)) == LEGEND_NOTE)


def _star_count(raw: _Raw) -> int:
    stars = _STARS.match(raw.tokens[0])
    return len(stars.group()) if stars is not None else 0


def _fits(names: Sequence[_Raw], size: int, legend: Mapping[int, str]) -> bool:
    """The names number the block's printed size, read one of three ways, each measured on
    an edition (#678): name for name; with each suffix counted as a name (the 1992 House
    prints ``Paris, Sr.`` in four blocks, each one over); or without the member a legend
    note marks (the 1992 Senate's Rules prints 18 beside the Lt. Governor and 18 senators)."""
    return size in {len(names), len(names) + _suffixes(names), len(names) - _noted(names, legend)}


def _with_stars(text: str, readings: StarReadings) -> str:
    """``text`` with each curated OCR reading of stars that starts a name read as the stars
    (:data:`OCR_STARS`); a capital the OCR split off the name after them is rejoined
    (``..B allasiotes``, 1993 House)."""
    if not readings:
        return text
    glyphs = "|".join(re.escape(glyph) for glyph in sorted(readings, key=len, reverse=True))
    starts = re.compile(rf"(?:^|(?<=[;,]))(\s*)({glyphs})([A-Z])(?: (?=[a-z]))?")
    return starts.sub(lambda m: f"{m[1]}{'*' * readings[m[2]]}{m[3]}", text)


def _committee(
    block: _Block, legend: Mapping[int, str], readings: StarReadings | None = None
) -> ListedCommittee:
    """A block read the one way its printed size fits; refused if no way fits, or both do
    with different names."""
    text = _with_stars(block.text, readings or {})
    fitting = [names for names in _readings(text) if _fits(names, block.size, legend)]
    read = {tuple(_entry(raw, legend) for raw in names) for names in fitting}
    if not read:
        return ListedCommittee(block.name, block.size, (), PROBLEM_SIZE_MISMATCH)
    if len(read) > 1:
        return ListedCommittee(block.name, block.size, (), PROBLEM_READING_AMBIGUOUS)
    return ListedCommittee(block.name, block.size, read.pop())


# --- the PDF ------------------------------------------------------------------------------


def page_columns(page: PageWords) -> list[list[str]]:
    """A page's printed lines by column: a page wider than tall is a two-up spread, read
    left page then right; any other page is one column."""
    if page.width > page.height:
        left, right = column_lines(page)
        return [left, right]
    return [printed_lines(page.words)]


def _runs(pages: Sequence[int]) -> list[list[int]]:
    """Page numbers → runs of consecutive pages."""
    runs: list[list[int]] = []
    for page in pages:
        if runs and page == runs[-1][-1] + 1:
            runs[-1].append(page)
        else:
            runs.append([page])
    return runs


def _list_pages(wire: bytes) -> list[int]:
    """The pages to lay out: each whose text holds a block head, and the page after it."""
    document = pypdfium2.PdfDocument(wire)
    try:
        heads = [
            index
            for index in range(len(document))
            if _HEAD_ON_PAGE.search(document[index].get_textpage().get_text_range())
        ]
        return sorted({p for index in heads for p in (index, index + 1) if p < len(document)})
    finally:
        document.close()


def _words(page: Any) -> list[Word]:
    return [
        Word(text=w["text"], x0=w["x0"], x1=w["x1"], top=w["top"]) for w in page.extract_words()
    ]


def _page_words(page: Any) -> list[Word]:
    """A pdfplumber page's words. A fake bold draws each glyph twice in one place (2009:
    ``JJuuddiicciiaarryy``), and such a page is read again with each glyph once. Only then:
    de-duplicating a page costs more than laying it out."""
    words = _words(page)
    if any(_DOUBLED.match(word.text) for word in words):
        return _words(page.dedupe_chars())
    return words


def read_directory(
    wire: bytes,
    *,
    legends: Mapping[str, Legend] | None = None,
    ocr_stars: Mapping[str, StarReadings] | None = None,
) -> DirectoryEdition | None:
    """An archived edition's bytes → its lists; ``None`` where the document is no readable
    PDF, for the caller to name. ``legends`` is the edition's, chamber → legend;
    ``ocr_stars`` its chamber → curated OCR readings of stars."""
    try:
        runs: list[list[list[str]]] = []
        with pdfplumber.open(io.BytesIO(wire)) as pdf:
            for run in _runs(_list_pages(wire)):
                runs.append([])
                for index in run:
                    page = pdf.pages[index]
                    words = _page_words(page)
                    runs[-1] += page_columns(PageWords(index + 1, page.width, page.height, words))
    except (*UNREADABLE_PDF, pypdfium2.PdfiumError):
        return None
    # a page not read breaks a list: a block after it is never the list before it
    return DirectoryEdition(
        tuple(listed for run in runs for listed in _read_run(run, legends or {}, ocr_stars or {}))
    )
