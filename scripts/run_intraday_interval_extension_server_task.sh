#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
cd "$REPO_ROOT"
source scripts/server-env.sh

BUSINESS_REVISION=""
EXECUTION_REVISION=""
RUN_ID=""
RUN_ROOT=""
CONTINUATION_ROOT=""
LOCAL_ROOT=""
SOURCE_OUTPUT_ROOT=""
SOURCE_RUNTIME_HANDOFF_ROOT=""
SOURCE_CALIBRATION_OUTPUT_ROOT=""
SOURCE_CALIBRATION_RUN_ID=""
SOURCE_CALIBRATION_REVISION=""
REQUESTED_START=""
REQUESTED_END_CEILING=""
EVALUATION_MODE=""
PRIOR_READINESS_EVIDENCE=""
PRIOR_FAILED_PANEL_RUN_ROOT=""
while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --business-revision) BUSINESS_REVISION="$2"; shift 2 ;;
    --execution-revision) EXECUTION_REVISION="$2"; shift 2 ;;
    --run-id) RUN_ID="$2"; shift 2 ;;
    --run-root) RUN_ROOT="$2"; shift 2 ;;
    --continuation-root) CONTINUATION_ROOT="$2"; shift 2 ;;
    --local-root) LOCAL_ROOT="$2"; shift 2 ;;
    --source-output-root) SOURCE_OUTPUT_ROOT="$2"; shift 2 ;;
    --source-runtime-handoff-root)
      SOURCE_RUNTIME_HANDOFF_ROOT="$2"; shift 2 ;;
    --source-calibration-output-root)
      SOURCE_CALIBRATION_OUTPUT_ROOT="$2"; shift 2 ;;
    --source-calibration-run-id)
      SOURCE_CALIBRATION_RUN_ID="$2"; shift 2 ;;
    --source-calibration-revision)
      SOURCE_CALIBRATION_REVISION="$2"; shift 2 ;;
    --requested-start) REQUESTED_START="$2"; shift 2 ;;
    --requested-end-ceiling) REQUESTED_END_CEILING="$2"; shift 2 ;;
    --evaluation-mode) EVALUATION_MODE="$2"; shift 2 ;;
    --prior-readiness-evidence)
      PRIOR_READINESS_EVIDENCE="$2"; shift 2 ;;
    --prior-failed-panel-run-root)
      PRIOR_FAILED_PANEL_RUN_ROOT="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

: "${BUSINESS_REVISION:?}"
: "${EXECUTION_REVISION:?}"
: "${RUN_ID:?}"
: "${RUN_ROOT:?}"
: "${CONTINUATION_ROOT:?}"
: "${LOCAL_ROOT:?}"
: "${SOURCE_OUTPUT_ROOT:?}"
: "${SOURCE_RUNTIME_HANDOFF_ROOT:?}"
: "${SOURCE_CALIBRATION_OUTPUT_ROOT:?}"
: "${SOURCE_CALIBRATION_RUN_ID:?}"
: "${SOURCE_CALIBRATION_REVISION:?}"
: "${REQUESTED_START:?}"
: "${REQUESTED_END_CEILING:?}"
: "${EVALUATION_MODE:?}"
: "${PRIOR_READINESS_EVIDENCE:?}"

EXPECTED_BUSINESS_REVISION="a429f9f99b2e5a1475ea39d9529f64003461b423"
STUDY_CONFIG="因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v4.yaml"
EVALUATION_CONFIG="因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
REGISTRY="PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml"
OUTPUT_ROOT="$RUN_ROOT/algobench"
GUARD_ROOT="$CONTINUATION_ROOT/guards"
LOG_ROOT="$CONTINUATION_ROOT/logs"
EVIDENCE_ROOT="$CONTINUATION_ROOT/evidence"
RUN_CONFIG="$CONTINUATION_ROOT/interval_bench_config.yaml"
COMPLETENESS="$EVIDENCE_ROOT/DATA_COMPLETENESS.json"
REQUESTED_COMPLETENESS="$EVIDENCE_ROOT/DATA_COMPLETENESS_REQUESTED.json"
ACCEPTED_QUOTE_AUDIT="$EVIDENCE_ROOT/QUOTE_TICK_ACCEPTED.json"
STOCK_DAY_ABSENCE="$EVIDENCE_ROOT/STOCK_DAY_ABSENCE.json"
PANEL_READINESS="$EVIDENCE_ROOT/PANEL_READINESS.json"
SOURCE_HANDOFF="$SOURCE_RUNTIME_HANDOFF_ROOT/CALIBRATION_HANDOFF.json"
INTERVAL_CONTRACT="$CONTINUATION_ROOT/INTERVAL_CONTRACT.json"
SEED_MANIFEST="$CONTINUATION_ROOT/PANEL_SEED_IMPORT.json"
PANEL_MANIFEST="$OUTPUT_ROOT/INTERVAL_PANEL_MANIFEST.json"
EVALUATION_MANIFEST="$OUTPUT_ROOT/evaluations/evaluation=intraday_open3m_vwap0944_0945_v1/manifest.json"
VALIDATION_RESULT="$OUTPUT_ROOT/INTRADAY_VALIDATION.json"
REPORT_ROOT="$CONTINUATION_ROOT/interval-report"
INTERVAL_REPORT="$CONTINUATION_ROOT/INTERVAL_REPORT_RESULT.json"
PRE_NOTEBOOK_RESULT="$OUTPUT_ROOT/FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json"
NOTEBOOK_TARGET_ROOT="$CONTINUATION_ROOT/notebooks"
NOTEBOOK_STAGING_ROOT="$LOCAL_ROOT/notebooks-staging"
NOTEBOOK_CACHE_ROOT="$LOCAL_ROOT/notebooks-cache"
NOTEBOOK_RUNTIME_ROOT="$LOCAL_ROOT/notebook-runtime"
NOTEBOOK_MANIFEST="$NOTEBOOK_TARGET_ROOT/NOTEBOOK_EXECUTION_MANIFEST.json"
NOTEBOOK_ARCHIVE_LOCAL="$NOTEBOOK_CACHE_ROOT/formal_notebooks.tar.gz"
NOTEBOOK_ARCHIVE_TARGET="$CONTINUATION_ROOT/formal_notebooks.tar.gz"
NOTEBOOK_ARCHIVE_SHA_TARGET="$CONTINUATION_ROOT/FORMAL_NOTEBOOKS_SHA256SUMS"
STAGE_EVIDENCE="$CONTINUATION_ROOT/INTERVAL_STAGE_EVIDENCE.json"
FORMAL_RESULT="$OUTPUT_ROOT/FORMAL_STUDY_RESULT.json"
FINAL_RESULT="$CONTINUATION_ROOT/INTRADAY_INTERVAL_RESUME_RESULT.json"
TEMPLATE_BEFORE="$EVIDENCE_ROOT/repository_notebook_templates.before.sha256"
TEMPLATE_AFTER="$EVIDENCE_ROOT/repository_notebook_templates.after.sha256"
START_EPOCH="$(date +%s)"
SHORT_EXECUTION="${EXECUTION_REVISION:0:8}"

for value in "$RUN_ROOT" "$CONTINUATION_ROOT" "$LOCAL_ROOT" \
  "$SOURCE_OUTPUT_ROOT" "$SOURCE_RUNTIME_HANDOFF_ROOT" \
  "$SOURCE_CALIBRATION_OUTPUT_ROOT" \
  "$PRIOR_READINESS_EVIDENCE"; do
  [[ "$value" = /* ]] || {
    echo "all task paths must be absolute: $value" >&2
    exit 2
  }
done
[[ "$REQUESTED_START" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]
[[ "$REQUESTED_END_CEILING" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]
[[ "$REQUESTED_START" = 2026-01-05 ]]
[[ "$EVALUATION_MODE" = fixed_parameter_historical ]]
[[ -s "$PRIOR_READINESS_EVIDENCE" ]]
if [[ -n "$PRIOR_FAILED_PANEL_RUN_ROOT" ]]; then
  [[ "$PRIOR_FAILED_PANEL_RUN_ROOT" = /* ]]
  [[ -d "$PRIOR_FAILED_PANEL_RUN_ROOT" ]]
  [[ "$PRIOR_FAILED_PANEL_RUN_ROOT" != "$RUN_ROOT" ]]
fi
[[ "$BUSINESS_REVISION" = "$EXPECTED_BUSINESS_REVISION" ]]
[[ "$(git rev-parse HEAD)" = "$EXECUTION_REVISION" ]]
[[ -z "$(git status --porcelain)" ]]
[[ "$CONTINUATION_ROOT" = "$RUN_ROOT/continuations/$RUN_ID" ]]
[[ "$OUTPUT_ROOT" != "$SOURCE_OUTPUT_ROOT" ]]
[[ ! -e "$RUN_ROOT" ]]
[[ ! -e "$LOCAL_ROOT" ]]
[[ -d "$SOURCE_OUTPUT_ROOT" ]]
[[ -d "$SOURCE_RUNTIME_HANDOFF_ROOT" ]]
[[ -d "$SOURCE_CALIBRATION_OUTPUT_ROOT" ]]
[[ -s "$SOURCE_HANDOFF" ]]
SOURCE_RUNTIME_BUNDLE="$(jq -er '.imports.runtime_bundle' "$SOURCE_HANDOFF")"
[[ "$SOURCE_RUNTIME_BUNDLE" = /* ]]
FROZEN_HIST_BASELINE_MANIFEST="$SOURCE_RUNTIME_BUNDLE/hist_baselines/hist_baseline_v1/win_0930_0933/frozen/MANIFEST.json"
[[ -s "$FROZEN_HIST_BASELINE_MANIFEST" ]]

mkdir -p "$OUTPUT_ROOT" "$GUARD_ROOT" "$LOG_ROOT" "$EVIDENCE_ROOT" "$LOCAL_ROOT"
printf '%s\n' "$RUN_ID" > "$CONTINUATION_ROOT/.interval-run-owned"
findmnt -T "$RUN_ROOT" > "$EVIDENCE_ROOT/run_root.findmnt.txt"
findmnt -T "$LOCAL_ROOT" > "$EVIDENCE_ROOT/local_root.findmnt.txt"
stat -f -c '%T %m' "$RUN_ROOT" > "$EVIDENCE_ROOT/run_root.statfs.txt"
stat -f -c '%T %m' "$LOCAL_ROOT" > "$EVIDENCE_ROOT/local_root.statfs.txt"
df -hT "$RUN_ROOT" "$LOCAL_ROOT" > "$EVIDENCE_ROOT/filesystems.df.txt"
LOCAL_FSTYPE="$(stat -f -c '%T' "$LOCAL_ROOT")"
[[ "$LOCAL_FSTYPE" != fuse* && "$LOCAL_FSTYPE" != s3fs ]]

find "因子/algobench/research/新factors" -type f -name '*.ipynb' \
  -print0 | sort -z | xargs -0 sha256sum > "$TEMPLATE_BEFORE"
[[ "$(wc -l < "$TEMPLATE_BEFORE")" -eq 201 ]]

on_error() {
  local exit_code=$?
  trap - ERR
  python - "$FINAL_RESULT" "$exit_code" "$BASH_LINENO" <<'PY' || true
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
target = Path(sys.argv[1])
if not target.exists():
    target.write_text(json.dumps({
        "schema_version": "intraday-formal-interval-resume-result-v1",
        "status": "failed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "exit_code": int(sys.argv[2]),
        "failed_line": sys.argv[3],
        "partial_artifacts_preserved": True,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
  exit "$exit_code"
}
trap on_error ERR

guarded() {
  local stage="$1"
  local watchdog="$2"
  shift 2
  local name="interval_${stage}_${SHORT_EXECUTION}"
  python -u scripts/run_guarded.py \
    --name "$name" \
    --memory-max 100G \
    --lock-name heavy_task \
    --manifest-pointer --manifest-out "$GUARD_ROOT/$stage.manifest_path" \
    --log "$LOG_ROOT/$stage.log" \
    --poll-interval 1 \
    --watchdog-timeout 7200 \
    --watchdog-check-interval 30 \
    --watchdog-path "$watchdog" \
    --watchdog-cpu-progress \
    --watchdog-cpu-min-delta-seconds 60 \
    -- "$@"
}

export SIRUI_OUTPUT_ROOT="$RUN_ROOT"
export SIRUI_SCRATCH_ROOT="$LOCAL_ROOT"
export SIRUI_DERIVED_SCRATCH_ROOT="$LOCAL_ROOT/derived"
export SIRUI_REFERENCE_OUTPUT_ROOT="$OUTPUT_ROOT"

python - "$RUN_CONFIG" "$REQUESTED_END_CEILING" <<'PY'
from pathlib import Path
import sys
import yaml
source = Path("因子/algobench/configs/default.yaml")
payload = yaml.safe_load(source.read_text(encoding="utf-8"))
payload["rqdata"]["end_date"] = sys.argv[2]
payload["l1"]["end_date"] = sys.argv[2]
payload["l1"]["adjusted_end_date"] = sys.argv[2]
Path(sys.argv[1]).write_text(
    yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
    encoding="utf-8",
)
PY

guarded l1_reference "$OUTPUT_ROOT" \
  python -u scripts/run_l1_fetch.py --config "$RUN_CONFIG" --force
python scripts/validate_reference_cache.py \
  --config "$RUN_CONFIG" \
  --output-root "$OUTPUT_ROOT" \
  --json > "$EVIDENCE_ROOT/L1_REFERENCE_VALIDATION.json"
jq -e '.passed == true and .generation_count == 1' \
  "$EVIDENCE_ROOT/L1_REFERENCE_VALIDATION.json" >/dev/null

guarded data_completeness_requested "$EVIDENCE_ROOT" \
  python -u scripts/audit_intraday_interval_completeness.py \
  --config "$RUN_CONFIG" \
  --requested-start "$REQUESTED_START" \
  --requested-end "$REQUESTED_END_CEILING" \
  --tail-dates 5 \
  --json-output "$REQUESTED_COMPLETENESS"
REFERENCE_LATEST_END="$(
  jq -r '.latest_complete_date' "$REQUESTED_COMPLETENESS"
)"
[[ "$REFERENCE_LATEST_END" < "$REQUESTED_END_CEILING" || \
  "$REFERENCE_LATEST_END" = "$REQUESTED_END_CEILING" ]]

guarded data_completeness_accepted "$EVIDENCE_ROOT" \
  python -u scripts/audit_intraday_interval_completeness.py \
  --config "$RUN_CONFIG" \
  --requested-start "$REQUESTED_START" \
  --requested-end "$REFERENCE_LATEST_END" \
  --tail-dates 5 \
  --json-output "$COMPLETENESS"

guarded quote_tick_audit "$EVIDENCE_ROOT" \
  python -u scripts/audit_intraday_interval_quote_ticks.py \
  --config "$RUN_CONFIG" \
  --start "$REQUESTED_START" \
  --end "$REFERENCE_LATEST_END" \
  --prior-readiness-evidence "$PRIOR_READINESS_EVIDENCE" \
  --json-output "$ACCEPTED_QUOTE_AUDIT"
jq -e '
  ((.status == "passed") or
   (.status == "diagnostic_failures_observed")) and
  (.formal_gate_modified == false) and
  (.catalog_modified == false)
' "$ACCEPTED_QUOTE_AUDIT" >/dev/null

guarded stock_day_absence_audit "$EVIDENCE_ROOT" \
  python -u scripts/audit_intraday_stock_day_absences.py \
  --quote-audit "$ACCEPTED_QUOTE_AUDIT" \
  --requested-start "$REQUESTED_START" \
  --requested-end "$REFERENCE_LATEST_END" \
  --business-revision "$BUSINESS_REVISION" \
  --execution-revision "$EXECUTION_REVISION" \
  --json-output "$STOCK_DAY_ABSENCE"
jq -e '
  (.schema_version == "intraday-stock-day-absence-evidence-v1") and
  (.status == "complete") and
  (.requested_end == "2026-07-31") and
  (.identity_count == 11) and
  ([.identities[].code] | unique == ["002898"]) and
  ([.identities[].date] == [
    "2026-07-17", "2026-07-20", "2026-07-21", "2026-07-22",
    "2026-07-23", "2026-07-24", "2026-07-27", "2026-07-28",
    "2026-07-29", "2026-07-30", "2026-07-31"
  ]) and
  (all(.identities[];
    (.reason == "suspended_no_l1_events") and
    (.raw_l2.order.row_count == 0) and
    (.raw_l2.trade.row_count == 0) and
    (.raw_l2.cancel.row_count == 0)))
' "$STOCK_DAY_ABSENCE" >/dev/null

guarded panel_readiness "$EVIDENCE_ROOT" \
  python -u scripts/audit_intraday_interval_panel_readiness.py \
  --config "$RUN_CONFIG" \
  --evaluation-mode "$EVALUATION_MODE" \
  --requested-start "$REQUESTED_START" \
  --requested-end "$REFERENCE_LATEST_END" \
  --accepted-end "$REFERENCE_LATEST_END" \
  --calibration-exclude-start 2026-03-23 \
  --calibration-exclude-end 2026-03-27 \
  --prior-readiness-evidence "$PRIOR_READINESS_EVIDENCE" \
  --accepted-quote-audit "$ACCEPTED_QUOTE_AUDIT" \
  --stock-day-absence-evidence "$STOCK_DAY_ABSENCE" \
  --business-revision "$BUSINESS_REVISION" \
  --execution-revision "$EXECUTION_REVISION" \
  --frozen-historical-baseline-manifest \
    "$FROZEN_HIST_BASELINE_MANIFEST" \
  --evaluation-config "$EVALUATION_CONFIG" \
  ${PRIOR_FAILED_PANEL_RUN_ROOT:+--prior-failed-panel-run-root} \
  ${PRIOR_FAILED_PANEL_RUN_ROOT:+"$PRIOR_FAILED_PANEL_RUN_ROOT"} \
  --json-output "$PANEL_READINESS"
python scripts/build_intraday_interval_contract.py \
  --config "$RUN_CONFIG" \
  --study-config "$STUDY_CONFIG" \
  --evaluation-config "$EVALUATION_CONFIG" \
  --registry "$REGISTRY" \
  --business-revision "$BUSINESS_REVISION" \
  --evaluation-mode "$EVALUATION_MODE" \
  --requested-start "$REQUESTED_START" \
  --requested-end "$REFERENCE_LATEST_END" \
  --data-completeness-evidence "$COMPLETENESS" \
  --panel-readiness-evidence "$PANEL_READINESS" \
  --json-output "$INTERVAL_CONTRACT"
ACTUAL_START="$(jq -r '.actual_start' "$INTERVAL_CONTRACT")"
ACTUAL_END="$(jq -r '.actual_end' "$INTERVAL_CONTRACT")"
DATE_COUNT="$(jq -r '.trading_date_count' "$INTERVAL_CONTRACT")"
[[ "$(jq -r '.evaluation_mode' "$INTERVAL_CONTRACT")" = \
  "$EVALUATION_MODE" ]]
[[ "$ACTUAL_START" > "$REQUESTED_START" || \
  "$ACTUAL_START" = "$REQUESTED_START" ]]
[[ "$ACTUAL_END" = "$REFERENCE_LATEST_END" ]]
[[ "$ACTUAL_END" = 2026-07-31 ]]
[[ "$DATE_COUNT" -ge 60 ]]

python scripts/formal_study_control.py preflight \
  --study-config "$STUDY_CONFIG" \
  --output-root "$OUTPUT_ROOT" \
  --phase evaluation \
  --json-output "$OUTPUT_ROOT/RUN_IDENTITY.json" \
  > "$EVIDENCE_ROOT/PREFLIGHT.stdout.json"

guarded calibration_handoff "$OUTPUT_ROOT" \
  python -u scripts/import_intraday_interval_runtime_handoff.py \
    --source-output-root "$SOURCE_RUNTIME_HANDOFF_ROOT" \
    --target-output-root "$OUTPUT_ROOT" \
    --study-config "$STUDY_CONFIG" \
    --business-revision "$BUSINESS_REVISION" \
    --execution-revision "$EXECUTION_REVISION" \
    --l1-validation "$EVIDENCE_ROOT/L1_REFERENCE_VALIDATION.json" \
    --l1-guard-pointer "$GUARD_ROOT/l1_reference.manifest_path" \
    --reference-latest-complete-date "$REFERENCE_LATEST_END" \
    --panel-ready-end "$ACTUAL_END" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$REGISTRY" \
    --json-output "$OUTPUT_ROOT/CALIBRATION_HANDOFF.json"
FROZEN_PARAMETERS_ROOT="$(
  jq -r '.imports.runtime_bundle' "$OUTPUT_ROOT/CALIBRATION_HANDOFF.json"
)"
[[ "$FROZEN_PARAMETERS_ROOT" = /* ]]
[[ -s "$FROZEN_PARAMETERS_ROOT/RUNTIME_BUNDLE.json" ]]

guarded panel_seed_import "$OUTPUT_ROOT" \
  python -u scripts/import_intraday_interval_panel_seed.py \
    --source-output-root "$SOURCE_OUTPUT_ROOT" \
    --target-output-root "$OUTPUT_ROOT" \
    --study-config "$STUDY_CONFIG" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --business-revision "$BUSINESS_REVISION" \
    ${PRIOR_FAILED_PANEL_RUN_ROOT:+--prior-failed-panel-run-root} \
    ${PRIOR_FAILED_PANEL_RUN_ROOT:+"$PRIOR_FAILED_PANEL_RUN_ROOT"} \
    --json-output "$SEED_MANIFEST"
if [[ -n "$PRIOR_FAILED_PANEL_RUN_ROOT" ]]; then
  [[ "$(jq -r '.seed_mode' "$SEED_MANIFEST")" = \
    verified_failed_panel_complete_days ]]
  [[ "$(jq -r '.reused_date_count' "$SEED_MANIFEST")" -eq \
    "$DATE_COUNT" ]]
else
  [[ "$(jq -r '.seed_mode' "$SEED_MANIFEST")" = \
    accepted_completed_interval_result ]]
  [[ "$(jq -r '.reused_date_count' "$SEED_MANIFEST")" -eq 120 ]]
fi

guarded panel_labels "$OUTPUT_ROOT" \
  python -u scripts/run_formal_panel.py \
    --start "$ACTUAL_START" \
    --end "$ACTUAL_END" \
    --phase evaluation \
    --workers 2 \
    --compute-workers 16 \
    --compute-queue-depth 32 \
    --parser-threads 4 \
    --materialized-day-limit 2 \
    --worker-internal-threads 1 \
    --train-artifact-mode sufficient \
    --pair-scoring-mode stream \
    --event-replay-mode fused \
    --response-execution-mode optimized \
    --config "$RUN_CONFIG" \
    --study-config "$STUDY_CONFIG" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --evaluation-id intraday_open3m_vwap0944_0945_v1 \
    --registry "$REGISTRY" \
    --frozen-parameters-root "$FROZEN_PARAMETERS_ROOT" \
    --build-labels \
    --output-root "$OUTPUT_ROOT" \
    --derived-scratch-root "$LOCAL_ROOT/derived" \
    --stock-day-progress \
    --resume
grep -E \
  "^formal-fixed-history dates=${DATE_COUNT} segments=(1|2) windows=1 processed=[0-9]+ skipped=[0-9]+ failed=0$" \
  "$LOG_ROOT/panel_labels.log" > "$EVIDENCE_ROOT/panel_summary.txt"
python scripts/build_intraday_interval_panel_manifest.py \
  --output-root "$OUTPUT_ROOT" \
  --study-config "$STUDY_CONFIG" \
  --interval-contract "$INTERVAL_CONTRACT" \
  --business-revision "$BUSINESS_REVISION" \
  --json-output "$PANEL_MANIFEST"

guarded factor_evaluation "$OUTPUT_ROOT/evaluations" \
  python -u scripts/evaluate_formal_factors.py \
    --start "$ACTUAL_START" \
    --end "$ACTUAL_END" \
    --output-root "$OUTPUT_ROOT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$REGISTRY" \
    --business-revision "$BUSINESS_REVISION" \
    --execution-revision "$EXECUTION_REVISION"
jq -e '
  (.expected_factors == 165) and
  (.failed_factors == 0) and
  (.evaluation_id == "intraday_open3m_vwap0944_0945_v1") and
  (.date_count == ($count | tonumber))
' --arg count "$DATE_COUNT" "$EVALUATION_MANIFEST" >/dev/null

guarded interval_report "$REPORT_ROOT" \
  python -u scripts/build_intraday_interval_report.py \
    --output-root "$OUTPUT_ROOT" \
    --report-root "$REPORT_ROOT" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --json-output "$INTERVAL_REPORT"

guarded output_validation "$OUTPUT_ROOT" \
  python -u scripts/validate_intraday_study_outputs.py \
    --output-root "$OUTPUT_ROOT" \
    --study-config "$STUDY_CONFIG" \
    --revision "$BUSINESS_REVISION" \
    --execution-revision "$EXECUTION_REVISION" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --json-output "$VALIDATION_RESULT"

CONTROL_SCRIPT_SHA256="$(sha256sum scripts/formal_study_control.py | awk '{print $1}')"
python scripts/formal_study_control.py prepare \
  --study-config "$STUDY_CONFIG" \
  --output-root "$OUTPUT_ROOT" \
  --business-revision "$BUSINESS_REVISION" \
  --execution-revision "$EXECUTION_REVISION" \
  --control-revision "$EXECUTION_REVISION" \
  --control-script-sha256 "$CONTROL_SCRIPT_SHA256" \
  --run-dir "$CONTINUATION_ROOT" \
  --start-epoch "$START_EPOCH" \
  --interval-contract "$INTERVAL_CONTRACT" \
  --json-output "$PRE_NOTEBOOK_RESULT"

EVALUATION_SHA="$(sha256sum "$EVALUATION_MANIFEST" | awk '{print $1}')"
export SIRUI_FORMAL_OUTPUT_ROOT="$OUTPUT_ROOT"
export SIRUI_EXPECTED_REVISION="$BUSINESS_REVISION"
export SIRUI_EVALUATION_MANIFEST_HASHES="$(
  printf '{"intraday_open3m_vwap0944_0945_v1":"%s"}' "$EVALUATION_SHA"
)"
export SIRUI_FORMAL_STUDY_RESULT_PATH="$PRE_NOTEBOOK_RESULT"
export SIRUI_NOTEBOOK_TARGET_ROOT="$NOTEBOOK_TARGET_ROOT"
export SIRUI_NOTEBOOK_STAGING_ROOT="$NOTEBOOK_STAGING_ROOT"
export SIRUI_NOTEBOOK_LOCAL_CACHE_ROOT="$NOTEBOOK_CACHE_ROOT"
mkdir -p \
  "$NOTEBOOK_RUNTIME_ROOT/tmp" \
  "$NOTEBOOK_RUNTIME_ROOT/jupyter" \
  "$NOTEBOOK_RUNTIME_ROOT/ipython" \
  "$NOTEBOOK_RUNTIME_ROOT/xdg-cache" \
  "$NOTEBOOK_RUNTIME_ROOT/matplotlib"
export TMPDIR="$NOTEBOOK_RUNTIME_ROOT/tmp"
export JUPYTER_RUNTIME_DIR="$NOTEBOOK_RUNTIME_ROOT/jupyter"
export IPYTHONDIR="$NOTEBOOK_RUNTIME_ROOT/ipython"
export XDG_CACHE_HOME="$NOTEBOOK_RUNTIME_ROOT/xdg-cache"
export MPLCONFIGDIR="$NOTEBOOK_RUNTIME_ROOT/matplotlib"

guarded notebooks "$LOCAL_ROOT" \
  python -u scripts/build_formal_notebooks.py \
    --registry "$REGISTRY" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --execute \
    --startup-timeout 300 \
    --output-root "$NOTEBOOK_TARGET_ROOT" \
    --staging-root "$NOTEBOOK_STAGING_ROOT" \
    --cache-root "$NOTEBOOK_CACHE_ROOT"
jq -e '
  (.status == "complete") and
  (.expected == 165) and
  (.generated == 165) and
  (.executed == 165) and
  (.failed == 0) and
  (.evaluation_ids == ["intraday_open3m_vwap0944_0945_v1"])
' "$NOTEBOOK_MANIFEST" >/dev/null

python scripts/build_intraday_interval_stage_evidence.py \
  --continuation-root "$CONTINUATION_ROOT" \
  --output-root "$OUTPUT_ROOT" \
  --business-revision "$BUSINESS_REVISION" \
  --execution-revision "$EXECUTION_REVISION" \
  --interval-contract "$INTERVAL_CONTRACT" \
  --l1-reference-guard "$GUARD_ROOT/l1_reference.manifest_path" \
  --l1-reference-output "$EVIDENCE_ROOT/L1_REFERENCE_VALIDATION.json" \
  --data-completeness-requested-guard \
    "$GUARD_ROOT/data_completeness_requested.manifest_path" \
  --data-completeness-requested-output "$REQUESTED_COMPLETENESS" \
  --data-completeness-accepted-guard \
    "$GUARD_ROOT/data_completeness_accepted.manifest_path" \
  --data-completeness-accepted-output "$COMPLETENESS" \
  --quote-tick-audit-guard \
    "$GUARD_ROOT/quote_tick_audit.manifest_path" \
  --quote-tick-audit-output "$ACCEPTED_QUOTE_AUDIT" \
  --stock-day-absence-audit-guard \
    "$GUARD_ROOT/stock_day_absence_audit.manifest_path" \
  --stock-day-absence-audit-output "$STOCK_DAY_ABSENCE" \
  --panel-readiness-guard \
    "$GUARD_ROOT/panel_readiness.manifest_path" \
  --panel-readiness-output "$PANEL_READINESS" \
  --calibration-handoff-guard \
    "$GUARD_ROOT/calibration_handoff.manifest_path" \
  --calibration-handoff-output "$OUTPUT_ROOT/CALIBRATION_HANDOFF.json" \
  --panel-seed-import-guard \
    "$GUARD_ROOT/panel_seed_import.manifest_path" \
  --panel-seed-import-output "$SEED_MANIFEST" \
  --panel-labels-guard "$GUARD_ROOT/panel_labels.manifest_path" \
  --panel-labels-output "$PANEL_MANIFEST" \
  --factor-evaluation-guard "$GUARD_ROOT/factor_evaluation.manifest_path" \
  --factor-evaluation-output "$EVALUATION_MANIFEST" \
  --interval-report-guard "$GUARD_ROOT/interval_report.manifest_path" \
  --interval-report-output "$INTERVAL_REPORT" \
  --output-validation-guard "$GUARD_ROOT/output_validation.manifest_path" \
  --output-validation-output "$VALIDATION_RESULT" \
  --notebooks-guard "$GUARD_ROOT/notebooks.manifest_path" \
  --notebooks-output "$NOTEBOOK_MANIFEST" \
  --json-output "$STAGE_EVIDENCE"

python scripts/formal_study_control.py complete \
  --study-config "$STUDY_CONFIG" \
  --output-root "$OUTPUT_ROOT" \
  --business-revision "$BUSINESS_REVISION" \
  --execution-revision "$EXECUTION_REVISION" \
  --control-revision "$EXECUTION_REVISION" \
  --control-script-sha256 "$CONTROL_SCRIPT_SHA256" \
  --run-dir "$CONTINUATION_ROOT" \
  --start-epoch "$START_EPOCH" \
  --pre-notebook-result "$PRE_NOTEBOOK_RESULT" \
  --notebook-manifest "$NOTEBOOK_MANIFEST" \
  --notebook-local-cache-root "$NOTEBOOK_CACHE_ROOT" \
  --notebook-archive "$NOTEBOOK_ARCHIVE_LOCAL" \
  --notebook-archive-target "$NOTEBOOK_ARCHIVE_TARGET" \
  --notebook-archive-sha256-target "$NOTEBOOK_ARCHIVE_SHA_TARGET" \
  --interval-contract "$INTERVAL_CONTRACT" \
  --interval-stage-evidence "$STAGE_EVIDENCE" \
  --json-output "$FORMAL_RESULT"

find "因子/algobench/research/新factors" -type f -name '*.ipynb' \
  -print0 | sort -z | xargs -0 sha256sum > "$TEMPLATE_AFTER"
cmp "$TEMPLATE_BEFORE" "$TEMPLATE_AFTER"
[[ "$(wc -l < "$TEMPLATE_AFTER")" -eq 201 ]]
[[ -z "$(git status --porcelain)" ]]

python scripts/build_intraday_interval_result.py \
  --output-root "$OUTPUT_ROOT" \
  --continuation-root "$CONTINUATION_ROOT" \
  --study-config "$STUDY_CONFIG" \
  --interval-contract "$INTERVAL_CONTRACT" \
  --business-revision "$BUSINESS_REVISION" \
  --execution-revision "$EXECUTION_REVISION" \
  --panel-manifest "$PANEL_MANIFEST" \
  --evaluation-manifest "$EVALUATION_MANIFEST" \
  --validation-result "$VALIDATION_RESULT" \
  --interval-report "$INTERVAL_REPORT" \
  --notebook-manifest "$NOTEBOOK_MANIFEST" \
  --formal-result "$FORMAL_RESULT" \
  --notebook-archive "$NOTEBOOK_ARCHIVE_TARGET" \
  --notebook-archive-sha256 "$NOTEBOOK_ARCHIVE_SHA_TARGET" \
  --template-snapshot-before "$TEMPLATE_BEFORE" \
  --template-snapshot-after "$TEMPLATE_AFTER" \
  --json-output "$FINAL_RESULT"

jq -e '.status == "complete"' "$FORMAL_RESULT" >/dev/null
jq -e '.status == "complete"' "$FINAL_RESULT" >/dev/null
sha256sum \
  "$PANEL_MANIFEST" \
  "$EVALUATION_MANIFEST" \
  "$NOTEBOOK_MANIFEST" \
  "$FORMAL_RESULT" \
  "$FINAL_RESULT" \
  "$NOTEBOOK_ARCHIVE_TARGET" \
  > "$CONTINUATION_ROOT/FINAL_SHA256SUMS"
printf '{"status":"complete","run_id":"%s","result":"%s"}\n' \
  "$RUN_ID" "$FINAL_RESULT"
