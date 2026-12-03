"""The nightly's two builds partition the one build they replaced (#661).

``pipeline-nightly.sh`` runs ``dbt build --selector registrar_inputs``, then the
registrar, then ``dbt build --selector conformed``: the conformed models read the
registry live, so they must build after it mints. Both selectors live in
``dbt/selectors.yml``. Parsed **non-hermetic**, as the nightly parses: a singular test
may ref a conformed model only outside ``USA_WA_PIPELINE_HERMETIC``
(``assignments_seat_occupancy_stale``), and its tier follows that ref. ``dbt ls``
reads no database, so this needs none.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from dbt.cli.main import dbtRunner

import usa_wa_pipeline
from usa_wa_pipeline import registrar
from usa_wa_pipeline.staging_read import STAGING_INPUTS

#: dbt warns deprecations in-process, as ``test_dbt_project`` already allows.
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

SELECTORS = ("registrar_inputs", "conformed")

#: #637's stale-entry warns: housekeeping that must still turn the nightly red, now
#: through the conformed build's gate.
STALE_ENTRY_WARNS = (
    "test.usa_wa_pipeline.persons_namesakes_stale",
    "test.usa_wa_pipeline.persons_initial_variants_stale",
)


def _ls(tmp: Path, *selection: str) -> dict[str, dict]:
    project = str(usa_wa_pipeline.PROJECT_DIR)
    result = dbtRunner().invoke(
        [
            "ls",
            "--project-dir",
            project,
            "--profiles-dir",
            project,
            "--target-path",
            str(tmp / "target"),
            "--log-path",
            str(tmp / "logs"),
            "--resource-type",
            "all",
            "--output",
            "json",
            "--quiet",
            *selection,
        ]
    )
    assert result.success, f"dbt ls {selection} failed: {result.exception}"
    nodes = (json.loads(line) for line in result.result)
    return {node["unique_id"]: node for node in nodes}


@pytest.fixture(scope="module")
def listing(tmp_path_factory) -> dict[str, dict[str, dict]]:
    """``{"all" | selector: {unique_id: node}}`` from one production-shaped parse."""
    tmp = tmp_path_factory.mktemp("selectors")
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("USA_WA_PIPELINE_HERMETIC", raising=False)
        mp.delenv("DATABASE_URL", raising=False)
        mp.setenv("USA_WA_PIPELINE_DB", str(tmp / "ls.duckdb"))
        mp.setenv("USA_WA_RAW_ROOT", str(tmp / "raw"))
        out = {"all": _ls(tmp)}
        for name in SELECTORS:
            out[name] = _ls(tmp, "--selector", name)
    return out


def test_the_two_builds_partition_the_one_build(listing) -> None:
    """Pre-flight 1: every node — the 44 singular tests in ``dbt/tests/`` included —
    runs exactly once a night, and none is dropped."""
    inputs, conformed = listing["registrar_inputs"], listing["conformed"]
    assert inputs and conformed
    assert not set(inputs) & set(conformed)
    assert set(inputs) | set(conformed) == set(listing["all"])


def test_the_first_build_needs_nothing_from_the_second(listing) -> None:
    """A test with parents in both tiers runs with its conformed parent; a first-build
    node that refs a conformed model would build ahead of it."""
    conformed = listing["conformed"]
    crossing = sorted(
        (uid, parent)
        for uid, node in listing["registrar_inputs"].items()
        for parent in node.get("depends_on", {}).get("nodes", [])
        if parent in conformed
    )
    assert crossing == []


def test_every_registry_reader_builds_after_the_registrar(listing) -> None:
    """The point of the split: a model that reads the registry builds once it has minted."""
    readers = {
        uid
        for uid, node in listing["all"].items()
        if node["resource_type"] == "model"
        and "registry_read"
        in (usa_wa_pipeline.PROJECT_DIR / node["original_file_path"]).read_text()
    }
    assert readers
    assert readers <= set(listing["conformed"])


def _duckdb_readers_behind_the_registrar() -> str:
    """Source of every ``usa_wa_pipeline`` module the registrar's namespace draws on that
    opens the built duckdb (CR 8): a read added to any of them is scanned too."""
    modules = {registrar.__name__} | {
        getattr(value, "__module__", None) or "" for value in vars(registrar).values()
    }
    texts = (
        Path(sys.modules[name].__file__).read_text()
        for name in sorted(modules)
        if name.startswith("usa_wa_pipeline")
    )
    return "".join(text for text in texts if "duckdb.connect" in text)


def test_everything_the_registrar_reads_is_built_before_it(listing) -> None:
    """The registrar reads the built duckdb: each table it names must come from the first
    build, or it would mint from yesterday's (or no) table."""
    models = {
        node["name"]: uid
        for uid, node in listing["all"].items()
        if node["resource_type"] == "model"
    }
    sources = _duckdb_readers_behind_the_registrar()
    assert "def load_staging" in sources  # the span inputs' reader is among them
    named = {m for m in re.findall(r"\b(?:from|join)\s+(\w+)", sources) if m in models}
    read = named | set(STAGING_INPUTS.values())
    assert {"proposed_links", "stg_wsl_sponsors", "stg_wsl_committees"} <= read
    assert {models[name] for name in read} <= set(listing["registrar_inputs"])


def test_the_stale_entry_warns_are_gated_after_the_conformed_build(listing) -> None:
    """Pre-flight 2: #637's warns run in the conformed build, so its gate must read them."""
    assert set(STALE_ENTRY_WARNS) <= set(listing["conformed"])
