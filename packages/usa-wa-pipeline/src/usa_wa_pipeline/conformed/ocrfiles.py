"""The conformed RCW and WAC index (#761, spec § Dataset contracts): the P1 datasets.

Pure over the staged rows of one code's newest complete snapshot
(:mod:`usa_wa_pipeline.staging.ocrfiles`), one builder per dataset, the same for both codes:
``statute_*`` from ``stg_statute_*``, ``code_*`` from ``stg_code_*``.

- **Chapters that built:** ``current``, or ``fell-back`` (its newest wire that parses). Which
  published chapters that leaves out, and why, is :mod:`.published_chapters`'s to say. A
  chapter that never parsed, or was settled absent, is left out (spec § How the gates apply);
  the staging warns make each loud. So is a ``leftover``, a chapter its title's digest doesn't
  name (spec § Snapshots): not in the code, so counted in staging and quiet.
- **Current sections only:** a retired row (``Repealed.`` and the rest) stays in staging for
  P3. A cite a digest lists twice keeps its first place: a section amended more than once
  prints once per version, so its caption then names one amendment only. The staging warn is loud
  only when more than one version lacks its ``(as amended by …)`` mark, or one repeats.
- **Counts from what is kept:** ``section_count``, ``chapter_count``. A listed chapter with no
  current section is published with 0.
- **Two dates** (the owner's stamping, 2026-12-22): ``currency_date`` the snapshot's,
  ``wire_currency_date`` the publication of the wire a chapter's rows were read from.
- **The bytes read:** ``wire_sha256`` on chapters and titles, the raw object each was read
  from (``resource_id`` resolves to the newest wire, which an older snapshot didn't read). A
  section's is its chapter's.
- **Publications:** every currency date observed; only the code's carry a WSR issue.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from usa_wa_adapter_legislature.ocrfiles.snapshot import VERDICT_CURRENT, VERDICT_FELL_BACK
from usa_wa_pipeline.staging.common import PROVENANCE_SCHEMA

#: The chapter verdicts that publish: the rest are counted in staging, never published.
BUILT = (VERDICT_CURRENT, VERDICT_FELL_BACK)

SECTION_SCHEMA = {
    "section_key": "VARCHAR",
    "chapter_key": "VARCHAR",
    "title_key": "VARCHAR",
    "cite": "VARCHAR",
    "caption": "VARCHAR",
    "ordinal": "BIGINT",
    "currency_date": "DATE",
    "wire_currency_date": "DATE",
    "source_url": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
CHAPTER_SCHEMA = {
    "chapter_key": "VARCHAR",
    "title_key": "VARCHAR",
    "chapter": "VARCHAR",
    "caption": "VARCHAR",
    "section_count": "BIGINT",
    "digest_modified": "TIMESTAMP",
    "currency_date": "DATE",
    "wire_currency_date": "DATE",
    "source_url": "VARCHAR",
    "wire_sha256": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
TITLE_SCHEMA = {
    "title_key": "VARCHAR",
    "title": "VARCHAR",
    "caption": "VARCHAR",
    "chapter_count": "BIGINT",
    "currency_date": "DATE",
    "source_url": "VARCHAR",
    "wire_sha256": "VARCHAR",
    **PROVENANCE_SCHEMA,
}
STATUTE_PUBLICATION_SCHEMA = {
    "currency_date": "DATE",
    "first_seen": "TIMESTAMP",
    "last_modified": "TIMESTAMP",
    **PROVENANCE_SCHEMA,
}
CODE_PUBLICATION_SCHEMA = {
    "currency_date": "DATE",
    "wsr_issue": "VARCHAR",
    "first_seen": "TIMESTAMP",
    "last_modified": "TIMESTAMP",
    **PROVENANCE_SCHEMA,
}

Row = dict[str, Any]


def _project(row: Mapping[str, Any], schema: Mapping[str, str], **values: Any) -> Row:
    return {column: values[column] if column in values else row[column] for column in schema}


def _built(chapters: list[Row]) -> list[Row]:
    return [c for c in chapters if c["status"] in BUILT]


def section_rows(sections: list[Row], chapters: list[Row]) -> list[Row]:
    """Each built chapter's current sections, in legal order; a repeated cite once."""
    built = {c["chapter_key"] for c in _built(chapters)}
    rows: dict[str, Row] = {}
    for section in sorted(sections, key=lambda s: (s["chapter_key"], s["ordinal"])):
        if section["retired"] is not None or section["chapter_key"] not in built:
            continue
        rows.setdefault(section["section_key"], _project(section, SECTION_SCHEMA))
    return list(rows.values())


def chapter_rows(chapters: list[Row], sections: list[Row]) -> list[Row]:
    """Each built chapter, with its current sections counted."""
    counts = Counter(s["chapter_key"] for s in section_rows(sections, chapters))
    return [
        _project(c, CHAPTER_SCHEMA, section_count=counts[c["chapter_key"]])
        for c in sorted(_built(chapters), key=lambda c: c["chapter_key"])
    ]


def title_rows(titles: list[Row], chapters: list[Row]) -> list[Row]:
    """Each title, with its built chapters counted."""
    counts = Counter(c["title_key"] for c in _built(chapters))
    return [
        _project(t, TITLE_SCHEMA, chapter_count=counts[t["title_key"]])
        for t in sorted(titles, key=lambda t: t["title_key"])
    ]


def publication_rows(publications: list[Row], schema: Mapping[str, str]) -> list[Row]:
    """Every currency date observed, in ``schema``'s columns (the code's has its issue)."""
    return [_project(p, schema) for p in sorted(publications, key=lambda p: p["currency_date"])]
