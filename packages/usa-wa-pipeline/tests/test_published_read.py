"""What the catalog last published of a dataset, read back by the build (#761 PR D)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from usa_wa_pipeline.published_read import PublishedRows, latest_published

VERSION = "v20261224T080500Z-aaaaaa"


def publish(root: Path, dataset: str, text: str, version: str = VERSION) -> None:
    """One dataset's version, written and listed as the publisher does."""
    path = root / dataset / version
    path.mkdir(parents=True)
    (path / "data.csv").write_text(text)
    catalog = root / "catalog.json"
    listed = json.loads(catalog.read_text())["datasets"] if catalog.is_file() else []
    listed = [d for d in listed if d["name"] != dataset]
    catalog.write_text(
        json.dumps({"datasets": [*listed, {"name": dataset, "latest_version": version}]})
    )


@pytest.fixture(autouse=True)
def _root(tmp_path, monkeypatch):
    monkeypatch.setenv("USA_WA_DATASETS_ROOT", str(tmp_path))
    monkeypatch.delenv("USA_WA_PIPELINE_HERMETIC", raising=False)


def test_the_listed_version_is_read(tmp_path) -> None:
    publish(tmp_path, "statute_chapters", "chapter_key,caption\nrcw:1.04,OLD\n", "v1")
    publish(tmp_path, "statute_chapters", 'chapter_key,caption\nrcw:1.08,"A, B"\n')
    assert latest_published("statute_chapters") == PublishedRows(
        VERSION, [{"chapter_key": "rcw:1.08", "caption": "A, B"}]
    )


def test_nothing_published_is_none(tmp_path) -> None:
    assert latest_published("statute_chapters") is None  # no catalog
    publish(tmp_path, "persons", "entity_id\nx\n")
    assert latest_published("statute_chapters") is None  # not in it


def test_a_listed_version_with_no_bytes_is_unread_not_unpublished(tmp_path) -> None:
    """The publisher tolerates a catalog restored without its tree; the reader says so."""
    publish(tmp_path, "statute_chapters", "chapter_key\nrcw:1.04\n")
    (tmp_path / "statute_chapters" / VERSION / "data.csv").unlink()
    assert latest_published("statute_chapters") == PublishedRows(VERSION, None)


def test_a_hermetic_build_reads_no_catalog(tmp_path, monkeypatch) -> None:
    """The commit gate runs beside production's catalog over an empty raw store."""
    publish(tmp_path, "statute_chapters", "chapter_key\nrcw:1.04\n")
    monkeypatch.setenv("USA_WA_PIPELINE_HERMETIC", "1")
    assert latest_published("statute_chapters") is None


def test_the_default_root_is_the_publishers(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("USA_WA_DATASETS_ROOT")
    monkeypatch.chdir(tmp_path)
    publish(tmp_path / "data" / "datasets", "statute_chapters", "chapter_key\nrcw:1.04\n")
    assert latest_published("statute_chapters").rows == [{"chapter_key": "rcw:1.04"}]
