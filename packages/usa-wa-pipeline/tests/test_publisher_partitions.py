"""Partitioned datasets (#28 D1b, S2): one ``data-<value>.csv`` resource per partition.

A dataset the size of the legislation record re-minted whole every night would write tens of
gigabytes a session. Partitioned, a new version re-writes only the partitions that moved and
hard-links the rest from the version before, so a quiet closed biennium costs no bytes.
"""

import csv
import io
import json

import duckdb
import pytest

from usa_wa_pipeline.publish import (
    ContractRelease,
    PublishedDataset,
    PublishRefused,
    contract_fingerprint,
    publish,
)

COLUMNS = ("biennium", "bill_id", "title")


def _bills() -> PublishedDataset:
    return PublishedDataset(
        "bills",
        "conformed",
        (ContractRelease("1.0.0", COLUMNS, "test baseline"),),
        min_rows=0,
        partition_by="biennium",
    )


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "pipeline.duckdb"
    con = duckdb.connect(str(path))
    con.execute("create table bills (biennium varchar, bill_id varchar, title varchar)")
    con.execute(
        "insert into bills values "
        "('2023-24', 'HB 1001', 'Old'), ('2023-24', 'HB 1002', 'Older'), "
        "('2025-26', 'HB 1001', 'New')"
    )
    con.close()
    return path


@pytest.fixture
def manifest(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"nodes": {"model.usa_wa_pipeline.bills": {"depends_on": {}}}}))
    return path


def _run(db, out, manifest, **kwargs):
    return publish(db, out, manifest, datasets=[_bills()], **kwargs)


def _entry(out) -> dict:
    catalog = json.loads((out / "catalog.json").read_text())
    return next(d for d in catalog["datasets"] if d["name"] == "bills")


def _package(out) -> dict:
    entry = _entry(out)
    return json.loads((out / "bills" / entry["latest_version"] / "datapackage.json").read_text())


def _sql(db, statement: str) -> None:
    con = duckdb.connect(str(db))
    con.execute(statement)
    con.close()


def test_each_partition_is_its_own_resource(db, tmp_path, manifest) -> None:
    out = tmp_path / "datasets"
    _run(db, out, manifest)
    entry = _entry(out)
    version_dir = out / "bills" / entry["latest_version"]

    assert sorted(p.name for p in version_dir.glob("*.csv")) == [
        "data-2023-24.csv",
        "data-2025-26.csv",
    ]
    resources = _package(out)["resources"]
    assert [(r["name"], r["path"], r["rows"]) for r in resources] == [
        ("bills-2023-24", "data-2023-24.csv", 2),
        ("bills-2025-26", "data-2025-26.csv", 1),
    ]
    assert all(r["hash"].startswith("sha256:") for r in resources)
    assert entry["rows"] == 3
    assert entry["bytes"] == sum(r["bytes"] for r in resources)
    assert entry["partition_by"] == "biennium"


def test_each_partition_obeys_the_declared_dialect(db, tmp_path, manifest) -> None:
    out = tmp_path / "datasets"
    _run(db, out, manifest)
    version_dir = out / "bills" / _entry(out)["latest_version"]
    for resource in _package(out)["resources"]:
        raw = (version_dir / resource["path"]).read_bytes()
        assert b"\r\n" not in raw
        rows = list(csv.reader(io.StringIO(raw.decode())))
        assert rows[0] == [f["name"] for f in resource["schema"]["fields"]]
        assert rows[1:] == sorted(rows[1:])
        assert len(rows) - 1 == resource["rows"]


def test_a_quiet_partitioned_dataset_mints_nothing(db, tmp_path, manifest) -> None:
    out = tmp_path / "datasets"
    _run(db, out, manifest)
    assert _run(db, out, manifest)["unchanged"] == 1


def test_an_unchanged_partition_is_hard_linked_not_rewritten(db, tmp_path, manifest) -> None:
    out = tmp_path / "datasets"
    _run(db, out, manifest)
    first = out / "bills" / _entry(out)["latest_version"]
    _sql(db, "insert into bills values ('2025-26', 'HB 1002', 'Newer')")
    assert _run(db, out, manifest)["minted"] == 1
    second = out / "bills" / _entry(out)["latest_version"]

    assert second != first
    old, new = first / "data-2023-24.csv", second / "data-2023-24.csv"
    assert new.stat().st_ino == old.stat().st_ino
    assert (second / "data-2025-26.csv").stat().st_ino != (first / "data-2025-26.csv").stat().st_ino
    assert [r["rows"] for r in _package(out)["resources"]] == [2, 2]


def test_a_vanished_partition_refuses_the_run(db, tmp_path, manifest) -> None:
    """Retraction is absence: a closed biennium missing from tonight's build is a degraded
    build until shown otherwise, however small its share of the rows."""
    out = tmp_path / "datasets"
    _sql(db, "insert into bills select '2025-26', 'X ' || i, 'pad' from range(40) t(i)")
    _run(db, out, manifest)
    _sql(db, "delete from bills where biennium = '2023-24'")
    with pytest.raises(PublishRefused, match="2023-24"):
        _run(db, out, manifest)
    # The deliberate override for a verified contraction lifts it, as it lifts the shrink gate.
    assert _run(db, out, manifest, max_shrink=1.0)["minted"] == 1


def test_the_shrink_gate_counts_every_partition(db, tmp_path, manifest) -> None:
    out = tmp_path / "datasets"
    _run(db, out, manifest)
    _sql(db, "delete from bills where bill_id = 'HB 1002'")
    with pytest.raises(PublishRefused, match="shrink"):
        _run(db, out, manifest)


@pytest.mark.parametrize("value", [None, "../up", "a b", ""])
def test_a_partition_value_that_names_no_safe_file_refuses(db, tmp_path, manifest, value) -> None:
    out = tmp_path / "datasets"
    con = duckdb.connect(str(db))
    con.execute("insert into bills values (?, 'HB 9', 'x')", [value])
    con.close()
    with pytest.raises(PublishRefused, match="partition"):
        _run(db, out, manifest)
    assert not list(out.glob(".tmp-*"))


def test_a_partition_column_must_be_published() -> None:
    with pytest.raises(ValueError, match="partition"):
        PublishedDataset(
            "bills", "conformed", (ContractRelease("1.0.0", COLUMNS, "x"),), partition_by="chamber"
        )


def test_the_layout_is_contract_and_an_unpartitioned_hash_does_not_move() -> None:
    fields = [{"name": c, "type": "string"} for c in COLUMNS]
    plain = contract_fingerprint(name="bills", tier="conformed", fields=fields)
    assert plain == contract_fingerprint(
        name="bills", tier="conformed", fields=fields, partition_by=None
    )
    assert plain != contract_fingerprint(
        name="bills", tier="conformed", fields=fields, partition_by="biennium"
    )
