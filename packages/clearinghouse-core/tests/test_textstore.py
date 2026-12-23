"""The compressed text store (#748): :class:`RawStore`'s layout, manifests and rules, its
objects gzipped on disk under the sha256 of the bytes as served."""

import gzip
import hashlib
import json

import pytest

from clearinghouse_core.rawstore import RawStore, verify_store
from clearinghouse_core.textstore import TEXT_ROOT_ENV, TextStore, get_text_root

#: Not UTF-8: the 1991-92 files are ``windows-1252``.
BODY = b"<html>\x93AN ACT Relating to text\x94</html>" * 20
SHA = hashlib.sha256(BODY).hexdigest()


@pytest.fixture
def store(tmp_path) -> TextStore:
    return TextStore(tmp_path, "src-a")


def _record(store: RawStore, *bodies: bytes) -> None:
    run = store.open_run()
    for i, body in enumerate(bodies):
        run.record(f"r{i}", body, url="u")
    run.close()


def test_the_root_is_its_own_not_the_raw_stores(monkeypatch) -> None:
    monkeypatch.delenv(TEXT_ROOT_ENV, raising=False)
    assert TEXT_ROOT_ENV == "USA_WA_TEXT_ROOT"
    assert str(get_text_root()) == "text"
    monkeypatch.setenv(TEXT_ROOT_ENV, "/srv/text")
    assert str(get_text_root()) == "/srv/text"


def test_an_object_is_compressed_under_the_hash_of_the_bytes_served(store) -> None:
    assert store.put_object(BODY) == (SHA, True)
    path = store.object_path(SHA)
    assert path == store.objects_dir / SHA[:2] / f"{SHA}.gz"
    assert len(path.read_bytes()) < len(BODY)
    assert gzip.decompress(path.read_bytes()) == BODY
    assert store.read_object(SHA) == BODY


def test_the_same_bytes_are_stored_once_and_compress_the_same(store, tmp_path) -> None:
    store.put_object(BODY)
    assert store.put_object(BODY) == (SHA, False)
    other = TextStore(tmp_path / "again", "src-a")
    other.put_object(BODY)
    assert other.object_path(SHA).read_bytes() == store.object_path(SHA).read_bytes()


def test_manifests_and_the_index_name_the_uncompressed_bytes(store) -> None:
    _record(store, BODY)
    [manifest] = store.manifest_paths()
    [entry] = json.loads(manifest.read_text())["entries"]
    assert (entry["sha256"], entry["bytes"]) == (SHA, len(BODY))
    assert store.latest()["r0"]["sha256"] == SHA


def test_the_raw_store_reads_its_objects_the_same_way(tmp_path) -> None:
    raw = RawStore(tmp_path, "src-a")
    raw.put_object(BODY)
    assert raw.read_object(SHA) == BODY
    assert raw.object_path(SHA).read_bytes() == BODY


def test_verify_reads_through_the_compression(store, tmp_path) -> None:
    _record(store, BODY, b"second")
    result = verify_store(tmp_path, store_class=TextStore)
    assert result.clean
    assert (result.objects_verified, result.bytes_verified) == (2, len(BODY) + len(b"second"))


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(lambda raw: gzip.compress(b"other bytes"), id="other-content"),
        pytest.param(lambda raw: raw[: len(raw) // 2], id="truncated"),
        pytest.param(lambda raw: b"not gzip at all", id="not-gzip"),
        pytest.param(lambda raw: raw[:20] + b"\x00\xff\x00\xff" + raw[24:], id="flipped"),
        pytest.param(lambda raw: b"", id="empty"),
    ],
)
def test_a_damaged_object_is_a_mismatch_not_a_crash(store, tmp_path, damage) -> None:
    _record(store, BODY)
    path = store.object_path(SHA)
    path.write_bytes(damage(path.read_bytes()))
    result = verify_store(tmp_path, store_class=TextStore)
    assert result.mismatched == [SHA]
    assert result.missing == []


def test_a_missing_object_is_reported(store, tmp_path) -> None:
    _record(store, BODY)
    store.object_path(SHA).unlink()
    assert verify_store(tmp_path, store_class=TextStore).missing == [SHA]
