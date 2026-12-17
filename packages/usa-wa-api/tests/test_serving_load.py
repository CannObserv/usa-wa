"""The serving loader (#313): published datasets → the disposable `serving` schema.

The deployment becomes the first consumer of its own datapackage contract, so
these pin the two things that makes true: the loader reads what the *catalog*
says is current (not a path it guesses), and it refuses a datapackage whose
fields no longer match the table it would load — a contract check with teeth,
rather than a silent partial load.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select

from usa_wa_api.serving.load import (
    ContractMismatch,
    catalog_entries,
    coerce_row,
    create_serving_tables,
    datapackage_resources,
    dataset_rows,
    ensure_serving_schema,
    load_serving,
    read_dataset,
    verify_contract,
    verify_header,
    verify_payload,
    verify_resources,
)
from usa_wa_api.serving.schema import SCHEMA, SERVING_TABLES, Assignment, LoadState, Person

FIELDS = {
    "persons": [
        {"name": "entity_id", "type": "string"},
        {"name": "name_full", "type": "string"},
        {"name": "name_source", "type": "string"},
        {"name": "name_own", "type": "string"},
    ],
    "assignments": [
        {"name": "entity_id", "type": "string"},
        {"name": "member_id", "type": "string"},
        {"name": "source", "type": "string"},
        {"name": "role_key", "type": "string"},
        {"name": "span_kind", "type": "string"},
        {"name": "span_discriminator", "type": "string"},
        {"name": "span_start_biennium", "type": "string"},
        {"name": "span_end_biennium", "type": "string"},
        {"name": "valid_from", "type": "date"},
        {"name": "valid_to", "type": "date"},
        {"name": "is_active", "type": "boolean"},
        # usa-wa#370 — the five key fields as one string, for power-map#490
        {"name": "span_key", "type": "string"},
        # usa-wa#501 — basis, interval and membership (assignments 1.8.0)
        {"name": "start_basis", "type": "string"},
        {"name": "end_basis", "type": "string"},
        {"name": "valid_from_latest", "type": "date"},
        {"name": "valid_to_earliest", "type": "date"},
        {"name": "membership_type", "type": "string"},
    ],
}


def _publish(root: Path, name: str, version: str, rows: list[dict], fields=None) -> None:
    """Write one dataset version the way the publisher does, and list it."""
    fields = fields if fields is not None else FIELDS[name]
    version_dir = root / name / version
    version_dir.mkdir(parents=True)
    header = [field["name"] for field in fields]
    lines = [",".join(header)]
    lines += [
        ",".join("" if row.get(k) is None else str(row.get(k)) for k in header) for row in rows
    ]
    payload = "\n".join(lines) + "\n"
    (version_dir / "data.csv").write_text(payload)
    # hash + rows as the publisher writes them — the loader verifies both.
    (version_dir / "datapackage.json").write_text(
        json.dumps(
            {
                "name": name,
                "version": version,
                "tier": "conformed",
                "resources": [
                    {
                        "name": name,
                        "hash": "sha256:" + hashlib.sha256(payload.encode()).hexdigest(),
                        "rows": len(rows),
                        "schema": {"fields": fields},
                    }
                ],
            }
        )
    )
    catalog_path = root / "catalog.json"
    catalog = (
        json.loads(catalog_path.read_text())
        if catalog_path.is_file()
        else {"checked_at": "2026-09-03T00:00:00.000000Z", "datasets": []}
    )
    catalog["datasets"] = [e for e in catalog["datasets"] if e["name"] != name] + [
        {
            "name": name,
            "tier": "conformed",
            "latest_version": version,
            "rows": len(rows),
            "generated_at": "2026-09-03T00:00:00.000000Z",
        }
    ]
    catalog_path.write_text(json.dumps(catalog))


def _resource(root: Path, name: str, version: str) -> dict:
    return json.loads((root / name / version / "datapackage.json").read_text())["resources"][0]


def test_the_catalog_names_the_version_the_loader_reads(tmp_path) -> None:
    """The loader must never guess a path. `catalog.json` is the published
    contract's own index of what is current, so an older version dir sitting
    beside the newest is simply not loaded — which is what makes the immutable
    version tree safe to keep forever."""
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Old"}])
    _publish(tmp_path, "persons", "v2", [{"entity_id": "01A", "name_full": "New"}])
    entries = catalog_entries(tmp_path)
    assert entries["persons"]["latest_version"] == "v2"
    rows = dataset_rows(tmp_path, "persons", "v2")
    assert rows[0]["name_full"] == "New"


def test_an_unpublished_catalog_is_empty_not_an_error(tmp_path) -> None:
    """Absence is the finding, the #180 posture: a box that has never published
    reports nothing to load rather than raising."""
    assert catalog_entries(tmp_path) == {}


def test_the_contract_is_verified_against_the_table(tmp_path) -> None:
    """The point of the flip is that the API consumes its own datapackage. A
    field the table has no column for — or a column the datapackage stopped
    publishing — is a contract break, and loading anyway would leave a table
    that silently disagrees with what `/datasets` serves."""
    assert verify_contract("persons", FIELDS["persons"], SERVING_TABLES["persons"]) == []


def test_a_datapackage_that_dropped_a_field_refuses_the_load(tmp_path) -> None:
    dropped = [f for f in FIELDS["persons"] if f["name"] != "name_source"]
    problems = verify_contract("persons", dropped, SERVING_TABLES["persons"])
    assert problems and "name_source" in problems[0]


def test_a_datapackage_that_added_a_field_refuses_the_load(tmp_path) -> None:
    added = [*FIELDS["persons"], {"name": "nickname", "type": "string"}]
    problems = verify_contract("persons", added, SERVING_TABLES["persons"])
    assert problems and "nickname" in problems[0]


def test_csv_strings_become_the_types_the_datapackage_declares() -> None:
    """CSV has one type. The datapackage says what each column means, so the
    coercion is contract-driven rather than guessed per column name."""
    row = coerce_row(
        {"valid_from": "2021-01-01", "valid_to": "", "is_active": "true", "member_id": "31526"},
        {
            "valid_from": "date",
            "valid_to": "date",
            "is_active": "boolean",
            "member_id": "string",
        },
    )
    assert row["valid_from"] == date(2021, 1, 1)
    assert row["valid_to"] is None
    assert row["is_active"] is True
    assert row["member_id"] == "31526"


def test_an_empty_string_is_null_not_an_empty_value() -> None:
    """Every published column round-trips absence as an empty CSV cell, so the
    loader must not turn a missing name into the empty string — `/api/v1` would
    then answer "" where the dataset says nothing is known."""
    row = coerce_row(
        {"name_source": "", "name_full": "Dana"}, {"name_source": "string", "name_full": "string"}
    )
    assert row["name_source"] is None
    assert row["name_full"] == "Dana"


@pytest.mark.db
async def test_load_replaces_the_whole_snapshot(serving_schema, db_session, tmp_path) -> None:
    """A dataset version is a snapshot, so the load is a replacement, not a
    merge: retraction-as-absence means a row the publisher stopped asserting
    must disappear here too."""
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Dana"}])
    counters = await load_serving(db_session, tmp_path, datasets=("persons",))
    assert counters["persons"] == 1

    _publish(tmp_path, "persons", "v2", [{"entity_id": "01B", "name_full": "Rae"}])
    counters = await load_serving(db_session, tmp_path, datasets=("persons",))
    assert counters["persons"] == 1
    rows = (await db_session.execute(select(Person.entity_id))).scalars().all()
    assert rows == ["01B"]


@pytest.mark.db
async def test_a_contract_break_loads_nothing_at_all(serving_schema, db_session, tmp_path) -> None:
    """Refusing one dataset but committing the others would leave the serving
    schema internally inconsistent — assignments pointing at persons that were
    not refreshed. The whole load is one transaction and one decision."""
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Dana"}])
    await load_serving(db_session, tmp_path, datasets=("persons",))

    broken = [*FIELDS["persons"], {"name": "nickname", "type": "string"}]
    _publish(tmp_path, "persons", "v2", [{"entity_id": "01B", "name_full": "Rae"}], fields=broken)
    with pytest.raises(ContractMismatch, match="nickname"):
        await load_serving(db_session, tmp_path, datasets=("persons",))
    # the previous snapshot still stands
    rows = (await db_session.execute(select(Person.entity_id))).scalars().all()
    assert rows == ["01A"]


@pytest.mark.db
async def test_typed_columns_survive_the_round_trip(serving_schema, db_session, tmp_path) -> None:
    """The dates and the boolean are what `/api/v1`'s `as_of` and `is_active`
    filters run on, so they have to arrive as dates and a boolean — not as the
    strings the CSV carries."""
    _publish(
        tmp_path,
        "assignments",
        "v1",
        [
            {
                "entity_id": "01A",
                "member_id": "31526",
                "source": "usa_wa_legislature",
                "role_key": "seat:senate:ld-14",
                "span_kind": "chamber-senate",
                "span_discriminator": "14",
                "span_start_biennium": "2021-22",
                "span_end_biennium": "2025-26",
                "valid_from": "2021-01-01",
                "valid_to": None,
                "is_active": "true",
                "span_key": "01A|seat:senate:ld-14|chamber-senate|14|2021-22",
            }
        ],
    )
    await load_serving(db_session, tmp_path, datasets=("assignments",))
    row = (await db_session.execute(select(Assignment))).scalars().one()
    assert row.valid_from == date(2021, 1, 1)
    assert row.valid_to is None
    assert row.is_active is True


@pytest.mark.db
async def test_a_dataset_the_catalog_does_not_list_refuses(
    serving_schema, db_session, tmp_path
) -> None:
    """The serving schema is rebuildable from `published/` alone — so a dataset
    the API needs and the catalog does not carry is a refusal, not an empty
    table that would answer 200 with nothing in it."""
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Dana"}])
    with pytest.raises(ContractMismatch, match="assignments"):
        await load_serving(db_session, tmp_path, datasets=("persons", "assignments"))
    assert (await db_session.scalar(select(func.count()).select_from(Person.__table__))) == 0


def test_the_published_hash_is_verified(tmp_path) -> None:
    """CR 91: the datapackage publishes a sha256 of `data.csv` for exactly this.
    A loader that reads the bytes and ignores the digest is not verifying a
    contract, it is trusting one — and a truncated CSV would exit 0, so the
    nightly's OnFailure= would never fire."""
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Dana"}])
    assert verify_payload(tmp_path, "persons", "v1", _resource(tmp_path, "persons", "v1")) == []


def test_a_corrupted_payload_is_refused(tmp_path) -> None:
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Dana"}])
    path = tmp_path / "persons" / "v1" / "data.csv"
    path.write_text(path.read_text().replace("Dana", "Rae!"))
    problems = verify_payload(tmp_path, "persons", "v1", _resource(tmp_path, "persons", "v1"))
    assert problems and "sha256" in problems[0]


def test_a_truncated_payload_is_refused_by_row_count(tmp_path) -> None:
    """`rows` comes free in the same pass and names the failure more usefully
    than a digest does when the cause is truncation."""
    _publish(
        tmp_path,
        "persons",
        "v1",
        [{"entity_id": "01A", "name_full": "Dana"}, {"entity_id": "01B", "name_full": "Rae"}],
    )
    resource = _resource(tmp_path, "persons", "v1")
    path = tmp_path / "persons" / "v1" / "data.csv"
    path.write_text("\n".join(path.read_text().splitlines()[:2]) + "\n")
    problems = verify_payload(tmp_path, "persons", "v1", resource)
    assert any("rows" in p for p in problems)


def test_the_csv_header_is_checked_against_its_own_datapackage(tmp_path) -> None:
    """CR 93: `verify_contract` compares the datapackage to the TABLE. Nothing
    compared it to the CSV it describes — and a header that lost a column yields
    DictReader rows without that key, so SQLAlchemy compiles the INSERT from the
    keys present and the column loads NULL for every row, silently."""
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Dana"}])
    path = tmp_path / "persons" / "v1" / "data.csv"
    path.write_text("entity_id,name_full\n01A,Dana\n")
    fieldnames, _rows = read_dataset(tmp_path, "persons", "v1")
    problems = verify_header("persons", fieldnames, FIELDS["persons"])
    assert problems and "name_source" in problems[0]


@pytest.mark.db
async def test_the_loaded_version_is_recorded(serving_schema, db_session, tmp_path) -> None:
    """CR 92: row counts cannot tell yesterday's snapshot from today's — and an
    unchanged count is the NORMAL case here, which is why the publisher has a
    skip-if-unchanged path at all. The version is the only thing that can."""
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Dana"}])
    await load_serving(db_session, tmp_path, datasets=("persons",))
    state = (await db_session.execute(select(LoadState))).scalars().one()
    assert state.dataset == "persons"
    assert state.version == "v1"
    assert state.rows == 1
    assert state.sha256.startswith("sha256:")


@pytest.mark.db
async def test_a_new_version_with_the_same_row_count_is_still_recorded(
    serving_schema, db_session, tmp_path
) -> None:
    """The case row counts are blind to, stated directly."""
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Dana"}])
    await load_serving(db_session, tmp_path, datasets=("persons",))
    _publish(tmp_path, "persons", "v2", [{"entity_id": "01A", "name_full": "Rae"}])
    await load_serving(db_session, tmp_path, datasets=("persons",))
    state = (await db_session.execute(select(LoadState))).scalars().one()
    assert state.version == "v2"


@pytest.mark.db
async def test_load_state_is_replaced_not_appended(serving_schema, db_session, tmp_path) -> None:
    """One row per dataset: the state is what IS loaded, not a history of what
    was. A ledger of loads is the job ledger's business (#178), not this."""
    _publish(tmp_path, "persons", "v1", [{"entity_id": "01A", "name_full": "Dana"}])
    await load_serving(db_session, tmp_path, datasets=("persons",))
    await load_serving(db_session, tmp_path, datasets=("persons",))
    assert len((await db_session.execute(select(LoadState))).scalars().all()) == 1


CITATION_FIELDS = [
    {"name": "entity_type", "type": "string"},
    {"name": "entity_id", "type": "string"},
    {"name": "source", "type": "string"},
    {"name": "resource_id", "type": "string"},
]
RAW_FETCH_FIELDS = [
    {"name": "source", "type": "string"},
    {"name": "resource_id", "type": "string"},
    {"name": "sha256", "type": "string"},
    {"name": "fetched_at", "type": "string"},
    {"name": "run_id", "type": "string"},
    {"name": "url", "type": "string"},
    {"name": "bytes", "type": "integer"},
    {"name": "content_type", "type": "string"},
]


class TestProvenanceChain:
    """#313 inc 3: the citations artifact and the attestation dimension it joins."""

    def test_both_halves_of_the_chain_are_served(self) -> None:
        assert SERVING_TABLES["citations"].name == "citations"
        assert SERVING_TABLES["stg_raw_fetches"].name == "raw_fetches"

    def test_the_published_names_match_the_serving_columns(self) -> None:
        """The dataset's name and its table's need not agree — a `stg_` prefix
        names a pipeline tier, not a fact about what the API reads — but the
        columns must, or the loader refuses."""
        assert verify_contract("citations", CITATION_FIELDS, SERVING_TABLES["citations"]) == []
        assert (
            verify_contract("stg_raw_fetches", RAW_FETCH_FIELDS, SERVING_TABLES["stg_raw_fetches"])
            == []
        )

    def test_a_renamed_table_is_named_in_the_refusal(self) -> None:
        dropped = [f for f in RAW_FETCH_FIELDS if f["name"] != "url"]
        [problem] = verify_contract("stg_raw_fetches", dropped, SERVING_TABLES["stg_raw_fetches"])
        assert "stg_raw_fetches" in problem and "serving.raw_fetches" in problem

    @pytest.mark.db
    async def test_a_citation_joins_its_attestation_after_a_load(
        self, serving_schema, tmp_path
    ) -> None:
        """The whole point: entity → resource → digest, closed in the database
        the API queries, with no provenance table left in it."""
        _publish(
            tmp_path,
            "citations",
            "v1",
            [
                {
                    "entity_type": "person",
                    "entity_id": "01A",
                    "source": "usa_wa_legislature",
                    "resource_id": "sponsors:2025-26",
                }
            ],
            fields=CITATION_FIELDS,
        )
        _publish(
            tmp_path,
            "stg_raw_fetches",
            "v1",
            [
                {
                    "source": "usa_wa_legislature",
                    "resource_id": "sponsors:2025-26",
                    "sha256": "abc123",
                    "fetched_at": "2026-09-04T08:03:56.172554Z",
                    "run_id": "20260904T080355-9be40a",
                    "url": "https://wslwebservices.leg.wa.gov/",
                    "bytes": 7503,
                    "content_type": "text/xml",
                }
            ],
            fields=RAW_FETCH_FIELDS,
        )
        citations = SERVING_TABLES["citations"]
        fetches = SERVING_TABLES["stg_raw_fetches"]
        await load_serving(serving_schema, tmp_path, datasets=("citations", "stg_raw_fetches"))
        row = (
            await serving_schema.execute(
                select(citations.c.entity_id, fetches.c.sha256, fetches.c.bytes).join(
                    fetches,
                    (citations.c.source == fetches.c.source)
                    & (citations.c.resource_id == fetches.c.resource_id),
                )
            )
        ).one()
        assert row == ("01A", "abc123", 7503)


async def test_a_drifted_serving_table_is_rebuilt_not_left_behind(db_session, tmp_path) -> None:
    """usa-wa#370: the tier owns no state, so a shape change is a rebuild.

    `create_serving_tables` is `create_all` — it creates MISSING tables and never
    alters an existing one. So a published dataset that gains a column found the
    physical table one column short and the insert failed with
    `UndefinedColumnError`, six hours after a gate that had nothing to catch.
    Manual DDL on prod for every additive column is not a contract, it is a
    tripwire; this tier is a projection of the published datasets and the load
    repopulates it in the same transaction, so dropping is free.
    """
    await ensure_serving_schema(db_session)
    await create_serving_tables(db_session)
    connection = await db_session.connection()
    await connection.exec_driver_sql(f'alter table "{SCHEMA}".assignments drop column span_key')

    await create_serving_tables(db_session)

    live = await connection.exec_driver_sql(
        "select column_name from information_schema.columns "
        f"where table_schema = '{SCHEMA}' and table_name = 'assignments'"
    )
    assert "span_key" in {row[0] for row in live}


async def test_an_undrifted_table_is_left_alone(db_session) -> None:
    """A rebuild drops rows, so it must fire on drift and nothing else — otherwise
    every load would churn the whole tier for no reason."""
    await ensure_serving_schema(db_session)
    await create_serving_tables(db_session)
    connection = await db_session.connection()
    await connection.exec_driver_sql(f"insert into \"{SCHEMA}\".roles (role_key) values ('canary')")

    await create_serving_tables(db_session)

    rows = await connection.exec_driver_sql(f'select role_key from "{SCHEMA}".roles')
    assert [row[0] for row in rows] == ["canary"]


# --- #28 D1 (owner, 12-17): stg_raw_fetches publishes one file per fetch month ---


def _fetch_row(resource_id: str, fetched_at: str) -> dict:
    return {
        "source": "usa_wa_legislature",
        "resource_id": resource_id,
        "sha256": "abc123",
        "fetched_at": fetched_at,
        "run_id": "20261217T110000-000000",
        "url": "https://wslwebservices.leg.wa.gov/",
        "bytes": 10,
        "content_type": "text/xml",
    }


def _publish_months(root: Path, version: str, months: dict[str, list[dict]]) -> dict:
    """Write ``stg_raw_fetches`` the way a month-partitioned publish does; its catalog entry."""
    name = "stg_raw_fetches"
    version_dir = root / name / version
    version_dir.mkdir(parents=True)
    header = [field["name"] for field in RAW_FETCH_FIELDS]
    resources = []
    for month, rows in months.items():
        lines = [",".join(header)]
        lines += [",".join(str(row[k]) for k in header) for row in rows]
        payload = "\n".join(lines) + "\n"
        path = f"data-{month}.csv"
        (version_dir / path).write_text(payload)
        resources.append(
            {
                "name": f"{name}-{month}",
                "path": path,
                "hash": "sha256:" + hashlib.sha256(payload.encode()).hexdigest(),
                "rows": len(rows),
                "schema": {"fields": RAW_FETCH_FIELDS},
            }
        )
    (version_dir / "datapackage.json").write_text(
        json.dumps({"name": name, "version": version, "resources": resources})
    )
    entry = {
        "name": name,
        "tier": "staging",
        "latest_version": version,
        "rows": sum(len(rows) for rows in months.values()),
        "hash": "sha256:" + "d" * 64,
        "partition_by": "fetched_at",
        "partition_grain": "month",
    }
    (root / "catalog.json").write_text(json.dumps({"datasets": [entry]}))
    return entry


MONTHS = {
    "2026-11": [_fetch_row("a", "2026-11-03T08:00:00.000000Z")],
    "2026-12": [
        _fetch_row("b", "2026-12-01T08:00:00.000000Z"),
        _fetch_row("c", "2026-12-17T08:00:00.000000Z"),
    ],
}


def test_every_partition_is_read(tmp_path) -> None:
    _publish_months(tmp_path, "v1", MONTHS)
    resources = datapackage_resources(tmp_path, "stg_raw_fetches", "v1")
    assert [r["path"] for r in resources] == ["data-2026-11.csv", "data-2026-12.csv"]
    _header, rows = read_dataset(tmp_path, "stg_raw_fetches", "v1", resources[1]["path"])
    assert [row["resource_id"] for row in rows] == ["b", "c"]


def test_each_partition_is_verified_against_its_own_digest(tmp_path) -> None:
    _publish_months(tmp_path, "v1", MONTHS)
    path = tmp_path / "stg_raw_fetches" / "v1" / "data-2026-11.csv"
    path.write_text(path.read_text().replace("abc123", "forged"))
    resources = datapackage_resources(tmp_path, "stg_raw_fetches", "v1")
    problems = verify_payload(tmp_path, "stg_raw_fetches", "v1", resources[0])
    assert problems and "data-2026-11.csv" in problems[0] and "sha256" in problems[0]
    assert verify_payload(tmp_path, "stg_raw_fetches", "v1", resources[1]) == []


@pytest.mark.parametrize("path", ["../data.csv", "sub/data.csv", ""])
def test_a_resource_path_must_be_a_file_in_its_version(tmp_path, path) -> None:
    _publish_months(tmp_path, "v1", MONTHS)
    resource = {**datapackage_resources(tmp_path, "stg_raw_fetches", "v1")[0], "path": path}
    problems = verify_payload(tmp_path, "stg_raw_fetches", "v1", resource)
    assert problems and "path" in problems[0]


def test_partitions_that_disagree_on_the_schema_are_named() -> None:
    dropped = [f for f in RAW_FETCH_FIELDS if f["name"] != "url"]
    resources = [
        {"path": "data-2026-11.csv", "schema": {"fields": RAW_FETCH_FIELDS}},
        {"path": "data-2026-12.csv", "schema": {"fields": dropped}},
    ]
    [problem] = verify_resources("stg_raw_fetches", resources)
    assert "data-2026-12.csv" in problem


@pytest.mark.db
async def test_a_month_partitioned_dataset_loads_every_file(serving_schema, tmp_path) -> None:
    entry = _publish_months(tmp_path, "v1", MONTHS)
    counters = await load_serving(serving_schema, tmp_path, datasets=("stg_raw_fetches",))
    assert counters == {"stg_raw_fetches": 3}
    fetches = SERVING_TABLES["stg_raw_fetches"]
    ids = (await serving_schema.execute(select(fetches.c.resource_id))).scalars().all()
    assert sorted(ids) == ["a", "b", "c"]
    state = (await serving_schema.execute(select(LoadState))).scalars().one()
    # Several files have no one digest: the catalog's dataset digest names what was loaded.
    assert (state.rows, state.sha256) == (3, entry["hash"])


@pytest.mark.db
async def test_a_bad_partition_loads_nothing(serving_schema, tmp_path) -> None:
    _publish_months(tmp_path, "v1", MONTHS)
    path = tmp_path / "stg_raw_fetches" / "v1" / "data-2026-12.csv"
    path.write_text("\n".join(path.read_text().splitlines()[:2]) + "\n")
    with pytest.raises(ContractMismatch, match="data-2026-12.csv"):
        await load_serving(serving_schema, tmp_path, datasets=("stg_raw_fetches",))


@pytest.mark.db
async def test_a_version_with_no_files_is_refused_not_crashed(serving_schema, tmp_path) -> None:
    """CR 1: an empty partitioned dataset publishes no resource, and with no file there is
    no schema to check the table against: a refusal, never an IndexError."""
    _publish_months(tmp_path, "v1", {})
    with pytest.raises(ContractMismatch, match="no resource"):
        await load_serving(serving_schema, tmp_path, datasets=("stg_raw_fetches",))


@pytest.mark.db
async def test_one_month_records_the_catalog_digest_too(serving_schema, tmp_path) -> None:
    """CR 2: a partitioned dataset's identity is the catalog's dataset digest, however many
    files it has today; one month must not switch it to that file's own."""
    entry = _publish_months(tmp_path, "v1", {"2026-12": MONTHS["2026-12"]})
    await load_serving(serving_schema, tmp_path, datasets=("stg_raw_fetches",))
    state = (await serving_schema.execute(select(LoadState))).scalars().one()
    assert state.sha256 == entry["hash"]


def test_a_missing_partition_file_is_named_not_raised(tmp_path) -> None:
    """CR 5: a month the datapackage lists and the version lacks is a contract break to name,
    never a FileNotFoundError that says nothing about which dataset or contract failed."""
    _publish_months(tmp_path, "v1", MONTHS)
    (tmp_path / "stg_raw_fetches" / "v1" / "data-2026-11.csv").unlink()
    resource = datapackage_resources(tmp_path, "stg_raw_fetches", "v1")[0]
    [problem] = verify_payload(tmp_path, "stg_raw_fetches", "v1", resource)
    assert "data-2026-11.csv" in problem and "missing" in problem


@pytest.mark.db
async def test_a_missing_partition_file_refuses_the_load(serving_schema, tmp_path) -> None:
    _publish_months(tmp_path, "v1", MONTHS)
    (tmp_path / "stg_raw_fetches" / "v1" / "data-2026-12.csv").unlink()
    with pytest.raises(ContractMismatch, match="data-2026-12.csv"):
        await load_serving(serving_schema, tmp_path, datasets=("stg_raw_fetches",))


def test_the_row_count_is_checked_against_rows_already_read(tmp_path) -> None:
    """CR 7: the loader parses each file once and hands verify_payload what it read."""
    _publish_months(tmp_path, "v1", MONTHS)
    resource = datapackage_resources(tmp_path, "stg_raw_fetches", "v1")[1]
    _header, rows = read_dataset(tmp_path, "stg_raw_fetches", "v1", resource["path"])
    assert verify_payload(tmp_path, "stg_raw_fetches", "v1", resource, rows) == []
    [problem] = verify_payload(tmp_path, "stg_raw_fetches", "v1", resource, rows[:1])
    assert "holds 1 rows" in problem
