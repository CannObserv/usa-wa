"""A raw store of OCR wires, written the way the #761 harvest records them.

The pipeline's tests never fetch: each publication is recorded straight into ``raw/`` as the
harvest's entries (validators, ``not_modified`` 304s, ``absent`` 404s, ``unreadable`` 200s),
so staging reads exactly the shapes Phase A writes. The wires are the audit's shapes
(``ocrfiles_fakes`` in the adapter's tests builds the same ones for the harvest).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import quote

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import OcrCode
from usa_wa_adapter_legislature.ocrfiles.resources import (
    chapter_digest_id,
    publish_id,
    root_id,
    title_digest_id,
    title_listing_id,
)
from usa_wa_adapter_legislature.ocrfiles.snapshot import (
    ABSENT_KEY,
    ETAG_KEY,
    LAST_MODIFIED_KEY,
    NOT_MODIFIED_KEY,
    UNREADABLE_KEY,
)

ORIGIN = "https://lawfilesext.leg.wa.gov"
HOST = "lawfilesext.leg.wa.gov"
OLD = " 7/12/2024  8:13 AM"
LAST_MODIFIED = "Wed, 09 Dec 2026 16:18:08 GMT"

#: A chapter: its caption, and its rows (cite, caption) in digest order.
Chapter = tuple[str, list[tuple[str, str]]]


def at(day: int, hour: int = 8) -> datetime:
    """A December 2026 recording time."""
    return datetime(2026, 12, day, hour, tzinfo=UTC)


def _listing(path: str, lines: list[str]) -> bytes:
    return (
        f"<html><head><title>{HOST} - {path}</title></head><body><H1>{HOST} - {path}</H1><hr>"
        f'\r\n\r\n<pre><A HREF="/Law/">[To Parent Directory]</A><br><br>{"".join(lines)}'
        "</pre><hr></body></html>"
    ).encode()


def _dir_line(href: str, name: str) -> str:
    return f'{OLD}        &lt;dir&gt; <A HREF="{quote(href)}">{name}</A><br>'


def digest(
    label: str,
    kind: str,
    number: str,
    caption: str,
    rows: list[tuple[str, str]],
    heading: str | None = None,
    after: list[tuple[str, str]] = (),
) -> bytes:
    """A title or chapter digest, as the audit found them; ``heading`` for one that names itself
    another way, ``after`` for a second table's rows (the WAC's dispositions)."""

    def table(rows: list[tuple[str, str]]) -> str:
        cells = "".join(
            f'<tr><td><a href="http://app.leg.wa.gov/x?cite={cite}">HTML</a></td>'
            f"<td>{cite}</td><td>{text}</td></tr>"
            for cite, text in rows
        )
        return f"<table>{cells}</table>"

    return (
        "\ufeff<html><body><h3><!-- field: Citations -->"
        f"{heading or f'{kind} {number} {label}'}"
        f"<!-- field: --></h3><h3><!-- field: CaptionsTitles -->{caption}<!-- field: --></h3>"
        f"{table(rows)}{table(after) if after else ''}</body></html>"
    ).encode()


@dataclass
class OcrTree:
    """One code as published: titles → chapters → (caption, rows)."""

    code: OcrCode
    currency: str
    titles: dict[str, dict[str, Chapter]]
    issue: str | None = None
    #: Each title's caption, by title (default ``TITLE <n>``).
    captions: dict[str, str] = field(default_factory=dict)
    #: Chapters the title listing names and the title digest doesn't: leftover directories.
    unnamed: set[str] = field(default_factory=set)
    #: Chapters the title digest names and the title listing doesn't.
    unlisted: set[str] = field(default_factory=set)
    #: Chapters the title digest prints as ``Repealed.``.
    repealed: set[str] = field(default_factory=set)
    #: A chapter digest's heading, by chapter (default ``Chapter <n> <label>``): Title 62A's
    #: chapters say ``Article 1``.
    headings: dict[str, str] = field(default_factory=dict)
    #: The chapters headed under a title digest's "formerly codified in this title", by title.
    formerly: dict[str, list[str]] = field(default_factory=dict)
    #: A chapter digest's second table, by chapter: the WAC's sections formerly codified.
    dispositions: dict[str, list[tuple[str, str]]] = field(default_factory=dict)

    @property
    def sep(self) -> str:
        return "." if self.code.label == "RCW" else "-"

    def title_dir(self, title: str) -> str:
        return f"/Law/{self.code.label}/{self.code.label}  {title}  TITLE/"

    def chapter_name(self, chapter: str) -> str:
        title, rest = chapter.split(self.sep, 1)
        return f"{self.code.label}  {title} {self.sep} {rest}  CHAPTER"

    def chapter_url(self, title: str, chapter: str) -> str:
        name = self.chapter_name(chapter)
        return f"{ORIGIN}{quote(f'{self.title_dir(title)}{name}/{name}.htm')}"

    def title_digest_url(self, title: str) -> str:
        name = f"{self.code.label}  {title}   TITLE"
        return f"{ORIGIN}{quote(f'{self.title_dir(title)}{name}/{name}.htm')}"

    def publish_wire(self) -> bytes:
        info = f"<SearchBase><CurrencyDate>{self.currency}</CurrencyDate>"
        if self.issue:
            info += f"<Issue>{self.issue}</Issue>"
        return f"\ufeff{info}</SearchBase>".encode()

    def root_wire(self) -> bytes:
        root = f"/Law/{self.code.label}/"
        lines = [_dir_line(f"{root}Images/", "Images")]
        lines += [
            _dir_line(self.title_dir(t), f"{self.code.label}  {t}  TITLE") for t in self.titles
        ]
        return _listing(root, lines)

    def title_wire(self, title: str) -> bytes:
        title_dir = self.title_dir(title)
        name = f"{self.code.label}  {title}   TITLE"
        lines = [_dir_line(f"{title_dir}{name}/", name)]
        for chapter in self.titles[title]:
            if chapter in self.unlisted:
                continue
            chapter_name = self.chapter_name(chapter)
            lines.append(_dir_line(f"{title_dir}{chapter_name}/", chapter_name))
        return _listing(title_dir, lines)

    def title_digest_wire(self, title: str) -> bytes:
        caption = self.captions.get(title, f"TITLE {title}")
        rows = [
            (c, "Repealed." if c in self.repealed else chapter[0])
            for c, chapter in self.titles[title].items()
            if c not in self.unnamed
        ]
        wire = digest(self.code.label, "Title", title, caption, rows)
        if title not in self.formerly:
            return wire
        headed = "".join(
            f'<tr><td colspan="2">Chapter {c}</td></tr><tr><td>{c}-010</td><td>Old.</td></tr>'
            for c in self.formerly[title]
        )
        part = f"<div>DISPOSITION OF CHAPTERS FORMERLY CODIFIED IN THIS TITLE</div><table>{headed}"
        return wire.replace(b"</body>", f"{part}</table></body>".encode())

    def chapter_wire(self, title: str, chapter: str) -> bytes:
        caption, rows = self.titles[title][chapter]
        heading = self.headings.get(chapter)
        after = self.dispositions.get(chapter, [])
        return digest(self.code.label, "Chapter", chapter, caption, rows, heading, after)


class Recorder:
    """Records a code's harvest into ``raw/``, one run per call, as Phase A writes it."""

    def __init__(self, root, code: OcrCode) -> None:
        self.store = RawStore(root, code.slug)
        self.code = code
        self._runs = 0

    def _run(self):
        self._runs += 1
        return self.store.open_run(run_id=f"run-{self._runs:03d}")

    def publish(self, tree: OcrTree, when: datetime, *, skip: set[str] = frozenset()) -> None:
        """Everything a full harvest of ``tree`` fetches, all ``ok``, but the resource ids in
        ``skip``."""
        cite = self.code.cite
        wires = [
            (publish_id(cite), tree.publish_wire(), f"{ORIGIN}/Law/LawPublishInfo/x.xml"),
            (root_id(cite), tree.root_wire(), f"{ORIGIN}/Law/{self.code.label}/"),
        ]
        for title in tree.titles:
            wires.append(
                (
                    title_listing_id(cite, title),
                    tree.title_wire(title),
                    f"{ORIGIN}{quote(tree.title_dir(title))}",
                )
            )
        for title in tree.titles:
            wires.append(
                (
                    title_digest_id(cite, title),
                    tree.title_digest_wire(title),
                    tree.title_digest_url(title),
                )
            )
        for title, chapters in tree.titles.items():
            for chapter in chapters:
                if chapter in tree.unlisted:
                    continue
                wires.append(
                    (
                        chapter_digest_id(cite, chapter),
                        tree.chapter_wire(title, chapter),
                        tree.chapter_url(title, chapter),
                    )
                )
        run = self._run()
        for rid, wire, url in wires:
            if rid in skip:
                continue
            extra = {ETAG_KEY: '"e"', LAST_MODIFIED_KEY: LAST_MODIFIED}
            run.record(rid, wire, url=url, fetched_at=when, extra=extra)
        run.close()

    def answer(self, rid: str, when: datetime, how: str, url: str = f"{ORIGIN}/x.htm") -> None:
        """One later answer for ``rid``: ``not-modified``, ``absent`` or ``unreadable``."""
        run = self._run()
        if how == "not-modified":
            run.record(
                rid,
                None,
                url=url,
                status="skipped",
                fetched_at=when,
                extra={NOT_MODIFIED_KEY: True},
            )
        elif how == "absent":
            run.record(rid, None, url=url, status="err", fetched_at=when, extra={ABSENT_KEY: True})
        else:
            run.record(
                rid,
                b"<html>Service Unavailable</html>",
                url=url,
                status="err",
                fetched_at=when,
                extra={UNREADABLE_KEY: True},
            )
        run.close()
