"""The raw-store integrity sweep CLI (#304).

The file-store successor to ``clearinghouse_core.integrity``: re-hash
manifest-referenced objects against their names, rolling byte budget with a
cursor persisted beside the store, exit ``1`` on any mismatch/missing object
(corruption/tamper — ``failed``, never ``degraded``).
"""

import json

from clearinghouse_core.job import EXIT_DEGRADED
from clearinghouse_core.raw_integrity import JOB_SLUG, main
from clearinghouse_core.rawstore import RawStore
from clearinghouse_core.testing import patch_job_runtime
from clearinghouse_core.textstore import TextStore


def _seed(tmp_path, bodies: list[bytes]) -> RawStore:
    store = RawStore(tmp_path, "src-a")
    run = store.open_run()
    for i, body in enumerate(bodies):
        run.record(f"r{i}", body, url="u")
    run.close()
    return store


def test_slug_is_stable() -> None:
    assert JOB_SLUG == "raw-integrity-sweep"


def test_clean_store_exits_zero(tmp_path, monkeypatch) -> None:
    patch_job_runtime(monkeypatch)
    _seed(tmp_path, [b"one", b"two"])
    assert main(["--root", str(tmp_path), "--json"]) == 0


def test_corruption_exits_one(tmp_path, monkeypatch) -> None:
    patch_job_runtime(monkeypatch)
    store = _seed(tmp_path, [b"one"])
    [obj] = [p for p in store.objects_dir.rglob("*") if p.is_file()]
    obj.write_bytes(b"tampered")
    assert main(["--root", str(tmp_path), "--json"]) == 1


def test_empty_store_is_clean(tmp_path, monkeypatch) -> None:
    """An empty root is a store nothing has harvested into yet, not a failure."""
    patch_job_runtime(monkeypatch)
    assert main(["--root", str(tmp_path), "--json"]) == 0


def test_budget_cursor_advances_and_wraps(tmp_path, monkeypatch) -> None:
    """Partial passes persist a cursor and cover the whole store across runs;
    reaching the tail resets it for a fresh coverage cycle."""
    patch_job_runtime(monkeypatch)
    _seed(tmp_path, [b"aaaa", b"bbbb", b"cccc"])
    state_path = tmp_path / ".raw_integrity_state.json"

    assert main(["--root", str(tmp_path), "--byte-budget", "4", "--json"]) == 0
    first = json.loads(state_path.read_text())
    assert first["cursors"][""] is not None

    assert main(["--root", str(tmp_path), "--byte-budget", "4", "--json"]) == 0
    second = json.loads(state_path.read_text())
    assert second["cursors"][""] != first["cursors"][""]

    # third pass reaches the tail and resets the cursor
    assert main(["--root", str(tmp_path), "--byte-budget", "1000000", "--json"]) == 0
    assert json.loads(state_path.read_text())["cursors"].get("") is None


def test_dry_run_does_not_persist_cursor(tmp_path, monkeypatch) -> None:
    patch_job_runtime(monkeypatch)
    _seed(tmp_path, [b"aaaa", b"bbbb"])
    assert main(["--root", str(tmp_path), "--byte-budget", "4", "--dry-run", "--json"]) == 0
    assert not (tmp_path / ".raw_integrity_state.json").exists()


def test_missing_tail_past_cursor_is_reported(tmp_path, monkeypatch) -> None:
    """A cursor sitting just before a missing-only tail must not launder the
    corruption: the wrap pass merges the tail findings instead of replacing them."""
    patch_job_runtime(monkeypatch)
    store = _seed(tmp_path, [b"aaaa", b"bbbb"])
    objects = sorted(p for p in store.objects_dir.rglob("*") if p.is_file())
    head, tail = objects[0], objects[-1]
    tail.unlink()
    state_path = tmp_path / ".raw_integrity_state.json"
    state_path.write_text(json.dumps({"cursors": {"": ["src-a", head.name]}}) + "\n")
    # budget 4 = one object: the wrap pass exhausts on the head and never
    # re-reaches the tail, so only a merged result reports the corruption
    assert main(["--root", str(tmp_path), "--byte-budget", "4", "--json"]) == 1


def test_legacy_cursor_shape_still_resumes(tmp_path, monkeypatch) -> None:
    """The pre-scoping state file ({"cursor": [...]}) reads as the unscoped cursor."""
    patch_job_runtime(monkeypatch)
    _seed(tmp_path, [b"aaaa", b"bbbb", b"cccc"])
    state_path = tmp_path / ".raw_integrity_state.json"
    assert main(["--root", str(tmp_path), "--byte-budget", "4", "--json"]) == 0
    cursor = json.loads(state_path.read_text())["cursors"][""]
    state_path.write_text(json.dumps({"cursor": cursor}) + "\n")
    assert main(["--root", str(tmp_path), "--byte-budget", "4", "--json"]) == 0
    assert json.loads(state_path.read_text())["cursors"][""] != cursor


def test_cursor_is_scoped_per_source(tmp_path, monkeypatch) -> None:
    """A --source B cursor must never skip --source A's keyspace (#302 CR)."""
    patch_job_runtime(monkeypatch)
    _seed(tmp_path, [b"aaaa", b"bbbb"])
    store_b = RawStore(tmp_path, "src-b")
    run = store_b.open_run()
    run.record("r0", b"zzzz", url="u")
    run.record("r1", b"yyyy", url="u")
    run.close()
    state_path = tmp_path / ".raw_integrity_state.json"

    # budget-limited scoped run on src-b persists a cursor for its own scope
    assert main(["--root", str(tmp_path), "--source", "src-b", "--byte-budget", "4", "--json"]) == 0
    state = json.loads(state_path.read_text())
    assert state["cursors"]["src-b"] is not None

    # corrupt src-a's first object; an unbudgeted scoped run on src-a must see it,
    # unaffected by src-b's persisted cursor
    store_a = RawStore(tmp_path, "src-a")
    [first, _second] = sorted(p for p in store_a.objects_dir.rglob("*") if p.is_file())
    first.write_bytes(b"tampered")
    argv = ["--root", str(tmp_path), "--source", "src-a", "--byte-budget", "1000000", "--json"]
    assert main(argv) == 1


def test_cursor_store_prunes_cleared_scopes_without_leftovers(tmp_path, monkeypatch) -> None:
    """CR 43/55: a scope whose cursor cleared is dropped rather than kept as an
    accumulating null, and the tmp+replace write leaves no stray tmp file.
    (Crash-atomicity itself follows from `replace` and is not asserted here.)"""
    patch_job_runtime(monkeypatch)
    _seed(tmp_path, [b"aaaa", b"bbbb", b"cccc"])
    state_path = tmp_path / ".raw_integrity_state.json"
    assert main(["--root", str(tmp_path), "--byte-budget", "4", "--json"]) == 0
    assert json.loads(state_path.read_text())["cursors"][""] is not None
    # wrap: the cursor clears and the scope key is pruned
    assert main(["--root", str(tmp_path), "--byte-budget", "1000000", "--json"]) == 0
    state = json.loads(state_path.read_text())
    assert state["cursors"] == {}
    assert not list(tmp_path.glob(".raw_integrity_state.json.*.tmp"))


def test_expect_objects_degrades_on_a_missing_root(tmp_path, monkeypatch) -> None:
    """A scheduled sweep of a store that is not there must alert, not report green
    forever (#412 CR 1): a moved store or a renamed ``USA_WA_RAW_ROOT`` is exit 4."""
    patch_job_runtime(monkeypatch)
    missing = tmp_path / "gone"
    assert main(["--root", str(missing), "--expect-objects", "--json"]) == EXIT_DEGRADED


def test_expect_objects_degrades_on_an_empty_store(tmp_path, monkeypatch) -> None:
    patch_job_runtime(monkeypatch)
    assert main(["--root", str(tmp_path), "--expect-objects", "--json"]) == EXIT_DEGRADED


def test_expect_objects_passes_once_the_cursor_wraps(tmp_path, monkeypatch) -> None:
    """A cursor parked at the tail verifies nothing on its first pass; the wrap pass
    does, so a populated store stays green."""
    patch_job_runtime(monkeypatch)
    _seed(tmp_path, [b"aaaa", b"bbbb"])
    argv = ["--root", str(tmp_path), "--byte-budget", "4", "--expect-objects", "--json"]
    assert main(argv) == 0
    assert main(argv) == 0
    assert main(argv) == 0


# --- the text store, swept by the same weekly run (#748) ---------------------------------


def _both(tmp_path, monkeypatch, *, text: list[bytes] | None) -> TextStore:
    patch_job_runtime(monkeypatch)
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path / "raw"))
    monkeypatch.setenv("USA_WA_TEXT_ROOT", str(tmp_path / "text"))
    _seed(tmp_path / "raw", [b"one"])
    store = TextStore(tmp_path / "text", "src-t")
    if text is not None:
        run = store.open_run()
        for i, body in enumerate(text):
            run.record(f"t{i}", body, url="u")
        run.close()
    return store


def test_a_bare_run_sweeps_both_stores(tmp_path, monkeypatch, capsys) -> None:
    _both(tmp_path, monkeypatch, text=[b"alpha", b"beta"])
    assert main(["--expect-objects", "--json"]) == 0
    out = capsys.readouterr().out
    assert '"objects_verified": 1' in out
    assert '"text"' in out


def test_a_damaged_text_object_fails_the_sweep(tmp_path, monkeypatch) -> None:
    store = _both(tmp_path, monkeypatch, text=[b"alpha"])
    [obj] = [p for p in store.objects_dir.rglob("*") if p.is_file()]
    obj.write_bytes(b"tampered")
    assert main(["--json"]) == 1


def test_a_damaged_raw_object_doesnt_stop_the_text_sweep(tmp_path, monkeypatch) -> None:
    _both(tmp_path, monkeypatch, text=[b"aaaa", b"bbbb"])
    raw = RawStore(tmp_path / "raw", "src-a")
    [obj] = [p for p in raw.objects_dir.rglob("*") if p.is_file()]
    obj.write_bytes(b"tampered")
    assert main(["--text-byte-budget", "4", "--json"]) == 1
    assert json.loads((tmp_path / "text" / ".raw_integrity_state.json").read_text())["cursors"][""]


def test_the_text_store_keeps_its_own_cursor_and_budget(tmp_path, monkeypatch) -> None:
    _both(tmp_path, monkeypatch, text=[b"aaaa", b"bbbb"])
    assert main(["--text-byte-budget", "4", "--json"]) == 0
    text_state = tmp_path / "text" / ".raw_integrity_state.json"
    assert json.loads(text_state.read_text())["cursors"][""]
    raw_state = tmp_path / "raw" / ".raw_integrity_state.json"
    assert json.loads(raw_state.read_text())["cursors"].get("") is None


def test_an_absent_text_store_is_degraded_only_when_objects_are_expected(
    tmp_path, monkeypatch
) -> None:
    _both(tmp_path, monkeypatch, text=None)
    assert main(["--json"]) == 0
    assert main(["--expect-objects", "--json"]) == EXIT_DEGRADED


def test_an_explicit_root_sweeps_that_store_alone(tmp_path, monkeypatch, capsys) -> None:
    store = _both(tmp_path, monkeypatch, text=[b"alpha"])
    [obj] = [p for p in store.objects_dir.rglob("*") if p.is_file()]
    obj.write_bytes(b"tampered")
    assert main(["--root", str(tmp_path / "raw"), "--json"]) == 0
    assert '"text"' not in capsys.readouterr().out
