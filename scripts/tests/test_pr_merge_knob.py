"""The pr-merge knob says ``on-green``, and there are checks to be green (#726).

``.skills/pr_merge`` tells the vendored ``shipping-work`` (``pr-merge.sh mode``,
gregoryfoster/skills#760) to merge a ``pr``-mode PR once every check run and
commit status on its pushed head is green, then run the post-merge pass. The
owner adopted ``on-green`` at #726's checkpoint (2026-12-14). Its grammar is
``merge_mode``'s: one word, whole-line ``#`` comments ignored; present but
unusable (another word, an empty file) is exit 2, never ``review``.

``pr-merge.sh`` refuses a PR with no checks (exit 3), so the knob is only
usable beside ``.github/workflows/ci.yml``; this test keeps the two together.
The vendored reader arrives with the skills refresh that carries skills#760
(#721), so the knob is read here as a pure parse.
"""

import os
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]  # scripts/tests/ → repo root
KNOB = REPO / ".skills" / "pr_merge"
MERGE_MODE = REPO / ".skills" / "merge_mode"
CI = REPO / ".github" / "workflows" / "ci.yml"
# git exports GIT_DIR to every hook it runs, and it beats ``-C``.
GIT_ENV = {
    k: v
    for k, v in os.environ.items()
    if k not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"}
}


def _words(path: Path) -> list[str]:
    """Every word outside whole-line ``#`` comments, by merge-mode.sh's grammar."""
    words: list[str] = []
    for line in path.read_text().splitlines():
        parts = line.split()
        if parts and not parts[0].startswith("#"):
            words.extend(parts)
    return words


def test_the_knob_says_on_green() -> None:
    assert _words(KNOB) == ["on-green"]


def test_on_green_rides_on_pr_mode() -> None:
    """The knob adds to ``pr`` mode; under ``direct`` nothing reads it."""
    assert _words(MERGE_MODE) == ["pr"]


def test_there_are_checks_to_be_green() -> None:
    """With no check on the head, ``pr-merge.sh merge`` exits 3, nothing merged."""
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    assert {"gate", "test"} <= set(jobs)


def test_the_knob_is_tracked() -> None:
    """The skills read it from the primary checkout, which only a merge updates."""
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "--error-unmatch", ".skills/pr_merge"],  # noqa: S607
        capture_output=True,
        check=False,
        env=GIT_ENV,
    )
    assert tracked.returncode == 0, ".skills/pr_merge is not tracked"
