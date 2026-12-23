"""The dbt project scaffold is buildable end-to-end (#303).

Drives dbt in-process (``dbtRunner``) against a throwaway duckdb file, so the
suite proves what the pre-commit gate proves: ``dbt build`` parses the project,
builds every model and runs every schema/data test, so a green build
exercises the whole harness, not an empty project.

It also proves dbt stays offline (#683): the project's ``flags:`` turn dbt's anonymous
usage telemetry off, for every invoker (the nightly, the commit gate, these tests).
"""

import ipaddress
import shutil
import socket
from typing import Any

import pytest
import yaml
from dbt import tracking
from dbt.cli.main import dbtRunner

import usa_wa_pipeline


def test_project_dir_exists() -> None:
    assert (usa_wa_pipeline.PROJECT_DIR / "dbt_project.yml").is_file()
    assert (usa_wa_pipeline.PROJECT_DIR / "profiles.yml").is_file()


def test_layer_dirs_exist() -> None:
    """The three pipeline layers are laid out per the replatform spec."""
    models = usa_wa_pipeline.PROJECT_DIR / "models"
    for layer in ("staging", "matching", "conformed"):
        assert (models / layer).is_dir(), f"missing models/{layer}/"


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_dbt_build_green(hermetic_build) -> None:
    """``dbt build`` on the scaffold exits clean against a throwaway duckdb.

    The build is the session's shared one (``conftest.hermetic_build``), which
    asserts success itself; this names that property where a reader looks for it.
    """
    assert hermetic_build.is_file()


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_dbt_data_test_failure_is_red(tmp_path, monkeypatch) -> None:
    """A failing data test fails the build — the property the commit gate relies on.

    Injects a model that violates its own ``accepted_values`` test into a copy of
    the scaffold; ``dbt build`` on the copy must report failure.
    """
    project = tmp_path / "project"
    shutil.copytree(usa_wa_pipeline.PROJECT_DIR, project)
    bad = project / "models" / "staging" / "stg_bad.sql"
    bad.write_text("select 'not-ok' as label\n")
    (project / "models" / "staging" / "stg_bad.yml").write_text(
        "version: 2\n"
        "models:\n"
        "  - name: stg_bad\n"
        "    columns:\n"
        "      - name: label\n"
        "        data_tests:\n"
        "          - accepted_values:\n"
        "              values: ['ok']\n"
    )
    monkeypatch.setenv("USA_WA_PIPELINE_DB", str(tmp_path / "test.duckdb"))
    monkeypatch.setenv("USA_WA_PIPELINE_HERMETIC", "1")
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path / "raw"))
    monkeypatch.setenv("USA_WA_TEXT_ROOT", str(tmp_path / "text"))
    # hermetic: the conformed crosswalk models read the registry only when a
    # DATABASE_URL is present, and this in-process build must never touch one
    # (nor call asyncio.run inside pytest's loop)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    result = dbtRunner().invoke(
        [
            "build",
            "--project-dir",
            str(project),
            "--profiles-dir",
            str(project),
            "--target-path",
            str(tmp_path / "target"),
            "--log-path",
            str(tmp_path / "logs"),
        ]
    )
    assert not result.success or any(
        getattr(r, "status", None) == "fail" for r in getattr(result.result, "results", [])
    ), "a violated data test did not fail dbt build"


def _is_local(host: object) -> bool:
    """``None``, ``localhost`` and loopback literals; any other IP literal is outside."""
    if host is None or host in ("localhost", b"localhost"):
        return True
    text = host.decode() if isinstance(host, bytes) else str(host)
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


@pytest.fixture
def outside_lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every non-local name lookup the test makes, recorded **and** refused (#683).

    Refusing alone proves nothing: dbt's telemetry emitter swallows a failed send
    (``TimeoutEmitter.handle_failure`` → ``disable_tracking``) and the invocation still
    succeeds. So the lookup is written down before it is refused, and the test asserts on
    the record. Nothing is ever resolved, so even a red run of this test sends nothing.
    """
    seen: list[str] = []
    real = socket.getaddrinfo

    def record(host: Any, *args: Any, **kwargs: Any) -> Any:
        if _is_local(host):
            return real(host, *args, **kwargs)
        seen.append(str(host))
        raise socket.gaierror(socket.EAI_NONAME, "outside lookup refused by test (#683)")

    monkeypatch.setattr(socket, "getaddrinfo", record)
    return seen


def test_project_flags_turn_dbt_telemetry_off() -> None:
    """The opt-out sits in ``dbt_project.yml``, so every invoker of the project gets it.

    An env var (``DO_NOT_TRACK``, ``DBT_SEND_ANONYMOUS_USAGE_STATS``) would cover only the
    processes that load it; the project file is read by all of them (#683).
    """
    project = yaml.safe_load((usa_wa_pipeline.PROJECT_DIR / "dbt_project.yml").read_text())
    assert project["flags"]["send_anonymous_usage_stats"] is False


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_real_dbt_invocation_makes_no_outside_lookup(
    tmp_path, monkeypatch, outside_lookups: list[str]
) -> None:
    """A real in-process ``dbt parse`` of the project looks up no outside host (#683).

    ``parse`` is enough: dbt's tracker fires invocation start/end and flushes them on
    every command. The profile is a tmp copy, so the test also sees whether dbt wrote
    its anonymous-ID cookie (``<profiles-dir>/.user.yml``), which it does only when
    tracking is on. The env overrides are cleared, so only the project file decides.
    """
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    shutil.copy(usa_wa_pipeline.PROJECT_DIR / "profiles.yml", profiles / "profiles.yml")
    monkeypatch.setenv("USA_WA_PIPELINE_DB", str(tmp_path / "test.duckdb"))
    monkeypatch.setenv("USA_WA_PIPELINE_HERMETIC", "1")
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path / "raw"))
    monkeypatch.setenv("USA_WA_TEXT_ROOT", str(tmp_path / "text"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DBT_SEND_ANONYMOUS_USAGE_STATS", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)

    result = dbtRunner().invoke(
        [
            "parse",
            "--project-dir",
            str(usa_wa_pipeline.PROJECT_DIR),
            "--profiles-dir",
            str(profiles),
            "--target-path",
            str(tmp_path / "target"),
            "--log-path",
            str(tmp_path / "logs"),
        ]
    )

    assert result.success, f"dbt parse failed: {result.exception}"
    assert outside_lookups == [], f"dbt looked up outside hosts: {sorted(set(outside_lookups))}"
    assert tracking.active_user is not None and tracking.active_user.do_not_track
    assert not (profiles / ".user.yml").exists(), "dbt wrote its anonymous-ID cookie"
