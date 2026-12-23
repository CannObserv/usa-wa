"""The receipt: what one job confirms off the host, written for another job to act on (#748)."""

from __future__ import annotations

import json
import os
import stat

import pytest

from clearinghouse_core import receipt
from clearinghouse_core.receipt import (
    BadReceipt,
    StoreReceipt,
    get_receipts_dir,
    read_receipt,
    write_receipt,
)

SHA = "ab" * 32
RECEIPT = StoreReceipt(
    bucket="a-text-bucket",
    written_at="2026-12-24T10:20:00Z",
    objects=2,
    runs={"usa_wa_bill_text": {"20261223T084700-abc123": [], "20261223T133200-def456": [SHA]}},
)


def test_round_trip(tmp_path) -> None:
    path = tmp_path / "text.json"
    write_receipt(path, RECEIPT)
    assert read_receipt(path) == RECEIPT


def test_a_write_replaces_whole_and_leaves_nothing_behind(tmp_path) -> None:
    path = tmp_path / "text.json"
    path.write_text("an earlier run's, by another uid")
    write_receipt(path, RECEIPT)
    assert [p.name for p in tmp_path.iterdir()] == ["text.json"]


def test_another_user_can_read_it_whatever_the_umask(tmp_path) -> None:
    """The writer is a temporary user; the reader is not in its group."""
    path = tmp_path / "text.json"
    before = os.umask(0o077)
    try:
        write_receipt(path, RECEIPT)
    finally:
        os.umask(before)
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_a_failed_write_keeps_the_last_receipt(tmp_path, monkeypatch) -> None:
    path = tmp_path / "text.json"
    write_receipt(path, RECEIPT)

    def refuse(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(receipt.os, "replace", refuse)
    with pytest.raises(OSError, match="disk full"):
        write_receipt(path, RECEIPT)
    assert [p.name for p in tmp_path.iterdir()] == ["text.json"]
    assert read_receipt(path) == RECEIPT


def test_a_receipt_replaced_while_it_is_read_is_still_read(tmp_path, monkeypatch) -> None:
    """The backup replaces it after every run it uploads: the opened file then has no name
    left, and is whole all the same."""
    path = tmp_path / "text.json"
    write_receipt(path, RECEIPT)
    real = os.fstat

    def replaced_first(fd):
        write_receipt(path, RECEIPT)
        return real(fd)

    monkeypatch.setattr(receipt.os, "fstat", replaced_first)
    assert read_receipt(path) == RECEIPT


def test_a_missing_receipt_says_so(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        read_receipt(tmp_path / "text.json")


class TestTheReaderTrustsNothing:
    """The writer holds the directory: a link there would aim the reader, which can open
    files the writer cannot, at one of them."""

    def test_a_symlink_is_refused(self, tmp_path) -> None:
        real = tmp_path / "real.json"
        write_receipt(real, RECEIPT)
        (tmp_path / "text.json").symlink_to(real)
        with pytest.raises(BadReceipt, match="not a plain file"):
            read_receipt(tmp_path / "text.json")

    def test_a_second_hard_link_is_refused(self, tmp_path) -> None:
        real = tmp_path / "real.json"
        write_receipt(real, RECEIPT)
        os.link(real, tmp_path / "text.json")
        with pytest.raises(BadReceipt, match="not a plain file"):
            read_receipt(tmp_path / "text.json")

    def test_a_pipe_is_refused_without_waiting_for_a_writer(self, tmp_path) -> None:
        os.mkfifo(tmp_path / "text.json")
        with pytest.raises(BadReceipt, match="not a plain file"):
            read_receipt(tmp_path / "text.json")

    def test_a_directory_is_refused(self, tmp_path) -> None:
        (tmp_path / "text.json").mkdir()
        with pytest.raises(BadReceipt, match="not a plain file"):
            read_receipt(tmp_path / "text.json")

    def test_an_oversized_file_is_refused(self, tmp_path, monkeypatch) -> None:
        write_receipt(tmp_path / "text.json", RECEIPT)
        monkeypatch.setattr(receipt, "MAX_BYTES", 10)
        with pytest.raises(BadReceipt, match="bytes"):
            read_receipt(tmp_path / "text.json")

    @pytest.mark.parametrize(
        "change",
        [
            {"version": 2},
            {"bucket": "evil/../bucket"},
            {"bucket": None},
            {"objects": "2"},
            {"objects": True},
            {"objects": -1},
            {"written_at": 5},
            {"runs": []},
            {"runs": {"src": []}},
            {"runs": {"src": {"run": None}}},
            {"runs": {"src": {"run": ["not-a-sha"]}}},
        ],
    )
    def test_a_document_of_another_shape_is_refused(self, tmp_path, change) -> None:
        path = tmp_path / "text.json"
        write_receipt(path, RECEIPT)
        path.write_text(json.dumps(json.loads(path.read_text()) | change))
        with pytest.raises(BadReceipt):
            read_receipt(path)

    @pytest.mark.parametrize("body", [b"", b"{", b"[]", b"\xff\xfe", b"[" * 100_000])
    def test_a_file_that_is_not_a_receipt_is_refused(self, tmp_path, body) -> None:
        (tmp_path / "text.json").write_bytes(body)
        with pytest.raises(BadReceipt):
            read_receipt(tmp_path / "text.json")


def test_the_directory_is_the_hosts_unless_told(monkeypatch) -> None:
    monkeypatch.delenv("USA_WA_RECEIPTS_DIR", raising=False)
    assert str(get_receipts_dir()) == "/var/lib/usa-wa-receipts"
    monkeypatch.setenv("USA_WA_RECEIPTS_DIR", "/elsewhere")
    assert str(get_receipts_dir()) == "/elsewhere"
