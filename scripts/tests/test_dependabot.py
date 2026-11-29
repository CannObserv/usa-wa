"""``.github/dependabot.yml`` is the update mechanism for ``uv.lock`` (#499).

Owner's decision (2026-10-15, weekly since 2026-11-29): Dependabot weekly, one
grouped PR, landed in the patching-hosts window (``.skills/patching-hosts``) next to the OS run; the
report-only ``scripts/audit-lock.sh`` shows a disclosure between runs. A
mistyped Dependabot config stops producing PRs without erroring anywhere a
person looks, so each property is pinned here. CannObserv/broker's and
CannObserv/notifier's ``test_dependabot.py`` are the templates.

* **``uv`` at ``/``.** The workspace's one ``uv.lock`` sits at the root.
* **``github-actions`` too (#593 CR 14).** It was left out while a re-render of
  ``context-cadence.yml`` wrote the template's checkout pin over the installed
  one. Since #373 ``install-cadence.sh`` keeps an installed SHA pin verbatim, so
  a bump survives. ``/`` is where the ecosystem scans ``.github/workflows/``
  from, and a block without a schedule is rejected silently (power-map's
  config). Every ``uses:`` is a SHA pin with its version in a comment, the form
  Dependabot moves and the installer keeps.
* **Both weekly** (owner, 2026-11-29; #593 CR 15), the cohort's interval: the
  ``uv`` block is one group over everything, so each week brings one lock PR,
  landed in that week's patching window.
* **``increase-if-necessary``.** The members are packages with a build backend;
  ``auto`` resolves to ``widen`` for libraries, unsupported for uv
  (dependabot-core#15290, notifier#33).
* **The commit prefix is one of AGENTS.md's types.**
* **No workspace dependency declares extras.** The uv updater gives a
  ``name[extra]`` requirement no previous version and then discards the whole
  grouped PR, green and silent (dependabot-core#16431): #499's first run did
  exactly that on ``sqlalchemy[asyncio]``. Spell the extra's own requirements
  out instead.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / ".github" / "dependabot.yml"
AGENTS = REPO / "AGENTS.md"
CADENCE = REPO / ".github" / "workflows" / "context-cadence.yml"
PATCHING_KNOB = REPO / ".skills" / "patching-hosts"
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
EXTRAS = re.compile(r"^\s*[A-Za-z0-9][A-Za-z0-9._-]*\s*\[")


def _config() -> dict:
    return yaml.safe_load(CONFIG.read_text()) if CONFIG.is_file() else {}


SHA_PIN = re.compile(r"^\s*(?:-\s+)?uses:\s*[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(?:\.\d+)*\s*$")
ECOSYSTEMS = ("github-actions", "uv")


def _block(ecosystem: str) -> dict:
    updates = _config().get("updates") or []
    matches = [u for u in updates if u.get("package-ecosystem") == ecosystem]
    assert len(matches) == 1, f"expected one {ecosystem} block, found {len(matches)}"
    return matches[0]


def test_config_exists():
    assert CONFIG.is_file(), "no .github/dependabot.yml: nothing moves uv.lock (#499)"


def test_config_is_version_2():
    """A version 1 config is ignored without an error."""
    assert _config().get("version") == 2


def test_the_ecosystems_are_uv_and_github_actions():
    updates = _config().get("updates") or []
    assert sorted(u.get("package-ecosystem") for u in updates) == list(ECOSYSTEMS)


def test_github_actions_scans_the_workflows_from_the_root():
    """``/`` scans ``.github/workflows/``; ``/.github/workflows`` opens nothing."""
    block = _block("github-actions")
    assert block.get("directory") == "/"
    assert "directories" not in block


def test_github_actions_runs_weekly():
    """The cohort's interval (CR 15): a checkout fix arrives within a week. A
    block without a schedule is rejected silently."""
    assert _block("github-actions")["schedule"]["interval"] == "weekly"


def _uses_lines() -> list[str]:
    workflows = sorted(CADENCE.parent.glob("*.y*ml"))
    assert CADENCE in workflows, "context-cadence.yml is missing"
    return [
        f"{w.name}: {line.strip()}"
        for w in workflows
        for line in w.read_text().splitlines()
        if re.match(r"^\s*(?:-\s+)?uses:", line)
    ]


def test_every_workflow_action_is_a_sha_pin_with_its_version():
    """The form Dependabot moves (SHA and comment together) and that
    ``install-cadence.sh`` keeps verbatim on a re-render (#373)."""
    lines = _uses_lines()
    assert lines, "no `uses:` line found - the scan broke"
    bad = [line for line in lines if not SHA_PIN.match(line.split(": ", 1)[1])]
    assert not bad, "pin each action by SHA, `# vX.Y.Z` after it:\n  " + "\n  ".join(bad)


def test_the_sha_pin_check_sees_a_tag():
    sha = "3d3c42e5aac5ba805825da76410c181273ba90b1"
    assert SHA_PIN.match(f"      - uses: actions/checkout@{sha} # v7.0.1")
    assert not SHA_PIN.match("      - uses: actions/checkout@v7")
    assert not SHA_PIN.match(f"      - uses: actions/checkout@{sha}")


def test_it_reads_the_workspace_root_lock():
    """``/`` is where ``uv.lock`` lives; any other directory is silence."""
    block = _block("uv")
    assert block.get("directory") == "/"
    assert "directories" not in block
    assert (REPO / "uv.lock").is_file()


def test_it_runs_weekly():
    """Weekly since 2026-11-29 (owner, #593), with the patching round."""
    assert _block("uv")["schedule"]["interval"] == "weekly"


def _first_window_day() -> int:
    """The earliest weekday among the patching knob's ``window <Day> ...`` lines."""
    days = re.findall(r"^window ([A-Z][a-z]{2}) ", PATCHING_KNOB.read_text(), re.MULTILINE)
    assert days, "the patching knob has no weekday window - the scan broke"
    return min(WEEKDAYS.index(next(w for w in WEEKDAYS if w.startswith(d.lower()))) for d in days)


@pytest.mark.parametrize("ecosystem", ECOSYSTEMS)
def test_the_weeks_pr_opens_before_the_weeks_window(ecosystem: str):
    """Each week's PR lands in that week's patching window (#593 CR 19), so its day is
    declared, not left to Dependabot's Monday default, and falls before the knob's
    first window day."""
    day = _block(ecosystem)["schedule"].get("day")
    assert day in WEEKDAYS, f"declare the {ecosystem} block's schedule day"
    assert WEEKDAYS.index(day) < _first_window_day(), day


def test_one_group_covers_every_dependency():
    """One PR a week, not one per package."""
    groups = _block("uv").get("groups") or {}
    assert len(groups) == 1, groups
    (group,) = groups.values()
    assert group.get("patterns") == ["*"], group
    assert not group.get("exclude-patterns"), group
    assert "dependency-type" not in group, "a dependency-type would split the week's PR"


def test_strategy_is_not_the_unsupported_widen():
    assert _block("uv").get("versioning-strategy") == "increase-if-necessary"


@pytest.mark.parametrize("ecosystem", ECOSYSTEMS)
def test_the_commit_prefix_is_one_of_agents_md_types(ecosystem: str):
    """The default "Bump x" subject matches no commit type."""
    types = re.search(r"^Types: (.*)$", AGENTS.read_text(), re.MULTILINE)
    assert types, "AGENTS.md lost its `Types:` line"
    assert _block(ecosystem)["commit-message"]["prefix"] in types.group(1).split(", ")


def _requirements(pyproject: Path) -> list[str]:
    """Every requirement string a pyproject declares: dependencies, optional
    dependencies and dependency groups (``{include-group}`` tables skipped)."""
    data = tomllib.loads(pyproject.read_text())
    project = data.get("project", {})
    reqs = list(project.get("dependencies", []))
    for group in project.get("optional-dependencies", {}).values():
        reqs += group
    for group in data.get("dependency-groups", {}).values():
        reqs += [r for r in group if isinstance(r, str)]
    return reqs


def test_no_workspace_dependency_declares_extras():
    pyprojects = [REPO / "pyproject.toml", *sorted(REPO.glob("packages/*/pyproject.toml"))]
    assert len(pyprojects) > 1, "found no workspace members - the glob broke"
    bad = [
        f"{p.relative_to(REPO)}: {r}"
        for p in pyprojects
        for r in _requirements(p)
        if EXTRAS.match(r)
    ]
    assert not bad, (
        "a dependency with extras makes Dependabot drop the whole weekly PR "
        "(dependabot-core#16431); declare the extra's requirements directly:\n  " + "\n  ".join(bad)
    )


def test_the_extras_check_sees_an_extra():
    assert EXTRAS.match("sqlalchemy[asyncio]>=2.0,<3")
    assert EXTRAS.match("uvicorn [standard]")
    assert not EXTRAS.match("sqlalchemy>=2.0,<3")
    assert not EXTRAS.match('pycurl; platform_python_implementation != "PyPy"')
