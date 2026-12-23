"""What the catalog last published of a dataset, read back by the build (#761 PR D).

A build that gates itself against the last publish reads the publisher's own tree, never the
duckdb of the night before: what subscribers hold is what a loss would take from them. Read
only, and only the listed version (``catalog.json`` promises no other).

Under ``USA_WA_PIPELINE_HERMETIC=1`` nothing was published: the commit gate builds an empty raw
store beside production's catalog, and every row would look lost.
"""

from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass

from usa_wa_pipeline.operator_read import HERMETIC_ENV
from usa_wa_pipeline.publish import datasets_root


@dataclass(frozen=True)
class PublishedRows:
    """A dataset's listed version and its rows, every value text as the CSV has it."""

    version: str
    #: ``None`` when the catalog lists the version and its file isn't there.
    rows: list[dict[str, str]] | None


def latest_published(dataset: str) -> PublishedRows | None:
    """The version of an unpartitioned ``dataset`` the catalog lists; ``None`` when it lists
    none, or in a hermetic build."""
    if os.environ.get(HERMETIC_ENV) == "1":
        return None
    root = datasets_root(None)
    catalog = root / "catalog.json"
    if not catalog.is_file():
        return None
    listed = {d["name"]: d["latest_version"] for d in json.loads(catalog.read_text())["datasets"]}
    if dataset not in listed:
        return None
    version = listed[dataset]
    path = root / dataset / version / "data.csv"
    if not path.is_file():
        return PublishedRows(version, None)
    with path.open(newline="", encoding="utf-8") as handle:
        return PublishedRows(version, list(csv.DictReader(handle)))
