"""The default-tier network guard (#684), ``conftest_network.py`` at the repo root.

Every test outside ``-m integration`` runs with ``socket.getaddrinfo`` wrapped: a lookup of
any host but loopback, ``None`` or the test database's is refused **and recorded**, and the
test that made it fails at teardown. Recording is the point: dbt swallowed its refused
telemetry lookups (#683) and its tests passed, and any library that catches ``OSError``
would hide a leak the same way.

The teeth tests drive the guard in a child pytest over a scratch test file, with
``socket.getaddrinfo`` stubbed in the child's conftest *before* the guard wraps it: what the
guard lets through reaches the stub, never a resolver, so no test here makes a lookup.

It stays at the lookup layer. ``socket.socket`` is never patched: an async test that runs
first builds the session event loop, and the loop's own ``socketpair`` must still open (the
reason #569's ``no_dns`` stopped at lookups too; the legislature package's sync-only
``no_network`` is the socket-level variant).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import pytest

import conftest_network
from conftest_network import NetworkGuard, allowed_hosts, is_local

REPO = Path(__file__).resolve().parents[2]

#: The test database DSN handed to the child. Its password must never reach the output.
FAKE_DSN = "postgresql+asyncpg://guard:never-printed-pw@db.guard-test.invalid:5432/guard"

CHILD_CONFTEST = """
import socket


def _stub(host, port, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port or 0))]


# Installed before the guard wraps getaddrinfo, so whatever the guard lets through
# resolves here and never leaves the process.
socket.getaddrinfo = _stub

pytest_plugins = ["conftest_network"]
"""

#: The child's exempt marker, formatted in rather than spelled out: ``test_unit_tier.py``
#: scans test files' text for the integration marker, and these are scratch tests, not ours.
EXEMPT_MARKER = "integration"

CHILD_TESTS = """
import asyncio
import socket

import pytest

try:
    socket.getaddrinfo("import.guard-test.invalid", 80)
except OSError:
    pass


def test_outside_lookup():
    with pytest.raises(OSError):
        socket.getaddrinfo("outside.guard-test.invalid", 443)


def test_swallowed_lookup():
    try:
        socket.getaddrinfo("swallowed.guard-test.invalid", 443)
    except OSError:
        pass


def test_ip_literal():
    try:
        socket.getaddrinfo("203.0.113.7", 443)
    except OSError:
        pass


@pytest.mark.{marker}
def test_integration_exempt():
    assert socket.getaddrinfo("exempt.guard-test.invalid", 443)


def test_loopback():
    for host in ("localhost", "127.0.0.1", "::1", None):
        assert socket.getaddrinfo(host, 5432)


def test_test_database_host():
    assert socket.getaddrinfo("db.guard-test.invalid", 5432)


async def test_async_loop():
    left, right = socket.socketpair()
    left.close()
    right.close()
    assert await asyncio.get_running_loop().getaddrinfo("localhost", 5432)
""".replace("{marker}", EXEMPT_MARKER)

CHILD_INI = """[pytest]
asyncio_mode = auto
markers =
    integration: exempt from the network guard
"""


def _run_child(tmp_path: Path, *args: str) -> ChildRun:
    """Run the scratch suite in a child pytest; return the process and outcome per test."""
    (tmp_path / "pytest.ini").write_text(CHILD_INI)
    (tmp_path / "conftest.py").write_text(CHILD_CONFTEST)
    (tmp_path / "test_child.py").write_text(CHILD_TESTS)
    report = tmp_path / "report.xml"
    env = {k: v for k, v in os.environ.items() if not k.startswith("COV_CORE")}
    env["PYTHONPATH"] = str(REPO)
    env["TEST_DATABASE_URL"] = FAKE_DSN
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:cov",
         "--rootdir", str(tmp_path), f"--junitxml={report}", *args, str(tmp_path)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    outcomes = {}
    for case in ElementTree.parse(report).iter("testcase"):
        bad = [child.tag for child in case if child.tag in ("failure", "error")]
        outcomes[case.get("name")] = bad[0] if bad else "passed"
    return proc, outcomes


ChildRun = tuple[subprocess.CompletedProcess[str], dict]


@pytest.fixture(scope="module")
def child(tmp_path_factory: pytest.TempPathFactory) -> ChildRun:
    return _run_child(tmp_path_factory.mktemp("guard-child"))


REFUSED = ["test_outside_lookup", "test_swallowed_lookup", "test_ip_literal"]
LET_THROUGH = [
    "test_integration_exempt",
    "test_loopback",
    "test_test_database_host",
    "test_async_loop",
]


@pytest.mark.parametrize("name", REFUSED)
def test_an_outside_lookup_fails_its_test(child, name: str) -> None:
    """Raised, swallowed, or an IP literal: each fails the test that made it, at teardown."""
    _proc, outcomes = child
    assert outcomes[name] == "error"


@pytest.mark.parametrize("name", LET_THROUGH)
def test_what_the_guard_lets_through(child, name: str) -> None:
    """Integration tests, loopback, ``None``, the test database host, an async test's loop."""
    _proc, outcomes = child
    assert outcomes[name] == "passed"


def test_the_failure_names_the_host_and_the_cassette_doc(child) -> None:
    proc, _outcomes = child
    output = proc.stdout + proc.stderr
    assert "swallowed.guard-test.invalid" in output
    assert "docs/COMMANDS.md § VCR cassettes" in output


def test_a_lookup_outside_any_test_fails_the_session(child) -> None:
    """A lookup at import (or in a fixture torn down after the last test) belongs to no test;
    the session fails instead, so it cannot pass unseen."""
    proc, _outcomes = child
    assert proc.returncode != 0
    assert "import.guard-test.invalid" in proc.stdout + proc.stderr


def test_the_test_database_url_is_never_printed(child) -> None:
    proc, _outcomes = child
    assert "never-printed-pw" not in proc.stdout + proc.stderr


def test_disabling_the_plugin_is_the_one_run_level_switch(tmp_path: Path) -> None:
    """``-p no:conftest_network`` turns the guard off for a deliberate cassette re-record
    (``PDC_RECORD=1`` / ``SOS_RECORD=1``); nothing else does."""
    _proc, outcomes = _run_child(tmp_path, "-p", "no:conftest_network")
    assert outcomes["test_swallowed_lookup"] == "passed"


def test_this_suite_runs_under_the_guard(pytestconfig: pytest.Config) -> None:
    """The root conftest registers the plugin, so every default-tier run carries it."""
    assert pytestconfig.pluginmanager.has_plugin("conftest_network")
    assert isinstance(socket.getaddrinfo, NetworkGuard)


@pytest.mark.parametrize("host", [None, "localhost", "LOCALHOST", "localhost.", "127.0.0.1",
                                  "127.8.9.1", "::1", b"localhost", "db.local.test"])  # fmt: skip
def test_local_hosts(host: object) -> None:
    assert is_local(host, frozenset({"db.local.test"}))


@pytest.mark.parametrize("host", ["example.com", "10.0.0.1", "203.0.113.7", "2001:db8::1",
                                  b"example.com", "", "db.local.test.evil"])  # fmt: skip
def test_outside_hosts(host: object) -> None:
    assert not is_local(host, frozenset({"db.local.test"}))


def test_allowed_hosts_reads_the_test_database_host_only() -> None:
    assert allowed_hosts({"TEST_DATABASE_URL": FAKE_DSN}) == frozenset({"db.guard-test.invalid"})
    assert allowed_hosts({}) == frozenset()
    assert allowed_hosts({"TEST_DATABASE_URL": "postgresql:///guard"}) == frozenset()


def test_the_cassette_doc_reference_is_live() -> None:
    """The failure message points at a section that exists."""
    assert conftest_network.CASSETTE_DOC == "docs/COMMANDS.md § VCR cassettes"
    assert "**VCR cassettes" in (REPO / "docs" / "COMMANDS.md").read_text()
