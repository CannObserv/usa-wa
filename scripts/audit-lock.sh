#!/usr/bin/env bash
# Audit uv.lock against OSV and report what it finds. Never fail (#499).
#
# Dependabot targets the direct dependencies (.github/dependabot.yml: weekly, one
# grouped PR, landed in the patching-hosts window), and only those: a transitive
# one moves only as a side effect of a direct bump, never for its own advisory
# (dependabot-core#14073; #526 measured 22 moved against 12 named). This report is
# what shows a disclosure between its runs and in whatever it can't move;
# scripts/pre-ship.sh runs it before every ship.
# It is report-only on purpose. A gate that failed on a finding would block
# every unrelated ship on someone else's disclosure date (CannObserv/broker#86,
# #79). So every exit is 0:
#   uv exit 1 (findings)        -> "WARNING: uv.lock advisories"
#   any other non-zero exit     -> "WARNING: uv audit did not run", never clean
#
# --frozen reads uv.lock as committed: the report describes the lock being
# shipped. `uv audit` is a preview command; uv 0.11 names the feature `audit`
# (broker's `audit-command` is an unknown flag here and exits 2).
# Ported from broker's audit_lock.sh. .github/workflows/audit.yml runs it too
# (#726): under Actions a finding is a warning annotation and the audit text
# goes to the job summary, still exit 0. The stdout copy sits between
# stop-commands and a random resume token: it is OSV's text, and a line of it
# starting `::` would otherwise be read as a workflow command.
# scripts/tests/test_audit_lock.py pins all of it.
set -u

cd "$(dirname "$0")/.."

out=$(uv audit --frozen --preview-features audit 2>&1)
rc=$?

advice="Report-only; bump each with uv lock --upgrade-package <name>. The weekly Dependabot PR targets direct dependencies only (dependabot-core#14073), so a transitive advisory waits for this (#499)."

if [ -n "${GITHUB_ACTIONS:-}" ]; then
  token=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
  echo "::stop-commands::$token"
  printf '%s\n' "$out"
  echo "::$token::"
  fence='```'
  printf '### uv audit --frozen (exit %s)\n\n%s\n%s\n%s\n' "$rc" "$fence" "$out" "$fence" >>"${GITHUB_STEP_SUMMARY:-/dev/null}"
  case $rc in
  0) ;;
  1) echo "::warning title=uv.lock advisories::uv audit found advisories in uv.lock; the job summary lists them. $advice" ;;
  *) echo "::warning title=uv audit did not run::uv audit exited $rc; the lock was not audited. The job summary has its output." ;;
  esac
  exit 0
fi

printf '%s\n' "$out"

case $rc in
0) ;;
1) echo "WARNING: uv.lock advisories: uv audit found advisories in uv.lock (listed above). $advice" >&2 ;;
*) echo "WARNING: uv audit did not run: uv audit exited $rc; the lock was not audited (output above)." >&2 ;;
esac
exit 0
