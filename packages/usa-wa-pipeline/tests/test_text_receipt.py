"""The nightly's receipt step (#748, spec § The receipt): keep the last good one.

The publisher refuses every dataset when one falls below its floor, so a bad receipt must not
empty this one: the build reads a copy, replaced only by a receipt that knows at least as much.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from clearinghouse_core.receipt import StoreReceipt, read_receipt, write_receipt
from usa_wa_pipeline import text_receipt

SHA = "a" * 64


def _receipt(objects: int = 2, *, bucket: str = "a-bucket", run: str = "r1") -> StoreReceipt:
    return StoreReceipt(bucket, "2026-12-26T10:20:00Z", objects, {"usa_wa_bill_text": {run: []}})


@pytest.fixture
def paths(tmp_path: Path) -> tuple[Path, Path]:
    """The backup's receipt, and the pipeline's copy: neither exists yet."""
    (tmp_path / "receipts").mkdir()
    (tmp_path / "data").mkdir()
    return tmp_path / "receipts" / "text.json", tmp_path / "data" / "text-receipt.json"


def test_the_first_receipt_is_kept(paths) -> None:
    published, kept = paths
    write_receipt(published, _receipt())
    result = text_receipt.adopt(published, kept)
    assert result.outcome == "ok"
    assert read_receipt(kept) == _receipt()
    assert result.counters["using"] == "new"
    assert result.counters["objects"] == 2
    assert "copy_unreadable" not in result.counters  # there was none to read


@pytest.mark.parametrize("objects", [2, 3])
def test_a_receipt_that_knows_as_much_or_more_replaces_the_copy(paths, objects) -> None:
    published, kept = paths
    write_receipt(kept, _receipt())
    write_receipt(published, _receipt(objects, run="r2"))
    assert text_receipt.adopt(published, kept).outcome == "ok"
    assert read_receipt(kept) == _receipt(objects, run="r2")


def test_a_receipt_that_knows_less_is_refused_and_the_night_is_degraded(paths) -> None:
    published, kept = paths
    write_receipt(kept, _receipt(3))
    write_receipt(published, _receipt(2))
    result = text_receipt.adopt(published, kept)
    assert (result.outcome, result.resolved_exit_code()) == ("degraded", 4)
    assert result.counters["using"] == "copy"
    assert "2" in result.counters["refused"] and "3" in result.counters["refused"]
    assert read_receipt(kept) == _receipt(3)


def test_a_missing_receipt_leaves_the_copy_in_use(paths) -> None:
    published, kept = paths
    write_receipt(kept, _receipt())
    result = text_receipt.adopt(published, kept)
    assert (result.outcome, result.counters["using"]) == ("degraded", "copy")
    assert read_receipt(kept) == _receipt()


def test_an_unreadable_receipt_leaves_the_copy_in_use(paths) -> None:
    published, kept = paths
    write_receipt(kept, _receipt())
    published.write_text("{")
    result = text_receipt.adopt(published, kept)
    assert (result.outcome, result.counters["using"]) == ("degraded", "copy")
    assert read_receipt(kept) == _receipt()


def test_a_receipt_that_is_a_link_is_refused(paths, tmp_path) -> None:
    """The backup's user writes that directory: it can't aim the pipeline at another file."""
    published, kept = paths
    write_receipt(tmp_path / "elsewhere.json", _receipt())
    os.symlink(tmp_path / "elsewhere.json", published)
    assert text_receipt.adopt(published, kept).outcome == "degraded"
    assert not kept.exists()


def test_neither_receipt_nor_copy_is_degraded_and_confirms_nothing(paths) -> None:
    published, kept = paths
    result = text_receipt.adopt(published, kept)
    assert (result.outcome, result.counters["using"]) == ("degraded", "none")


def test_a_damaged_copy_is_replaced(paths) -> None:
    published, kept = paths
    kept.write_text("not a receipt")
    write_receipt(published, _receipt())
    result = text_receipt.adopt(published, kept)
    assert result.outcome == "ok"
    assert "copy_unreadable" in result.counters
    assert read_receipt(kept) == _receipt()


def test_the_copy_sits_beside_the_build(monkeypatch, tmp_path) -> None:
    """One location for the step and the model, and a scratch build has its own."""
    monkeypatch.setenv("USA_WA_PIPELINE_DB", str(tmp_path / "scratch.duckdb"))
    assert text_receipt.kept_path() == tmp_path / "text-receipt.json"
    assert text_receipt.kept_path("elsewhere/p.duckdb") == Path("elsewhere/text-receipt.json")


def test_the_model_reads_the_copy_or_nothing(monkeypatch, tmp_path) -> None:
    """No copy, or a damaged one: nothing is confirmed, and the build stands."""
    monkeypatch.setenv("USA_WA_PIPELINE_DB", str(tmp_path / "scratch.duckdb"))
    assert text_receipt.kept_receipt() is None
    (tmp_path / "text-receipt.json").write_text("{")
    assert text_receipt.kept_receipt() is None
    write_receipt(tmp_path / "text-receipt.json", _receipt())
    assert text_receipt.kept_receipt() == _receipt()


def test_the_job_reads_the_receipts_directory(paths, monkeypatch, capsys) -> None:
    published, kept = paths
    write_receipt(published, _receipt())
    monkeypatch.setenv("USA_WA_RECEIPTS_DIR", str(published.parent))
    monkeypatch.setenv("USA_WA_JOB_LEDGER", "0")
    args = ["--db", str(kept.parent / "pipeline.duckdb"), "--json"]
    assert text_receipt.main(args) == 0
    assert read_receipt(kept) == _receipt()
    published.unlink()
    assert text_receipt.main(args) == 4
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])
