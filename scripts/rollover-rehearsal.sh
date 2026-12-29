#!/usr/bin/env bash
# Biennium-rollover rehearsal (#135 item 2): the REAL nightly chain, run under the next
# biennium against scratch copies of the production raw store and catalog.
#
#   scripts/rollover-rehearsal.sh replay           # no harvests: the copied raw store as the
#                                                  # 08:00 nightly left it (#451; the default
#                                                  # under the network directive, 2026-12-04)
#   scripts/rollover-rehearsal.sh empty            # live harvests: whatever upstream serves today
#   scripts/rollover-rehearsal.sh partial [keep]   # no harvests; a synthesized sponsors:<next>
#                                                  # wire, `keep` (default 0.6) of the outgoing
#                                                  # biennium's members (scripts/rehearsal_roster.py)
#
# It prints the scratch dir; the chain's whole output is <scratch>/nightly.log, and the built
# duckdb, dbt run_results and published catalog stay there for reading. Exit = the chain's.
#
# Isolation is pipeline-nightly.sh's rehearsal mode, which refuses to start unless every root
# lies in the scratch dir and none of them (nor the dir) lies in the checkout or the
# production checkout: it skips the registrar, the serving load and the coverage seed, and
# this script sets USA_WA_JOB_LEDGER=0 so no run reaches /health/jobs. This script also
# refuses an existing scratch dir and a running nightly. What it still READS from
# production: the registry crosswalk and operator events (DATABASE_URL), because the build
# joins them — read-only, as every nightly does; and the text store's manifests (#748), which
# are read where they are: the store is large, and the chain never writes to it.
#
# The code that runs is this checkout's (so a worktree rehearses its branch); the data copied
# is the production checkout's. Seams for the suite, unset in real use:
# ROLLOVER_REHEARSAL_SOURCE (production checkout), ROLLOVER_REHEARSAL_ENV_FILES (the env files
# loaded before the overrides), ROLLOVER_REHEARSAL_DIR (the scratch dir),
# ROLLOVER_REHEARSAL_BIENNIUM (default 2027-28) and ROLLOVER_REHEARSAL_SYSTEMCTL (the
# `systemctl` asked whether the nightly is running).
set -euo pipefail

scenario=${1:-}
keep=${2:-0.6}
case "$scenario" in
  replay | empty | partial) ;;
  *)
    echo "usage: rollover-rehearsal.sh replay | empty | partial [keep-fraction, partial only]" >&2
    exit 2
    ;;
esac

code_root=$(cd "$(dirname "$0")/.." && pwd)
source_root=${ROLLOVER_REHEARSAL_SOURCE:-/home/exedev/usa-wa}
biennium=${ROLLOVER_REHEARSAL_BIENNIUM:-2027-28}
start=${biennium%%-*}
outgoing="$((start - 2))-$(printf '%02d' $(((start - 1) % 100)))"
scratch=${ROLLOVER_REHEARSAL_DIR:-$HOME/rehearsal/$biennium-$scenario-$(date -u +%Y%m%dT%H%M%SZ)}

# The production env first, as the unit loads it — the build needs DATABASE_URL — then every
# root it names is overridden. /etc/usa-wa/.env sets USA_WA_RAW_ROOT to production's. Each
# KEY=VALUE line is taken literally, as `export $(cat … | xargs)` takes it: never sourced, so
# a `$` or a backtick in a secret is data, not code.
for env_file in ${ROLLOVER_REHEARSAL_ENV_FILES-/etc/usa-wa/.env $source_root/.env}; do
  [ -r "$env_file" ] || continue
  while IFS= read -r line || [ -n "$line" ]; do
    if [[ $line =~ ^[A-Za-z_][A-Za-z0-9_]*= ]]; then
      export "$line"
    fi
  done <"$env_file"
done

# Never mid-nightly (CR 9): copying raw/ and the catalog while the 08:00 chain writes them can
# catch a half-written run — objects without their manifest, a catalog mid-publish — and the
# rehearsal would report a state production never had.
if ${ROLLOVER_REHEARSAL_SYSTEMCTL:-systemctl} is-active --quiet usa-wa-pipeline.service; then
  echo "rollover-rehearsal: refusing: usa-wa-pipeline.service is running — retry when it finishes" >&2
  exit 2
fi

# A fresh dir every run (CR 2): `cp -a` into an existing one nests the copies and the build
# would read a previous run's leftovers.
if [ -e "$scratch" ]; then
  echo "rollover-rehearsal: refusing: $scratch exists — every rehearsal starts from a fresh copy" >&2
  exit 2
fi
mkdir -p "$(dirname "$scratch")"
mkdir "$scratch"
echo "$biennium $scenario" >"$scratch/.rehearsal"
cp -a "$source_root/raw" "$scratch/raw"
cp -a "$source_root/data/datasets" "$scratch/datasets"
# The receipt the nightly keeps beside its duckdb (#748), which it falls back to when the
# backup's is refused. Without it a rehearsal would confirm no text then, and the publisher
# would refuse a run production makes.
if [ -e "$source_root/data/text-receipt.json" ]; then
  cp -a "$source_root/data/text-receipt.json" "$scratch/text-receipt.json"
fi

export USA_WA_BIENNIUM="$biennium"
export USA_WA_RAW_ROOT="$scratch/raw"
export USA_WA_PIPELINE_DB="$scratch/pipeline.duckdb"
export USA_WA_DATASETS_ROOT="$scratch/datasets"
export USA_WA_TEXT_ROOT="${USA_WA_TEXT_ROOT:-$source_root/text}"
export USA_WA_JOB_LEDGER=0
export PIPELINE_NIGHTLY_REHEARSAL="$scratch"
export PIPELINE_NIGHTLY_ROOT="$code_root"

UV="${PIPELINE_NIGHTLY_UV:-/usr/local/bin/uv run --frozen --no-sync}"
harvests="usa_wa_adapter_legislature.raw_harvest usa_wa_adapter_legislature.legislation.raw_harvest usa_wa_adapter_legislature.amendments.raw_harvest usa_wa_adapter_pdc.raw_harvest usa_wa_adapter_sos.raw_harvest usa_wa_adapter_legislature.leg_documents.raw_harvest usa_wa_adapter_legislature.ocrfiles.raw_harvest"
if [ "$scenario" = replay ]; then
  # Since #599 the nightly lands the next biennium's WSL wires every morning, so the copied
  # store already is the published case: replaying it asks upstream nothing (#451).
  export PIPELINE_NIGHTLY_SKIP="$harvests"
elif [ "$scenario" = partial ]; then
  (cd "$code_root" && $UV python scripts/rehearsal_roster.py \
    --root "$scratch/raw" --from "$outgoing" --to "$biennium" --keep "$keep")
  # A live harvest would re-fetch sponsors:<next> and supersede the synthesized wire.
  export PIPELINE_NIGHTLY_SKIP="$harvests"
else
  # The RCW and WAC refresh never runs in a rehearsal (#761): its lock and its daily cap live
  # in the scratch copy, so nothing would hold it to the host's.
  export PIPELINE_NIGHTLY_SKIP="usa_wa_adapter_legislature.ocrfiles.raw_harvest"
fi

echo "rollover-rehearsal: $scenario under $biennium in $scratch"
rc=0
bash "$code_root/scripts/pipeline-nightly.sh" 2>&1 | tee "$scratch/nightly.log" || rc=${PIPESTATUS[0]}
echo "rollover-rehearsal: $scenario exit $rc — scratch $scratch"
exit "$rc"
