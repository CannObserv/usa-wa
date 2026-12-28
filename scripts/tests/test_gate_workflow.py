"""Pin ``.github/workflows/ci.yml``, the clean-runner gate (#726), to the repo.

From init-project-fastapi's ``assets/test-gate-workflow.py`` (skills#598,
CannObserv/power-map#761), as CannObserv/address-validator#470 adapted it. CI
runs ``pre-commit run --all-files``, the definition every commit runs, never a
hand-copied job list: a list that drifts from ``.pre-commit-config.yaml`` checks
something other than what a commit checked, and still shows green. Derived from
the repo, so these fail when the two drift:

- a local ``system`` hook whose tool no step in the gate job provisions;
- a second gate command, a check run beside it, or a ``SKIP=``;
- a deploy unit whose host path the gate's layout step does not lay out, which
  turns ``systemd-verify-units`` red on the runner (the hook verifies the VM's
  absolute paths, ``/home/exedev/usa-wa/...`` and ``/usr/local/bin/uv``);
- a job that lets uv re-resolve a stale ``uv.lock``, or a uv that is not the
  host's (the host's writes the lock);
- a job with no timeout, any permission beyond ``contents: read``, or a secret;
- a job off ``ubuntu-24.04``, the host's release;
- a ``test`` job that narrows the default tier or drops the coverage floor;
- a Postgres log step that a timed-out job skips (#801);
- an image pulled from Docker Hub (skills#793), whether the workflow names it or
  ``scripts/ci_service.sh`` would pull it (skills#854);
- a ``scripts/ci_service.sh`` edited by hand. One older than the vendored skill's
  warns, with the command that updates it.

The last two are from ``assets/test-ci-workflow.py`` at skills ``8414eeeb`` (#744,
#788). Three of the assets' checks are not ported: ``id-token: write`` (no co-pypi
here), the ``tested tree`` step (no attestation skips a tier here), and the
``deploy_hooks.sh`` ``CI_JOBS`` match (nothing here deploys on CI's verdict; the VM
pulls ``main``). In the last one's place the job set is pinned, since a ruleset's
required checks name jobs.

``yaml`` is pre-commit's own dependency, so the dev group already carries it.
"""

from __future__ import annotations

import hashlib
import re
import shlex
import shutil
import subprocess
import warnings
from pathlib import Path

import pytest
import yaml

from clearinghouse_core.testing import assert_test_url_safety

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
PRE_COMMIT = REPO / ".pre-commit-config.yaml"
DEPLOY = REPO / "deploy"
#: Starts a job's service container from a second registry when the first refuses
#: the pull (skills#854). A copy of the vendored skill's, never edited here.
SERVICE = REPO / "scripts" / "ci_service.sh"
SERVICE_MARK = "# init-project-fastapi-ci-service"
VENDORED = "skills-vendor/*/skills/init-project-fastapi/assets/ci_service.sh"

#: The job ids. A required status check names a job, so a rename is a ruleset edit.
JOBS = {"gate", "test"}
RUNNER = "ubuntu-24.04"
GATE = "uv run pre-commit run --all-files --show-diff-on-failure"
#: The default tier, as ``addopts`` defines it, with the skip reasons printed so a
#: host-only test is never read as covered. No ``-m``, ``--no-cov`` or floor flag.
PYTEST = "uv run pytest -rs"
#: The host's major version. A bare name: ci_service.sh chooses the registries.
POSTGRES = "postgres:16"
#: How a step runs the repo's own copy, the one these tests read.
RUN_SERVICE = f'bash "$GITHUB_WORKSPACE/scripts/{SERVICE.name}" '
SETUP_UV = "astral-sh/setup-uv"
CHECKOUT = "actions/checkout"
#: A local hook's first entry word -> the step that puts it on the runner's PATH.
#: A remote hook's tool is pre-commit's to install, so only local hooks map.
PROVIDERS = {
    "uv": SETUP_UV,
    "npm": "actions/setup-node",
    "npx": "actions/setup-node",
}
#: On every GitHub-hosted runner image; no step provides them.
RUNNER_TOOLS = {"bash"}
#: pre-commit 4.4 renamed ``system`` to ``unsupported``; both mean "on the PATH".
SYSTEM = {"system", "unsupported"}
#: What may run before the gate: installs, never a check.
PROVISIONING = re.compile(r"^(uv sync( --[\w-]+( [\w.-]+)?)*|npm ci)$")
#: The one named non-install step: it lays out the VM's paths so the
#: systemd-verify-units hook resolves deploy/'s absolute Exec paths on the runner.
LAYOUT = "Lay out the VM's paths for systemd-analyze verify"
PROVISIONING_NAMES = {LAYOUT}
#: Exec paths every runner has; anything else a unit execs is laid out.
SYSTEM_BIN = ("/bin/", "/usr/bin/")
CHECKOUT_ROOT = "/home/exedev/usa-wa"
#: When Docker Hub's token service, auth.docker.io, fails, every pull from Docker
#: Hub fails, and the commit has no CI verdict until someone re-runs the job
#: (skills#793). Credentials don't help: they ask the same service. Pull from
#: another registry: for an Official Image, public.ecr.aws/docker/library/<name>
#: serves the same one.
DOCKER_HUB = {
    "docker.io",
    "index.docker.io",
    "registry-1.docker.io",
    "registry.hub.docker.com",
}
#: An image this repo pulls from Docker Hub on purpose, the reason beside it.
DOCKER_HUB_ALLOWED: set[str] = set()
HUB_ADVICE = (
    "pulled from Docker Hub, whose auth outages leave the commit with no verdict; "
    "use another registry or name it in DOCKER_HUB_ALLOWED"
)


def _workflow() -> dict:
    assert WORKFLOW.is_file(), f"{WORKFLOW.relative_to(REPO)} is missing"
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _jobs() -> dict[str, dict]:
    return _workflow()["jobs"]


def _run(step: dict) -> str:
    return " ".join(str(step.get("run", "")).split())


def _uses(step: dict) -> str:
    return str(step.get("uses", "")).split("@")[0]


def _steps(*, uses: str) -> list[tuple[str, dict]]:
    return [
        (job_id, step)
        for job_id, job in _jobs().items()
        for step in job.get("steps", [])
        if _uses(step) == uses
    ]


def _gate() -> dict:
    """The one job whose steps run pre-commit."""
    gates = [
        job
        for job in _jobs().values()
        if any("pre-commit" in _run(step) for step in job.get("steps", []))
    ]
    assert len(gates) == 1, f"expected one job running pre-commit, found {len(gates)}"
    return gates[0]


def _registry(image: str) -> str:
    """Where an image is pulled from, by Docker's reference grammar: the first
    component names a registry only with a `.`, `:` or capital in it, or as
    `localhost` (distribution/reference's splitDockerDomain)."""
    first, slash, _ = image.partition("/")
    named = "." in first or ":" in first or first != first.lower()
    if slash and (named or first == "localhost"):
        return first
    return "docker.io"


def _images() -> list[tuple[str, str]]:
    """Every image a job pulls before its steps run: container, services and
    `docker://` steps, as (where, image)."""
    found = []
    for job_id, job in _jobs().items():
        container = job.get("container")
        if container:
            image = container.get("image") if isinstance(container, dict) else container
            found.append((f"{job_id}.container", image))
        for svc_id, svc in (job.get("services") or {}).items():
            image = svc.get("image") if isinstance(svc, dict) else svc
            found.append((f"{job_id}.services.{svc_id}", image))
        for step in job.get("steps", []):
            uses = str(step.get("uses", ""))
            if uses.startswith("docker://"):
                found.append((f"{job_id}.uses", uses.removeprefix("docker://")))
    # GitHub starts no service, and pulls nothing, for an empty image.
    return [(where, str(image)) for where, image in found if image]


def _asked_images() -> list[tuple[str, str]]:
    """Every `--image` a step gives ci_service.sh, as (where, image). An
    expression reads as `$EXPR`, which the script takes in a tag only. An image
    in a step's own `docker run` or `docker pull` isn't read."""
    found = []
    for job_id, job in _jobs().items():
        for step in job.get("steps", []):
            run = str(step.get("run", ""))
            if SERVICE.name not in run:
                continue
            run = re.sub(r"\$\{\{.*?\}\}", "$EXPR", run).replace("\\\n", " ")
            words = shlex.split(run, comments=True)
            images = [b for a, b in zip(words, words[1:], strict=False) if a == "--image"]
            found += [(f"{job_id}.{SERVICE.name}", image) for image in images or [""]]
    return found


def _unreadable(image: str) -> bool:
    """An expression where the registry is named: nothing in the file says
    where it pulls from. One past the first `/` leaves the registry readable."""
    return "${{" in image.partition("/")[0]


def _from_docker_hub(image: str) -> bool:
    if image in DOCKER_HUB_ALLOWED:
        return False
    return _unreadable(image) or _registry(image) in DOCKER_HUB


def _service_version(text: str) -> int:
    found = re.search(rf"(?m)^{SERVICE_MARK}: version (\d+)$", text)
    return int(found[1]) if found else 0


def _warn_of_a_newer(text: str, root: Path = REPO) -> None:
    """Warn when a vendored ci_service.sh under `root` is newer than `text`. As a
    PytestWarning: `filterwarnings` makes upstream's bare UserWarning an error
    (#544), which would turn the daily skills refresh PR red."""
    mine = _service_version(text)
    for path in sorted(root.glob(VENDORED)):
        theirs = _service_version(path.read_text(encoding="utf-8"))
        if theirs > mine:
            warnings.warn(
                f"scripts/{SERVICE.name} is version {mine}, the vendored skill's is "
                f"version {theirs}: cp {path.relative_to(root)} scripts/{SERVICE.name}",
                pytest.PytestWarning,
                stacklevel=1,
            )


def _triggers() -> dict:
    # YAML 1.1 reads a bare `on:` key as the boolean True.
    workflow = _workflow()
    return workflow.get("on", workflow.get(True)) or {}


def test_the_jobs_are_gate_and_test() -> None:
    assert set(_jobs()) == JOBS
    named = {job_id: job["name"] for job_id, job in _jobs().items() if "name" in job}
    assert not named, f"a `name:` replaces the id as the check's name: {named}"


def test_ci_runs_the_local_definition_after_provisioning_only() -> None:
    gate_runs = [
        _run(step)
        for job in _jobs().values()
        for step in job.get("steps", [])
        if "pre-commit" in _run(step)
    ]
    assert gate_runs == [GATE], f"expected exactly one `{GATE}`, found {gate_runs}"
    *before, last = _gate()["steps"]
    assert _run(last) == GATE, "the gate command is the job's last step"
    checks = [
        _run(step)
        for step in before
        if "run" in step
        and not PROVISIONING.match(_run(step))
        and step.get("name") not in PROVISIONING_NAMES
    ]
    assert not checks, f"not provisioning, so a second gate: {checks}"


def test_no_hook_is_skipped() -> None:
    """`SKIP=` is a second, hand-kept list of what CI leaves out."""
    assert not re.search(r"\bSKIP\b", WORKFLOW.read_text(encoding="utf-8"))


def test_every_local_system_hook_tool_is_provisioned() -> None:
    config = yaml.safe_load(PRE_COMMIT.read_text(encoding="utf-8"))
    uses = {_uses(step) for step in _gate()["steps"]}
    missing = []
    for repo in config["repos"]:
        if repo["repo"] != "local":
            continue
        for hook in repo["hooks"]:
            if hook.get("language") not in SYSTEM:
                continue
            tool = shlex.split(hook["entry"])[0]
            if (REPO / tool).is_file() or tool in RUNNER_TOOLS:
                continue  # a script in this repo, or on every runner
            if PROVIDERS.get(tool) not in uses:
                step = PROVIDERS.get(tool, "a setup step, and a PROVIDERS entry")
                missing.append(f"{hook['id']}: `{tool}` needs {step}")
    assert not missing, "; ".join(missing)


def _unit_exec_paths() -> set[str]:
    """Every absolute program a deploy/ unit's Exec*= line names, prefixes stripped."""
    paths = set()
    for unit in sorted(DEPLOY.glob("*.service")):
        for line in unit.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip().startswith("Exec") and value.strip():
                paths.add(value.strip().lstrip("-+!@:").split()[0])
    return paths


def test_the_layout_step_gives_every_unit_its_exec_paths() -> None:
    """The systemd-verify-units hook verifies the units as the VM runs them, and
    `systemd-analyze verify` fails on a missing Exec program. So the gate lays out
    what the units exec before it runs pre-commit, and a unit that execs something
    new fails here rather than red on the runner."""
    layout = [step for step in _gate()["steps"] if step.get("name") == LAYOUT]
    assert len(layout) == 1, f"the gate has no `{LAYOUT}` step"
    script = _run(layout[0])
    paths = _unit_exec_paths()
    assert paths, "no Exec line found in deploy/ - the scan broke"
    needed = {
        CHECKOUT_ROOT if path.startswith(f"{CHECKOUT_ROOT}/") else path
        for path in paths
        if not path.startswith(SYSTEM_BIN)
    }
    missing = sorted(path for path in needed if path not in script)
    assert not missing, f"`{LAYOUT}` lays out none of: {missing}"


def test_every_job_asserts_the_lock() -> None:
    """UV_LOCKED=1 fails on a stale uv.lock. `uv sync --frozen` doesn't: it
    installs the stale lock, and the next `uv run` silently re-locks."""
    for job_id, job in _jobs().items():
        if not any(_run(step).startswith("uv ") for step in job.get("steps", [])):
            continue
        env = {**(_workflow().get("env") or {}), **(job.get("env") or {})}
        assert str(env.get("UV_LOCKED")) == "1", f"{job_id}: set UV_LOCKED: '1'"


def test_uv_is_the_hosts() -> None:
    """The host's uv writes uv.lock (revision 5 at 0.13.5); a runner on another
    uv reads that lock under UV_LOCKED. One pin, in every job, equal to the uv on
    this machine: on the host, a host upgrade fails here until the pin moves; on
    the runner, setup-uv put the pinned one on the PATH."""
    versions = {str(step.get("with", {}).get("version")) for _, step in _steps(uses=SETUP_UV)}
    assert len(_steps(uses=SETUP_UV)) == len(JOBS), "one setup-uv in each job"
    assert len(versions) == 1, f"setup-uv versions differ: {sorted(versions)}"
    uv = shutil.which("uv")
    assert uv, "no uv on the PATH"
    found = subprocess.run([uv, "--version"], capture_output=True, text=True, check=True)  # noqa: S603
    assert found.stdout.split()[1] == versions.pop()


def test_every_checkout_brings_the_submodules() -> None:
    """pre-ship and the hook-registration hook read skills-vendor/; both are public."""
    checkouts = _steps(uses=CHECKOUT)
    assert len(checkouts) == len(JOBS), "one checkout in each job"
    for job_id, step in checkouts:
        assert step.get("with", {}).get("submodules") == "recursive", job_id


def test_jobs_are_bounded_read_only_and_on_the_hosts_release() -> None:
    assert _workflow().get("permissions") == {"contents": "read"}
    for job_id, job in _jobs().items():
        assert job.get("timeout-minutes"), f"{job_id}: no timeout-minutes"
        assert (job.get("permissions") or {"contents": "read"}) == {"contents": "read"}, job_id
        assert job.get("runs-on") == RUNNER, f"{job_id}: runs on {job.get('runs-on')}"


def test_no_secret_reaches_the_workflow() -> None:
    """CI is a gate, never a deploy: it needs only the read-only github.token."""
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "GITHUB_TOKEN" not in text and "github.token" not in text


def test_triggers_and_concurrency() -> None:
    """PRs and pushes to main, a manual run, and a daily backstop on main's tip.
    A schedule and a manual run get their own groups: GitHub keeps one pending
    run per group and cancels the older, whatever cancel-in-progress says."""
    triggers = _triggers()
    assert set(triggers) == {"push", "pull_request", "workflow_dispatch", "schedule"}
    assert triggers["push"] == {"branches": ["main"]}
    assert triggers["pull_request"] == {"branches": ["main"]}
    assert len(triggers["schedule"]) == 1
    concurrency = _workflow()["concurrency"]
    assert "'schedule'" in concurrency["group"] and "'dispatch'" in concurrency["group"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_the_test_job_runs_the_default_tier_with_the_floor() -> None:
    """addopts deselects the integration tier (VM-only) and carries the coverage
    floor; a flag here would narrow the one or drop the other, still green."""
    test = _jobs()["test"]
    runs = [_run(step) for step in test["steps"] if "pytest" in _run(step)]
    assert runs == [PYTEST], f"expected exactly `{PYTEST}`, found {runs}"


def test_the_test_database_is_one_the_suite_accepts() -> None:
    """Postgres 16 started by ci_service.sh, never by `services:`, which takes one
    image and so one registry (#788); and a DSN the conftest's safety belts accept."""
    with_services = [job_id for job_id, job in _jobs().items() if "services" in job]
    assert not with_services, f"start it with scripts/{SERVICE.name}: {with_services}"
    assert _asked_images() == [(f"test.{SERVICE.name}", POSTGRES)]
    starts = [_run(step) for step in _jobs()["test"]["steps"] if SERVICE.name in _run(step)]
    assert all(run.startswith(RUN_SERVICE) for run in starts), (
        f"not the copy these tests read, `{RUN_SERVICE.strip()}`: {starts}"
    )
    assert_test_url_safety(_jobs()["test"]["env"]["TEST_DATABASE_URL"])


def test_the_postgres_log_prints_whenever_the_job_did_not_pass() -> None:
    """GitHub cancels a job that reaches `timeout-minutes`, and `failure()` is false
    in a cancelled job, so a test stuck on a lock would leave no server log (#801)."""
    logs = [step for step in _jobs()["test"]["steps"] if "docker logs" in _run(step)]
    assert [step.get("if") for step in logs] == [
        "${{ !success() && steps.postgres.outcome == 'success' }}"
    ]


def test_the_postgres_log_names_a_lock_wait() -> None:
    """`log_lock_waits` is off by default in 16, and then a wait leaves no line in the
    log (#801). Set before the first step that connects as the suite does."""
    runs = [_run(step) for step in _jobs()["test"]["steps"]]
    setting = [i for i, run in enumerate(runs) if "SET log_lock_waits = on" in run]
    assert len(setting) == 1 and "pg_reload_conf()" in runs[setting[0]]
    first = next(i for i, run in enumerate(runs) if "alembic" in run or "pytest" in run)
    assert setting[0] < first


def test_no_image_is_pulled_from_docker_hub() -> None:
    pulled, refused = _images(), []
    for where, image in _asked_images():
        # The repo's own script says what it would pull, so an edit to its
        # registries is read too.
        asked = subprocess.run(
            ["bash", str(SERVICE), "--refs", image], capture_output=True, text=True
        )
        pulled += [(where, ref) for ref in asked.stdout.split()]
        if asked.returncode != 0:
            refused.append(f"{where}: {asked.stderr.strip()}")
    assert not refused, "; ".join(refused)
    hub = []
    for where, image in pulled:
        if _from_docker_hub(image):
            unread = " (can't tell from the file)" if _unreadable(image) else ""
            hub.append(f"{where}: {image}{unread}")
    assert not hub, f"{HUB_ADVICE}: {'; '.join(hub)}"


def test_ci_service_is_the_skills_own_and_current() -> None:
    """The copy is never edited here: the next one would drop the edit. A lag only
    warns, so the daily skills refresh PR stays green."""
    text = SERVICE.read_text(encoding="utf-8")
    line = re.compile(rf"(?m)^({SERVICE_MARK}-sha256: )(.*)$")
    recorded = line.search(text)
    zeroed = line.sub(rf"\g<1>{'0' * 64}", text)
    digest = hashlib.sha256(zeroed.encode()).hexdigest()
    assert recorded and recorded[2] == digest, (
        f"{SERVICE.name} was edited by hand: restore it from {VENDORED}, and raise "
        "the change on gregoryfoster/skills"
    )
    _warn_of_a_newer(text)


def test_a_newer_vendored_ci_service_warns_and_never_fails(tmp_path: Path) -> None:
    """Raised under the live filters, a UserWarning fails this test as it would the
    refresh PR; `pytest.warns` takes a PytestWarning only."""
    text = f"{SERVICE_MARK}: version 1\n"
    vendored = tmp_path / VENDORED.replace("*", "some-skills")
    vendored.parent.mkdir(parents=True)
    vendored.write_text(text, encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _warn_of_a_newer(text, tmp_path)  # the same version: silent
    vendored.write_text(f"{SERVICE_MARK}: version 2\n", encoding="utf-8")
    with pytest.warns(pytest.PytestWarning, match="is version 1, .* version 2: cp skills-vendor"):
        _warn_of_a_newer(text, tmp_path)
