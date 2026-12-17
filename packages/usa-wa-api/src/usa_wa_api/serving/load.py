"""The serving loader (#313): published datasets → the `serving` schema.

    python -m usa_wa_api.serving.load [--root DIR] [--json]

This is where the deployment becomes **the first consumer of its own datapackage
contract** (spec § Transition plan step 8). It reads what ``catalog.json`` says
is current — never a path it guesses — and refuses any dataset whose declared
fields no longer match the table they load into.

Three properties, each deliberate:

- **The catalog is the index.** Version dirs are immutable, and older ones are kept
  (``publish``'s retention contract, #396), so
  the newest one on disk is not necessarily the published one; only the catalog
  says which is. Guessing would silently serve a superseded or half-written
  snapshot.
- **One transaction, one decision.** Every dataset is replaced or none is.
  Refusing one while committing the rest would leave assignments pointing at a
  person table that was not refreshed — an internally inconsistent snapshot is
  worse than a stale consistent one, which is exactly why the publisher's own
  gates work the same way.
- **Replacement, not merge.** A dataset version *is* the whole live set, so a
  row the publisher stopped asserting has to disappear here too
  (retraction-as-absence, the #302 publication contract).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Table, delete, insert
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger
from usa_wa_api.serving.schema import SCHEMA, SERVING_TABLES, LoadState, ServingBase

logger = get_logger(__name__)

#: Stable ledger identity (#178).
JOB_SLUG = "serving-load"

DATASETS_ROOT_ENV = "USA_WA_DATASETS_ROOT"
_DEFAULT_ROOT = "data/datasets"

#: Datasets the API serves from. Every one must be in the catalog: the serving
#: schema is rebuildable from ``published/`` alone, so a missing dataset is a
#: refusal rather than an empty table answering 200 with nothing in it.
SERVED_DATASETS: tuple[str, ...] = tuple(SERVING_TABLES)


class ContractMismatch(RuntimeError):
    """The published contract and the serving schema disagree — load nothing."""


@dataclass(frozen=True)
class _Staged:
    """One dataset read and coerced, waiting for every other one to pass too."""

    table: Table
    version: str
    sha256: str | None
    rows: list[dict[str, Any]]


def datasets_root() -> Path:
    """The publisher's output tree, the same root ``/datasets/*`` serves from."""
    return Path(os.environ.get(DATASETS_ROOT_ENV, _DEFAULT_ROOT))


def catalog_entries(root: Path) -> dict[str, dict[str, Any]]:
    """``name → catalog entry`` for what is published now.

    An unpublished box returns ``{}`` rather than raising: absence is a finding
    the caller reports (the #180 posture), not a crash.
    """
    catalog_path = Path(root) / "catalog.json"
    if not catalog_path.is_file():
        return {}
    catalog = json.loads(catalog_path.read_text())
    return {entry["name"]: entry for entry in catalog.get("datasets", [])}


def datapackage_fields(root: Path, name: str, version: str) -> list[dict[str, Any]]:
    """The declared schema fields of one published version."""
    path = Path(root) / name / version / "datapackage.json"
    descriptor = json.loads(path.read_text())
    return list(descriptor["resources"][0]["schema"]["fields"])


def datapackage_resources(root: Path, name: str, version: str) -> list[dict[str, Any]]:
    """Every resource of one published version: one ``data.csv``, or one file per partition
    (#28: ``stg_raw_fetches`` publishes one ``data-<YYYY-MM>.csv`` per fetch month)."""
    path = Path(root) / name / version / "datapackage.json"
    return [dict(resource) for resource in json.loads(path.read_text())["resources"]]


def _resource_path(resource: dict[str, Any]) -> str:
    """The file a resource names. A descriptor with no ``path`` predates partitions."""
    return str(resource.get("path", "data.csv"))


def _in_version(file: str) -> bool:
    """Whether ``file`` is a plain name in the version directory: the publisher writes
    nothing else there (#28), so a path that climbs or descends is refused unread."""
    return bool(file) and Path(file).name == file and file not in {".", ".."}


def _readable(root: Path, name: str, version: str, file: str) -> bool:
    """Whether ``file`` is in its version directory and there to read (CR 5)."""
    return _in_version(file) and (Path(root) / name / version / file).is_file()


def read_dataset(
    root: Path, name: str, version: str, file: str = "data.csv"
) -> tuple[list[str], list[dict[str, str]]]:
    """``(header, rows)`` of one published file — every value still a string.

    The header comes back because the CSV has to be checked against the
    datapackage that describes it, not only against the table (CR 93).
    """
    path = Path(root) / name / version / file
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def dataset_rows(root: Path, name: str, version: str) -> list[dict[str, str]]:
    """One published version's rows, verbatim — every value still a string."""
    return read_dataset(root, name, version)[1]


def verify_payload(
    root: Path,
    name: str,
    version: str,
    resource: dict[str, Any],
    rows: list[dict[str, str]] | None = None,
) -> list[str]:
    """The published bytes against the digest and row count that describe them.

    The datapackage carries a ``sha256`` of ``data.csv`` for exactly this, and a
    loader that reads the bytes while ignoring the digest is trusting a contract
    rather than verifying one (CR 91). Truncation is the failure that matters:
    it exits 0 everywhere else, so the nightly's ``OnFailure=`` never fires and
    a short table just looks like a quiet day. ``rows`` is checked alongside
    because it costs nothing here and names that cause far better than a digest
    mismatch does.
    """
    file = _resource_path(resource)
    if not _in_version(file):
        return [f"{name}: resource path {file!r} names no file in its version directory"]
    path = Path(root) / name / version / file
    if not path.is_file():
        # CR 5: a listed file the version lacks is a break to name, not a FileNotFoundError.
        return [f"{name}: {file} is missing from {version}, which its datapackage lists"]
    problems: list[str] = []
    declared_hash = resource.get("hash")
    if declared_hash:
        digest = f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"
        if digest != declared_hash:
            problems.append(
                f"{name}: {file} sha256 is {digest}, datapackage declares {declared_hash} — "
                "the published bytes are not the bytes on disk"
            )
    declared_rows = resource.get("rows")
    if declared_rows is not None:
        # CR 7: the loader passes the rows it already parsed rather than parse them twice.
        actual = len(rows if rows is not None else read_dataset(root, name, version, file)[1])
        if actual != declared_rows:
            problems.append(
                f"{name}: {file} holds {actual} rows, datapackage declares {declared_rows}"
            )
    return problems


def verify_resources(name: str, resources: list[dict[str, Any]]) -> list[str]:
    """Every partition of one version declares the first one's fields (#28).

    One table loads from all of them, so a file whose schema differs would either
    load NULLs into a column its rows never carried or fail half-way through.
    """
    first = resources[0]["schema"]["fields"]
    return [
        f"{name}: {_resource_path(resource)} declares fields that differ from "
        f"{_resource_path(resources[0])}'s"
        for resource in resources[1:]
        if resource["schema"]["fields"] != first
    ]


def verify_header(
    name: str, header: list[str], fields: list[dict[str, Any]], file: str = "data.csv"
) -> list[str]:
    """The CSV's own header against the fields its datapackage declares (CR 93).

    Compared as sets: the loader keys rows by name, never by position, so a
    reordering is not a contract break. A **missing** column is the silent one —
    ``csv.DictReader`` simply omits the key, SQLAlchemy compiles the INSERT from
    the keys present, and that column loads NULL for every row with no error. An
    extra column fails loudly on its own, but is named here for symmetry.
    """
    declared = {field["name"] for field in fields}
    present = set(header)
    problems = []
    if missing := sorted(declared - present):
        problems.append(
            f"{name}: {file} header is missing {missing}, which its datapackage declares"
        )
    if extra := sorted(present - declared):
        problems.append(
            f"{name}: {file} header carries {extra}, which its datapackage does not declare"
        )
    return problems


def verify_contract(name: str, fields: list[dict[str, Any]], table: Table) -> list[str]:
    """Declared fields vs. the table's columns. Empty list = the contract holds.

    Both directions matter. A field the table has no column for means the
    publisher started asserting something this deployment would silently drop;
    a column no field fills means the API would answer nulls for a value the
    dataset used to carry. Either way the right move is to refuse and be told.
    """
    declared = {field["name"] for field in fields}
    columns = set(table.columns.keys())
    # The dataset's published name and the table's are not always the same — a
    # `stg_` prefix names a pipeline tier, which is not a fact about the table
    # the API reads — so the message says both rather than assuming one.
    target = f"serving.{table.name}"
    problems = []
    if extra := sorted(declared - columns):
        problems.append(f"{name}: datapackage declares {extra}, which `{target}` has no column for")
    if missing := sorted(columns - declared):
        problems.append(
            f"{name}: `{target}` has columns {missing} the datapackage no longer declares"
        )
    return problems


def _coerce(value: str | None, field_type: str) -> Any:
    """One CSV cell → the type the datapackage declares for its column."""
    if value is None or value == "":
        # Every published column round-trips absence as an empty cell, so ""
        # is "nothing known", never the empty string. Answering "" where the
        # dataset says nothing would invent a value.
        return None
    if field_type == "date":
        return date.fromisoformat(value)
    if field_type == "boolean":
        return value.strip().lower() in {"true", "t", "1", "yes"}
    if field_type == "integer":
        return int(value)
    return value


def coerce_row(row: dict[str, str | None], types: dict[str, str]) -> dict[str, Any]:
    """A CSV row → typed values, driven by the datapackage's own declarations.

    Contract-driven rather than guessed per column name: the publisher says
    what each column means, and this is the deployment taking it at its word.
    """
    return {name: _coerce(value, types.get(name, "string")) for name, value in row.items()}


async def load_serving(
    session: AsyncSession,
    root: Path,
    *,
    datasets: tuple[str, ...] = SERVED_DATASETS,
) -> dict[str, int]:
    """Replace the whole serving snapshot from the published tree. Returns row counts.

    Raises :class:`ContractMismatch` before writing anything when a dataset is
    absent from the catalog or its declared fields disagree with the table.
    """
    entries = catalog_entries(root)
    problems: list[str] = []
    staged: dict[str, _Staged] = {}
    for name in datasets:
        entry = entries.get(name)
        if entry is None:
            problems.append(
                f"{name}: not listed in catalog.json — the serving schema cannot be built"
            )
            continue
        version = entry["latest_version"]
        resources = datapackage_resources(root, name, version)
        if not resources:
            # CR 1: no file, no schema to hold the table to — an empty partitioned dataset.
            problems.append(f"{name}: {version} declares no resource — nothing to verify or load")
            continue
        fields = list(resources[0]["schema"]["fields"])
        table = SERVING_TABLES[name]
        # Three checks, in widening order, on every file (#28: a partitioned dataset is
        # several): the bytes are the published bytes, the CSV matches the datapackage
        # describing it, and the datapackage matches the table it loads into.
        problems.extend(verify_resources(name, resources))
        problems.extend(verify_contract(name, fields, table))
        types = {field["name"]: field["type"] for field in fields}
        rows: list[dict[str, Any]] = []
        for resource in resources:
            file = _resource_path(resource)
            if not _readable(root, name, version, file):
                problems.extend(verify_payload(root, name, version, resource))
                continue
            header, raw_rows = read_dataset(root, name, version, file)
            problems.extend(verify_payload(root, name, version, resource, raw_rows))
            problems.extend(verify_header(name, header, fields, file))
            rows.extend(coerce_row(row, types) for row in raw_rows)
        staged[name] = _Staged(
            table=table,
            version=version,
            # The catalog's dataset digest: one file's own for ``data.csv``, and the only one a
            # partitioned dataset has, however many files it holds tonight (CR 2).
            sha256=entry.get("hash") or resources[0].get("hash"),
            rows=rows,
        )
    if problems:
        # Refuse before the first write: a partial load leaves the snapshot
        # internally inconsistent, which is worse than a stale consistent one.
        logger.error("serving_load_contract_mismatch", extra={"problems": problems})
        raise ContractMismatch("; ".join(problems))

    loaded_at = datetime.now(UTC)
    counters: dict[str, int] = {}
    for name, item in staged.items():
        await session.execute(delete(item.table))
        if item.rows:
            await session.execute(insert(item.table), item.rows)
        # Same transaction as the rows it describes: a state row that could
        # outlive its data would be worse than no state row at all.
        await session.execute(delete(LoadState.__table__).where(LoadState.dataset == name))
        await session.execute(
            insert(LoadState.__table__),
            [
                {
                    "dataset": name,
                    "version": item.version,
                    "sha256": item.sha256,
                    "rows": len(item.rows),
                    "loaded_at": loaded_at,
                }
            ],
        )
        counters[name] = len(item.rows)
    logger.info("serving_load_complete", extra=dict(counters))
    return counters


def _drop_drifted_tables(connection: Connection) -> None:
    """Drop any serving table whose live columns differ from its model (usa-wa#370).

    ``create_all`` creates MISSING tables and never alters an existing one, so a
    published dataset that gains a column met a physical table one column short
    and the insert failed with ``UndefinedColumnError`` — in the nightly chain,
    six hours after a gate that had nothing to catch. Manual DDL on production for
    every additive column is not a contract, it is a tripwire.

    Dropping is the right answer rather than a scary one: this tier owns no state.
    It is a projection of the published datasets, the load repopulates it in the
    SAME transaction, and the app role owns every table it built here, which is
    what makes drop-and-rebuild its own to do (see :func:`create_serving_tables`).
    A rebuild is loud — it discards rows — so it fires on drift and nothing else.

    **Names only, not types** (CR 17). A column whose *type or width* changed —
    the model widening a ``String(26)`` to ``String(512)``, say — leaves the
    physical column at its old shape and fails the insert with a value-too-long
    instead of an undefined-column: the same failure this exists to prevent, one
    layer down. Deliberate for now, because reflected types do not compare
    cleanly across dialects and a false positive here discards the tier. Widen
    the check when a width change actually bites, not before.
    """
    inspector = sa_inspect(connection)
    for table in SERVING_TABLES.values():
        if not inspector.has_table(table.name, schema=SCHEMA):
            continue
        live = {column["name"] for column in inspector.get_columns(table.name, schema=SCHEMA)}
        modelled = set(table.columns.keys())
        if live == modelled:
            continue
        logger.warning(
            "serving_table_rebuilt_on_drift",
            extra={
                "table": f"{SCHEMA}.{table.name}",
                "added": sorted(modelled - live),
                "removed": sorted(live - modelled),
            },
        )
        table.drop(connection)


async def create_serving_tables(session: AsyncSession) -> None:
    """Create any missing serving table, and REBUILD any whose shape has drifted.

    Idempotent, and NOT a migration — see :mod:`usa_wa_api.serving.schema` on why
    this tier owns no state, and :func:`_drop_drifted_tables` on why a shape
    change is a drop rather than an ``ALTER``.

    The **schema** is not created here. ``CREATE SCHEMA`` needs CREATE on the
    database, which the app role does not have and should not — that is the #22
    DDL/DML role split. Postgres checks that privilege *before* ``IF NOT EXISTS``
    short-circuits, so even a no-op call fails as the app role (verified against
    prod). ``scripts/grants.sql`` provisions the schema under the owner role and
    grants the app CREATE *inside* it; the app then owns every table it builds
    there, which is what makes drop-and-rebuild its own to do.
    """
    connection = await session.connection()
    await connection.run_sync(_drop_drifted_tables)
    await connection.run_sync(ServingBase.metadata.create_all)


async def ensure_serving_schema(session: AsyncSession) -> None:
    """Create the schema itself — owner privileges only; see :func:`create_serving_tables`.

    Production provisions it through ``scripts/grants.sql``. This exists for
    contexts that own their database outright (the test harness), so a suite can
    stand the tier up without a privileged deploy step.
    """
    connection = await session.connection()
    await connection.exec_driver_sql(f'CREATE SCHEMA IF NOT EXISTS "{SCHEMA}"')


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--root", default=None, help=f"Published datasets root (default {DATASETS_ROOT_ENV})."
    )


async def _load_job(ctx: JobContext) -> JobResult:
    session = ctx.require_session()
    root = Path(ctx.args.root) if ctx.args.root else datasets_root()
    await create_serving_tables(session)
    if not catalog_entries(root):
        # Nothing published yet is a degraded run, not a failure: a fresh box
        # has no catalog and the API answers empty until the first publish.
        logger.warning("serving_load_unpublished", extra={"root": str(root)})
        return JobResult.degraded({"published": False})
    return JobResult.ok(await load_serving(session, root))


def main(argv: list[str] | None = None) -> int:
    """Load the published datasets into the serving schema."""
    return run_job(
        JOB_SLUG,
        _load_job,
        argv=argv,
        prog="python -m usa_wa_api.serving.load",
        description="Published datasets → the disposable Postgres serving schema (#313).",
        extra_args=_add_args,
    )


if __name__ == "__main__":
    raise SystemExit(main())
