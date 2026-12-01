"""End-to-end tests for scripts/notify-failure.sh with its triage summary (#656).

``systemctl``, ``journalctl``, ``hostname`` and ``curl`` are fakes on ``PATH``;
``jq`` and ``python3`` are the host's own. The fake ``curl`` records the JSON
payload the script would POST to the exe.dev email gateway.
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from systemd_units import DEPLOY, unit_values

SCRIPTS = Path(__file__).parent.parent
SCRIPT = SCRIPTS / "notify-failure.sh"
FIXTURE = Path(__file__).parent / "fixtures" / "notify" / "usa-wa-caucus-coc-recheck.run.jsonl"
UNIT = "usa-wa-caucus-coc-recheck.service"

ALERTING_UNITS = sorted(
    path
    for path in DEPLOY.glob("*.service")
    if "usa-wa-notify-failure@%n.service" in unit_values(path, "Unit", "OnFailure")
)

_RUNBOOK_COMMENT = re.compile(r"^#.*\bRunbook:\s*(docs/[\w./-]+?\.md)", re.MULTILINE)


def _comment_runbooks(units: list[Path]) -> dict[str, str]:
    """``{unit name: runbook}`` for each unit whose comments say ``Runbook: docs/….md``.

    Derived, not listed (#658): #654 added a unit whose comment named its runbook while
    #657 pinned a hand-kept list of such units, and neither saw the other.
    """
    found = {}
    for unit in units:
        if match := _RUNBOOK_COMMENT.search(unit.read_text()):
            found[unit.name] = match.group(1)
    return found


COMMENT_RUNBOOKS = _comment_runbooks(ALERTING_UNITS)

REPO = SCRIPTS.parent
FAILURE_ID = "d9b373ed55a64feb8242e02dbe79a49c"

FAKE_SYSTEMCTL = """#!/bin/bash
case "$1 $*" in
  cat*) printf '%s\\n' '[Unit]' 'X-ExitMeaning=4 degraded: a caucus is unreadable' \\
         'X-Runbook=docs/COMMANDS-CAUCUS.md' ;;
  *ExecMainStatus*) echo 4 ;;
  *Result*) echo exit-code ;;
  *InvocationID*) echo edf343934c9543f0ac02bf09db343813 ;;
  *TriggeredBy*) echo usa-wa-caucus-coc-recheck.timer ;;
  *NextElapseUSecRealtime*) echo "Wed 2026-12-02 09:41:07 UTC" ;;
esac
"""

FAKE_JOURNALCTL = f"""#!/bin/bash
case "$*" in
  *"-o json"*_SYSTEMD_INVOCATION_ID*|*_SYSTEMD_INVOCATION_ID*"-o json"*) cat {FIXTURE} ;;
  *UNIT=*) echo '{{"MESSAGE_ID": "{FAILURE_ID}", "__REALTIME_TIMESTAMP": "2000000"}}' ;;
  *) echo "2026-12-01T09:51:45+00:00 usa-wa systemd[1]: tail line" ;;
esac
"""

FAKE_CURL = """#!/bin/bash
while [ $# -gt 0 ]; do
  if [ "$1" = "-d" ]; then printf '%s' "$2" > "$CURL_PAYLOAD"; fi
  shift
done
echo '{"ok":true}'
"""


def _fake(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text(body)
    path.chmod(0o755)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake(bin_dir, "systemctl", FAKE_SYSTEMCTL)
    _fake(bin_dir, "journalctl", FAKE_JOURNALCTL)
    _fake(bin_dir, "curl", FAKE_CURL)
    _fake(bin_dir, "hostname", "#!/bin/bash\necho usa-wa\n")
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "USA_WA_ALERT_EMAIL": "operator@example.invalid",
        "CURL_PAYLOAD": str(tmp_path / "payload.json"),
    }


def _send(env: dict[str, str]) -> dict[str, str]:
    result = subprocess.run(
        ["bash", str(SCRIPT), UNIT], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(Path(env["CURL_PAYLOAD"]).read_text())


def test_subject_and_body_lead_with_the_triage_summary(env):
    payload = _send(env)
    assert payload["subject"].startswith(
        "[usa-wa] caucus-coc-recheck: caucus-coc-raw-harvest degraded"
        " — caucus_coc_unreadable caucus=hrc"
    )
    body = payload["body"]
    assert body.index("Exit 4: degraded: a caucus is unreadable") < body.index(
        "--- last journal lines ---"
    )
    assert "Next run: Wed 2026-12-02 09:41:07 UTC (usa-wa-caucus-coc-recheck.timer)" in body
    assert "Unit:   usa-wa-caucus-coc-recheck.service" in body
    assert "tail line" in body


def test_a_failing_summary_falls_back_to_the_plain_alert(env, tmp_path):
    _fake(Path(env["PATH"].split(":")[0]), "python3", "#!/bin/bash\nexit 1\n")
    payload = _send(env)
    assert payload["subject"] == f"[usa-wa] {UNIT} failed (exit 4, exit-code)"
    assert "Unit:   usa-wa-caucus-coc-recheck.service" in payload["body"]
    assert "tail line" in payload["body"]


def test_a_missing_recipient_still_fails_closed(env):
    env.pop("USA_WA_ALERT_EMAIL")
    result = subprocess.run(
        ["bash", str(SCRIPT), UNIT], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 1
    assert "USA_WA_ALERT_EMAIL unset" in result.stderr


# --- the alerting units explain themselves (#656) ----------------------------


def test_every_alerting_unit_is_covered():
    assert len(ALERTING_UNITS) >= 7


@pytest.mark.parametrize("unit", ALERTING_UNITS, ids=lambda p: p.name)
def test_alerting_unit_explains_its_failure_exit_codes(unit):
    """A unit's failing codes are in X-ExitMeaning=, which the failure email quotes."""
    meanings = unit_values(unit, "Unit", "X-ExitMeaning")
    assert meanings, (
        f"{unit.name}: no X-ExitMeaning= — the failure email can give only the generic meaning"
    )
    for meaning in meanings:
        code, _, text = meaning.partition(" ")
        assert code.isdigit() and code != "0" and text.strip(), (
            f"{unit.name}: malformed X-ExitMeaning={meaning}"
        )


@pytest.mark.parametrize("unit", ALERTING_UNITS, ids=lambda p: p.name)
def test_alerting_unit_runbooks_exist(unit):
    for runbook in unit_values(unit, "Unit", "X-Runbook"):
        assert (REPO / runbook).is_file(), (
            f"{unit.name}: X-Runbook={runbook} is not a file in the repo"
        )


@pytest.mark.parametrize(
    ("unit", "code", "words"),
    [
        ("usa-wa-roster-pdf-recheck.service", 4, "new edition"),
        ("usa-wa-wsl-availability-probe.service", 4, "changed state"),
        ("usa-wa-caucus-coc-recheck.service", 4, "Internet Archive"),
        ("usa-wa-backup.service", 2, "USA_WA_BACKUP_BUCKET"),
        ("usa-wa-integrity-sweep.service", 1, "tamper"),
        # psql -v ON_ERROR_STOP=1 in migrate.sh: 3 = grants.sql failed partway, 2 = no connection.
        ("usa-wa-migrate.service", 3, "half-applied"),
        ("usa-wa-migrate.service", 2, "connect"),
    ],
)
def test_news_and_unit_specific_codes_are_not_left_generic(unit, code, words):
    """Where exit 4 is news rather than a fault, the generic "degraded" would mislead."""
    meanings = {}
    for meaning in unit_values(DEPLOY / unit, "Unit", "X-ExitMeaning"):
        number, _, text = meaning.partition(" ")
        meanings[int(number)] = text
    assert words in meanings.get(code, ""), f"{unit}: X-ExitMeaning={code} should mention {words!r}"


def test_backup_credential_meaning_names_every_loaded_credential():
    """243/CREDENTIALS is any LoadCredential= source missing: name each, or the email misleads."""
    unit = DEPLOY / "usa-wa-backup.service"
    [meaning] = [m for m in unit_values(unit, "Unit", "X-ExitMeaning") if m.startswith("243 ")]
    for credential in unit_values(unit, "Service", "LoadCredential"):
        source = credential.split(":", 1)[1]
        assert source in meaning, f"X-ExitMeaning=243 does not name {source}"


def test_runbook_comments_are_found():
    """The derivation below has teeth: a regex that matched nothing would pass vacuously."""
    assert {
        "usa-wa-caucus-coc-recheck.service",
        "usa-wa-leg-documents-recheck.service",
        "usa-wa-roster-pdf-recheck.service",
        "usa-wa-wsl-availability-probe.service",
    } <= COMMENT_RUNBOOKS.keys()


@pytest.mark.parametrize(
    "unit",
    # usa-wa-backup names docs/RECOVERY.md only in X-Runbook=, so it is listed by hand.
    sorted(COMMENT_RUNBOOKS.keys() | {"usa-wa-backup.service"}),
)
def test_units_whose_comments_name_a_runbook_declare_it(unit):
    declared = unit_values(DEPLOY / unit, "Unit", "X-Runbook")
    assert declared, f"{unit}: no X-Runbook="
    if unit in COMMENT_RUNBOOKS:
        assert COMMENT_RUNBOOKS[unit] in declared, (
            f"{unit}: its comment names {COMMENT_RUNBOOKS[unit]}, X-Runbook= says {declared}"
        )
