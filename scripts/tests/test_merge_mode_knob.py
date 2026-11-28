"""The merge-mode knob says ``pr``, and what pushes to ``main`` agrees (#593).

``.skills/merge_mode`` tells the vendored ``shipping-work``, ``using-git-worktrees``,
the skills refresh hook and ``install-cadence.sh`` that work lands on ``main``
through a pull request merged on GitHub (gregoryfoster/skills#342, #560).
**Absent reads as ``direct``**, which silently restores local merges into the
main checkout (a deploy) and direct pushes to ``main``, both of which the
ruleset on ``main`` refuses. **Present but unusable is exit 2**: no ship, no
refresh. Neither shows as an error until a ship goes wrong, so this test is the
notice.

The skills read the knob from the *primary* checkout, so from a linked worktree
the vendored readers answer for the main checkout, not this tree. They run here
against a copy of this tree's knob in a scratch repository. They ship in a
submodule a fresh worktree lacks: off this host that is a skip, on it a failure
(``bash .skills/doctor.sh``). The rest are pure parses.

Shape from CannObserv/address-validator's ``tests/unit/test_merge_mode_knob.py``
(its #426, the cohort's precedent) and ``test_patching_hosts_knob.py``.
"""

import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]  # scripts/tests/ → repo root
KNOB = REPO / ".skills" / "merge_mode"
READERS = [
    REPO / "skills" / "shipping-work" / "scripts" / "merge-mode.sh",
    REPO / "skills" / "using-git-worktrees" / "scripts" / "merge-mode.sh",
]
CADENCE = REPO / ".github" / "workflows" / "context-cadence.yml"
HOST = "usa-wa"

# git exports GIT_DIR to every hook it runs, and it beats ``-C``: a suite run
# from a hook would otherwise ``git init`` into, and ask, the wrong repository.
GIT_ENV = {
    k: v
    for k, v in os.environ.items()
    if k not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"}
}


def _git() -> str:
    git = shutil.which("git")
    assert git
    return git


def _words() -> list[str]:
    """Every word outside whole-line ``#`` comments, by merge-mode.sh's grammar."""
    words: list[str] = []
    for line in KNOB.read_text().splitlines():
        parts = line.split()
        if parts and not parts[0].startswith("#"):
            words.extend(parts)
    return words


def test_the_knob_says_pr() -> None:
    assert _words() == ["pr"]


def test_the_knob_says_where_it_is_documented() -> None:
    """A header, as the cohort's knobs carry: the issue and the doc section."""
    comments = " ".join(ln for ln in KNOB.read_text().splitlines() if ln.startswith("#"))
    assert "#593" in comments
    assert "docs/DEPLOYMENT.md" in comments


def test_the_knob_is_committed_not_ignored() -> None:
    """An ignored knob exists only in the checkout that wrote it: every other
    clone reads ``direct``, and so does the ``pr``-rendered cadence workflow,
    which reads the committed knob from its Actions checkout at run time."""
    git = _git()
    tracked = subprocess.run(  # noqa: S603
        [git, "-C", str(REPO), "ls-files", "--error-unmatch", ".skills/merge_mode"],
        capture_output=True,
        text=True,
        check=False,
        env=GIT_ENV,
    )
    assert tracked.returncode == 0, tracked.stderr
    ignored = subprocess.run(  # noqa: S603
        [git, "-C", str(REPO), "check-ignore", "-q", "--no-index", ".skills/merge_mode"],
        capture_output=True,
        check=False,
        env=GIT_ENV,
    )
    assert ignored.returncode == 1, ".skills/merge_mode matches a .gitignore pattern"


@pytest.mark.parametrize("reader", READERS, ids=lambda p: p.parts[-3])
def test_the_vendored_reader_reads_pr(reader: Path, tmp_path: Path) -> None:
    if not reader.is_file():
        if socket.gethostname() == HOST:
            pytest.fail(f"{reader} missing on the host: run bash .skills/doctor.sh")
        pytest.skip("skills-vendor/ unpopulated: git submodule update --init --recursive")
    git, bash = _git(), shutil.which("bash")
    assert bash
    subprocess.run([git, "init", "-q", str(tmp_path)], check=True, env=GIT_ENV)  # noqa: S603
    (tmp_path / ".skills").mkdir()
    shutil.copyfile(KNOB, tmp_path / ".skills" / "merge_mode")
    result = subprocess.run(  # noqa: S603
        [bash, str(reader)], cwd=tmp_path, capture_output=True, text=True, check=False, env=GIT_ENV
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "pr\n"


def test_the_cadence_workflow_is_rendered_for_pr() -> None:
    """A ``direct`` render pushes straight to ``main``, which the PR-only ruleset
    refuses, losing the week's row (gregoryfoster/skills#560). The markers are
    the steps ``install-cadence.sh --check`` looks for; a re-render under the
    wrong mode, or a hand edit, fails here first."""
    workflow = CADENCE.read_text()
    assert "  pull-requests: write\n" in workflow
    assert "- name: Read the merge mode" in workflow
    assert "PR_BRANCH=context/weekly-measurement" in workflow
