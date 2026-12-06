#!/usr/bin/env bash
set -Eeuo pipefail
trap 'echo "STEP7A_CANARY=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

: "${SIRUI_REPO_ROOT:?SIRUI_REPO_ROOT is not set}"
: "${EXPECTED_REVISION:?EXPECTED_REVISION is not set}"
: "${CANARY_OUTPUT_ROOT:?CANARY_OUTPUT_ROOT is not set}"
: "${CANARY_RUN_DIR:?CANARY_RUN_DIR is not set}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh

test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain)"
test "$SIRUI_DB_NAME" = l2
test "$SIRUI_L1_DB_NAME" = l1
test "$SIRUI_CPU_QUOTA" = 16
test "$SIRUI_MEM_QUOTA_GIB" = 120
case "$CANARY_OUTPUT_ROOT" in /*) ;; *) exit 2 ;; esac
case "$CANARY_RUN_DIR" in /*) ;; *) exit 2 ;; esac
test ! -e "$CANARY_OUTPUT_ROOT"
test ! -e "$CANARY_RUN_DIR"
mkdir -p "$(dirname "$CANARY_OUTPUT_ROOT")" "$(dirname "$CANARY_RUN_DIR")"
mkdir "$CANARY_OUTPUT_ROOT"
mkdir "$CANARY_RUN_DIR"
mkdir "$CANARY_RUN_DIR/guards" "$CANARY_RUN_DIR/logs"

CANONICAL_ROOT="$SIRUI_OUTPUT_ROOT/algobench"
test -d "$CANONICAL_ROOT/hist_baselines"
test ! -e "$CANARY_OUTPUT_ROOT/panel_win0930_1030"
ln -s "$CANONICAL_ROOT/hist_baselines" "$CANARY_OUTPUT_ROOT/hist_baselines"
test "$(readlink -f "$CANARY_OUTPUT_ROOT/hist_baselines")" \
  = "$(readlink -f "$CANONICAL_ROOT/hist_baselines")"

GUARD_POINTER="$CANARY_RUN_DIR/guards/panel.manifest_path"
GUARD_LOG="$CANARY_RUN_DIR/logs/panel.log"
python scripts/run_guarded.py \
  --name "step7a_canary_$(git rev-parse --short HEAD)" \
  --memory-max 100G \
  --manifest-pointer --manifest-out "$GUARD_POINTER" \
  --log "$GUARD_LOG" \
  --watchdog-timeout 7200 \
  --watchdog-path "$CANARY_OUTPUT_ROOT/performance/query_telemetry.jsonl" \
  --watchdog-path "$CANARY_OUTPUT_ROOT/panel_win0930_1030/shards" -- \
  python -u scripts/run_formal_panel.py \
    --start 2020-01-02 --end 2020-01-07 --phase train \
    --workers 4 --compute-workers 8 --parser-threads 8 \
    --stock-day-progress \
    --output-root "$CANARY_OUTPUT_ROOT"

test -s "$GUARD_POINTER"
GUARD_MANIFEST="$(cat "$GUARD_POINTER")"
test -s "$GUARD_MANIFEST"
jq -e '
  (.exit_code == 0)
  and (.killed_by_guard == false)
  and (.termination_reason == null)
  and (.scope.events_source == "memory.events")
  and (.parent_slice.events_source == "memory.events.local")
  and (.scope.events_delta.max == 0)
  and (.scope.events_delta.oom == 0)
  and (.scope.events_delta.oom_kill == 0)
  and (.parent_slice.events_delta.oom_kill == 0)
' "$GUARD_MANIFEST" >/dev/null
grep -F \
  "formal-panel dates=4 processed=4 skipped=0 failed=0" \
  "$GUARD_LOG" >/dev/null

SCHEDULER_MANIFEST="$CANARY_OUTPUT_ROOT/panel_win0930_1030/scheduler/scheduler_2020-01-02_2020-01-07.jsonl"
test -s "$SCHEDULER_MANIFEST"
head -n 1 "$SCHEDULER_MANIFEST" | jq -e '
  (.record_type == "run")
  and (.extract_workers == 4)
  and (.compute_workers == 8)
  and (.parser_threads_per_stream == 8)
  and (.materialized_day_limit == 1)
  and (.max_materialized_days_observed <= 1)
  and (.max_compute_tasks_in_flight_observed <= 8)
' >/dev/null

python - "$CANARY_OUTPUT_ROOT" <<'PY'
from __future__ import annotations

import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
days = ("2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07")
for day in days:
    shard = root / "panel_win0930_1030" / "shards" / f"date={day}.parquet"
    telemetry = (
        root
        / "panel_win0930_1030"
        / "shards"
        / f"date={day}.telemetry.json"
    )
    assert shard.is_file() and shard.stat().st_size > 0, shard
    payload = json.loads(telemetry.read_text(encoding="utf-8"))
    assert payload["status"] == "success", (day, payload.get("status"))
    assert payload["date"] == day, (day, payload.get("date"))
PY

sha256sum "$GUARD_MANIFEST" "$SCHEDULER_MANIFEST" \
  > "$CANARY_RUN_DIR/canary_evidence.sha256"
CANARY_RESULT="$CANARY_RUN_DIR/canary_result.json"
jq -n \
  --arg revision "$EXPECTED_REVISION" \
  --arg output_root "$CANARY_OUTPUT_ROOT" \
  --arg run_dir "$CANARY_RUN_DIR" \
  --arg guard_manifest "$GUARD_MANIFEST" \
  --arg scheduler_manifest "$SCHEDULER_MANIFEST" \
  '{
    passed:true,
    revision:$revision,
    output_root:$output_root,
    run_dir:$run_dir,
    dates:["2020-01-02","2020-01-03","2020-01-06","2020-01-07"],
    resume:false,
    extract_workers:4,
    compute_workers:8,
    parser_threads_per_stream:8,
    memory_max:"100G",
    guard_manifest:$guard_manifest,
    scheduler_manifest:$scheduler_manifest
  }' > "$CANARY_RESULT.tmp"
jq -e '.passed == true' "$CANARY_RESULT.tmp" >/dev/null
mv "$CANARY_RESULT.tmp" "$CANARY_RESULT"

printf 'STEP7A_CANARY=PASS revision=%s evidence=%s\n' \
  "$EXPECTED_REVISION" "$CANARY_RESULT"
