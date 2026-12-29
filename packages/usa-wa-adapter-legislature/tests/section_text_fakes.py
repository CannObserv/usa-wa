"""Fakes for the section-text harvest (#762): the WAC or the RCW as the nightly refresh leaves it
in the raw store, and the file server's own chapter directories, which print a date at the UTC
offset in force when they are asked."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar
from urllib.parse import quote, unquote

import httpx
from bill_text_fakes import FakeFileServer, ServedFile
from ocrfiles_fakes import ORIGIN, _digest, _dir_line, _listing

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import CODE, STATUTE, OcrCode
from usa_wa_adapter_legislature.ocrfiles.resources import (
    chapter_digest_id,
    publish_id,
    root_id,
    title_digest_id,
    title_listing_id,
)
from usa_wa_common.legislative_calendar import SITE_TZ

#: When a file last changed unless told otherwise: a July day, printed an hour early in winter.
WRITTEN = datetime(2024, 7, 12, 15, 18, 40, tzinfo=UTC)


def page(cite: str, text: str = "A rule.") -> bytes:
    """A section's page, served whole."""
    return f"<html><body><h1>WAC {cite}</h1>{text}</body></html>\r\n".encode()


def printed(at: datetime, asked: datetime) -> str:
    """``at`` as the server's listing prints it when asked at ``asked``."""
    offset = asked.astimezone(SITE_TZ).utcoffset()
    return (at.astimezone(UTC) + offset).strftime("%m/%d/%Y %I:%M %p")


@dataclass
class FakeWac(FakeFileServer):
    """Title directories the raw store holds and chapter directories the server lists."""

    code: ClassVar[OcrCode] = CODE
    #: What stands between a cite's parts.
    sep: ClassVar[str] = "-"

    #: chapter → cite → its file.
    chapters: dict[str, dict[str, ServedFile]] = field(default_factory=dict)
    #: Sections each digest lists as current beside those with a file.
    no_file: dict[str, list[str]] = field(default_factory=dict)
    #: A directory's date, where it isn't its newest file's.
    dated: dict[str, datetime] = field(default_factory=dict)
    #: More lines a chapter's directory prints, as names.
    strays: dict[str, list[str]] = field(default_factory=dict)
    #: Directories the title's listing names and its digest doesn't.
    leftovers: set[str] = field(default_factory=set)
    #: Directories answered with this in place of their listing: a status, a body,
    #: or an error to raise.
    broken: dict[str, int | bytes | Exception] = field(default_factory=dict)
    now: datetime = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
    #: The other code on the same server.
    beside: FakeWac | None = None

    def write(
        self, cite: str, body: bytes | None = None, *, at: datetime = WRITTEN, **over
    ) -> ServedFile:
        """Write a section's file, as the publication at ``at`` would."""
        chapter = cite.rsplit(self.sep, 1)[0]
        served = ServedFile(page(cite) if body is None else body, at, **over)
        self.chapters.setdefault(chapter, {})[cite] = served
        self.files[self.path(cite)] = served
        return served

    def drop(self, cite: str) -> None:
        """Take a repealed section's file away."""
        del self.chapters[cite.rsplit(self.sep, 1)[0]][cite]
        del self.files[self.path(cite)]

    @classmethod
    def directory(cls, chapter: str) -> str:
        """A chapter's directory, as a path."""
        label, (title, rest) = cls.code.label, chapter.split(cls.sep)
        return f"/Law/{label}/{label}  {title}  TITLE/{label}  {title} {cls.sep} {rest}  CHAPTER/"

    @classmethod
    def path(cls, cite: str) -> str:
        """A section's file, as a path."""
        chapter, section = cite.rsplit(cls.sep, 1)
        title, rest = chapter.split(cls.sep)
        name = f"{cls.code.label}  {title} {cls.sep} {rest} {cls.sep}{section}.htm"
        return f"{cls.directory(chapter)}{name}"

    def changed(self, chapter: str) -> datetime:
        """The directory's date: its newest file's, unless :attr:`dated` says else."""
        newest = max((f.modified for f in self.chapters[chapter].values()), default=WRITTEN)
        return self.dated.get(chapter, newest)

    def hold_index(self, root: Path, *, at: datetime, currency: str = "December 2, 2026") -> None:
        """Record what a nightly refresh at ``at`` would: the publication, the root, and every
        title's listing and digest and chapter's digest."""
        cite, label = self.code.cite, self.code.label
        titles: dict[str, list[str]] = {}
        for chapter in self.chapters:
            titles.setdefault(chapter.split(self.sep)[0], []).append(chapter)
        run = RawStore(root, self.code.slug).open_run(at.strftime("%Y%m%dT%H%M%S-000000"))

        def hold(rid: str, body: bytes, path: str) -> None:
            run.record(rid, body, url=f"{ORIGIN}{quote(path)}", fetched_at=at)

        info = f"<SearchBase><CurrencyDate>{currency}</CurrencyDate><Issue>27-01</Issue>"
        hold(publish_id(cite), f"{info}</SearchBase>".encode(), "/Law/LawPublishInfo/x.xml")
        base = f"/Law/{label}/"
        old = printed(WRITTEN, at)
        lines = [
            _dir_line(old, f"{base}{label}  {t}  TITLE/", f"{label}  {t}  TITLE") for t in titles
        ]
        hold(root_id(cite), _listing(base, lines), base)
        for title, chapters in titles.items():
            home = f"{base}{label}  {title}  TITLE/"
            digest = f"{label}  {title}   TITLE"
            newest = max(self.changed(c) for c in chapters)
            lines = [_dir_line(printed(newest, at), f"{home}{digest}/", digest)]
            for chapter in chapters:
                directory = self.directory(chapter)
                name = directory.removesuffix("/").rpartition("/")[2]
                lines.append(_dir_line(printed(self.changed(chapter), at), directory, name))
                rows = [(c, "Purpose.") for c in self.chapters[chapter]]
                rows += [(c, "No file.") for c in self.no_file.get(chapter, [])]
                hold(
                    chapter_digest_id(cite, chapter),
                    _digest(label, "Chapter", chapter, "A CHAPTER", rows),
                    f"{directory}{name}.htm",
                )
            hold(title_listing_id(cite, title), _listing(home, lines), home)
            rows = [(c, f"Chapter {c}.") for c in chapters if c not in self.leftovers]
            hold(
                title_digest_id(cite, title),
                _digest(label, "Title", title, "A TITLE", rows),
                f"{home}{digest}/{digest}.htm",
            )
        run.close()

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.raw_path.decode())
        if self.beside is not None and not path.startswith(f"/Law/{self.code.label}/"):
            return self.beside.handler(request)
        if not path.endswith("/"):
            return super().handler(request)
        self.requests.append(request)
        assert "if-modified-since" not in request.headers, "a listing has no date to send"
        chapter = next((c for c in self.chapters if self.directory(c) == path), None)
        broken = self.broken.get(chapter)
        if chapter is None:
            return httpx.Response(404)
        if isinstance(broken, Exception):
            raise broken
        if isinstance(broken, int):
            return httpx.Response(broken)
        if broken is not None:
            return httpx.Response(200, content=broken)
        name = path.removesuffix("/").rpartition("/")[2]
        lines = [self._file_line(self.changed(chapter), 900, f"{path}{name}.htm")]
        lines += [
            self._file_line(served.modified, len(served.body), self.path(cite))
            for cite, served in self.chapters[chapter].items()
        ]
        lines += [
            self._file_line(WRITTEN, 5, f"{path}{stray}") for stray in self.strays.get(chapter, [])
        ]
        return httpx.Response(200, content=_listing(path, lines))

    def _file_line(self, at: datetime, size: int, path: str) -> str:
        name = path.rpartition("/")[2]
        return f'{printed(at, self.now)}  {size} <A HREF="{quote(path)}">{name}</A><br>'

    def asked(self) -> list[str]:
        """Every request since :meth:`forget`, in order: a chapter for its listing, a cite for a
        section's file."""
        chapters = {self.directory(c): c for c in self.chapters}
        cites = {self.path(cite): cite for files in self.chapters.values() for cite in files}
        return [chapters.get(p) or cites.get(p) or p for p in self.paths()]

    def forget(self) -> None:
        """Start the count of requests again."""
        self.requests.clear()


@dataclass
class FakeRcw(FakeWac):
    """The same, for the RCW."""

    code: ClassVar[OcrCode] = STATUTE
    sep: ClassVar[str] = "."
