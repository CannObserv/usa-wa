"""The merge-mode knob says ``pr``, and what pushes to ``main`` agrees (#593).

``.skills/merge_mode`` tells the vendored ``shipping-work``, ``using-git-worktrees``
and the skills refresh hook how work reaches ``main``: ``pr`` means a pull
request, never a local merge and push. **A knob present but unusable is no mode
at all**: the readers refuse it (exit 2) rather than fall back to ``direct``, so
every ship and every daily refresh stops until it is fixed. The vendored reader
runs here against the committed file.

- **One word, ``pr``**, under the grammar every reader shares: blank lines and
  whole-line ``#`` comments ignored.
- **Committed.** The context-cadence job reads the knob from its own checkout,
  so an untracked one reads ``direct`` there and the row is pushed to ``main``,
  which the ruleset on ``main`` rejects.
- **The cadence workflow is rendered for ``pr``** (``install-cadence.sh
  --merge-mode pr``): it may open a pull request, reads the knob at run time,
  and sends its row to one standing PR branch. The ``direct`` render pushes
  ``HEAD:$BRANCH`` alone.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]  # scripts/tests/ → repo root
KNOB = REPO / ".skills" / "merge_mode"
READER = REPO / "skills" / "shipping-work" / "scripts" / "merge-mode.sh"
CADENCE = REPO / ".github" / "workflows" / "context-cadence.yml"


def _words() -> list[str]:
    """The knob's words, read as merge-mode.sh reads them."""
    words = []
    for line in KNOB.read_text().splitlines():
        line_words = line.split()
        if line_words and not line_words[0].startswith("#"):
            words.extend(line_words)
    return words


def test_the_knob_is_one_word_pr() -> None:
    assert _words() == ["pr"]


def test_the_knob_is_committed() -> None:
    git = shutil.which("git")
    assert git
    tracked = subprocess.run(  # noqa: S603
        [git, "-C", str(REPO), "ls-files", "--error-unmatch", ".skills/merge_mode"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert tracked.returncode == 0, tracked.stderr


def test_the_vendored_reader_reads_pr(tmp_path: Path) -> None:
    """In a scratch primary: the reader resolves the primary checkout, which from
    a linked worktree of this repo is the main checkout, not the branch's file."""
    if not READER.is_file():
        pytest.skip("skills-vendor/ unpopulated: git submodule update --init --recursive")
    git, bash = shutil.which("git"), shutil.which("bash")
    assert git
    assert bash
    subprocess.run([git, "init", "-q", str(tmp_path)], check=True)  # noqa: S603
    (tmp_path / ".skills").mkdir()
    shutil.copyfile(KNOB, tmp_path / ".skills" / "merge_mode")
    result = subprocess.run(  # noqa: S603
        [bash, str(READER)], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "pr"


def test_the_cadence_workflow_is_rendered_for_pr() -> None:
    workflow = CADENCE.read_text()
    assert "  pull-requests: write\n" in workflow
    assert "- name: Read the merge mode" in workflow
    assert "PR_BRANCH=context/weekly-measurement" in workflow
