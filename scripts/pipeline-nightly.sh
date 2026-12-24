#!/usr/bin/env bash
# Nightly #302 pipeline chain (#311): raw harvests → text receipt → dbt build registrar_inputs →
# build warnings → registrar → dbt build conformed → build warnings → publish →
# serving load → coverage seed → datasets size → probes.
# ExecStart of usa-wa-pipeline.service.
#
# The PM anchor export sat between registrar and publish until #314 retired it
# along with the `pm_anchors` dataset it fed.
#
# Two builds around the registrar (#661). The conformed models read the registry
# live, so a registrar after one whole build left a first-seen identity headless
# for a night. The registrar reads only seeds, staging and matching; those build
# first (`--selector registrar_inputs`), the registry-joined tier after it
# (`--selector conformed`). dbt/selectors.yml holds both; together they are one
# plain build. Each writes its own target dir, so each gate reads its own
# run_results.json, and the conformed build keeps $DATA/target, whose manifest
# publish reads lineage from.
#
# Failure policy, stage by stage:
# - a HARVEST failure is contained (counted, chain continues): the raw store
#   keeps the last good wires and the publish shrink-gate protects downstream.
#   A harvest may also exit 0 while reporting a KNOWN outage it has named in
#   code (sos ACCEPTED_OUTAGES, #333; the rollover's WSL roster fault,
#   ACCEPTED_ROSTER_FAULTS, #452) — that is deliberate: a nightly email
#   nobody can act on is how alerting stops being read. The outage is still in
#   the journal, and the acceptance fails the run once upstream recovers;
# - a TEXT RECEIPT refused, or a run of the text store unreadable (exit 4, #748), is counted:
#   the build uses the last good copy and the versions it had, and nothing else is held back;
# - a BUILD failure aborts. A failed registrar_inputs build never reaches the
#   registrar: nothing is minted from a half-built input. A failed conformed
#   build aborts before publish (owner, 2026-12-02), after the registrar has
#   run: its mints stand, registered but unpublished until the next good night
#   (a mint happens once per identity and repeats as a no-op);
# - a BUILD WARNING is counted, not fatal (#412 PR E): `dbt build` exits 0 on a
#   `warn` test, so build_warnings reads each build's run_results.json and fails
#   on it. A vacancy is news, not a defect, so the registrar and publish still run. The
#   rollover's all-closed vacancy is accepted while the new biennium stages no
#   sponsors (ACCEPTED_WARNINGS, #452), read from --db;
# - REGISTRAR conflicts (exit 4) are counted, not fatal: the pipeline stays
#   publishable during a triage backlog — yesterday's identity universe with
#   today's attributes, never a guessed identity (spec § registrar);
# - PUBLISH refusal (exit 1) is counted — the gate did its job, the catalog
#   still lists the last good versions;
# - a SERVING LOAD failure is counted: the API keeps serving the last good
#   snapshot (the load is one transaction), so this is stale-but-correct;
# - a COVERAGE SEED failure is counted: /sources keeps yesterday's claims. The
#   seed reconciles each adapter's declared coverage (#180), which the canonical
#   refreshes did until #412 PR E disabled them;
# - a DATASETS SIZE past its limit (exit 4, #670) is counted: the tree wants pruning, and what
#   published stands;
# - a PROBE failure is counted — observational, runs after publish.
#   registry_coverage (#412 PR B) re-reads the registry against every span the
#   build derives: a gap the registrar did not close. parity_citations gates
#   that every published entity stays citable and, since #661, that every role
#   carries its registry id — the guard for the order above.
#   multi_person_folds (#548) flags a roster identity holding two people: rows
#   after its own death, or a widow's `Mrs.` rows beside others.
#   chamber_move_departures (#518) flags a member-wide `departed` dated at a
#   move to the other chamber, against a named allowlist. The
#   canonical-oracle probes (parity_wsl, _pdc, _registry, _spans) retired with
#   the canonical refreshes in #412 PR E.
# Any counted failure exits 1 at the end so OnFailure= emails the operator.
# Either exit restates every failed stage's last stdout line — the harness
# summary, counters included — as its closing lines: the email carries only
# the last 25 journal lines, and a stage's own summary sits hundreds above
# them (#331 CR 6).
#
# Paths are absolute or resolved from the primary checkout (WorkingDirectory):
# raw/ + data/pipeline.duckdb + data/datasets are the documented defaults, and
# dbt resolves --target-path relative to the PROJECT dir, so it is spelled out.
# $DATA and $DB hold them, so a rehearsal (below) can move all of them at once.
set -u
# Guarded (#302 CR): with no -e, a failed cd would scatter raw/ and data/
# under whatever cwd a by-hand invocation inherited.
# PIPELINE_NIGHTLY_ROOT / PIPELINE_NIGHTLY_UV are test seams (#331 CR 6): the
# suite points them at a tmp dir and a stub `uv`. The unit sets neither.
cd "${PIPELINE_NIGHTLY_ROOT:-/home/exedev/usa-wa}" || exit 1

UV="${PIPELINE_NIGHTLY_UV:-/usr/local/bin/uv run --frozen --no-sync}"
failures=0
failed=()

# PIPELINE_NIGHTLY_REHEARSAL=<dir> — the #135 rollover rehearsal's scratch mode
# (scripts/rollover-rehearsal.sh sets it). The chain is the real one, but every
# path it writes moves under <dir>, and the three stages that write state no
# scratch root holds are skipped: the registrar (the registry), the serving
# load (the API's tables) and the coverage seed (/sources). The run ledger is
# the fourth such writer, so USA_WA_JOB_LEDGER=0 is required. It fails closed
# before the first stage: prod sets USA_WA_RAW_ROOT in /etc/usa-wa/.env, so one
# missed override would harvest into the production raw store.
# PIPELINE_NIGHTLY_SKIP (stage labels) is honoured only in a rehearsal, so a
# stray variable can never talk production out of a stage.
REHEARSAL="${PIPELINE_NIGHTLY_REHEARSAL:-}"
WRITERS=""
SKIP=""
# The production checkout is checked by name, not only as $PWD: rehearsing a worktree's
# code, $PWD is the worktree, and a scratch dir above or inside production would otherwise
# pass with roots that are production's own raw store, catalog and duckdb (CR 1).
PRODUCTION=/home/exedev/usa-wa
if [ -n "$REHEARSAL" ]; then
  REHEARSAL=$(realpath -m "$REHEARSAL")
  # Physical, like every path compared against it (CR 10): after a `cd` through a symlink
  # $PWD is the link, and a resolved root never matched it.
  here=$(pwd -P)
  for checkout in "$here" "$PRODUCTION"; do
    case "$REHEARSAL/" in
      "$checkout"/*)
        echo "pipeline-nightly: rehearsal refusing: $REHEARSAL is inside the checkout $checkout" \
          "(the production checkout is $PRODUCTION)" >&2
        exit 2
        ;;
    esac
  done
  for var in USA_WA_RAW_ROOT USA_WA_PIPELINE_DB USA_WA_DATASETS_ROOT; do
    root=$(realpath -m "${!var:-.}")
    case "$root" in
      "$REHEARSAL"/*) ;;
      *)
        echo "pipeline-nightly: rehearsal refusing: $var=${!var:-} is outside $REHEARSAL" >&2
        exit 2
        ;;
    esac
    for checkout in "$here" "$PRODUCTION"; do
      case "$root/" in
        "$checkout"/*)
          echo "pipeline-nightly: rehearsal refusing: $var=$root is inside the checkout $checkout" \
            "(the production checkout is $PRODUCTION)" >&2
          exit 2
          ;;
      esac
    done
  done
  if [ "${USA_WA_JOB_LEDGER:-}" != 0 ]; then
    echo "pipeline-nightly: rehearsal refusing: USA_WA_JOB_LEDGER must be 0 (the run ledger is shared state)" >&2
    exit 2
  fi
  DATA="$REHEARSAL"
  DB=$(realpath -m "$USA_WA_PIPELINE_DB")
  WRITERS=" usa_wa_pipeline.registrar usa_wa_api.serving.load usa_wa_pipeline.coverage_seed "
  SKIP=" ${PIPELINE_NIGHTLY_SKIP:-} "
else
  DATA=/home/exedev/usa-wa/data
  DB=data/pipeline.duckdb
  # A rehearsal variable leaked into production (CR 5) blinds /health/jobs for every job.
  # Publishing continues — a monitoring loss is no reason to stop the chain — but it is mailed.
  if [ "${USA_WA_JOB_LEDGER:-}" = 0 ]; then
    echo "pipeline-nightly: USA_WA_JOB_LEDGER=0 outside a rehearsal — no job records a run" >&2
    failures=$((failures + 1))
    failed+=("USA_WA_JOB_LEDGER=0 in production: /health/jobs records nothing — remove it from the env files")
  fi
fi

# skipped LABEL — true, and says so, when a rehearsal leaves LABEL out.
skipped() {
  case "$WRITERS" in
    *" $1 "*) echo "pipeline-nightly: rehearsal skipped $1 (writes shared state)"; return 0 ;;
  esac
  case "$SKIP" in
    *" $1 "*) echo "pipeline-nightly: rehearsal skipped $1 (PIPELINE_NIGHTLY_SKIP)"; return 0 ;;
  esac
  return 1
}

# run_stage LABEL CMD... — run one stage, its stdout streamed as before; on
# failure, keep "LABEL (exit N): <its last stdout line>" for report_failures.
# The last line is held in memory (lastpipe keeps the read loop in this shell):
# a file under /tmp shares / with the raw store, so on a disk-full night it
# would restate nothing or a stale line (CR 8). printf writes the inherited fd;
# never reopen /dev/stdout or /dev/fd/N — under systemd that is the journal
# socket, which open(2) refuses (ENXIO).
shopt -s lastpipe extglob
run_stage() {
  local label=$1 line last="" rc
  shift
  "$@" | while IFS= read -r line || [ -n "$line" ]; do
    printf '%s\n' "$line"
    last=$line
  done
  rc=${PIPESTATUS[0]}
  if [ "$rc" -ne 0 ]; then
    # dbt colors off a TTY too, and journalctl hands the escapes to the email
    # raw: restate plain text (CR 9). The stage's own lines stay as printed.
    last=${last//$'\e['*([0-9;])m/}
    failed+=("$label (exit $rc): ${last:-(no summary on stdout)}")
  fi
  return "$rc"
}

# report_failures — restate each failed stage as the run's closing lines.
report_failures() {
  local line
  for line in "${failed[@]}"; do
    echo "pipeline-nightly: failed stage: $line" >&2
  done
}

# #28: legislation is its own job beside the WSL roster harvest (not inside it), so a
# LegislationService failure is contained and named on its own (#331). #719: amendments
# likewise, after legislation.
for job in usa_wa_adapter_legislature.raw_harvest usa_wa_adapter_legislature.legislation.raw_harvest usa_wa_adapter_legislature.amendments.raw_harvest usa_wa_adapter_pdc.raw_harvest usa_wa_adapter_sos.raw_harvest; do
  skipped "$job" && continue
  if ! run_stage "$job" $UV python -m "$job"; then
    echo "pipeline-nightly: harvest failed (contained): $job" >&2
    failures=$((failures + 1))
  fi
done

# #695: the day-one Journals, archived nightly (owner, 2026-12-05) and last among the
# harvests, so an issue posted today builds tonight: the 2027-28 President span opens on its
# day-one Senate Journal. The journal feed only (the directories stay monthly, #648): its
# index and year pages, then any href not yet held, through the leg.wa.gov limiter. No
# ETag to be conditional on (#648 measured none); a re-issue mints a new href.
job=usa_wa_adapter_legislature.leg_documents.raw_harvest
if ! skipped "$job"; then
  if ! run_stage "$job" $UV python -m "$job" --feed journal; then
    echo "pipeline-nightly: harvest failed (contained): $job" >&2
    failures=$((failures + 1))
  fi
fi

# #761: the RCW and WAC refresh (lawfilesext.leg.wa.gov), last among the harvests and
# contained like each: a file-server failure never costs bills or legislators their publish.
# Bare: the module's default is the refresh, capped at 600 requests (~11 min at the host's
# 1 s floor) to fit this unit's TimeoutStartSec, resuming tomorrow. While a code's backfill
# is outstanding it only probes that code's publish-info; the paced backfill is its own unit.
job=usa_wa_adapter_legislature.ocrfiles.raw_harvest
if ! skipped "$job"; then
  if ! run_stage "$job" $UV python -m "$job"; then
    echo "pipeline-nightly: harvest failed (contained): $job" >&2
    failures=$((failures + 1))
  fi
fi

# #748: the backup's receipt of the text bucket, vetted into $DB's directory before the build
# reads it there. Its copy is this chain's own, so a rehearsal keeps one in its scratch.
job=usa_wa_pipeline.text_receipt
if ! skipped "$job" && ! run_stage "$job" $UV python -m "$job" --db "$DB"; then
  echo "pipeline-nightly: text receipt refused, or a text run unreadable (what was built before stands)" >&2
  failures=$((failures + 1))
fi

# dbt_build SELECTOR TARGET — one of the two builds (#661), into its own target dir.
dbt_build() {
  run_stage "dbt build $1" $UV dbt build \
    --selector "$1" \
    --project-dir packages/usa-wa-pipeline/dbt \
    --profiles-dir packages/usa-wa-pipeline/dbt \
    --target-path "$2" \
    --log-path "$DATA/dbt-logs"
}

# gate_build SELECTOR TARGET — build_warnings over that build's own run_results.json,
# recorded under the tier's own ledger slug. Counted, never an abort.
gate_build() {
  if ! run_stage "usa_wa_pipeline.build_warnings $1" $UV python -m usa_wa_pipeline.build_warnings \
      --tier "$1" \
      --db "$DB" \
      --run-results "$2/run_results.json"; then
    echo "pipeline-nightly: dbt build $1 warned (publish continues)" >&2
    failures=$((failures + 1))
  fi
}

if ! dbt_build registrar_inputs "$DATA/target-registrar-inputs"; then
  echo "pipeline-nightly: dbt build registrar_inputs failed — aborting before registrar/publish" >&2
  report_failures
  exit 1
fi
gate_build registrar_inputs "$DATA/target-registrar-inputs"

if ! skipped usa_wa_pipeline.registrar \
    && ! run_stage usa_wa_pipeline.registrar $UV python -m usa_wa_pipeline.registrar --db "$DB"; then
  echo "pipeline-nightly: registrar reported conflicts/failure (triage; publish continues)" >&2
  failures=$((failures + 1))
fi

if ! dbt_build conformed "$DATA/target"; then
  echo "pipeline-nightly: dbt build conformed failed — aborting before publish" >&2
  report_failures
  exit 1
fi
gate_build conformed "$DATA/target"

if ! run_stage usa_wa_pipeline.publish $UV python -m usa_wa_pipeline.publish \
    --db "$DB" \
    --manifest "$DATA/target/manifest.json"; then
  echo "pipeline-nightly: publish refused/failed (last good catalog stands)" >&2
  failures=$((failures + 1))
fi

# The deployment's own projection of what just published (#313). After publish
# so it loads the new catalog; before the probes so a load failure is counted
# beside them rather than discovered by a 200 answering stale rows.
if ! skipped usa_wa_api.serving.load \
    && ! run_stage usa_wa_api.serving.load $UV python -m usa_wa_api.serving.load; then
  echo "pipeline-nightly: serving load failed (API still serves the last snapshot)" >&2
  failures=$((failures + 1))
fi

if ! skipped usa_wa_pipeline.coverage_seed \
    && ! run_stage usa_wa_pipeline.coverage_seed $UV python -m usa_wa_pipeline.coverage_seed; then
  echo "pipeline-nightly: coverage seed failed (/sources keeps yesterday's claims)" >&2
  failures=$((failures + 1))
fi

# #670: nothing prunes the published tree yet, and this is what watches it.
if ! run_stage usa_wa_pipeline.datasets_size $UV python -m usa_wa_pipeline.datasets_size; then
  echo "pipeline-nightly: the published tree is past its size limit, or missing (what published stands)" >&2
  failures=$((failures + 1))
fi

for probe in usa_wa_pipeline.registry_coverage usa_wa_pipeline.parity_citations \
    usa_wa_pipeline.multi_person_folds usa_wa_pipeline.chamber_move_departures; do
  if ! run_stage "$probe" $UV python -m "$probe" --db "$DB"; then
    echo "pipeline-nightly: probe failed: $probe" >&2
    failures=$((failures + 1))
  fi
done

if [ "$failures" -gt 0 ]; then
  echo "pipeline-nightly: $failures stage(s) failed" >&2
  report_failures
  exit 1
fi
