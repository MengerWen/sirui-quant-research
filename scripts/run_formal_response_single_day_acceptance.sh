#!/usr/bin/env bash
set -Eeuo pipefail
trap 'echo "FORMAL_RESPONSE_SINGLE_DAY=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
cd "$REPO_ROOT"
source scripts/server-env.sh

: "${SIRUI_SINGLE_DAY_STUDY_ROOT:?fresh formal-storage study root is required}"
: "${SIRUI_SINGLE_DAY_SCRATCH_ROOT:?fresh local scratch root is required}"
: "${SIRUI_RUNTIME_BUNDLE_ROOT:?prepared response runtime bundle is required}"
: "${SIRUI_EXPECTED_REVISION:?expected git revision is required}"

DATE="2026-04-01"
RESPONSE_MODE="optimized"
STUDY_ROOT="$SIRUI_SINGLE_DAY_STUDY_ROOT"
ROOT="$STUDY_ROOT/algobench"
SCRATCH_ROOT="$SIRUI_SINGLE_DAY_SCRATCH_ROOT"
RUNTIME_ROOT="$SIRUI_RUNTIME_BUNDLE_ROOT"
REVISION="$(git rev-parse HEAD)"
SHORT_REVISION="$(git rev-parse --short=8 HEAD)"
STUDY_CONFIG="因子/algobench/configs/formal_logic_intraday_2026q2.yaml"
EVALUATION_CONFIG="因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
REGISTRY="PLAN/factor_preregister_2026q2_intraday.yaml"

test "$SIRUI_DB_NAME" = l2
test "$REVISION" = "$SIRUI_EXPECTED_REVISION"
test -z "$(git status --porcelain)"
case "$STUDY_ROOT" in /*) ;; *) echo "study root must be absolute" >&2; exit 2 ;; esac
case "$SCRATCH_ROOT" in /*) ;; *) echo "scratch root must be absolute" >&2; exit 2 ;; esac
case "$RUNTIME_ROOT" in /*) ;; *) echo "runtime root must be absolute" >&2; exit 2 ;; esac
test "$(realpath -m -- "$STUDY_ROOT")" = "$STUDY_ROOT"
test "$(realpath -m -- "$SCRATCH_ROOT")" = "$SCRATCH_ROOT"
test "$(realpath -m -- "$RUNTIME_ROOT")" = "$RUNTIME_ROOT"
[[ "$STUDY_ROOT" == /home/wenjie/hdd-store/* ]]
[[ "$SCRATCH_ROOT" == /tmp/* ]]
[[ "$RUNTIME_ROOT" == /home/wenjie/hdd-store/* ]]
test ! -e "$STUDY_ROOT"
test ! -e "$SCRATCH_ROOT"
test -d "$RUNTIME_ROOT"

filesystem_type() {
  findmnt -n -o FSTYPE -T "$1" | head -n 1
}

OUTPUT_FILESYSTEM="$(filesystem_type "$(dirname "$STUDY_ROOT")")"
SCRATCH_FILESYSTEM="$(filesystem_type /tmp)"
RUNTIME_FILESYSTEM="$(filesystem_type "$RUNTIME_ROOT")"
test "$OUTPUT_FILESYSTEM" = "fuse.s3fs"
test "$SCRATCH_FILESYSTEM" = "tmpfs"
test "$RUNTIME_FILESYSTEM" = "fuse.s3fs"

RUNTIME_MANIFEST="$RUNTIME_ROOT/RUNTIME_BUNDLE.json"
test -s "$RUNTIME_MANIFEST"
jq -e '
  (.status == "complete")
  and (.pending_parameter_set_count == 0)
  and (.pending_calibration_specification_count == 0)
  and (.contains_raw_l2_rows == false)
  and (.copied_source_day_bucket_files == 0)
  and (.contains_derived_day_buckets == false)
  and (.contains_placebo == false)
' "$RUNTIME_MANIFEST" >/dev/null

PARAM_RELATIVE="$(jq -er '.params_frozen.relative_path' "$RUNTIME_MANIFEST")"
PARAM_MANIFEST_RELATIVE="$(jq -er '.parameter_manifest.relative_path' "$RUNTIME_MANIFEST")"
BASELINE_MANIFEST_RELATIVE="$(jq -er '.baseline_manifest.relative_path' "$RUNTIME_MANIFEST")"
for relative in \
  "$PARAM_RELATIVE" \
  "$PARAM_MANIFEST_RELATIVE" \
  "$BASELINE_MANIFEST_RELATIVE"
do
  case "$relative" in
    /*|../*|*/../*|*/..) echo "unsafe runtime relative path: $relative" >&2; exit 2 ;;
  esac
done
PARAM_PATH="$RUNTIME_ROOT/$PARAM_RELATIVE"
PARAM_MANIFEST_PATH="$RUNTIME_ROOT/$PARAM_MANIFEST_RELATIVE"
BASELINE_MANIFEST_PATH="$RUNTIME_ROOT/$BASELINE_MANIFEST_RELATIVE"
test -s "$PARAM_PATH"
test -s "$PARAM_MANIFEST_PATH"
test -s "$BASELINE_MANIFEST_PATH"
PARAM_HASH="$(sha256sum "$PARAM_PATH" | awk '{print $1}')"
PARAM_MANIFEST_HASH="$(sha256sum "$PARAM_MANIFEST_PATH" | awk '{print $1}')"
BASELINE_MANIFEST_HASH="$(sha256sum "$BASELINE_MANIFEST_PATH" | awk '{print $1}')"
RUNTIME_MANIFEST_HASH="$(sha256sum "$RUNTIME_MANIFEST" | awk '{print $1}')"
test "$PARAM_HASH" = "$(jq -er '.params_frozen.sha256' "$RUNTIME_MANIFEST")"
test "$PARAM_MANIFEST_HASH" = \
  "$(jq -er '.parameter_manifest.sha256' "$RUNTIME_MANIFEST")"
test "$BASELINE_MANIFEST_HASH" = \
  "$(jq -er '.baseline_manifest.sha256' "$RUNTIME_MANIFEST")"

LIQUIDITY_DATES_PATH="$(jq -er '
  .source_liquidity_artifacts[]
  | select(.relative_path | endswith("liquidity_group_2026q2_dates_v1.parquet"))
  | .path
' "$RUNTIME_MANIFEST")"
LIQUIDITY_DATES_HASH="$(jq -er '
  .source_liquidity_artifacts[]
  | select(.relative_path | endswith("liquidity_group_2026q2_dates_v1.parquet"))
  | .sha256
' "$RUNTIME_MANIFEST")"
test -s "$LIQUIDITY_DATES_PATH"
test "$(sha256sum "$LIQUIDITY_DATES_PATH" | awk '{print $1}')" = \
  "$LIQUIDITY_DATES_HASH"
LIQUIDITY_ROOT="$(dirname "$LIQUIDITY_DATES_PATH")"

REFERENCE_ROOT="$(jq -er '.source_reference.path' "$RUNTIME_MANIFEST")"
test -d "$REFERENCE_ROOT"
test "$(jq -er '.source_reference.artifacts | length' "$RUNTIME_MANIFEST")" -eq 3
while IFS=$'\t' read -r path expected_hash
do
  test -s "$path"
  test "$(sha256sum "$path" | awk '{print $1}')" = "$expected_hash"
done < <(
  jq -er '.source_reference.artifacts[] | [.path, .sha256] | @tsv' \
    "$RUNTIME_MANIFEST"
)

mkdir -p "$STUDY_ROOT" "$SCRATCH_ROOT"
test "$(filesystem_type "$STUDY_ROOT")" = "fuse.s3fs"
test "$(filesystem_type "$SCRATCH_ROOT")" = "tmpfs"
export SIRUI_OUTPUT_ROOT="$STUDY_ROOT"
export SIRUI_SCRATCH_ROOT="$SCRATCH_ROOT"

mkdir -p \
  "$ROOT/hist_baselines/hist_baseline_v1/win_0930_0933" \
  "$ROOT/calibration" \
  "$ROOT/anchors/raw"
ln -s \
  "$RUNTIME_ROOT/hist_baselines/hist_baseline_v1/win_0930_0933/frozen" \
  "$ROOT/hist_baselines/hist_baseline_v1/win_0930_0933/frozen"
ln -s "$LIQUIDITY_ROOT" "$ROOT/calibration/liquidity"
ln -s "$REFERENCE_ROOT" "$ROOT/anchors/raw/reference"
ln -s "$RUNTIME_MANIFEST" "$ROOT/RUNTIME_BUNDLE.json"

PREFLIGHT="$STUDY_ROOT/PREFLIGHT.json"
python - \
  "$PREFLIGHT" \
  "$ROOT" \
  "$SCRATCH_ROOT" \
  "$RUNTIME_ROOT" \
  "$RUNTIME_MANIFEST_HASH" \
  "$PARAM_HASH" \
  "$BASELINE_MANIFEST_HASH" \
  "$REVISION" \
  "$DATE" \
  "$OUTPUT_FILESYSTEM" \
  "$SCRATCH_FILESYSTEM" \
  "$RUNTIME_FILESYSTEM" \
  "$EVALUATION_CONFIG" \
  "$REGISTRY" \
  "$PARAM_PATH" <<'PY'
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

repo = Path.cwd()
source = repo / "因子" / "algobench" / "src"
sys.path.insert(0, str(source))
from algobench.formal_engine import PreregisterCatalog
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_scorers import build_formal_scorer_registry

(
    output,
    output_root,
    scratch_root,
    runtime_root,
    runtime_hash,
    params_hash,
    baseline_hash,
    revision,
    day,
    output_fs,
    scratch_fs,
    runtime_fs,
    evaluation_config,
    registry,
    parameters,
) = sys.argv[1:]
specs = load_formal_evaluation_specs(evaluation_config)
binding = specs.evaluation("intraday_open3m_vwap0944_0945_v1")
window = specs.factor_windows[binding.factor_window_id]
catalog = PreregisterCatalog.from_path(
    registry,
    frozen_parameters_path=parameters,
    window_spec=window,
)
scorers = build_formal_scorer_registry()
payload = {
    "status": "complete",
    "revision": revision,
    "date": day,
    "response_execution_mode": "optimized",
    "explicit_code_whitelist": False,
    "output_root": output_root,
    "output_filesystem": output_fs,
    "scratch_root": scratch_root,
    "scratch_filesystem": scratch_fs,
    "runtime_bundle_root": runtime_root,
    "runtime_filesystem": runtime_fs,
    "runtime_manifest_sha256": runtime_hash,
    "params_frozen_sha256": params_hash,
    "baseline_manifest_sha256": baseline_hash,
    "evaluation_config_hash": specs.config_hash,
    "registry_hash": catalog.registry_hash,
    "scorer_registry_hash": scorers.registry_hash,
    "resources": {
        "memory_max": "100G",
        "extract_workers": 2,
        "compute_workers": 16,
        "compute_queue_depth": 18,
        "parser_threads_per_stream": 4,
        "materialized_day_limit": 1,
        "worker_internal_threads": 1,
    },
}
target = Path(output)
temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
temporary.write_text(
    json.dumps(payload, sort_keys=True, indent=2) + "\n",
    encoding="utf-8",
)
os.replace(temporary, target)
PY
test -s "$PREFLIGHT"

mkdir -p "$STUDY_ROOT/guards" "$STUDY_ROOT/logs"
GUARD_POINTER="$STUDY_ROOT/guards/panel.manifest_path"
GUARD_LOG="$STUDY_ROOT/logs/panel.log"
python scripts/run_guarded.py \
  --name "formal_response_full_${SHORT_REVISION}" \
  --memory-max 100G \
  --manifest-out "$GUARD_POINTER" \
  --log "$GUARD_LOG" \
  --watchdog-timeout 7200 \
  --watchdog-check-interval 30 \
  --watchdog-cpu-progress \
  --watchdog-path "$ROOT/performance/query_telemetry.jsonl" \
  --watchdog-path "$ROOT/formal_multiwindow" -- \
  python -u scripts/run_formal_panel.py \
  --start "$DATE" \
  --end "$DATE" \
  --phase evaluation \
  --workers 2 \
  --compute-workers 16 \
  --compute-queue-depth 18 \
  --parser-threads 4 \
  --materialized-day-limit 1 \
  --worker-internal-threads 1 \
  --train-artifact-mode sufficient \
  --pair-scoring-mode stream \
  --event-replay-mode fused \
  --response-execution-mode "$RESPONSE_MODE" \
  --evaluation-config "$EVALUATION_CONFIG" \
  --evaluation-id intraday_open3m_vwap0944_0945_v1 \
  --registry "$REGISTRY" \
  --frozen-parameters-root "$RUNTIME_ROOT" \
  --no-build-labels \
  --output-root "$ROOT" \
  --derived-scratch-root "$SCRATCH_ROOT/evaluation" \
  --stock-day-progress

test -s "$GUARD_POINTER"
RESULT="$STUDY_ROOT/FULL_SINGLE_DAY_ACCEPTANCE.json"
python scripts/validate_formal_response_single_day_acceptance.py \
  --output-root "$ROOT" \
  --runtime-bundle "$RUNTIME_ROOT" \
  --guard-pointer "$GUARD_POINTER" \
  --date "$DATE" \
  --json-output "$RESULT"
test -s "$RESULT"
jq -e '.status == "complete"' "$RESULT" >/dev/null
echo "FORMAL_RESPONSE_SINGLE_DAY=COMPLETE result=$RESULT output=$ROOT"
