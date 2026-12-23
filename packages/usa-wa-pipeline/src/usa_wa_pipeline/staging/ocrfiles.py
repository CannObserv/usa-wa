"""OCR staging (#761, spec § P1): each code's newest complete snapshot → rows.

The Code Reviser's RCW (``statute``) and WAC (``code``) index, from the wires the Phase A
harvest (``usa_wa_adapter_legislature.ocrfiles.raw_harvest``) records. Four builders per code,
one per staging model (``stg_statute_*``, ``stg_code_*``): titles, chapters, sections and
publications.

**Which snapshot.** :meth:`~usa_wa_adapter_legislature.ocrfiles.snapshot.CodeState.newest_complete`,
the harvest's own completeness rules (spec § Snapshots): a published version is one complete
snapshot at one currency date, and the previous one stands until the next completes. Before
any is complete, titles, chapters and sections stage nothing.

**Every listed digest stages, with its verdict** (``status`` on a chapter, ``digest_status``
on a title):

- ``current``;
- ``fell-back``, built from its newest wire that parses (spec § How the gates apply): a chapter
  whose newest answers don't read; or one its title's digest lists as current that answers 404,
  or that the title's listing left out;
- ``never-parsed``, a chapter with no such wire;
- ``absent``, answered 404 in two runs with none to stand in;
- ``leftover``, a chapter its title's digest doesn't name, or heads as formerly codified, so not
  in the code (spec § Snapshots): counted here, its ``resource_id`` the title digest that says so.

The conformed models build the first two only; the dbt tests make ``fell-back``,
``never-parsed`` and ``absent`` loud. A chapter only its title's digest names has no file to
fetch: the title names it (``unlisted_chapters``), which warns too, and with no page held it
stages no row.

**For the gate on published chapters** (``conformed.published_chapters``): ``digest_decides``,
whether a title's digest may say which chapters are in the code and its every row read;
``listed_current``, whether it lists the chapter as current law; ``digest_rows``, the rows of any
kind on the chapter's page.

**Two dates on a chapter and its sections** (the owner's stamping, 2026-12-22):
``currency_date`` is the snapshot's; ``wire_currency_date`` is the publication of the wire the
row was read from, the snapshot's own unless the chapter fell back.

**Retired rows stay in staging** (``Repealed.`` and the rest, and the WAC's formerly-codified
block): ``retired`` names why, for P3. Keys are the citation prefix and the cite as printed,
whitespace removed (spec § Entities and identity). The digest's own cite and its rows that fit
no shape are carried (``digest_cite``; ``unread_rows``, any of which warns,
``unread_after_list``, those past the current list, and ``note_rows``, the list's editorial and
blank rows, which are no section), never dropped silently (CR 57).

**The bytes read.** ``source`` + ``resource_id`` resolve through ``stg_raw_fetches`` to a
resource's newest wire, but an older snapshot (the newer one incomplete) reads older bytes:
``wire_sha256`` names the raw object each row was read from.

A code's snapshot is built once per set of manifests, shared by the four builders; the dbt
binders pass :func:`pinned`, so every model of one build reads the same set.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from clearinghouse_core.rawstore import RawStore
from usa_wa_adapter_legislature.ocrfiles.coverage import OCR_CODE_BY_CITE, OcrCode
from usa_wa_adapter_legislature.ocrfiles.digest import Digest, parse_digest
from usa_wa_adapter_legislature.ocrfiles.resources import (
    publish_id,
    title_digest_id,
    title_listing_id,
)
from usa_wa_adapter_legislature.ocrfiles.snapshot import (
    VERDICT_CURRENT,
    VERDICT_FELL_BACK,
    VERDICT_LEFTOVER,
    Assessment,
    CodeState,
    Member,
)
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA, provenance

TITLE_SCHEMA = {
    "title_key": "VARCHAR",
    "title": "VARCHAR",
    "caption": "VARCHAR",
    "digest_status": "VARCHAR",
    "digest_decides": "BOOLEAN",
    "unlisted_chapters": "VARCHAR",
    "currency_date": "DATE",
    "source_url": "VARCHAR",
    "wire_sha256": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
CHAPTER_SCHEMA = {
    "chapter_key": "VARCHAR",
    "title_key": "VARCHAR",
    "chapter": "VARCHAR",
    "caption": "VARCHAR",
    "status": "VARCHAR",
    "listed_current": "BOOLEAN",
    "digest_cite": "VARCHAR",
    "digest_rows": "BIGINT",
    "unread_rows": "BIGINT",
    "unread_after_list": "BIGINT",
    "note_rows": "BIGINT",
    "digest_modified": "TIMESTAMP",
    "currency_date": "DATE",
    "wire_currency_date": "DATE",
    "source_url": "VARCHAR",
    "wire_sha256": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
SECTION_SCHEMA = {
    "section_key": "VARCHAR",
    "chapter_key": "VARCHAR",
    "title_key": "VARCHAR",
    "cite": "VARCHAR",
    "caption": "VARCHAR",
    "ordinal": "BIGINT",
    "retired": "VARCHAR",
    "currency_date": "DATE",
    "wire_currency_date": "DATE",
    "source_url": "VARCHAR",
    "wire_sha256": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
PUBLICATION_SCHEMA = {
    "currency_date": "DATE",
    "wsr_issue": "VARCHAR",
    "first_seen": "TIMESTAMP",
    "last_modified": "TIMESTAMP",
    **PROVENANCE_SCHEMA,
}

_STAMP = "%Y-%m-%dT%H:%M:%S.%fZ"


@dataclass(frozen=True)
class Staged:
    """One code's four staging tables."""

    titles: list[dict[str, Any]]
    chapters: list[dict[str, Any]]
    sections: list[dict[str, Any]]
    publications: list[dict[str, Any]]


def key(code: OcrCode, cite: str) -> str:
    """``rcw:69.50.4011``: the citation prefix and the cite, whitespace removed."""
    return f"{code.cite}:{''.join(cite.split())}"


Manifests = tuple[Path, ...]


def title_rows(
    store: RawStore, code: OcrCode, *, manifests: Manifests | None = None
) -> list[dict[str, Any]]:
    """The snapshot's titles: one per title its root listing names."""
    return stage(store, code, manifests=manifests).titles


def chapter_rows(
    store: RawStore, code: OcrCode, *, manifests: Manifests | None = None
) -> list[dict[str, Any]]:
    """The snapshot's chapters: one per chapter its title listings name, with its verdict."""
    return stage(store, code, manifests=manifests).chapters


def section_rows(
    store: RawStore, code: OcrCode, *, manifests: Manifests | None = None
) -> list[dict[str, Any]]:
    """The snapshot's digest rows, chapter by chapter in legal order, the retired kept."""
    return stage(store, code, manifests=manifests).sections


def publication_rows(
    store: RawStore, code: OcrCode, *, manifests: Manifests | None = None
) -> list[dict[str, Any]]:
    """Every currency date the store ever saw, complete or not, by its first fetch."""
    return stage(store, code, manifests=manifests).publications


_PINNED: dict[tuple[str, str], Manifests] = {}


def pinned(store: RawStore) -> Manifests:
    """The store's closed manifests as this process first saw them (PR B review).

    The four models of one code build one after another, and a harvest may close a manifest
    between two. Manifests are immutable once closed (written whole, atomically), so the dbt
    binders pass this set and every model of one ``dbt build`` (one process) stages the same
    snapshot; the next build sees what landed meanwhile."""
    return _PINNED.setdefault((str(store.root), store.source), tuple(store.manifest_paths()))


def stage(store: RawStore, code: OcrCode, *, manifests: Manifests | None = None) -> Staged:
    """The code's staging tables from ``manifests`` (default: every closed one now), built
    once per set."""
    paths = tuple(store.manifest_paths()) if manifests is None else manifests
    fingerprint = tuple((p, p.stat().st_mtime_ns) for p in paths)
    return _stage(str(store.root), store.source, code.cite, fingerprint)


@lru_cache(maxsize=4)
def _stage(root: str, source: str, cite: str, fingerprint: tuple) -> Staged:
    store = RawStore(root, source)
    paths = [path for path, _mtime in fingerprint]
    state = CodeState.load(store, OCR_CODE_BY_CITE[cite], paths)
    publications = _publications(state)
    assessment = state.newest_complete()
    if assessment is None:
        return Staged([], [], [], publications)
    builder = _Builder(state, assessment)
    return Staged(builder.titles(), builder.chapters(), builder.sections(), publications)


class _Builder:
    """Rows of one complete snapshot."""

    def __init__(self, state: CodeState, assessment: Assessment) -> None:
        self.state = state
        self.code = state.code
        self.store = state.store
        self.assessment = assessment
        self.currency = assessment.anchor.info.currency_date
        self._digests: dict[str, Digest | None] = {}

    def _digest(self, member: Member) -> Digest | None:
        if member.resource_id not in self._digests:
            wire = member.wire
            self._digests[member.resource_id] = (
                None if wire is None else parse_digest(self.state.wire(wire), self.code.label)
            )
        return self._digests[member.resource_id]

    def _source_url(self, member: Member) -> str | None:
        if member.wire is not None:
            return member.wire.url
        if member.verdict == VERDICT_LEFTOVER:  # never asked, or asked before the rule
            return None
        return self.state.history(member.resource_id).attempts[-1].url

    @staticmethod
    def _sha(member: Member | None) -> str | None:
        """The bytes read: ``resource_id`` resolves to the newest wire, which an older
        snapshot didn't read (PR B review)."""
        return member.wire.sha256 if member is not None and member.wire is not None else None

    def _wire_currency(self, member: Member) -> date | None:
        if member.verdict not in (VERDICT_CURRENT, VERDICT_FELL_BACK):
            return None
        anchor = member.wire_anchor
        return None if anchor is None else anchor.info.currency_date

    def _chapters(self) -> Iterator[Member]:
        return (m for m in self.assessment.members if m.chapter is not None)

    def titles(self) -> list[dict[str, Any]]:
        digests = {m.title: m for m in self.assessment.members if m.chapter is None}
        rows = []
        for title, _entry in self.assessment.titles:
            member = digests.get(title)
            read = self._digest(member) if member is not None else None
            rid = member.resource_id if member else title_listing_id(self.code.cite, title)
            rows.append(
                {
                    "title_key": key(self.code, title),
                    "title": title,
                    "caption": read.caption if read else None,
                    "digest_status": member.verdict if member else None,
                    "digest_decides": title in self.assessment.decided,
                    "unlisted_chapters": " ".join(self.assessment.unlisted.get(title, ())) or None,
                    "currency_date": self.currency,
                    "source_url": member.wire.url if member and member.wire else None,
                    "wire_sha256": self._sha(member),
                    **provenance(self.store, rid),
                }
            )
        return rows

    def chapters(self) -> list[dict[str, Any]]:
        rows = []
        for member in self._chapters():
            read = self._digest(member)
            rid = member.resource_id
            if member.verdict == VERDICT_LEFTOVER:
                rid = title_digest_id(self.code.cite, member.title)
            rows.append(
                {
                    "chapter_key": key(self.code, member.chapter),
                    "title_key": key(self.code, member.title),
                    "chapter": member.chapter,
                    "caption": read.caption if read else None,
                    "status": member.verdict,
                    "listed_current": member.listed_current,
                    "digest_cite": read.cite if read else None,
                    "digest_rows": len(read.rows) if read else None,
                    "unread_rows": len(read.unread) if read else None,
                    "unread_after_list": len(read.unread_after_list) if read else None,
                    "note_rows": len(read.notes) if read else None,
                    "digest_modified": _http_date(member.wire.last_modified)
                    if member.wire
                    else None,
                    "currency_date": self.currency,
                    "wire_currency_date": self._wire_currency(member),
                    "source_url": self._source_url(member),
                    "wire_sha256": self._sha(member),
                    **provenance(self.store, rid),
                }
            )
        return rows

    def sections(self) -> list[dict[str, Any]]:
        rows = []
        for member in self._chapters():
            read = self._digest(member)
            if read is None:
                continue
            for row in read.rows:
                rows.append(
                    {
                        "section_key": key(self.code, row.cite),
                        "chapter_key": key(self.code, member.chapter),
                        "title_key": key(self.code, member.title),
                        "cite": row.cite,
                        "caption": row.caption,
                        "ordinal": row.ordinal,
                        "retired": row.retired,
                        "currency_date": self.currency,
                        "wire_currency_date": self._wire_currency(member),
                        "source_url": self._source_url(member),
                        "wire_sha256": self._sha(member),
                        **provenance(self.store, member.resource_id),
                    }
                )
        return rows


def _publications(state: CodeState) -> list[dict[str, Any]]:
    """One row per currency date, at the first fetch that showed it (spec § Dataset
    contracts): a publication seen again later is the same row."""
    rid = publish_id(state.code.cite)
    fetches = {a.fetched_at: a for a in state.history(rid).attempts}
    rows: dict[date, dict[str, Any]] = {}
    for anchor in state.anchors():
        if anchor.info.currency_date in rows:
            continue
        fetch = fetches.get(anchor.at)
        rows[anchor.info.currency_date] = {
            "currency_date": anchor.info.currency_date,
            "wsr_issue": anchor.info.wsr_issue,
            "first_seen": datetime.strptime(anchor.at, _STAMP),
            "last_modified": _http_date(fetch.last_modified) if fetch else None,
            **provenance(state.store, rid),
        }
    return sorted(rows.values(), key=lambda r: r["currency_date"])


def _http_date(value: str | None) -> datetime | None:
    """An HTTP date header as a naive UTC instant; ``None`` when absent or unreadable."""
    if not value:
        return None
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(UTC).replace(tzinfo=None)
