"""The default-tier network guard (#684): no test outside ``-m integration`` reaches the network.

Owner directive (2026-12-04, #640/#414): every request is recorded with vcrpy. This plugin
enforces it instead of leaving it to each author's opt-in fixture.

How it works:

* **Lookup layer only.** ``socket.getaddrinfo`` is wrapped for the whole run, collection
  included. ``socket.socket`` is never patched: an async test that runs first builds the
  session event loop, and the loop's own ``socketpair`` must open (the reason #569 stopped
  at lookups; the legislature package's sync-only ``no_network`` is the socket-level variant).
* **Allowed:** ``None``, ``localhost``, loopback literals, and the host named by
  ``TEST_DATABASE_URL`` (read once at configure, never printed). A non-loopback IP literal
  is outside: it resolves nothing, so a guard that let literals through would miss them.
* **Refused and recorded.** Raising is not enough: dbt swallowed its refused telemetry
  lookups and its tests passed (#683); any library that catches ``OSError`` hides a leak the
  same way. So each attempt is written down, and the autouse ``_network_guard`` fixture fails
  the test that made it at teardown, naming the host. An attempt outside any test (import
  time, or a session fixture torn down after the last test) fails the session.
* **Exempt:** a test carrying the ``integration`` marker, and nothing else. A deliberate
  cassette re-record (``PDC_RECORD=1`` / ``SOS_RECORD=1``) turns the whole guard off for
  that run with ``-p no:conftest_network``.

Limits: a resolver that is not Python's (libpq resolving its own host, DuckDB's httpfs, a
subprocess) never calls ``socket.getaddrinfo``, so it is outside this guard's reach.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import pytest

#: Where a test that needs an upstream response learns how to record one.
CASSETTE_DOC = "docs/COMMANDS.md § VCR cassettes"

_LOOPBACK_NAMES = frozenset({"localhost"})


def allowed_hosts(environ: Mapping[str, str]) -> frozenset[str]:
    """The test database's host, from ``TEST_DATABASE_URL``; empty when unset or socket-only."""
    url = environ.get("TEST_DATABASE_URL")
    host = urlsplit(url).hostname if url else None
    return frozenset({host.lower()}) if host else frozenset()


def is_local(host: object, allowed: frozenset[str]) -> bool:
    """``None``, ``localhost``, a loopback literal, or an allowed host. Anything else is outside."""
    if host is None:
        return True
    text = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)
    name = text.rstrip(".").lower()
    if not name:
        return False
    if name in _LOOPBACK_NAMES or name in allowed:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


@dataclass
class NetworkGuard:
    """A ``socket.getaddrinfo`` stand-in that refuses and records every outside lookup."""

    resolve: Callable[..., Any]
    allowed: frozenset[str]
    test: str | None = None
    exempt: bool = False
    mark: int = 0
    attempts: list[tuple[str | None, str]] = field(default_factory=list)

    def __call__(self, host: Any, *args: Any, **kwargs: Any) -> Any:
        """Resolve a local or exempt lookup; refuse and record any other."""
        if self.exempt or is_local(host, self.allowed):
            return self.resolve(host, *args, **kwargs)
        self.attempts.append((self.test, str(host)))
        raise socket.gaierror(socket.EAI_NONAME, _refusal(str(host)))

    def start(self, nodeid: str, exempt: bool) -> None:
        """A test begins: lookups from here on are its own."""
        self.test, self.exempt, self.mark = nodeid, exempt, len(self.attempts)

    def take(self) -> list[str]:
        """The hosts the running test tried, removed from the record so they report once."""
        mine = [host for _test, host in self.attempts[self.mark :]]
        del self.attempts[self.mark :]
        return mine


def _refusal(host: str) -> str:
    return (
        f"outside name lookup refused by the default-tier network guard (#684): {host}. "
        f"Replay a recorded cassette ({CASSETTE_DOC}), or mark the test integration."
    )


_GUARD: NetworkGuard | None = None


def pytest_configure(config: pytest.Config) -> None:
    """Wrap ``socket.getaddrinfo`` for the whole run, collection included."""
    global _GUARD
    _GUARD = NetworkGuard(resolve=socket.getaddrinfo, allowed=allowed_hosts(os.environ))
    socket.getaddrinfo = _GUARD


def pytest_unconfigure(config: pytest.Config) -> None:
    """Put the real ``socket.getaddrinfo`` back."""
    global _GUARD
    if _GUARD is not None and socket.getaddrinfo is _GUARD:
        socket.getaddrinfo = _GUARD.resolve
    _GUARD = None


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Name the running test before any of its fixtures set up, session ones included."""
    if _GUARD is not None:
        _GUARD.start(item.nodeid, item.get_closest_marker("integration") is not None)


@pytest.fixture(autouse=True)
def _network_guard() -> Iterator[None]:
    """Fail the test, at teardown, for every outside lookup it made (#684)."""
    yield
    hosts = _GUARD.take() if _GUARD is not None else []
    if hosts:
        pytest.fail(
            f"{len(hosts)} outside name lookup(s) refused by the network guard (#684): "
            f"{', '.join(sorted(set(hosts)))}. Every upstream request is replayed from a vcrpy "
            f"cassette ({CASSETTE_DOC}); a test that needs the live service is marked integration.",
            pytrace=False,
        )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Fail the run for a lookup no test reported: import time, or a fixture torn down after
    its test's own check (module or session scope)."""
    if _GUARD is None or not _GUARD.attempts:
        return
    hosts = sorted({host for _test, host in _GUARD.attempts})
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    message = (
        f"network guard (#684): outside name lookup(s) no test reported: {', '.join(hosts)} "
        f"({CASSETTE_DOC})"
    )
    if reporter is not None:
        reporter.write_line(message, red=True)
    if session.exitstatus in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
