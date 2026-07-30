#!/usr/bin/env bash
set -Eeuo pipefail

TASK=""
BUSINESS_REVISION=""
EXECUTION_REVISION=""
SOURCE_OUTPUT=""
SOURCE_SCRATCH=""
SOURCE_HOT=""
CONTINUATION_ID=""
CONTINUATION_ROOT=""
PERSISTENT_SCRATCH_ROOT=""
HOT_SCRATCH_ROOT=""
STUDY_CONFIG=""
SOURCE_EVIDENCE=""
RESUME_READINESS=""
POST_PANEL_EVIDENCE=""
RESUME=0
RESUME_FROM_FACTOR_EVALUATION=0
RESUME_FROM_OUTPUT_VALIDATION=0
PRIOR_CONTINUATION_ROOT=""

die() {
  printf 'intraday resume task: %s\n' "$*" >&2
  exit 2
}

need_value() {
  [[ "$#" -ge 2 && -n "$2" ]] || die "$1 requires a non-empty value"
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --task) need_value "$@"; TASK="$2"; shift 2 ;;
    --business-revision)
      need_value "$@"; BUSINESS_REVISION="$2"; shift 2 ;;
    --execution-revision)
      need_value "$@"; EXECUTION_REVISION="$2"; shift 2 ;;
    --source-output-root)
      need_value "$@"; SOURCE_OUTPUT="$2"; shift 2 ;;
    --source-scratch-root)
      need_value "$@"; SOURCE_SCRATCH="$2"; shift 2 ;;
    --source-hot-root)
      need_value "$@"; SOURCE_HOT="$2"; shift 2 ;;
    --continuation-id)
      need_value "$@"; CONTINUATION_ID="$2"; shift 2 ;;
    --continuation-root)
      need_value "$@"; CONTINUATION_ROOT="$2"; shift 2 ;;
    --persistent-scratch-root)
      need_value "$@"; PERSISTENT_SCRATCH_ROOT="$2"; shift 2 ;;
    --hot-scratch-root)
      need_value "$@"; HOT_SCRATCH_ROOT="$2"; shift 2 ;;
    --study-config)
      need_value "$@"; STUDY_CONFIG="$2"; shift 2 ;;
    --source-evidence)
      need_value "$@"; SOURCE_EVIDENCE="$2"; shift 2 ;;
    --resume-readiness)
      need_value "$@"; RESUME_READINESS="$2"; shift 2 ;;
    --post-panel-evidence)
      need_value "$@"; POST_PANEL_EVIDENCE="$2"; shift 2 ;;
    --resume-from-factor-evaluation)
      RESUME_FROM_FACTOR_EVALUATION=1; shift ;;
    --resume-from-output-validation)
      RESUME_FROM_FACTOR_EVALUATION=1
      RESUME_FROM_OUTPUT_VALIDATION=1
      shift
      ;;
    --prior-continuation-root)
      need_value "$@"; PRIOR_CONTINUATION_ROOT="$2"; shift 2 ;;
    --resume) RESUME=1; shift ;;
    --no-resume) die "--no-resume is forbidden" ;;
    *) die "unknown argument: $1" ;;
  esac
done

[[ "$TASK" = evaluation_full_resume ]] ||
  die "only evaluation_full_resume is accepted"
[[ "$BUSINESS_REVISION" =~ ^[0-9a-f]{40}$ ]] ||
  die "business revision must be a full lowercase Git SHA"
[[ "$EXECUTION_REVISION" =~ ^[0-9a-f]{40}$ ]] ||
  die "execution revision must be a full lowercase Git SHA"
[[ "$RESUME" -eq 1 ]] || die "explicit --resume is required"
if [[ "$RESUME_FROM_FACTOR_EVALUATION" -eq 1 ]]; then
  [[ "$PRIOR_CONTINUATION_ROOT" = /* ]] ||
    die "factor recovery requires an absolute prior continuation root"
  [[ -d "$PRIOR_CONTINUATION_ROOT" ]] ||
    die "prior continuation root does not exist"
else
  [[ -z "$PRIOR_CONTINUATION_ROOT" ]] ||
    die "prior continuation root requires factor recovery mode"
fi

for value in \
  "$SOURCE_OUTPUT" \
  "$SOURCE_SCRATCH" \
  "$SOURCE_HOT" \
  "$CONTINUATION_ROOT" \
  "$PERSISTENT_SCRATCH_ROOT" \
  "$HOT_SCRATCH_ROOT" \
  "$STUDY_CONFIG" \
  "$SOURCE_EVIDENCE" \
  "$RESUME_READINESS" \
  "$POST_PANEL_EVIDENCE"
do
  [[ "$value" = /* ]] || die "all run and evidence paths must be absolute"
done
[[ "$SOURCE_OUTPUT" != "$CONTINUATION_ROOT" ]] ||
  die "source output and continuation root must differ"
[[ "$SOURCE_SCRATCH" != "$PERSISTENT_SCRATCH_ROOT" ]] ||
  die "source and continuation persistent roots must differ"
[[ "$SOURCE_HOT" != "$HOT_SCRATCH_ROOT" ]] ||
  die "source and continuation hot roots must differ"
[[ -d "$SOURCE_OUTPUT" ]] || die "source output does not exist"
[[ -d "$SOURCE_SCRATCH" ]] || die "source scratch does not exist"
[[ -d "$SOURCE_HOT" ]] || die "source hot root does not exist"
[[ -d "$CONTINUATION_ROOT" ]] ||
  die "launcher-created continuation root is required"
[[ -d "$PERSISTENT_SCRATCH_ROOT" ]] ||
  die "launcher-created persistent root is required"
[[ -d "$HOT_SCRATCH_ROOT" ]] ||
  die "launcher-created hot root is required"
[[ -f "$STUDY_CONFIG" ]] || die "study config does not exist"
[[ -f "$SOURCE_EVIDENCE" ]] || die "source evidence does not exist"
[[ -f "$RESUME_READINESS" ]] || die "resume readiness does not exist"
if [[ "$RESUME_FROM_FACTOR_EVALUATION" -eq 1 ]]; then
  [[ -f "$POST_PANEL_EVIDENCE" ]] ||
    die "factor recovery requires inherited post-panel evidence"
  jq -e '
    (.status == "passed") and
    (.reused_artifacts_unchanged == true) and
    (.reused_date_count == 41) and
    (.processed_date_count == 19) and
    (.complete_date_count == 60) and
    (.missing_date_count == 0) and
    ((.failures // []) | length == 0)
  ' "$POST_PANEL_EVIDENCE" >/dev/null
  jq -e '
    (.stages.panel_labels.status == "completed") and
    (.stages.panel_labels.exit_code == 0)
  ' "$PRIOR_CONTINUATION_ROOT/EVALUATION_CONTINUATION_STAGES.json" \
    >/dev/null
  if [[ "$RESUME_FROM_OUTPUT_VALIDATION" -eq 1 ]]; then
    jq -e '
      (.stages.factor_evaluation.status == "completed") and
      (.stages.factor_evaluation.exit_code == 0) and
      (.stages.factor_evaluation.output_manifest_sha256 |
        test("^[0-9a-f]{64}$"))
    ' "$PRIOR_CONTINUATION_ROOT/EVALUATION_CONTINUATION_STAGES.json" \
      >/dev/null
  fi
else
  [[ ! -e "$POST_PANEL_EVIDENCE" ]] ||
    die "post-panel evidence already exists"
fi

OWNERSHIP="$CONTINUATION_ID:$EXECUTION_REVISION"
for root in \
  "$CONTINUATION_ROOT" \
  "$PERSISTENT_SCRATCH_ROOT" \
  "$HOT_SCRATCH_ROOT"
do
  marker="$root/.resume-launcher-owned"
  [[ -f "$marker" ]] || die "launcher ownership marker is missing"
  [[ "$(cat "$marker")" = "$OWNERSHIP" ]] ||
    die "launcher ownership marker identity mismatch"
done
rm -- "$HOT_SCRATCH_ROOT/.resume-launcher-owned"

[[ "$(git branch --show-current)" = main ]] ||
  die "server branch is not main"
[[ -z "$(git status --porcelain)" ]] || die "server checkout is dirty"
[[ "$(git rev-parse HEAD)" = "$EXECUTION_REVISION" ]] ||
  die "server HEAD differs from execution revision"
[[ "$(git rev-parse origin/main)" = "$EXECUTION_REVISION" ]] ||
  die "origin/main differs from execution revision"
EXECUTION_REPO_ROOT="$(git rev-parse --show-toplevel)"

SEMANTIC_PATHS=(
  因子/algobench/src
  因子/clusterlob/src
  因子/factor_lab/src
  因子/lowlat/src
  lv2_snapshot_workspace/src
  因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v4.yaml
  因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml
  PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml
  scripts/run_formal_panel.py
  scripts/evaluate_formal_factors.py
  scripts/validate_intraday_study_outputs.py
  scripts/record_intraday_evaluation_stage.py
)
git diff --exit-code "$BUSINESS_REVISION" "$EXECUTION_REVISION" \
  -- "${SEMANTIC_PATHS[@]}"

jq -e \
  --arg business "$BUSINESS_REVISION" \
  --arg output "$SOURCE_OUTPUT" '
    (.schema_version == "intraday_resume_source_evidence_v1") and
    (.status == "passed") and
    (.business_revision == $business) and
    (.source_output == $output) and
    (.reused_date_count == 41) and
    (.missing_date_count == 19) and
    (.root_cause.verification ==
      "externally_observed_not_independently_verified_in_source_logs") and
    (.root_cause.approved_exception == true) and
    (.root_cause.claim_as_source_native_evidence == false) and
    ((.failures // []) | length == 0)
  ' "$SOURCE_EVIDENCE" >/dev/null

jq -e \
  --arg business "$BUSINESS_REVISION" \
  --arg execution "$EXECUTION_REVISION" '
    (.schema_version == "intraday_resume_readiness_v1") and
    (.status == "passed") and
    (.ready == true) and
    (.business_revision == $business) and
    (.execution_revision == $execution) and
    (.reused_date_count == 41) and
    (.missing_date_count == 19) and
    (.semantic_diff_empty == true) and
    ((.failures // []) | length == 0)
  ' "$RESUME_READINESS" >/dev/null

SOURCE_RUNTIME_ROOT="$SOURCE_SCRATCH/runtime-bundle"
RUNTIME_MANIFEST="$SOURCE_RUNTIME_ROOT/RUNTIME_BUNDLE.json"
[[ -f "$RUNTIME_MANIFEST" ]] || die "verified runtime bundle is missing"
python - "$SOURCE_RUNTIME_ROOT" "$BUSINESS_REVISION" <<'PY'
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve()
revision = sys.argv[2]
manifest = json.loads(
    (root / "RUNTIME_BUNDLE.json").read_text(encoding="utf-8")
)
files = manifest.get("runtime_files")
if (
    manifest.get("schema_version") != "formal_response_runtime_bundle_v1"
    or manifest.get("status") != "complete"
    or manifest.get("target_revision") != revision
    or manifest.get("contains_raw_l2_rows") is not False
    or not isinstance(files, list)
    or manifest.get("runtime_file_count") != len(files)
    or len(files) != 5
):
    raise SystemExit("runtime bundle identity mismatch")
total = 0
for record in files:
    path = root / str(record["relative_path"])
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    size = path.stat().st_size
    if digest != record.get("sha256") or size != record.get("bytes"):
        raise SystemExit(f"runtime bundle file mismatch: {path}")
    total += size
if total != manifest.get("runtime_bytes"):
    raise SystemExit("runtime bundle byte count mismatch")
PY

mapfile -t STUDY_BINDINGS < <(
  python - "$STUDY_CONFIG" <<'PY'
from pathlib import Path
import sys
import yaml

document = yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8"))
if not isinstance(document, dict):
    raise SystemExit("study config must be a mapping")
for key in ("evaluation_config", "registry"):
    value = str(document.get(key, "")).strip()
    if not value or not Path(value).is_file():
        raise SystemExit(f"study binding is unavailable: {key}={value}")
    print(value)
PY
)
[[ "${#STUDY_BINDINGS[@]}" -eq 2 ]] ||
  die "study config bindings are incomplete"
EVALUATION_CONFIG="${STUDY_BINDINGS[0]}"
REGISTRY="${STUDY_BINDINGS[1]}"
BENCH_CONFIG="因子/algobench/configs/default.yaml"
[[ -f "$BENCH_CONFIG" ]] || die "bench config does not exist"

SERVER_TASK_RESULT="$CONTINUATION_ROOT/SERVER_TASK_RESULT.json"
START_EPOCH="$(date +%s)"
finish() {
  local exit_code="$?"
  trap - EXIT
  python - \
    "$SERVER_TASK_RESULT" \
    "$exit_code" \
    "$START_EPOCH" \
    "$TASK" \
    "$BUSINESS_REVISION" \
    "$EXECUTION_REVISION" \
    "$CONTINUATION_ID" <<'PY' || true
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
import uuid

target = Path(sys.argv[1])
exit_code = int(sys.argv[2])
payload = {
    "schema_version": "intraday_resume_server_task_result_v1",
    "status": "complete" if exit_code == 0 else "failed",
    "exit_code": exit_code,
    "task": sys.argv[4],
    "business_revision": sys.argv[5],
    "execution_revision": sys.argv[6],
    "continuation_id": sys.argv[7],
    "ended_at": datetime.now(timezone.utc).isoformat(),
    "wall_seconds": max(0, int(time.time()) - int(sys.argv[3])),
}
temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
temporary.write_text(
    json.dumps(payload, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
os.replace(temporary, target)
PY
  exit "$exit_code"
}
trap finish EXIT

ORIGINAL_FAILURE_DIR="$CONTINUATION_ROOT/evidence/original_failure"
mkdir -p "$ORIGINAL_FAILURE_DIR"
while IFS=$'\t' read -r name source expected_hash; do
  [[ -n "$name" && -f "$source" ]] ||
    die "source sidecar inventory is invalid"
  destination="$ORIGINAL_FAILURE_DIR/$name--$(basename "$source")"
  cp --no-clobber -- "$source" "$destination"
  [[ "$(sha256sum "$destination" | awk '{print $1}')" = "$expected_hash" ]] ||
    die "copied source sidecar hash mismatch: $name"
done < <(
  jq -r '
    .original_sidecars
    | to_entries[]
    | [.key, .value.path, .value.sha256]
    | @tsv
  ' "$SOURCE_EVIDENCE"
)

STAGE_LEDGER="$CONTINUATION_ROOT/EVALUATION_CONTINUATION_STAGES.json"
GUARD_POINTER="${SIRUI_TASK_GUARD_POINTER:?}"
FORMAL_LOG="${SIRUI_RESUME_FORMAL_LOG:?}"
ALGOBENCH_ROOT="$SOURCE_OUTPUT/algobench"
BUSINESS_CHECKOUT="$PERSISTENT_SCRATCH_ROOT/business-revision-checkout"
mkdir -p "$HOT_SCRATCH_ROOT/derived"

stage_begin() {
  python scripts/record_intraday_evaluation_stage.py \
    --event begin \
    --stage "$1" \
    --ledger "$STAGE_LEDGER" \
    --business-revision "$BUSINESS_REVISION" \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$REGISTRY" \
    --frozen-parameters-root "$SOURCE_RUNTIME_ROOT" \
    --guard-pointer "$GUARD_POINTER"
}

stage_end() {
  local stage="$1"
  local exit_code="$2"
  local output_root="$3"
  shift 3
  local include_args=()
  local pattern
  for pattern in "$@"; do
    include_args+=(--include-glob "$pattern")
  done
  python scripts/record_intraday_evaluation_stage.py \
    --event end \
    --stage "$stage" \
    --ledger "$STAGE_LEDGER" \
    --business-revision "$BUSINESS_REVISION" \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$REGISTRY" \
    --frozen-parameters-root "$SOURCE_RUNTIME_ROOT" \
    --guard-pointer "$GUARD_POINTER" \
    --output-root "$output_root" \
    "${include_args[@]}" \
    --exit-code "$exit_code"
}

run_resume_panel() {
  python -u scripts/run_formal_panel.py \
    --start 2026-04-01 \
    --end 2026-06-30 \
    --phase evaluation \
    --workers "${SIRUI_EXTRACT_WORKERS:?}" \
    --compute-workers "${SIRUI_COMPUTE_WORKERS:?}" \
    --compute-queue-depth "${SIRUI_COMPUTE_QUEUE_DEPTH:?}" \
    --parser-threads "${SIRUI_PARSER_THREADS_PER_STREAM:?}" \
    --materialized-day-limit "${SIRUI_MATERIALIZED_DAY_LIMIT:?}" \
    --worker-internal-threads "${SIRUI_WORKER_INTERNAL_THREADS:?}" \
    --train-artifact-mode sufficient \
    --pair-scoring-mode stream \
    --event-replay-mode fused \
    --response-execution-mode optimized \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --evaluation-id intraday_open3m_vwap0944_0945_v1 \
    --registry "$REGISTRY" \
    --frozen-parameters-root "$SOURCE_RUNTIME_ROOT" \
    --build-labels \
    --output-root "$SOURCE_OUTPUT/algobench" \
    --derived-scratch-root "$HOT_SCRATCH_ROOT/derived" \
    --stock-day-progress \
    --study-date-subset \
    --resume
}

EXPECTED_SUMMARY="formal-multiwindow dates=60 windows=1 processed=19 skipped=41 failed=0"
if [[ "$RESUME_FROM_FACTOR_EVALUATION" -eq 1 ]]; then
  printf '%s\n' \
    '{"event":"inherit","stage":"panel_labels","status":"running"}'
  stage_begin panel_labels
  stage_end \
    panel_labels \
    0 \
    "$ALGOBENCH_ROOT" \
    "panel_win0930_0933/shards/date=*.telemetry.json" \
    "panel_win0930_0933/shards/date=*.parquet" \
    "intraday_labels/**/*"
else
  stage_begin panel_labels
  set +e
  run_resume_panel
  PANEL_EXIT_CODE="$?"
  set -e
  stage_end \
    panel_labels \
    "$PANEL_EXIT_CODE" \
    "$ALGOBENCH_ROOT" \
    "panel_win0930_0933/shards/date=*.telemetry.json" \
    "panel_win0930_0933/shards/date=*.parquet" \
    "intraday_labels/**/*"
  [[ "$PANEL_EXIT_CODE" -eq 0 ]] || die "resume panel failed"

  SUMMARY_COUNT="$(
    grep -Fxc -- "$EXPECTED_SUMMARY" "$FORMAL_LOG" 2>/dev/null || true
  )"
  [[ "$SUMMARY_COUNT" -eq 1 ]] ||
    die "resume panel summary is not the exact 19/41/0 partition"
  if grep -E \
    'formal-multiwindow dates=[0-9]+ windows=[0-9]+ processed=[0-9]+ skipped=[0-9]+ failed=[0-9]+' \
    "$FORMAL_LOG" |
    grep -Fvx -- "$EXPECTED_SUMMARY" >/dev/null
  then
    die "an unexpected resume panel summary was observed"
  fi

  python scripts/build_intraday_resume_source_evidence.py \
    --mode post-panel \
    --source-output-root "$SOURCE_OUTPUT" \
    --source-scratch-root "$SOURCE_SCRATCH" \
    --source-hot-root "$SOURCE_HOT" \
    --business-revision "$BUSINESS_REVISION" \
    --bench-config "$BENCH_CONFIG" \
    --study-config "$STUDY_CONFIG" \
    --pre-resume-evidence "$SOURCE_EVIDENCE" \
    --json-output "$POST_PANEL_EVIDENCE"
  jq -e '
    (.status == "passed") and
    (.reused_artifacts_unchanged == true) and
    (.reused_date_count == 41) and
    (.processed_date_count == 19) and
    (.complete_date_count == 60) and
    (.missing_date_count == 0) and
    ((.failures // []) | length == 0)
  ' "$POST_PANEL_EVIDENCE" >/dev/null
fi

git clone --shared --no-checkout -- "$EXECUTION_REPO_ROOT" \
  "$BUSINESS_CHECKOUT"
git -C "$BUSINESS_CHECKOUT" checkout --detach "$BUSINESS_REVISION"
[[ "$(git -C "$BUSINESS_CHECKOUT" rev-parse HEAD)" = "$BUSINESS_REVISION" ]] ||
  die "business checkout revision mismatch"
[[ -z "$(git -C "$BUSINESS_CHECKOUT" status --porcelain)" ]] ||
  die "business checkout is dirty"
BUSINESS_STUDY_CONFIG="$BUSINESS_CHECKOUT/因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v4.yaml"
BUSINESS_EVALUATION_CONFIG="$BUSINESS_CHECKOUT/因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
BUSINESS_REGISTRY="$BUSINESS_CHECKOUT/PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml"

prepare_formal_calibration_handoff() {
  local handoff="$ALGOBENCH_ROOT/CALIBRATION_HANDOFF.json"
  local schema
  schema="$(jq -r '.schema_version' "$handoff")"
  local source_root source_run_id source_revision liquidity
  source_root="$(jq -r '.source.output_root' "$handoff")"
  source_run_id="$(jq -r '.source.run_id' "$handoff")"
  source_revision="$(jq -r '.source.revision' "$handoff")"
  liquidity="$ALGOBENCH_ROOT/calibration/liquidity"
  if [[ "$schema" = intraday_calibration_handoff_v2 ]]; then
    [[ "$source_root" = /* && -d "$source_root" ]] ||
      die "v2 handoff source root is unavailable"
    [[ "$source_run_id" != null && "$source_revision" =~ ^[0-9a-f]{40}$ ]] ||
      die "v2 handoff source identity is invalid"
    [[ -L "$liquidity" ]] ||
      die "v2 handoff liquidity path is not a symlink"
    [[ "$(readlink -f "$liquidity")" = \
      "$(readlink -f "$source_root/calibration/liquidity")" ]] ||
      die "v2 handoff liquidity target mismatch"
    jq -e \
      --arg revision "$BUSINESS_REVISION" '
        (.status == "complete") and
        (.revision == $revision) and
        (.return_labels_read == false) and
        (.imports.window_id == "open3m_v1") and
        (.imports.window_token == "win_0930_0933") and
        (.imports.runtime_manifest_sha256 | test("^[0-9a-f]{64}$")) and
        (.interday_calibration_artifacts.imported == false)
      ' "$handoff" >/dev/null
    local runtime_manifest
    runtime_manifest="$(jq -r '.imports.runtime_bundle' "$handoff")/RUNTIME_BUNDLE.json"
    [[ -s "$runtime_manifest" ]] ||
      die "v2 runtime bundle manifest is unavailable"
    [[ "$(sha256sum "$runtime_manifest" | awk '{print $1}')" = \
      "$(jq -r '.imports.runtime_manifest_sha256' "$handoff")" ]] ||
      die "v2 runtime bundle manifest hash mismatch"
  elif [[ "$schema" = formal-calibration-handoff-v1 ]]; then
    jq -e '
      (.status == "complete") and
      (.formal_result_scope == "intraday_only") and
      (.imports.window_id == "open3m_v1") and
      (.imports.window_token == "win_0930_0933") and
      (.interday_calibration_artifacts.imported == false)
    ' "$handoff" >/dev/null
  else
    die "unsupported calibration handoff schema: $schema"
  fi

  local liquidity_manifest liquidity_membership
  local liquidity_manifest_membership_hash
  local liquidity_membership_file_sha256 observation_root
  liquidity_manifest="$ALGOBENCH_ROOT/calibration/liquidity/MANIFEST.json"
  liquidity_membership="$ALGOBENCH_ROOT/calibration/liquidity/liquidity_group_2026q2_calibweek_v1.parquet"
  observation_root="$ALGOBENCH_ROOT/calibration/open3m_v1/historical/observations"
  [[ -s "$liquidity_manifest" && -s "$liquidity_membership" ]] ||
    die "formal handoff liquidity evidence is incomplete"
  liquidity_manifest_membership_hash="$(
    jq -r '.membership_hash' "$liquidity_manifest"
  )"
  [[ "$liquidity_manifest_membership_hash" =~ ^[0-9a-f]{64}$ ]] ||
    die "formal handoff liquidity membership hash is invalid"
  liquidity_membership_file_sha256="$(
    sha256sum "$liquidity_membership" | awk '{print $1}'
  )"
  [[ "$liquidity_membership_file_sha256" =~ ^[0-9a-f]{64}$ ]] ||
    die "formal handoff liquidity membership file hash is invalid"
  local observation_manifest observation_activity
  observation_manifest="$observation_root/MANIFEST.json"
  observation_activity="$observation_root/activity.parquet"

  validate_formal_observations() {
    local activity_sha manifest_sha
    [[ -f "$observation_manifest" && -f "$observation_activity" ]] ||
      die "historical observations are incomplete"
    jq -e \
      --arg source_revision "$source_revision" \
      --arg liquidity_hash "$liquidity_membership_file_sha256" '
        (.schema_version == "hist_observations_v1") and
        (.status == "complete") and
        (.source_revision == $source_revision) and
        (.factor_window_id == "open3m_v1") and
        (.factor_window_token == "win_0930_0933") and
        (.factor_window_spec_hash ==
          "96b89bf8a40da5a555a38bf2c3b0fd8d044045d60b18a79928c84b0684e08c1d") and
        (.liquidity_membership_hash == $liquidity_hash) and
        (.evidence_start == "09:30:00") and
        (.evidence_end_exclusive == "09:33:00") and
        (.minute_bucket_count == 3) and
        (.return_labels_read == false) and
        (.baseline_kinds == ["activity"]) and
        (.excluded_baseline_kinds ==
          ["cancel_intensity", "lifetime", "response_latency"]) and
        (.baseline_kind_status == {
          "activity": {
            "reason": "active_study_consumer",
            "status": "included"
          },
          "cancel_intensity": {
            "reason": "no_active_study_consumer",
            "status": "omitted"
          },
          "lifetime": {
            "reason": "no_active_study_consumer",
            "status": "omitted"
          },
          "response_latency": {
            "reason": "no_active_study_consumer",
            "status": "omitted"
          }
        }) and
        (.tables | keys == ["activity"]) and
        (.tables.activity.path == "activity.parquet") and
        (.tables.activity.row_count == 43197) and
        (.tables.activity.sha256 | test("^[0-9a-f]{64}$")) and
        (.observation_bundle_hash ==
          "3339a8d7de35effe2d738c7e617e4b9153de7929a82119400e299b88dd33f4a0")
      ' "$observation_manifest" >/dev/null
    activity_sha="$(sha256sum "$observation_activity" | awk '{print $1}')"
    [[ "$activity_sha" = \
      "$(jq -r '.tables.activity.sha256' "$observation_manifest")" ]] ||
      die "historical activity observation hash mismatch"
    [[ "$(
      find "$observation_root" -mindepth 1 -maxdepth 1 -type f |
        wc -l
    )" -eq 2 ]] ||
      die "historical observation file inventory mismatch"
    [[ -z "$(
      find "$observation_root" -mindepth 1 -maxdepth 1 ! -type f \
        -print -quit
    )" ]] || die "historical observation path type mismatch"
    manifest_sha="$(sha256sum "$observation_manifest" | awk '{print $1}')"
    printf \
      '{"event":"verified","stage":"historical_observations","manifest_sha256":"%s","activity_sha256":"%s","row_count":43197}\n' \
      "$manifest_sha" "$activity_sha"
  }

  if [[ ! -e "$observation_manifest" && ! -e "$observation_activity" ]]; then
    (
      cd "$BUSINESS_CHECKOUT"
      SIRUI_LIQUIDITY_MEMBERSHIP_HASH="$liquidity_manifest_membership_hash" \
        python -u scripts/build_hist_observations.py \
        --output-root "$ALGOBENCH_ROOT" \
        --source-output-root "$source_root" \
        --evaluation-config "$BUSINESS_EVALUATION_CONFIG" \
        --window-id open3m_v1 \
        --registry "$BUSINESS_REGISTRY" \
        --liquidity-membership "$liquidity_membership" \
        --source-revision "$source_revision"
    )
    validate_formal_observations
    chmod -R a-w "$ALGOBENCH_ROOT/calibration/open3m_v1/historical"
  elif [[ -f "$observation_manifest" && -f "$observation_activity" ]]; then
    printf \
      '{"event":"reuse","stage":"historical_observations","root":"%s"}\n' \
      "$observation_root"
    validate_formal_observations
  else
    die "partial historical observation publication is not reusable"
  fi
  [[ ! -e "$observation_root/cancel_intensity.parquet" ]] ||
    die "excluded cancel observations were generated"
  [[ ! -e "$observation_root/lifetime.parquet" ]] ||
    die "excluded lifetime observations were generated"
  [[ ! -e "$observation_root/response_latency.parquet" ]] ||
    die "excluded response observations were generated"
}

stage_begin factor_evaluation
if [[ "$RESUME_FROM_OUTPUT_VALIDATION" -eq 1 ]]; then
  printf '%s\n' \
    '{"event":"inherit","stage":"factor_evaluation","status":"running"}'
  EVALUATION_EXIT_CODE=0
else
  set +e
  (
    cd "$BUSINESS_CHECKOUT"
    python -u scripts/evaluate_formal_factors.py \
      --start 2026-04-01 \
      --end 2026-06-30 \
      --output-root "$ALGOBENCH_ROOT" \
      --evaluation-config "$BUSINESS_EVALUATION_CONFIG" \
      --registry "$BUSINESS_REGISTRY" \
      --revision "$BUSINESS_REVISION"
  )
  EVALUATION_EXIT_CODE="$?"
  set -e
fi
stage_end \
  factor_evaluation \
  "$EVALUATION_EXIT_CODE" \
  "$ALGOBENCH_ROOT" \
  "evaluations/evaluation=intraday_open3m_vwap0944_0945_v1/**/*"
[[ "$EVALUATION_EXIT_CODE" -eq 0 ]] || die "factor evaluation failed"
if [[ "$RESUME_FROM_OUTPUT_VALIDATION" -eq 1 ]]; then
  [[ "$(
    jq -r '.stages.factor_evaluation.output_manifest_sha256' "$STAGE_LEDGER"
  )" = "$(
    jq -r '.stages.factor_evaluation.output_manifest_sha256' \
      "$PRIOR_CONTINUATION_ROOT/EVALUATION_CONTINUATION_STAGES.json"
  )" ]] || die "inherited factor evaluation artifacts changed"
fi

prepare_formal_calibration_handoff

stage_begin output_validation
set +e
(
  cd "$EXECUTION_REPO_ROOT"
  CONTROL_SCRIPT_SHA256="$(
    sha256sum scripts/formal_study_control.py | awk '{print $1}'
  )"
  python -u scripts/formal_study_control.py validate-resume \
    --output-root "$ALGOBENCH_ROOT" \
    --study-config "$BUSINESS_STUDY_CONFIG" \
    --business-revision "$BUSINESS_REVISION" \
    --execution-revision "$EXECUTION_REVISION" \
    --control-revision "$EXECUTION_REVISION" \
    --control-script-sha256 "$CONTROL_SCRIPT_SHA256" \
    --run-dir "$CONTINUATION_ROOT" \
    --business-validator \
      "$BUSINESS_CHECKOUT/scripts/validate_intraday_study_outputs.py" \
    --json-output "$SOURCE_OUTPUT/INTRADAY_VALIDATION.json"
)
VALIDATION_EXIT_CODE="$?"
set -e
stage_end \
  output_validation \
  "$VALIDATION_EXIT_CODE" \
  "$SOURCE_OUTPUT" \
  "INTRADAY_VALIDATION.json"
[[ "$VALIDATION_EXIT_CODE" -eq 0 ]] || die "output validation failed"
