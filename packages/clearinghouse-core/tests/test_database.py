"""The shared engine's pool outlives a Postgres restart (#812)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from clearinghouse_core import database


@pytest.mark.db  # get_engine() opens its own; the fixture sweep marks it too
async def test_shared_engine_replaces_a_pooled_connection_whose_backend_died(
    monkeypatch, test_engine
):
    """The first query after a restart gets a live connection, not the pool's dead one.

    ``pg_terminate_backend`` stands in for the restart: the client sees the same
    closed connection. Its 5 s wait returns only once the backend is gone.
    """
    test_url = test_engine.url.render_as_string(hide_password=False)
    monkeypatch.setattr(database, "get_database_url", lambda: test_url)
    monkeypatch.setattr(database, "_engine", None)
    engine = database.get_engine()
    backend_pid = text("SELECT pg_backend_pid()")
    try:
        async with engine.connect() as conn:
            pooled = await conn.scalar(backend_pid)
        assert engine.pool.checkedin() == 1

        async with test_engine.connect() as conn:
            ended = await conn.scalar(
                text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pooled}
            )
        assert ended is True

        async with engine.connect() as conn:
            assert await conn.scalar(backend_pid) != pooled
    finally:
        await engine.dispose()
