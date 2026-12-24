"""The published tree's size, watched (#670 D7): real bytes, and a limit that is reported."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from usa_wa_pipeline import datasets_size


def _version(root: Path, name: str, version: str, size: int) -> Path:
    directory = root / name / version
    directory.mkdir(parents=True)
    (directory / "data.csv").write_bytes(b"x" * size)
    return directory


@pytest.fixture
def root(tmp_path) -> Path:
    """300 bytes in three versions of two datasets, one file of them in two versions."""
    root = tmp_path / "datasets"
    first = _version(root, "bills", "v1", 100)
    _version(root, "bills", "v2", 50)
    os.link(first / "data.csv", root / "bills" / "v2" / "data-2023-24.csv")
    _version(root, "persons", "v1", 150)
    return root


def test_a_file_that_versions_share_is_counted_once(root) -> None:
    result = datasets_size.measure(root, limit=1_000)
    assert result.outcome == "ok"
    assert result.counters == {
        "bytes": 300,
        "limit_bytes": 1_000,
        "datasets": 2,
        "versions": 3,
        "largest": {"bills": 150, "persons": 150},
    }


def test_at_the_limit_is_within_it(root) -> None:
    assert datasets_size.measure(root, limit=300).outcome == "ok"


def test_past_the_limit_is_reported(root, caplog) -> None:
    result = datasets_size.measure(root, limit=299)
    assert result.outcome == "degraded"
    assert result.resolved_exit_code() == 4
    assert result.counters["bytes"] == 300
    assert "PIPELINE-PUBLICATION.md" in result.counters["over_limit"]
    assert "datasets_size_over_limit" in [r.message for r in caplog.records]


def test_only_the_largest_are_named(tmp_path) -> None:
    for n in range(1, 8):
        _version(tmp_path, f"d{n}", "v1", n)
    largest = datasets_size.measure(tmp_path, limit=1_000).counters["largest"]
    assert list(largest.items()) == [("d7", 7), ("d6", 6), ("d5", 5), ("d4", 4), ("d3", 3)]


def test_the_publishers_leftovers_take_space_and_are_no_version(root) -> None:
    _version(root, ".tmp-bills-0a1b", "x", 40)
    (root / "catalog.json").write_bytes(b"x" * 10)
    counters = datasets_size.measure(root, limit=1_000).counters
    assert (counters["bytes"], counters["versions"], counters["datasets"]) == (350, 3, 2)


def test_a_link_out_of_the_tree_is_not_followed(tmp_path, root) -> None:
    (tmp_path / "big").write_bytes(b"x" * 9_000)
    (root / "persons" / "v1" / "link").symlink_to(tmp_path / "big")
    assert datasets_size.measure(root, limit=1_000).outcome == "ok"


def test_a_file_gone_while_it_is_measured_is_passed_over(root, monkeypatch) -> None:
    real = os.walk

    def walk(*args, **kwargs):
        for directory, dirs, files in real(*args, **kwargs):
            yield directory, dirs, [*files, "gone.csv"]

    monkeypatch.setattr(datasets_size.os, "walk", walk)
    assert datasets_size.measure(root, limit=1_000).counters["bytes"] == 300


def test_the_limit_is_the_owners() -> None:
    """2 GiB (D7, 2026-12-24). The pruner lowers it."""
    assert datasets_size.LIMIT_BYTES == 2 * 1024**3


@pytest.mark.parametrize("given", ["env", "flag"])
def test_main_measures_the_published_tree(root, monkeypatch, capsys, given) -> None:
    monkeypatch.setenv("USA_WA_JOB_LEDGER", "0")
    monkeypatch.setenv("USA_WA_DATASETS_ROOT", str(root if given == "env" else root / "nowhere"))
    assert datasets_size.main(["--root", str(root)] if given == "flag" else []) == 0
    assert "bytes=300" in capsys.readouterr().out


def test_no_tree_at_all_is_a_failure(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("USA_WA_JOB_LEDGER", "0")
    assert datasets_size.main(["--root", str(tmp_path / "nowhere")]) == 1
