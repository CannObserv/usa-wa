"""Pure parser for the roster PDF's *by district* section (#225).

**Pure over word geometry, not text.** The source's layout defeats text extraction three ways,
each measured against the real document (233pp, revision 2025-06-05):

1. The **year gutter is a separate text block** from the member-name block. A line-oriented
   parse therefore loses the year association entirely.
2. Each district page is **two columns**. Flattened text interleaves them onto one line.
3. **Annotations wrap**, and a continuation line can itself end in dots + a party letter, so it
   parses as a spurious member row (``"Served in Pos. 1 until December 7, 2012) ..... R"``).

Together (1) and (2) mean a naive line parse recovers **464 of 8,485 records** -- 5%. So rows are
reassembled by y-coordinate within an x-bounded column, which is why the transport hands this
module word bounding boxes rather than text.

Party tokens are carried through **verbatim**. Canonicalisation is a separate concern (#227):
``canonicalize_party`` folds only R/D and returns ``None`` otherwise, so folding here would
silently drop the 167 historical minor-party records. Never key on an exact upstream string --
an unrecognised token is reported, never dropped.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

#: Party tokens the source uses, longest-first so ``Silver Rep.`` wins over a bare ``S``.
#: Verbatim source vocabulary -- not a canonical set (see module docstring).
PARTY_TOKENS: tuple[str, ...] = (
    "Silver Rep.",
    "P.P.",
    "F.L.",
    "Prog.",
    "Pop.",
    "Cit.",
    "Ind.",
    "Soc.",
    "Ind",
    "D",
    "R",
    "S",
)

_PARTY_ALT = "|".join(re.escape(t) for t in PARTY_TOKENS)

#: The party token closing a member row. The dot leader is **optional**: a long annotation can
#: consume the leader entirely (``"David E. McMillan (Redistricted out of district) D"``), so
#: requiring dots drops real rows. The token must still be preceded by a space or a dot, or a
#: trailing ``D`` would match inside a name like ``Ted``.
_ROW_PARTY = re.compile(rf"[\s.]\s*(?P<party>{_PARTY_ALT})$")

#: ``PARTY_TOKENS`` folded for the drop-detector below.
_PARTY_TOKENS_FOLDED = {t.lower() for t in PARTY_TOKENS}

#: A member row's *shape* — a dot leader, then a short trailing token — used only to decide
#: whether a line ``_ROW_PARTY`` rejected still looks like a member row (#227 CR #50).
#:
#: ``_ROW_PARTY`` is a closed alternation over ``PARTY_TOKENS``, so a row whose party
#: abbreviation the source has newly introduced fails that match, fails ``_PROSE``, and was
#: **dropped silently as furniture**. That is the never-silently-drop rule broken one layer
#: above the vocabulary that was written to enforce it: ``resolve_party_token``'s
#: ``unknown_token`` branch could never fire from this path, so the #227 party oracle could
#: report a clean run over exactly the records that survived the parse. Detecting the shape
#: here routes such a row to ``unparsed`` instead, where the report-don't-drop contract sees it.
#:
#: One optional interior space, so a two-word abbreviation (the source already has
#: ``Silver Rep.``) qualifies; no dot runs inside the tail, so a row that merely repeats its
#: leader — ``"… ) ....D ....... D"`` — resolves to its real trailing token rather than
#: swallowing the gap. Measured against the archived edition: **0 lines**, so this adds no
#: noise and fires only on a genuinely new token.
#:
#: **The leader threshold is two dots, and the coverage is not total** (#227 CR #59). The
#: leader is *optional* in this source — a long annotation can consume it entirely — so a
#: detector keyed on it cannot see every member row. Measured: **13 of 4,601** lines ending in
#: a declared token (0.3%) carry no leader of two or more dots, e.g.
#: ``"… (Resigned, Appntd to the Senate) ..D"`` (caught at two, missed at three) and
#: ``"… Appointed U.S. Marshal, Western District of WA.) D"`` (missed at either). Two dots was
#: chosen over three because it measured identically clean — 0 false positives — while
#: shrinking that residual. A genuinely new token landing on one of the remaining leaderless
#: rows is still dropped; closing that needs a signal other than the leader.
_LEADER_TAIL = re.compile(r"\.{2,}\s*(?P<tail>[A-Za-z][A-Za-z.]*(?: [A-Za-z][A-Za-z.]*)?)\s*$")


def _has_undeclared_party_tail(body: str) -> bool:
    """Whether ``body`` has member-row shape but ends in a token ``PARTY_TOKENS`` lacks (#227)."""
    match = _LEADER_TAIL.search(body)
    if match is None:
        return False
    return " ".join(match.group("tail").split()).lower() not in _PARTY_TOKENS_FOLDED


#: An optional leading session year: the year sits in a gutter but is part of the same physical
#: line, so it is the row's first token rather than a separate block.
_LEADING_YEAR = re.compile(r"^(?P<year>1[89]\d{2}|20\d{2})\s+(?P<rest>.*)$")

#: ``DISTRICT NO. 12`` (banner), ``District No. 12`` or ``District Nos. 50 – 51`` (running
#: head) anywhere on the page: whether the page is inside the *by district* section at all.
#: The plural matters once district is read per banner (#588): a shared page continuing a
#: district with no banner of its own still belongs to the section.
_DISTRICT = re.compile(r"DISTRICT NOS?\.\s*(\d+)", re.IGNORECASE)

#: A district banner's **shape**: ``DISTRICT NO. N`` as the whole of its text (#588). Tested
#: against one column's share of a physical line first, then the whole line, because the
#: source sets banners two ways (measured, 2025-06-05 edition):
#:
#: * **full-width** — centred across the midline, one per district's opening page (pp. 20-150):
#:   ``DISTRICT`` falls left of the midline and ``NO. N`` right of it, so neither column's
#:   share matches alone. A y-divider for both columns, like the chamber banner (#233).
#: * **column-local** — wholly inside one column, on the pages that print several pre-1933
#:   districts (pp. 151-154 hold 50-60). It governs only its own column, from its line down.
#:
#: Reading one district per page instead filed every row on a shared page under the first
#: banner in reading order: 53 districts where the PDF prints 60.
_DISTRICT_BANNER = re.compile(r"^\s*DISTRICT NO\.\s*(\d+)\s*$", re.IGNORECASE)

#: The running head's singular form, ``District No. 12``. A shared page's head is a range
#: (``District Nos. 50 – 51``), which names no one district and so is not matched.
_HEAD_DISTRICT = re.compile(r"\bDistrict No\.\s*(\d+)", re.IGNORECASE)


def _row_awaiting_leader(buffer: str) -> bool:
    """A year-led, name-shaped line with no party token yet — a row whose dotted leader and
    party wrapped onto a following line (#252).

    The source sometimes breaks a member row *before* the leader: the name line then carries
    neither a party token nor an opening parenthesis, so without this test it reads as
    furniture, the row vanishes (LD28's 1969 Senate listing), and the wrapped ``...... R``
    fragment glues onto whatever record was emitted last. Such a buffer is kept accumulating —
    the same machinery as a wrapped annotation — until its party token arrives.

    Name-shaped means every token after the year opens with an uppercase letter, a quote (the
    source's nickname form) or a parenthesis: the era-block furniture that also leads with a
    year fails it (``1889 No district`` on the lowercase ``district``, ``1891 - Lewis`` on the
    dash), so furniture is still dropped rather than swallowing its neighbours. The same test
    fails a lowercase name particle (``Dick van Dyke``), so a wrapped row with one degrades to
    the old silent drop — the corpus's one particle name carries its leader inline and never
    reaches this path, and the seat-gap sweep is the detector if a future edition changes that
    (CR #79).

    A **year-less** buffer qualifies too, under :func:`_successor_awaiting_annotation` (#514).
    """
    match = _LEADING_YEAR.match(buffer)
    if match is None:
        return _successor_awaiting_annotation(buffer)
    return _name_shaped(match.group("rest"))


def _name_shaped(text: str) -> bool:
    """Every token opens with an uppercase letter, a quote or a parenthesis (see above)."""
    tokens = text.split()
    return bool(tokens) and all(t[0].isupper() or t[0] in "“”\"'(" for t in tokens)


def _successor_awaiting_annotation(buffer: str) -> bool:
    """A year-less successor row whose own annotation and leader wrap below its name (#514).

    A mid-term successor is listed under its predecessor's year with no year of its own, and
    when its annotation wraps the source vertically centres it on the name: the name line
    carries neither a party token nor an opening parenthesis, and its ``(Appointed …`` opens on
    the next line. Read as furniture, the name was dropped and the successor's annotation and
    leader glued onto the predecessor — W. C. Raugust's 1949 appointment published as J. H.
    Robertson's seating, and Marjorie B. Happy absent from the roster entirely.

    Prose and a closing-parenthesis tail are a predecessor's wrapped annotation, never a name.
    Era-block fragments the column split strands (``Spokane``) are name-shaped too; they are
    told apart by what follows, which :func:`_parse_column` checks (a successor's next line
    opens its own parenthetical or leader). One that ends a column has no next line there, so
    it is reported in ``unparsed`` rather than dropped — 0 such lines in the 2025 edition.
    """
    if _PROSE.match(buffer) or buffer.count("(") != buffer.count(")"):
        return False
    return _name_shaped(buffer)


#: The centred chamber banners that open a district's Senate and House blocks. A district's two
#: blocks routinely share one page (35 of 166 district pages in the 2025 edition), so the chamber
#: is a **full-width divider at a y-position**, not a page-level property. Reading it once from
#: the running header put every House row on such a page into the Senate — which is how the 1913
#: Socialist ended up as a senator (#233).
_CHAMBER_BANNER = re.compile(r"^\s*(SENATE|HOUSE OF REPRESENTATIVES)\s*$", re.IGNORECASE)

#: Prose that must never be mistaken for a member name once a wrapped annotation is joined.
_PROSE = re.compile(
    r"unexpired|^to serve|^Sworn in|^Elected \w+\.? \d|^Appointed|^Served |^Named |"
    r"^Changed party|^\(|^Resigned|^Deceased|^\d",
    re.IGNORECASE,
)

#: What makes a parenthetical an *annotation* rather than part of the name — tested against the
#: parenthetical's **content**, never against the bracket itself.
#:
#: The source writes marital and nickname forms inline (``Margaret (Mrs. Joseph E.) Hurley``,
#: ``Judith (Judy) Warnick``). Treating every parenthetical as prose stranded the surname in the
#: annotation and left the name a bare given name — 39 records across 7 members in the 2025
#: edition, which would mint Persons called "Margaret" and make them unmatchable to any wire.
_ANNOTATION_CUE = re.compile(
    r"^(?:Appointed|Resigned|Deceased|Died|Elected|Sworn|Served|Named|Changed|Redistricted|"
    r"Holdover|Speaker|President|Election|Vacan|Position|Contested|Removed|Expelled|Term|"
    r"Died|To serve|Unseated|Seated|Succeeded|Replaced|Withdrew|Died)\b|unexpired",
    re.IGNORECASE,
)

#: Header/footer bands as a **fraction of page height**, not absolute points. The column split
#: is already width-relative, so absolute bands were the one geometry constant that would break
#: silently on a future edition typeset at a different page size — dropping rows rather than
#: failing (CR finding 7).
_HEADER_FRACTION = 0.101
#: Measured across every district page of the 2025-06-05 edition: member-table content reaches
#: 0.9205 of page height (an annotation tail, PDF page 50) and the printed footer starts at
#: 0.9646 (the centred page number). 0.94 splits the empty band between them. The prior 0.909
#: cut real rows on full pages — the bottom line of D10's House block (Windust 1897, Long 1905)
#: sat at 0.917 and silently vanished (#252).
_FOOTER_FRACTION = 0.94

#: The page height these fractions were derived from (US Letter, 792pt), used when a caller
#: supplies no height.
_DEFAULT_PAGE_HEIGHT = 792.0

#: Rows within this many points of each other vertically are the same physical line.
_LINE_TOLERANCE = 3.0

#: How many lines a wrapped annotation may span before the row is abandoned as unparsed. The
#: source's longest genuine wrap is three lines; beyond that the accumulation is chasing an
#: unclosed parenthesis and would swallow the rest of the column.
_MAX_CONTINUATION_LINES = 3


@dataclass(frozen=True)
class Word:
    """One extracted word with its bounding box (``top`` grows downward, as pdfplumber reports)."""

    text: str
    x0: float
    x1: float
    top: float


@dataclass(frozen=True)
class PageWords:
    """One page's extracted words plus its size.

    Both band and column geometry are expressed relative to these, so an edition typeset at a
    different page size degrades visibly rather than silently dropping rows.
    """

    page_number: int
    width: float
    height: float = _DEFAULT_PAGE_HEIGHT
    words: Sequence[Word] = field(default_factory=tuple)


@dataclass(frozen=True)
class RosterRecord:
    """One member-year record: who held a seat in this district/chamber in this session year.

    ``order`` is 1-based **within** ``(district, chamber, year)`` and is load-bearing -- it
    encodes seat-lineage order, the signal the House Position inference rests on (#229).
    ``party_token`` is the source's verbatim abbreviation; ``annotation`` is the parenthetical
    prose (succession dates, party changes, redistricting), joined across wrapped lines.
    """

    district: int
    chamber: str
    year: int
    order: int
    name: str
    party_token: str
    annotation: str | None
    page_number: int


@dataclass(frozen=True)
class ParseReport:
    """Records plus what could not be parsed -- report-don't-drop (the never-silently-drop rule)."""

    records: tuple[RosterRecord, ...]
    unparsed: tuple[str, ...]

    @property
    def party_tokens(self) -> set[str]:
        return {r.party_token for r in self.records}


def _lines(words: Sequence[Word]) -> list[tuple[float, list[Word]]]:
    """Group words into physical lines by ``top``, each line's words ordered left to right."""
    grouped: list[tuple[float, list[Word]]] = []
    for word in sorted(words, key=lambda w: (w.top, w.x0)):
        if grouped and abs(word.top - grouped[-1][0]) <= _LINE_TOLERANCE:
            grouped[-1][1].append(word)
        else:
            grouped.append((word.top, [word]))
    for _, line in grouped:
        line.sort(key=lambda w: w.x0)
    return grouped


def _text(line: Sequence[Word]) -> str:
    return " ".join(w.text for w in line).strip()


def _split_annotation(raw: str) -> tuple[str, str | None]:
    """Split ``"Name (Resigned May 11, 1981)"`` into its name and annotation halves.

    A parenthetical is an annotation only when its **own content** reads as prose
    (:data:`_ANNOTATION_CUE`). A marital or nickname form — ``Margaret (Mrs. Joseph E.) Hurley``,
    ``Judith (Judy) Warnick`` — stays part of the name, surname included; splitting on the
    bracket alone left those members as bare given names.

    The cue is tested against the **balanced** parenthetical, not the rest of the string: a
    member carrying both forms (``Gladys (Mrs. Douglas G.) Kirk (Appointed …)``) would otherwise
    match the later annotation's cue while splitting at the earlier nickname.
    """
    for i, ch in enumerate(raw):
        if ch != "(":
            continue
        inner = _balanced(raw, i)
        if _ANNOTATION_CUE.search(inner.lstrip()):
            return raw[:i].strip(), raw[i + 1 :].strip().rstrip(")").strip()
    return raw.strip(), None


def _balanced(raw: str, start: int) -> str:
    """The content of the parenthetical opening at ``start``, to its match or the string end.

    Unclosed is normal here: the source contains genuinely unbalanced parentheses, and a
    wrapped annotation may be truncated at a page break.
    """
    depth = 0
    for j in range(start, len(raw)):
        if raw[j] == "(":
            depth += 1
        elif raw[j] == ")":
            depth -= 1
            if depth == 0:
                return raw[start + 1 : j]
    return raw[start + 1 :]


def parse_district_pages(pages: Sequence[PageWords]) -> tuple[RosterRecord, ...]:
    """Parse the *by district* pages into member-year records. Pure and order-preserving."""
    return parse_district_pages_reporting(pages).records


def parse_district_pages_reporting(pages: Sequence[PageWords]) -> ParseReport:
    """:func:`parse_district_pages` plus the unparsed-row tally."""
    records: list[RosterRecord] = []
    unparsed: list[str] = []
    # The district the reading order is in at the foot of the last page's right column.
    district: int | None = None
    chamber: str | None = None
    # Year/order state per (district, chamber) block (#252, #588). A single scalar pair
    # threads the wrong block's state across a column boundary: on a page whose Senate block
    # spills into the right column's top while the House block opens at the left column's
    # bottom, the left column exits carrying House state, and the right column's first
    # (year-less) Senate row would inherit it -- C. W. Beck's 1974 appointment emitted as an
    # 1899 senator. Keying the state by block lets each resume its own sequence wherever it is
    # interrupted, and a block first seen starts at the floor. The district is in the key
    # because a shared page interleaves districts the same way (#588).
    state: dict[tuple[int, str], tuple[int | None, int]] = {}

    for page in pages:
        lines = _lines(page.words)
        page_text = " ".join(_text(line) for _, line in lines)
        if _DISTRICT.search(page_text) is None:
            # Outside the *by district* section (front matter, officers, maps, the name index).
            # Reset rather than carrying the last district forward -- the section is bounded by
            # its own banners and running heads, never by a hard-coded page range: the districts
            # run 1-60 historically, so any fixed window silently truncates the tail.
            district = chamber = None
            continue

        header_band = page.height * _HEADER_FRACTION
        footer_band = page.height * _FOOTER_FRACTION
        mid = page.width / 2
        head = " ".join(_text(line) for top, line in lines if top < header_band)
        banners = _district_banners(lines, header_band, mid)
        # A row above every banner in its column continues the district the page opens in:
        # the running head's, when it names one, else the one carried from the previous page.
        head_district = _HEAD_DISTRICT.search(head)
        entry = int(head_district.group(1)) if head_district else district
        if entry != district:
            chamber = None
        district_at = (
            _district_at(banners, 0, entry),
            _district_at(banners, 1, _right_column_entry(banners, entry)),
        )
        district = district_at[1](float("inf"))[0]

        page_chamber = None
        if re.search(r"House of Representatives", head, re.IGNORECASE):
            page_chamber = "house"
        elif re.search(r"\bSenate\b", head, re.IGNORECASE):
            page_chamber = "senate"
        if page_chamber is not None:
            chamber = page_chamber
        # Banner dividers below the running header: everything under one belongs to its chamber.
        # ``SENATE`` -> "senate", ``HOUSE OF REPRESENTATIVES`` -> "house".
        dividers = [
            (top, match.group(1).lower().split()[0])
            for top, line in lines
            if top >= header_band and (match := _CHAMBER_BANNER.match(_text(line)))
        ]
        if chamber is None and not dividers:
            continue

        for index, (lo, hi) in enumerate(((0.0, mid), (mid, float("inf")))):
            column = [
                (top, [w for w in line if lo <= w.x0 < hi])
                for top, line in lines
                if header_band <= top < footer_band
            ]
            column = [(top, line) for top, line in column if line]
            # Year state threads through columns and pages: the right column continues the left
            # column's year sequence, and a year group can span a page break. Resetting per
            # column strands those rows with no year (Jesse Wineberry, LD43). The state dict is
            # mutated in place, per (district, chamber) block (#252, #588).
            _parse_column(
                column,
                district_at[index],
                chamber,
                page_chamber,
                page.page_number,
                unparsed,
                state,
                records,
                dividers,
            )

    return ParseReport(records=tuple(records), unparsed=tuple(unparsed))


def _parse_column(
    column: list[tuple[float, list[Word]]],
    district_at: Callable[[float], tuple[int | None, float | None]],
    chamber: str | None,
    page_chamber: str | None,
    page_number: int,
    unparsed: list[str],
    state: dict[tuple[int, str], tuple[int | None, int]],
    out: list[RosterRecord],
    dividers: list[tuple[float, str]],
) -> None:
    """Parse one column top-to-bottom, joining wrapped annotations before classifying rows.

    ``state`` carries each ``(district, chamber)`` block's ``(year, order)`` and is mutated in
    place: crossing a chamber divider or a district banner saves the departing block's state and
    resumes the entered block's, so a block interrupted by a column or page boundary continues
    its own sequence (#252) rather than inheriting the neighbouring block's (#588).

    ``chamber`` is the chamber the page opens in (carried across pages); ``page_chamber`` is
    this page's running head's alone. A district a banner opens on this page takes only the
    latter, or a chamber banner at or below its own (CR 1).

    Three line shapes occur, and only the first is a record on its own:

    * ``1903 M. E. Stansell ............ R`` -- a row, optionally opening a new year
    * ``1985 R. Ted Bottiger (Resigned November 20, 1987;`` -- a row whose annotation wraps;
      the parenthesis is unbalanced, so the next line completes it
    * ``(Changed party affiliation 1897) ......... Pop.`` -- an annotation belonging to the row
      above. It ends in a party token and would otherwise parse as a spurious member.
    """
    buffer = ""
    carried = 0
    # None until a buffer opens. 0.0 would silently mean "top of page", which resolves to the
    # first divider — a plausible-looking answer to a question that was never asked.
    buffer_top: float | None = None
    row_district = district_at(float("-inf"))[0]
    row_chamber = chamber
    current_year, order = _resume(state, row_district, row_chamber)

    def chamber_at(top: float) -> str | None:
        """The chamber whose banner most recently precedes ``top``; the page's otherwise.

        Under a district banner on this page, only chamber banners at or below it count, and
        the fallback is this page's head: the district above it, and the chamber carried from
        the previous page, are another district's (CR 1). Inheriting them filed a district
        with no chamber of its own silently; with neither, its rows are reported.
        """
        _, opened = district_at(top)
        floor = float("-inf") if opened is None else opened
        applicable = [name for divider_top, name in dividers if floor <= divider_top <= top]
        if applicable:
            return applicable[-1]
        return chamber if opened is None else page_chamber

    for line_top, line in column:
        text = _text(line)
        if not text:
            continue
        if _successor_awaiting_annotation(buffer) and not text.startswith(("(", ".")):
            # The held name-shaped line was not a successor row: its next line opens neither
            # its own parenthetical nor its leader, so it is furniture (an era-block fragment
            # the column split stranded). Drop it, as before #514, and read this line afresh.
            buffer = ""
            carried = 0
        if not buffer:
            buffer_top = line_top
        buffer = f"{buffer} {text}".strip() if buffer else text
        at = (
            (district_at(buffer_top)[0], chamber_at(buffer_top)) if buffer_top is not None else None
        )
        if at is not None and at != (row_district, row_chamber):
            # Crossing a divider or a banner enters another block: save the departing block's
            # year state and resume the entered block's own (#252, #588). A block first seen
            # starts at the floor, which is the old reset behaviour; a block re-entered across
            # a column or page boundary continues its sequence instead of stealing the
            # neighbouring block's. A block with no chamber is entered too, so its rows are
            # reported rather than filed under the block above (CR 1).
            _suspend(state, row_district, row_chamber, current_year, order)
            row_district, row_chamber = at
            current_year, order = _resume(state, row_district, row_chamber)
        # The party token at the right margin terminates a row -- check it BEFORE the paren
        # balance. The source contains unclosed parentheses (e.g. LD25 2021 Chris Gildon,
        # "...to serve unexpired term" with no closing paren); balancing alone would swallow the
        # remainder of the column into one runaway row.
        if _ROW_PARTY.search(buffer) is None:
            incomplete = buffer.count("(") > buffer.count(")") or _row_awaiting_leader(buffer)
            if incomplete and carried < _MAX_CONTINUATION_LINES:
                carried += 1
                continue  # a wrapped annotation or a leader-less row -- keep accumulating
            if carried >= _MAX_CONTINUATION_LINES:
                unparsed.append(buffer)
                buffer = ""
                carried = 0
                continue
        carried = 0

        year_match = _LEADING_YEAR.match(buffer)
        body = year_match.group("rest") if year_match else buffer
        party_match = _ROW_PARTY.search(body)

        if party_match is None:
            # No party token: either non-member furniture (district composition lines, banners)
            # or an annotation tail. Attach prose to the row above; drop furniture silently --
            # EXCEPT a line with member-row shape whose trailing token PARTY_TOKENS does not
            # declare, which is a new source abbreviation and must be reported, not dropped
            # (#227 CR #50). Without this the closed alternation makes the party vocabulary's
            # own unknown-token guardrail unreachable.
            if out and _PROSE.match(body):
                out[-1] = _with_annotation(out[-1], body)
            elif _has_undeclared_party_tail(body):
                unparsed.append(buffer)
            buffer = ""
            continue

        raw_name = body[: party_match.start()].rstrip(". ").strip()
        name, annotation = _split_annotation(raw_name)

        if not name or _PROSE.match(name):
            # An annotation line that happens to end in a party token -- belongs to the row above.
            if out:
                out[-1] = _with_annotation(out[-1], f"{raw_name} {party_match.group('party')}")
            else:
                unparsed.append(buffer)
            buffer = ""
            continue

        if year_match:
            current_year = int(year_match.group("year"))
            order = 0
        if current_year is None:
            unparsed.append(buffer)
            buffer = ""
            continue
        if len(name) < 3:
            unparsed.append(buffer)
            buffer = ""
            continue

        if row_chamber is None or row_district is None:
            # Discard BEFORE incrementing: ``order`` is the seat-lineage signal #229 infers
            # Positions from, so a consumed-but-unused slot shifts every later row in the group.
            unparsed.append(buffer)
            buffer = ""
            continue
        order += 1
        out.append(
            RosterRecord(
                district=row_district,
                chamber=row_chamber,
                year=current_year,
                order=order,
                name=name,
                party_token=party_match.group("party"),
                annotation=annotation,
                page_number=page_number,
            )
        )
        buffer = ""

    if buffer:
        unparsed.append(buffer)
    _suspend(state, row_district, row_chamber, current_year, order)


def _resume(
    state: dict[tuple[int, str], tuple[int | None, int]],
    district: int | None,
    chamber: str | None,
) -> tuple[int | None, int]:
    """The ``(year, order)`` a block left off at; the floor for a block not yet seen."""
    if district is None or chamber is None:
        return None, 0
    return state.get((district, chamber), (None, 0))


def _suspend(
    state: dict[tuple[int, str], tuple[int | None, int]],
    district: int | None,
    chamber: str | None,
    year: int | None,
    order: int,
) -> None:
    """Record where a block left off, so the next column or page resumes it (#252)."""
    if district is not None and chamber is not None:
        state[(district, chamber)] = (year, order)


@dataclass(frozen=True)
class _Banner:
    """One ``DISTRICT NO. N`` banner: where it sits and which columns it governs (#588)."""

    top: float
    district: int
    columns: frozenset[int]


def _district_banners(
    lines: list[tuple[float, list[Word]]], header_band: float, mid: float
) -> list[_Banner]:
    """Every district banner below the running header, top to bottom (see ``_DISTRICT_BANNER``).

    A column's share of the line is tested first, so a column-local banner sharing its line
    with the other column's text (PDF p.153: LD54's banner beside LD55's ``1891-1901 No
    district``) still reads; only when neither share is a banner is the whole line tested,
    which is how a centred banner straddling the midline is found.
    """
    banners: list[_Banner] = []
    for top, line in lines:
        if top < header_band:
            continue
        halves = ([w for w in line if w.x0 < mid], [w for w in line if w.x0 >= mid])
        local = [
            _Banner(top, int(match.group(1)), frozenset({index}))
            for index, half in enumerate(halves)
            if half and (match := _DISTRICT_BANNER.match(_text(half)))
        ]
        if local:
            banners.extend(local)
        elif match := _DISTRICT_BANNER.match(_text(line)):
            banners.append(_Banner(top, int(match.group(1)), frozenset({0, 1})))
    return banners


def _district_at(
    banners: Sequence[_Banner], column: int, entry: int | None
) -> Callable[[float], tuple[int | None, float | None]]:
    """The district of a row at ``top`` in ``column`` and where its banner sits: the most
    recent banner governing that column at or above it, else ``(entry, None)`` -- the district
    the column opens in, with no banner on this page."""
    governing = [banner for banner in banners if column in banner.columns]

    def at(top: float) -> tuple[int | None, float | None]:
        applicable = [banner for banner in governing if banner.top <= top]
        return (applicable[-1].district, applicable[-1].top) if applicable else (entry, None)

    return at


def _right_column_entry(banners: Sequence[_Banner], entry: int | None) -> int | None:
    """The district the right column opens in: the reading order arrives from the foot of the
    left column, so a column-local banner there carries over. A full-width banner does not --
    it is a divider for the right column too, so rows above it keep the page's entry."""
    left = [banner for banner in banners if 0 in banner.columns]
    if left and left[-1].columns == frozenset({0}):
        return left[-1].district
    return entry


def _with_annotation(record: RosterRecord, extra: str) -> RosterRecord:
    """Append a wrapped annotation fragment onto an already-emitted record."""
    joined = extra.strip() if record.annotation is None else f"{record.annotation} {extra.strip()}"
    return RosterRecord(
        district=record.district,
        chamber=record.chamber,
        year=record.year,
        order=record.order,
        name=record.name,
        party_token=record.party_token,
        annotation=joined.strip(),
        page_number=record.page_number,
    )
