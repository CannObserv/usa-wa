"""Test helpers for the OCR file-server source (#761): its recordings, read as wires.

The recordings are #754's audit fixtures (``docs/research/cassettes/754/``), copied here as
``cassettes/ocrfiles_<name>.yaml``, one request each. Parser tests read their bodies; transport
and harvest tests replay them through vcrpy (``record_mode='none'``).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote

import httpx
import yaml

CASSETTE_DIR = Path(__file__).parent / "cassettes"


def ocr_recording(name: str) -> dict:
    """The one interaction of ``cassettes/ocrfiles_<name>.yaml``."""
    document = yaml.safe_load((CASSETTE_DIR / f"ocrfiles_{name}.yaml").read_text())
    [interaction] = document["interactions"]
    return interaction


def ocr_wire(name: str) -> bytes:
    """The recorded response body, as the server sent its bytes."""
    body = ocr_recording(name)["response"]["body"]["string"]
    return body.encode() if isinstance(body, str) else body


def ocr_url(name: str) -> str:
    """The recorded request's URL."""
    return ocr_recording(name)["request"]["uri"]


def ocr_header(name: str, header: str) -> str | None:
    """One recorded response header, or ``None``."""
    values = ocr_recording(name)["response"]["headers"].get(header.lower())
    return values[0] if values else None


HOST = "lawfilesext.leg.wa.gov"
ORIGIN = f"https://{HOST}"


@dataclass
class FakeFile:
    """One file the fake server serves: its body, and whether it sends validators."""

    body: bytes
    validators: bool = True
    status: int = 200
    #: Answers 503 this many times before the file (a transient failure).
    fail_first: int = 0

    @property
    def etag(self) -> str:
        return f'"{hashlib.sha256(self.body).hexdigest()[:16]}:0"'


@dataclass
class FakeOcrServer:
    """``lawfilesext`` as the audit found it: listings with no validators, publish-info and
    digests with an ``ETag`` (a 304 to a matching ``If-None-Match``), 404 for anything else."""

    files: dict[str, FakeFile] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        found = self.files.get(str(request.url))
        if found is None:
            return httpx.Response(404, text="<html>Not Found</html>")
        if found.fail_first > 0:
            found.fail_first -= 1
            return httpx.Response(503)
        if found.status != 200:
            return httpx.Response(found.status)
        headers = {}
        if found.validators:
            headers = {"etag": found.etag, "last-modified": "Wed, 09 Dec 2026 16:18:08 GMT"}
            if request.headers.get("if-none-match") == found.etag:
                return httpx.Response(304, headers=headers)
        return httpx.Response(200, content=found.body, headers=headers)

    def paths(self) -> list[str]:
        """Every request's path, unquoted, in order."""
        return [unquote(r.url.path) for r in self.requests]

    def conditional(self) -> int:
        """How many requests carried ``If-None-Match``."""
        return sum("if-none-match" in r.headers for r in self.requests)


def _listing(path: str, lines: list[str]) -> bytes:
    return (
        f"<html><head><title>{HOST} - {path}</title></head><body><H1>{HOST} - {path}</H1><hr>"
        f'\r\n\r\n<pre><A HREF="/Law/">[To Parent Directory]</A><br><br>{"".join(lines)}'
        "</pre><hr></body></html>"
    ).encode()


def empty_listing(path: str) -> bytes:
    """A directory listing that parses and names nothing but its parent."""
    return _listing(path, [])


def _dir_line(modified: str, href: str, name: str) -> str:
    return f'{modified}        &lt;dir&gt; <A HREF="{quote(href)}">{name}</A><br>'


def formerly_codified(headings: list[str]) -> str:
    """The end of a WAC title's page, as Titles 98 and 317 print it (2026-12-24): under the
    part's heading, each repealed chapter's own heading, its caption and its old sections."""
    chapters = "".join(
        f'<tr><td style="font-weight:bold;" colspan="2">{heading}</td></tr>'
        '<tr><td colspan="2">OLD RULES</td></tr>'
        f"<tr><td>{heading.split()[1]}-010</td><td>Purpose. Repealed by WSR 20-09-031.</td></tr>"
        for heading in headings
    )
    return (
        "<div>DISPOSITION OF CHAPTERS FORMERLY CODIFIED IN THIS TITLE</div>"
        f"<table><tr><td /><td /></tr>{chapters}</table>"
    )


def _digest(
    label: str,
    kind: str,
    number: str,
    caption: str,
    rows: list[tuple[str, str]],
    end: str = "",
) -> bytes:
    cells = "".join(
        f'<tr><td><a href="http://app.leg.wa.gov/x?cite={cite}">HTML</a></td>'
        f"<td>{cite}</td><td>{text}</td></tr>"
        for cite, text in rows
    )
    table = f"<table>{cells}</table>" if rows or not end else "<div>No active sections</div>"
    return (
        f"\ufeff<html><body><h3><!-- field: Citations -->{kind} {number} {label}"
        f"<!-- field: --></h3><h3><!-- field: CaptionsTitles -->{caption}<!-- field: --></h3>"
        f"{table}{end}</body></html>"
    ).encode()


@dataclass
class FakeCode:
    """One code's tree, published onto a :class:`FakeOcrServer` by :meth:`publish`.

    ``titles`` maps a title to its chapters, each to its sections' ``(cite, caption)``.
    ``modified`` holds a directory date per title or chapter number (the listing's printed
    form), defaulting to :data:`OLD`; ``captions`` a chapter caption to override."""

    label: str
    currency: str
    titles: dict[str, dict[str, list[tuple[str, str]]]]
    issue: str | None = None
    modified: dict[str, str] = field(default_factory=dict)
    captions: dict[str, str] = field(default_factory=dict)
    #: Chapters the title listing names and the title digest doesn't: leftover directories.
    unnamed: set[str] = field(default_factory=set)
    #: More rows each title digest ends in, ``(cite cell, caption)``.
    extra_rows: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    #: The headings under each title digest's "formerly codified in this title" (the WAC's),
    #: ``Chapter 98-08`` as printed.
    formerly: dict[str, list[str]] = field(default_factory=dict)

    @property
    def sep(self) -> str:
        return "." if self.label == "RCW" else "-"

    def _title_dir(self, title: str) -> str:
        return f"/Law/{self.label}/{self.label}  {title}  TITLE/"

    def _chapter_name(self, chapter: str) -> str:
        title, rest = chapter.split(self.sep, 1)
        return f"{self.label}  {title} {self.sep} {rest}  CHAPTER"

    def publish(self, server: FakeOcrServer) -> None:
        files = server.files
        info = f"<SearchBase><CurrencyDate>{self.currency}</CurrencyDate>"
        if self.issue:
            info += f"<Issue>{self.issue}</Issue>"
        files[f"{ORIGIN}/Law/LawPublishInfo/{self.label.capitalize()}PublishInfo.xml"] = FakeFile(
            f"\ufeff{info}</SearchBase>".encode()
        )
        root = f"/Law/{self.label}/"
        lines = [_dir_line(OLD, f"{root}Images/", "Images")]
        for title, chapters in self.titles.items():
            title_dir = self._title_dir(title)
            lines.append(
                _dir_line(self.modified.get(title, OLD), title_dir, f"{self.label}  {title}  TITLE")
            )
            digest_name = f"{self.label}  {title}   TITLE"
            title_lines = [
                _dir_line(self.modified.get(title, OLD), f"{title_dir}{digest_name}/", digest_name)
            ]
            for chapter in chapters:
                name = self._chapter_name(chapter)
                title_lines.append(
                    _dir_line(self.modified.get(chapter, OLD), f"{title_dir}{name}/", name)
                )
                files[f"{ORIGIN}{quote(f'{title_dir}{name}/{name}.htm')}"] = FakeFile(
                    _digest(
                        self.label,
                        "Chapter",
                        chapter,
                        self.captions.get(chapter, f"CHAPTER {chapter}"),
                        chapters[chapter],
                    )
                )
            files[f"{ORIGIN}{quote(title_dir)}"] = FakeFile(
                _listing(title_dir, title_lines), validators=False
            )
            files[f"{ORIGIN}{quote(f'{title_dir}{digest_name}/{digest_name}.htm')}"] = FakeFile(
                _digest(
                    self.label,
                    "Title",
                    title,
                    f"TITLE {title}",
                    [(c, f"Chapter {c}.") for c in chapters if c not in self.unnamed]
                    + self.extra_rows.get(title, []),
                    formerly_codified(self.formerly[title]) if title in self.formerly else "",
                )
            )
        files[f"{ORIGIN}{root}"] = FakeFile(_listing(root, lines), validators=False)

    def retract(self, server: FakeOcrServer) -> None:
        """Drop every file this code serves (before a re-publish of a smaller tree)."""
        for url in [u for u in server.files if f"/Law/{self.label}/" in u]:
            del server.files[url]


#: The directory date every fake directory shows unless told otherwise.
OLD = " 7/12/2024  8:13 AM"
NEW = "12/14/2026 12:41 PM"


def small_rcw() -> FakeCode:
    """Two titles, three chapters, the 15.14/15.140 pair among them."""
    return FakeCode(
        "RCW",
        "December 9, 2026",
        {
            "15": {
                "15.14": [("15.14.010", "Definitions.")],
                "15.140": [("15.140.010", "Intent."), ("15.140.020", "Definitions.")],
            },
            "9A": {"9A.04": [("9A.04.010", "Title.")]},
        },
    )


def small_wac() -> FakeCode:
    """One title, two chapters."""
    return FakeCode(
        "WAC",
        "November 18, 2026",
        {"314": {"314-55": [("314-55-005", "Purpose.")], "314-01": [("314-01-005", "Purpose.")]}},
        issue="26-24",
    )
