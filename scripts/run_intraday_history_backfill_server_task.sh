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
SOURCE_CONTINUATION_ROOT=""
RECOVERY_RUN_ROOT=""
RECOVERY_SOURCE_EXECUTION_REVISION=""
SOURCE_RUNTIME_HANDOFF_ROOT=""
SOURCE_CALIBRATION_OUTPUT_ROOT=""
SOURCE_CALIBRATION_RUN_ID=""
SOURCE_CALIBRATION_REVISION=""
REQUESTED_START=""
REQUESTED_END=""
SOURCE_SEED_START=""
EXPECTED_SOURCE_DATE_COUNT=""
EXPECTED_RECOVERY_DATE_COUNT=""
VALIDATE_ONLY=0
while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --business-revision) BUSINESS_REVISION="$2"; shift 2 ;;
    --execution-revision) EXECUTION_REVISION="$2"; shift 2 ;;
    --run-id) RUN_ID="$2"; shift 2 ;;
    --run-root) RUN_ROOT="$2"; shift 2 ;;
    --continuation-root) CONTINUATION_ROOT="$2"; shift 2 ;;
    --local-root) LOCAL_ROOT="$2"; shift 2 ;;
    --source-output-root) SOURCE_OUTPUT_ROOT="$2"; shift 2 ;;
    --source-continuation-root) SOURCE_CONTINUATION_ROOT="$2"; shift 2 ;;
    --recovery-run-root) RECOVERY_RUN_ROOT="$2"; shift 2 ;;
    --recovery-source-execution-revision)
      RECOVERY_SOURCE_EXECUTION_REVISION="$2"; shift 2 ;;
    --source-runtime-handoff-root)
      SOURCE_RUNTIME_HANDOFF_ROOT="$2"; shift 2 ;;
    --source-calibration-output-root)
      SOURCE_CALIBRATION_OUTPUT_ROOT="$2"; shift 2 ;;
    --source-calibration-run-id)
      SOURCE_CALIBRATION_RUN_ID="$2"; shift 2 ;;
    --source-calibration-revision)
      SOURCE_CALIBRATION_REVISION="$2"; shift 2 ;;
    --requested-start) REQUESTED_START="$2"; shift 2 ;;
    --requested-end) REQUESTED_END="$2"; shift 2 ;;
    --source-seed-start) SOURCE_SEED_START="$2"; shift 2 ;;
    --expected-source-date-count)
      EXPECTED_SOURCE_DATE_COUNT="$2"; shift 2 ;;
    --expected-recovery-date-count)
      EXPECTED_RECOVERY_DATE_COUNT="$2"; shift 2 ;;
    --validate-only) VALIDATE_ONLY=1; shift ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 2 ;;
  esac
done

for name in BUSINESS_REVISION EXECUTION_REVISION RUN_ID RUN_ROOT \
  CONTINUATION_ROOT LOCAL_ROOT SOURCE_OUTPUT_ROOT \
  SOURCE_CONTINUATION_ROOT RECOVERY_RUN_ROOT \
  RECOVERY_SOURCE_EXECUTION_REVISION SOURCE_RUNTIME_HANDOFF_ROOT \
  SOURCE_CALIBRATION_OUTPUT_ROOT SOURCE_CALIBRATION_RUN_ID \
  SOURCE_CALIBRATION_REVISION REQUESTED_START REQUESTED_END \
  SOURCE_SEED_START EXPECTED_SOURCE_DATE_COUNT \
  EXPECTED_RECOVERY_DATE_COUNT; do
  [[ -n "${!name}" ]] || { printf 'required argument missing: %s\n' "$name" >&2; exit 2; }
done

EXPECTED_BUSINESS_REVISION="a429f9f99b2e5a1475ea39d9529f64003461b423"
EXPECTED_RECOVERY_RUN_ID="open3m_fixed_history_20250102_20260731_20260803T093900Z_a429f9f9_405cfc8c"
EXPECTED_RECOVERY_EXECUTION_REVISION="405cfc8c08a96b544e43badf3b5aec1ea1237bf3"
EXPECTED_BUSINESS_BLOB="dac19d66cc85096d40682261b6ccb23b8db99099"
EXPECTED_EXECUTION_BLOB="31a46d2c182af788207d0f7595e9a4d17d905756"
EXPECTED_SOURCE_CONTRACT_SHA256="fba67c067a224a0e385981f241cc51c5cc8af0a68c2b291ac385c86a1c5d5579"
EXPECTED_SOURCE_PANEL_SHA256="3110ce7e232bd5001c56e78c864a8932808933d89c392abc8165b9d601a08559"
EXPECTED_SOURCE_EVALUATION_SHA256="ad80adf9de5be66ceb39692a60a134eccbcf0d026af46621aa2975add96699b7"
EXPECTED_SOURCE_FORMAL_SHA256="f66c48b7ebbbb7ff2b871258002fb5d31670e61e6ab1d17b4a65d49c1ccb9407"
EXPECTED_SOURCE_FINAL_SHA256="1255d10c2c071f66f9f0b71b201bfe7c9c4765db2a98c2ba66f2f01a29cc4e41"
EXPECTED_SOURCE_NOTEBOOK_SHA256="5b17d998b8f46d1e2ea38f5dc8a102ff180cd6b59068b86eff70d5c1f11012c5"
EXPECTED_SOURCE_ARCHIVE_SHA256="f1c22731b87f5f205b836f0f2f69b432ba8e5f9b5ed95e067facfeb8ba850429"
STUDY_CONFIG="因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v4.yaml"
EVALUATION_CONFIG="因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
REGISTRY="PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml"
OUTPUT_ROOT="$RUN_ROOT/algobench"
GUARD_ROOT="$CONTINUATION_ROOT/guards"
LOG_ROOT="$CONTINUATION_ROOT/logs"
EVIDENCE_ROOT="$CONTINUATION_ROOT/evidence"
UNIFIED_ROOT="$EVIDENCE_ROOT/unified"
RUN_CONFIG="$CONTINUATION_ROOT/history_backfill_bench_config.yaml"
REFERENCE_SEED_IMPORT="$OUTPUT_ROOT/REFERENCE_SEED_IMPORT.json"
REFERENCE_VALIDATION="$EVIDENCE_ROOT/REFERENCE_CACHE_VALIDATION.json"
PREFIX_COMPLETENESS="$EVIDENCE_ROOT/PREFIX_DATA_COMPLETENESS.json"
PREFIX_QUOTE_AUDIT="$EVIDENCE_ROOT/PREFIX_QUOTE_TICK_AUDIT.json"
PREFIX_STOCK_DAY_ABSENCE="$EVIDENCE_ROOT/PREFIX_STOCK_DAY_ABSENCE.json"
PREFIX_PANEL_READINESS="$EVIDENCE_ROOT/PREFIX_PANEL_READINESS.json"
COMPOSITION_RESULT="$CONTINUATION_ROOT/HISTORY_BACKFILL_COMPOSITION_RESULT.json"
HISTORY_BACKFILL_EVIDENCE="$UNIFIED_ROOT/HISTORY_BACKFILL_EVIDENCE.json"
INTERVAL_CONTRACT="$CONTINUATION_ROOT/INTERVAL_CONTRACT.json"
SEED_MANIFEST="$CONTINUATION_ROOT/PANEL_SEED_IMPORT.json"
LABEL_RESUME_COMPATIBILITY="$CONTINUATION_ROOT/PANEL_SEED_LABEL_RESUME_COMPATIBILITY.json"
PANEL_RESUME_VALIDATION="$CONTINUATION_ROOT/PANEL_RESUME_VALIDATION.json"
PANEL_MANIFEST="$OUTPUT_ROOT/INTERVAL_PANEL_MANIFEST.json"
EVALUATION_MANIFEST="$OUTPUT_ROOT/evaluations/evaluation=intraday_open3m_vwap0944_0945_v1/manifest.json"
REPORT_ROOT="$CONTINUATION_ROOT/interval-report"
INTERVAL_REPORT="$CONTINUATION_ROOT/INTERVAL_REPORT_RESULT.json"
VALIDATION_RESULT="$OUTPUT_ROOT/INTRADAY_VALIDATION.json"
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
PREFLIGHT_ROOT="$(dirname "$RUN_ROOT")/launchers"
PREFLIGHT_JSON="$PREFLIGHT_ROOT/$RUN_ID.preflight.json"
SOURCE_VERIFY_TMP="/tmp/${RUN_ID}.source-verify.$$.json"
trap 'rm -f -- "$SOURCE_VERIFY_TMP"' EXIT

[[ "$BUSINESS_REVISION" = "$EXPECTED_BUSINESS_REVISION" ]]
[[ "$REQUESTED_START" = "2025-01-02" ]]
[[ "$REQUESTED_END" = "2026-07-31" ]]
[[ "$SOURCE_SEED_START" = "2026-01-05" ]]
[[ "$EXPECTED_SOURCE_DATE_COUNT" = "131" ]]
[[ "$EXPECTED_RECOVERY_DATE_COUNT" = "232" ]]
[[ "$(basename "$RECOVERY_RUN_ROOT")" = "$EXPECTED_RECOVERY_RUN_ID" ]]
[[ "$RECOVERY_SOURCE_EXECUTION_REVISION" = "$EXPECTED_RECOVERY_EXECUTION_REVISION" ]]
[[ "$CONTINUATION_ROOT" = "$RUN_ROOT/continuations/$RUN_ID" ]]
[[ "$(git branch --show-current)" = main ]]
[[ "$(git rev-parse HEAD)" = "$EXECUTION_REVISION" ]]
[[ -z "$(git status --porcelain)" ]]
for value in "$RUN_ROOT" "$CONTINUATION_ROOT" "$LOCAL_ROOT" \
  "$SOURCE_OUTPUT_ROOT" "$SOURCE_CONTINUATION_ROOT" \
  "$RECOVERY_RUN_ROOT" "$SOURCE_RUNTIME_HANDOFF_ROOT" \
  "$SOURCE_CALIBRATION_OUTPUT_ROOT"; do
  [[ "$value" = /* ]] || { printf 'task path is not absolute: %s\n' "$value" >&2; exit 2; }
done
python - "$RUN_ROOT" "$CONTINUATION_ROOT" "$LOCAL_ROOT" \
  "$SOURCE_OUTPUT_ROOT" "$SOURCE_CONTINUATION_ROOT" \
  "$RECOVERY_RUN_ROOT" "$SOURCE_RUNTIME_HANDOFF_ROOT" \
  "$SOURCE_CALIBRATION_OUTPUT_ROOT" <<'PY'
from pathlib import Path
import sys
targets = [Path(value).resolve() for value in sys.argv[1:4]]
sources = [Path(value).resolve() for value in sys.argv[4:]]
for target in targets:
    for source in sources:
        if target == source or target in source.parents or source in target.parents:
            raise SystemExit(f"source/target roots overlap: {source} {target}")
PY
[[ ! -e "$RUN_ROOT" ]]
[[ ! -e "$LOCAL_ROOT" ]]
[[ -d "$SOURCE_OUTPUT_ROOT" ]]
[[ -d "$SOURCE_CONTINUATION_ROOT" ]]
[[ -d "$RECOVERY_RUN_ROOT" ]]
[[ -d "$SOURCE_RUNTIME_HANDOFF_ROOT" ]]
[[ -d "$SOURCE_CALIBRATION_OUTPUT_ROOT" ]]
git cat-file -e "$EXPECTED_BUSINESS_BLOB^{blob}"
git cat-file -e "$EXPECTED_EXECUTION_BLOB^{blob}"
[[ "$(git rev-parse "$BUSINESS_REVISION:因子/algobench/src/algobench/intraday_labels.py")" = "$EXPECTED_BUSINESS_BLOB" ]]
[[ "$(git hash-object 因子/algobench/src/algobench/intraday_labels.py)" = "$EXPECTED_EXECUTION_BLOB" ]]

SOURCE_CONTRACT="$SOURCE_CONTINUATION_ROOT/INTERVAL_CONTRACT.json"
SOURCE_FINAL="$SOURCE_CONTINUATION_ROOT/INTRADAY_INTERVAL_RESUME_RESULT.json"
SOURCE_PANEL="$SOURCE_OUTPUT_ROOT/INTERVAL_PANEL_MANIFEST.json"
SOURCE_EVALUATION="$SOURCE_OUTPUT_ROOT/evaluations/evaluation=intraday_open3m_vwap0944_0945_v1/manifest.json"
SOURCE_FORMAL="$SOURCE_OUTPUT_ROOT/FORMAL_STUDY_RESULT.json"
SOURCE_NOTEBOOK="$SOURCE_CONTINUATION_ROOT/notebooks/NOTEBOOK_EXECUTION_MANIFEST.json"
SOURCE_ARCHIVE="$SOURCE_CONTINUATION_ROOT/formal_notebooks.tar.gz"
[[ "$(sha256sum "$SOURCE_CONTRACT" | awk '{print $1}')" = "$EXPECTED_SOURCE_CONTRACT_SHA256" ]]
[[ "$(sha256sum "$SOURCE_PANEL" | awk '{print $1}')" = "$EXPECTED_SOURCE_PANEL_SHA256" ]]
[[ "$(sha256sum "$SOURCE_EVALUATION" | awk '{print $1}')" = "$EXPECTED_SOURCE_EVALUATION_SHA256" ]]
[[ "$(sha256sum "$SOURCE_FORMAL" | awk '{print $1}')" = "$EXPECTED_SOURCE_FORMAL_SHA256" ]]
[[ "$(sha256sum "$SOURCE_FINAL" | awk '{print $1}')" = "$EXPECTED_SOURCE_FINAL_SHA256" ]]
[[ "$(sha256sum "$SOURCE_NOTEBOOK" | awk '{print $1}')" = "$EXPECTED_SOURCE_NOTEBOOK_SHA256" ]]
[[ "$(sha256sum "$SOURCE_ARCHIVE" | awk '{print $1}')" = "$EXPECTED_SOURCE_ARCHIVE_SHA256" ]]
jq -e --arg business "$BUSINESS_REVISION" '
  (.status == "accepted") and
  (.business_revision == $business) and
  (.actual_start == "2026-01-05") and
  (.actual_end == "2026-07-31") and
  (.trading_date_count == 131) and
  (.evaluation_nature == "fixed_parameter_historical_evaluation_not_pure_oos")
' "$SOURCE_CONTRACT" >/dev/null
jq -e --arg business "$BUSINESS_REVISION" '
  (.status == "complete") and
  (.business_revision == $business) and
  (.execution_revision == "38d654851299190be3fb487e5017d74d1598ebeb")
' "$SOURCE_FINAL" >/dev/null
jq -e '.schema_version == "intraday_calibration_handoff_v2" and .status == "complete"' \
  "$SOURCE_RUNTIME_HANDOFF_ROOT/CALIBRATION_HANDOFF.json" >/dev/null
[[ "$(basename "$SOURCE_CALIBRATION_OUTPUT_ROOT")" = "$SOURCE_CALIBRATION_RUN_ID" ]]

LOCAL_PARENT="$(dirname "$LOCAL_ROOT")"
[[ -d "$LOCAL_PARENT" ]]
LOCAL_FSTYPE="$(stat -f -c '%T' "$LOCAL_PARENT")"
[[ "$LOCAL_FSTYPE" != fuse* && "$LOCAL_FSTYPE" != s3fs ]]
if pgrep -af 'run_guarded.py.*--lock-name heavy_task' | grep -v -E 'pgrep -af|grep -v' >/dev/null; then
  printf '%s\n' 'competing heavy_task guard is active' >&2
  exit 1
fi

python scripts/import_intraday_reference_seed.py \
  --source-output-root "$SOURCE_OUTPUT_ROOT" \
  --source-continuation-root "$SOURCE_CONTINUATION_ROOT" \
  --target-output-root "$OUTPUT_ROOT" \
  --expected-source-final-sha256 "$EXPECTED_SOURCE_FINAL_SHA256" \
  --expected-source-formal-sha256 "$EXPECTED_SOURCE_FORMAL_SHA256" \
  --requested-start "$REQUESTED_START" \
  --requested-end "$REQUESTED_END" \
  --json-output "$SOURCE_VERIFY_TMP" \
  --verify-only >/dev/null
mkdir -p "$PREFLIGHT_ROOT"
python - "$SOURCE_VERIFY_TMP" "$PREFLIGHT_JSON" "$SOURCE_OUTPUT_ROOT" \
  "$EXECUTION_REVISION" "$LOCAL_FSTYPE" "$LOCAL_PARENT" <<'PY'
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
import pandas as pd
source_verify_path, target_path, source_root, revision, fstype, local_parent = sys.argv[1:]
source_verify = json.loads(Path(source_verify_path).read_text())
raw_manifest = Path(source_root) / "anchors/raw/reference/batch_manifest.jsonl"
records = [json.loads(line) for line in raw_manifest.read_text().splitlines() if line.strip()]
calendar = next(value for value in records if value["dataset"] == "trading_calendar")
calendar_dates = sorted(
    value
    for value in pd.read_parquet(calendar["path"], columns=["date"])["date"].astype(str).unique()
    if "2025-01-02" <= value <= "2026-07-31"
)
prefix = [value for value in calendar_dates if value < "2026-01-05"]
source = [value for value in calendar_dates if value >= "2026-01-05"]
if not prefix or prefix[0] != "2025-01-02" or not prefix[-1].startswith("2025-"):
    raise SystemExit("prefix calendar boundary mismatch")
if source[0] != "2026-01-05" or source[-1] != "2026-07-31":
    raise SystemExit("source calendar boundary mismatch")
prefix_scale = len(prefix) / 131
required_bytes = int((378366 * 32768 * prefix_scale + 10 * 1024**3) * 1.30)
available_bytes = shutil.disk_usage(local_parent).free
if available_bytes < required_bytes:
    raise SystemExit(
        f"local scratch capacity insufficient: {available_bytes} < {required_bytes}"
    )
payload = {
    "schema_version": "intraday-history-backfill-preflight-v1",
    "status": "passed",
    "created_at": datetime.now(timezone.utc).isoformat(),
    "execution_revision": revision,
    "source_verification": source_verify,
    "prefix_calendar_dates": prefix,
    "prefix_calendar_date_count": len(prefix),
    "prefix_first": prefix[0],
    "prefix_last": prefix[-1],
    "source_calendar_dates": source,
    "source_calendar_date_count": len(source),
    "scratch_fstype": fstype,
    "scratch_available_bytes": available_bytes,
    "scratch_required_bytes_with_30pct_margin": required_bytes,
}
target = Path(target_path)
if target.exists():
    prior = json.loads(target.read_text())
    for key in (
        "execution_revision", "source_verification", "prefix_calendar_dates",
        "source_calendar_dates", "scratch_fstype"
    ):
        if prior.get(key) != payload.get(key):
            raise SystemExit(f"preflight changed between validation and launch: {key}")
else:
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    temporary.replace(target)
PY
rm -f -- "$SOURCE_VERIFY_TMP"

if [[ "$VALIDATE_ONLY" -eq 1 ]]; then
  jq -e '.status == "passed" and .source_verification.status == "verified"' \
    "$PREFLIGHT_JSON" >/dev/null
  printf '{"status":"validated","preflight":"%s"}\n' "$PREFLIGHT_JSON"
  exit 0
fi

mkdir -p "$OUTPUT_ROOT" "$GUARD_ROOT" "$LOG_ROOT" "$EVIDENCE_ROOT" "$LOCAL_ROOT"
printf '%s\n' "$RUN_ID" > "$CONTINUATION_ROOT/.interval-run-owned"
findmnt -T "$RUN_ROOT" > "$EVIDENCE_ROOT/run_root.findmnt.txt"
findmnt -T "$LOCAL_ROOT" > "$EVIDENCE_ROOT/local_root.findmnt.txt"
stat -f -c '%T %m' "$RUN_ROOT" > "$EVIDENCE_ROOT/run_root.statfs.txt"
stat -f -c '%T %m' "$LOCAL_ROOT" > "$EVIDENCE_ROOT/local_root.statfs.txt"
df -hT "$RUN_ROOT" "$LOCAL_ROOT" > "$EVIDENCE_ROOT/filesystems.df.txt"
find "因子/algobench/research/新factors" -type f -name '*.ipynb' \
  -print0 | sort -z | xargs -0 sha256sum > "$TEMPLATE_BEFORE"
[[ "$(wc -l < "$TEMPLATE_BEFORE")" -eq 201 ]]

on_error() {
  local exit_code=$?
  trap - ERR
  python - "$FINAL_RESULT" "$exit_code" "$BASH_LINENO" <<'PY' || true
from datetime import datetime, timezone
import json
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
    }, indent=2, sort_keys=True) + "\n")
PY
  exit "$exit_code"
}
trap on_error ERR

guarded() {
  local stage="$1"
  local watchdog="$2"
  shift 2
  python -u scripts/run_guarded.py \
    --name "history_backfill_${stage}_${SHORT_EXECUTION}" \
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
python - "$RUN_CONFIG" "$REQUESTED_END" <<'PY'
from pathlib import Path
import sys
import yaml
payload = yaml.safe_load(Path("因子/algobench/configs/default.yaml").read_text(encoding="utf-8"))
payload["rqdata"]["end_date"] = sys.argv[2]
payload["l1"]["end_date"] = sys.argv[2]
payload["l1"]["adjusted_end_date"] = sys.argv[2]
Path(sys.argv[1]).write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
PY
PREFIX_LAST="$(jq -r '.prefix_last' "$PREFLIGHT_JSON")"

guarded reference_seed_import "$SOURCE_OUTPUT_ROOT" \
  python -u scripts/import_intraday_reference_seed.py \
    --source-output-root "$SOURCE_OUTPUT_ROOT" \
    --source-continuation-root "$SOURCE_CONTINUATION_ROOT" \
    --target-output-root "$OUTPUT_ROOT" \
    --expected-source-final-sha256 "$EXPECTED_SOURCE_FINAL_SHA256" \
    --expected-source-formal-sha256 "$EXPECTED_SOURCE_FORMAL_SHA256" \
    --requested-start "$REQUESTED_START" \
    --requested-end "$REQUESTED_END" \
    --json-output "$REFERENCE_SEED_IMPORT"

guarded reference_validation "$OUTPUT_ROOT" \
  python -u scripts/validate_reference_cache.py \
    --config "$RUN_CONFIG" \
    --output-root "$OUTPUT_ROOT" \
    --json-output "$REFERENCE_VALIDATION" \
    --json
jq -e '.passed == true and .generation_count == 1 and .providers == ["DorisL1"]' \
  "$REFERENCE_VALIDATION" >/dev/null

guarded prefix_data_completeness "$EVIDENCE_ROOT" \
  python -u scripts/audit_intraday_interval_completeness.py \
    --config "$RUN_CONFIG" \
    --requested-start "$REQUESTED_START" \
    --requested-end "$PREFIX_LAST" \
    --tail-dates 5 \
    --json-output "$PREFIX_COMPLETENESS"
jq -e --arg end "$PREFIX_LAST" '.status == "complete" and .latest_complete_date == $end' \
  "$PREFIX_COMPLETENESS" >/dev/null

guarded prefix_quote_tick_audit "$EVIDENCE_ROOT" \
  python -u scripts/audit_intraday_interval_quote_ticks.py \
    --config "$RUN_CONFIG" \
    --start "$REQUESTED_START" \
    --end "$PREFIX_LAST" \
    --json-output "$PREFIX_QUOTE_AUDIT"

guarded prefix_stock_day_absence_audit "$EVIDENCE_ROOT" \
  python -u scripts/audit_intraday_stock_day_absences.py \
    --quote-audit "$PREFIX_QUOTE_AUDIT" \
    --requested-start "$REQUESTED_START" \
    --requested-end "$PREFIX_LAST" \
    --business-revision "$BUSINESS_REVISION" \
    --execution-revision "$EXECUTION_REVISION" \
    --json-output "$PREFIX_STOCK_DAY_ABSENCE"

SOURCE_HANDOFF="$SOURCE_RUNTIME_HANDOFF_ROOT/CALIBRATION_HANDOFF.json"
SOURCE_RUNTIME_BUNDLE="$(jq -er '.imports.runtime_bundle' "$SOURCE_HANDOFF")"
FROZEN_HIST_BASELINE_MANIFEST="$SOURCE_RUNTIME_BUNDLE/hist_baselines/hist_baseline_v1/win_0930_0933/frozen/MANIFEST.json"
[[ -s "$FROZEN_HIST_BASELINE_MANIFEST" ]]
guarded prefix_panel_readiness "$EVIDENCE_ROOT" \
  python -u scripts/audit_intraday_interval_panel_readiness.py \
    --config "$RUN_CONFIG" \
    --evaluation-mode fixed_parameter_historical \
    --requested-start "$REQUESTED_START" \
    --requested-end "$PREFIX_LAST" \
    --accepted-end "$PREFIX_LAST" \
    --calibration-exclude-start 2026-03-23 \
    --calibration-exclude-end 2026-03-27 \
    --accepted-quote-audit "$PREFIX_QUOTE_AUDIT" \
    --stock-day-absence-evidence "$PREFIX_STOCK_DAY_ABSENCE" \
    --business-revision "$BUSINESS_REVISION" \
    --execution-revision "$EXECUTION_REVISION" \
    --frozen-historical-baseline-manifest "$FROZEN_HIST_BASELINE_MANIFEST" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --json-output "$PREFIX_PANEL_READINESS"
jq -e '.actual_start == "2025-01-02"' "$PREFIX_PANEL_READINESS" >/dev/null

export RUN_CONFIG PREFIX_COMPLETENESS PREFIX_QUOTE_AUDIT \
  PREFIX_STOCK_DAY_ABSENCE PREFIX_PANEL_READINESS SOURCE_OUTPUT_ROOT \
  SOURCE_CONTINUATION_ROOT EXPECTED_SOURCE_CONTRACT_SHA256 \
  EXPECTED_SOURCE_FINAL_SHA256 BUSINESS_REVISION EXECUTION_REVISION \
  REQUESTED_START REQUESTED_END SOURCE_SEED_START \
  EXPECTED_SOURCE_DATE_COUNT UNIFIED_ROOT COMPOSITION_RESULT \
  STUDY_CONFIG EVALUATION_CONFIG REGISTRY INTERVAL_CONTRACT
guarded unified_evidence "$UNIFIED_ROOT" \
  bash -Eeuo pipefail -c '
    python -u scripts/compose_intraday_history_backfill_evidence.py \
      --config "$RUN_CONFIG" \
      --prefix-data-completeness "$PREFIX_COMPLETENESS" \
      --prefix-quote-audit "$PREFIX_QUOTE_AUDIT" \
      --prefix-stock-day-absence "$PREFIX_STOCK_DAY_ABSENCE" \
      --prefix-panel-readiness "$PREFIX_PANEL_READINESS" \
      --source-output-root "$SOURCE_OUTPUT_ROOT" \
      --source-continuation-root "$SOURCE_CONTINUATION_ROOT" \
      --expected-source-contract-sha256 "$EXPECTED_SOURCE_CONTRACT_SHA256" \
      --expected-source-final-sha256 "$EXPECTED_SOURCE_FINAL_SHA256" \
      --business-revision "$BUSINESS_REVISION" \
      --execution-revision "$EXECUTION_REVISION" \
      --requested-start "$REQUESTED_START" \
      --requested-end "$REQUESTED_END" \
      --source-seed-start "$SOURCE_SEED_START" \
      --expected-source-date-count "$EXPECTED_SOURCE_DATE_COUNT" \
      --output-root "$UNIFIED_ROOT" \
      --json-output "$COMPOSITION_RESULT"
    python -u scripts/build_intraday_interval_contract.py \
      --config "$RUN_CONFIG" \
      --study-config "$STUDY_CONFIG" \
      --evaluation-config "$EVALUATION_CONFIG" \
      --registry "$REGISTRY" \
      --business-revision "$BUSINESS_REVISION" \
      --evaluation-mode fixed_parameter_historical \
      --requested-start "$REQUESTED_START" \
      --requested-end "$REQUESTED_END" \
      --data-completeness-evidence "$UNIFIED_ROOT/DATA_COMPLETENESS.json" \
      --panel-readiness-evidence "$UNIFIED_ROOT/PANEL_READINESS.json" \
      --history-backfill-evidence "$UNIFIED_ROOT/HISTORY_BACKFILL_EVIDENCE.json" \
      --json-output "$INTERVAL_CONTRACT"
  '
ACTUAL_START="$(jq -r '.actual_start' "$INTERVAL_CONTRACT")"
ACTUAL_END="$(jq -r '.actual_end' "$INTERVAL_CONTRACT")"
DATE_COUNT="$(jq -r '.trading_date_count' "$INTERVAL_CONTRACT")"
PREFIX_ACCEPTED_COUNT="$(jq -r '.prefix_accepted_date_count' "$INTERVAL_CONTRACT")"
[[ "$ACTUAL_START" = "$REQUESTED_START" ]]
[[ "$ACTUAL_END" = "$REQUESTED_END" ]]
[[ "$DATE_COUNT" -eq $((PREFIX_ACCEPTED_COUNT + 131)) ]]

python scripts/formal_study_control.py preflight \
  --study-config "$STUDY_CONFIG" \
  --output-root "$OUTPUT_ROOT" \
  --phase evaluation \
  --json-output "$OUTPUT_ROOT/RUN_IDENTITY.json" \
  > "$EVIDENCE_ROOT/PREFLIGHT.stdout.json"

guarded runtime_handoff "$OUTPUT_ROOT" \
  python -u scripts/import_intraday_interval_runtime_handoff.py \
    --source-output-root "$SOURCE_RUNTIME_HANDOFF_ROOT" \
    --target-output-root "$OUTPUT_ROOT" \
    --study-config "$STUDY_CONFIG" \
    --business-revision "$BUSINESS_REVISION" \
    --execution-revision "$EXECUTION_REVISION" \
    --l1-validation "$REFERENCE_VALIDATION" \
    --l1-guard-pointer "$GUARD_ROOT/reference_seed_import.manifest_path" \
    --reference-seed-import "$REFERENCE_SEED_IMPORT" \
    --reference-latest-complete-date "$REQUESTED_END" \
    --panel-ready-end "$ACTUAL_END" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$REGISTRY" \
    --json-output "$OUTPUT_ROOT/CALIBRATION_HANDOFF.json"
FROZEN_PARAMETERS_ROOT="$(jq -er '.imports.runtime_bundle' "$OUTPUT_ROOT/CALIBRATION_HANDOFF.json")"

guarded panel_seed_import "$OUTPUT_ROOT" \
  python -u scripts/import_intraday_interval_panel_seed.py \
    --source-output-root "$SOURCE_OUTPUT_ROOT" \
    --source-continuation-root "$SOURCE_CONTINUATION_ROOT" \
    --target-output-root "$OUTPUT_ROOT" \
    --study-config "$STUDY_CONFIG" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --business-revision "$BUSINESS_REVISION" \
    --source-seed-start "$SOURCE_SEED_START" \
    --source-seed-end "$REQUESTED_END" \
    --expected-source-date-count "$EXPECTED_SOURCE_DATE_COUNT" \
    --expected-source-final-sha256 "$EXPECTED_SOURCE_FINAL_SHA256" \
    --expected-source-contract-sha256 "$EXPECTED_SOURCE_CONTRACT_SHA256" \
    --expected-source-panel-sha256 "$EXPECTED_SOURCE_PANEL_SHA256" \
    --expected-source-evaluation-sha256 "$EXPECTED_SOURCE_EVALUATION_SHA256" \
    --expected-source-formal-sha256 "$EXPECTED_SOURCE_FORMAL_SHA256" \
    --recovery-run-root "$RECOVERY_RUN_ROOT" \
    --recovery-source-execution-revision \
      "$RECOVERY_SOURCE_EXECUTION_REVISION" \
    --target-execution-revision "$EXECUTION_REVISION" \
    --expected-recovery-date-count "$EXPECTED_RECOVERY_DATE_COUNT" \
    --json-output "$SEED_MANIFEST"
jq -e '
  .seed_mode == "accepted_source_and_verified_recovery_seed" and
  .source_seed_date_count == 131 and
  .recovery_seed_date_count == 232 and
  .newly_processed_prefix_date_count == 1 and
  .prefix_total_date_count == 233 and
  .unified_total_date_count == 364 and
  .reused_date_count == 363 and
  .target_execution_revision == $execution and
  .source_position == "suffix" and
  .label_resume_compatibility_contract.schema_version == "intraday-label-resume-compatibility-v1" and
  .label_resume_compatibility_contract.compatible_date_count == 363 and
  .label_resume_compatibility_contract.source_seed_date_count == 131 and
  .label_resume_compatibility_contract.recovery_seed_date_count == 232 and
  .label_resume_compatibility_contract.legacy_label_code_revision == "d7ed4783220da03bee66ff8ad3ac8671e4924c3c544481331c7ee0cfaaf22ee0" and
  .label_resume_compatibility_contract.target_label_code_revision == "4596ed4304b49ec1888de4bdc1072ec9b00a2c47f5a957af1a8f9911eff5cbd7" and
  .recovery_lineage.source_execution_revision == "405cfc8c08a96b544e43badf3b5aec1ea1237bf3" and
  .recovery_lineage.target_execution_revision == $execution and
  .recovery_lineage.business_semantics_changed == false and
  .recovery_lineage.parameter_recalibration == false and
  .recovery_lineage.factor_selection == false
' --arg execution "$EXECUTION_REVISION" \
  "$SEED_MANIFEST" >/dev/null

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
    --panel-seed-import-manifest "$SEED_MANIFEST" \
    --panel-seed-label-resume-audit "$LABEL_RESUME_COMPATIBILITY" \
    --resume

python - "$LOG_ROOT/panel_labels.log" "$INTERVAL_CONTRACT" "$SEED_MANIFEST" \
  "$OUTPUT_ROOT" "$PANEL_RESUME_VALIDATION" \
  "$LABEL_RESUME_COMPATIBILITY" <<'PY'
import importlib.util
import json
from pathlib import Path
import sys
(
    log_path, contract_path, seed_path, output_root, target_path,
    compatibility_path,
) = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location("panel_seed", Path("scripts/import_intraday_interval_panel_seed.py"))
module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(module)
contract = json.loads(contract_path.read_text())
seed = json.loads(seed_path.read_text())
compatibility = json.loads(compatibility_path.read_text())
summary = next(
    line for line in reversed(log_path.read_text().splitlines())
    if line.startswith("formal-fixed-history ")
)
prefix = tuple(contract["prefix_accepted_dates"])
source = tuple(contract["source_seed_dates"])
recovery = tuple(seed["recovery_seed_dates"])
newly_processed = tuple(seed["newly_processed_prefix_dates"])
panel_root = output_root / "panel_win0930_0933" / "shards"
publication = module.validate_published_recovery_resume(
    target_output_root=output_root,
    prefix_dates=prefix,
    source_dates=source,
    recovery_dates=recovery,
    newly_processed_dates=newly_processed,
)
processed = publication["processed_dates"]
skipped = publication["skipped_dates"]
counts = module.validate_panel_resume_summary(
    summary=summary,
    prefix_dates=prefix,
    source_dates=source,
    recovery_dates=recovery,
    newly_processed_dates=newly_processed,
    processed_dates=processed,
    skipped_dates=skipped,
)
if (
    compatibility.get("schema_version")
    != "intraday-label-resume-compatibility-v1"
    or compatibility.get("status") != "complete"
    or compatibility.get("accepted_date_count") != 363
    or compatibility.get("accepted_dates") != list(skipped)
    or compatibility.get("accepted_dates_sha256")
    != seed["label_resume_compatibility_contract"]["compatible_dates_sha256"]
    or compatibility.get("source_seed_date_count") != 131
    or compatibility.get("recovery_seed_date_count") != 232
    or compatibility.get("legacy_label_code_revision")
    != "d7ed4783220da03bee66ff8ad3ac8671e4924c3c544481331c7ee0cfaaf22ee0"
    or compatibility.get("target_label_code_revision")
    != "4596ed4304b49ec1888de4bdc1072ec9b00a2c47f5a957af1a8f9911eff5cbd7"
    or compatibility.get("newly_processed_dates") != ["2025-11-26"]
    or compatibility.get("seed_manifest", {}).get("sha256")
    != module._sha256(seed_path)
):
    raise SystemExit("seeded label resume compatibility audit mismatch")
for entry in seed["artifacts"]:
    declared_root = Path(entry["source_root"]).resolve()
    for declaration in entry["files"].values():
        source_path = Path(declaration["source_path"])
        if (
            declared_root not in Path(declaration["target_path"]).resolve().parents
            or
            source_path.stat().st_mtime_ns != declaration["source_mtime_ns"]
            or module._sha256(source_path) != declaration["source_sha256"]
        ):
            raise SystemExit(f"source seed artifact changed: {source_path}")
lineage = seed["recovery_lineage"]
for name in (
    "failure_ledger", "scheduler_ledger", "source_identity",
    "source_interval_contract", "failed_result",
):
    declaration = lineage[name]
    source_path = Path(declaration["path"])
    if module._sha256(source_path) != declaration["sha256"]:
        raise SystemExit(f"recovery lineage source changed: {source_path}")
guard = lineage["failed_panel_guard"]
for path_key, sha_key in (
    ("pointer_path", "pointer_sha256"),
    ("manifest_path", "manifest_sha256"),
):
    source_path = Path(guard[path_key])
    if module._sha256(source_path) != guard[sha_key]:
        raise SystemExit(f"recovery guard source changed: {source_path}")
for level in seed["completed_source_backing_lineage"]["levels"]:
    backing = level["panel_seed_import"]
    backing_path = Path(backing["path"])
    if module._sha256(backing_path) != backing["sha256"]:
        raise SystemExit(f"completed source backing lineage changed: {backing_path}")
payload = {
    "schema_version": "intraday-history-backfill-panel-resume-validation-v1",
    "status": "complete",
    **counts,
    "processed_dates": list(processed),
    "skipped_dates": list(skipped),
    "source_seed_dates": list(source),
    "recovery_seed_dates": list(recovery),
    "newly_processed_prefix_dates": list(newly_processed),
    "panel_seed_import_sha256": module._sha256(seed_path),
    "recovery_dates_sha256": seed["recovery_lineage"]["recovery_dates_sha256"],
    "source_artifacts_unchanged": True,
    "label_resume_compatibility": {
        "path": str(compatibility_path),
        "sha256": module._sha256(compatibility_path),
        "accepted_date_count": compatibility["accepted_date_count"],
        "accepted_dates_sha256": compatibility["accepted_dates_sha256"],
        "legacy_label_code_revision": compatibility[
            "legacy_label_code_revision"
        ],
        "target_label_code_revision": compatibility[
            "target_label_code_revision"
        ],
    },
}
target_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
PY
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
jq -e --argjson count "$DATE_COUNT" \
  --argjson dates "$(jq -c '.trading_dates' "$INTERVAL_CONTRACT")" '
  (.expected_factors == 165) and (.failed_factors == 0) and
  (.date_count == $count) and
  (.date_range.observed_days == $dates)
' "$EVALUATION_MANIFEST" >/dev/null

guarded interval_report "$REPORT_ROOT" \
  python -u scripts/build_intraday_interval_report.py \
    --output-root "$OUTPUT_ROOT" \
    --report-root "$REPORT_ROOT" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --panel-seed-import "$SEED_MANIFEST" \
    --panel-resume-validation "$PANEL_RESUME_VALIDATION" \
    --json-output "$INTERVAL_REPORT"
jq -e '.factor_count == 165 and .period_row_count == 495 and .ranking_policy == "report_only_not_factor_selection_or_parameter_tuning"' \
  "$INTERVAL_REPORT" >/dev/null

guarded output_validation "$OUTPUT_ROOT" \
  python -u scripts/validate_intraday_study_outputs.py \
    --output-root "$OUTPUT_ROOT" \
    --study-config "$STUDY_CONFIG" \
    --revision "$BUSINESS_REVISION" \
    --execution-revision "$EXECUTION_REVISION" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --panel-seed-import "$SEED_MANIFEST" \
    --panel-resume-validation "$PANEL_RESUME_VALIDATION" \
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
export SIRUI_EVALUATION_MANIFEST_HASHES="$(printf '{"intraday_open3m_vwap0944_0945_v1":"%s"}' "$EVALUATION_SHA")"
export SIRUI_FORMAL_STUDY_RESULT_PATH="$PRE_NOTEBOOK_RESULT"
export SIRUI_NOTEBOOK_TARGET_ROOT="$NOTEBOOK_TARGET_ROOT"
export SIRUI_NOTEBOOK_STAGING_ROOT="$NOTEBOOK_STAGING_ROOT"
export SIRUI_NOTEBOOK_LOCAL_CACHE_ROOT="$NOTEBOOK_CACHE_ROOT"
mkdir -p "$NOTEBOOK_RUNTIME_ROOT/tmp" "$NOTEBOOK_RUNTIME_ROOT/jupyter" \
  "$NOTEBOOK_RUNTIME_ROOT/ipython" "$NOTEBOOK_RUNTIME_ROOT/xdg-cache" \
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
jq -e '.status == "complete" and .expected == 165 and .generated == 165 and .executed == 165 and .failed == 0' \
  "$NOTEBOOK_MANIFEST" >/dev/null

python scripts/build_intraday_interval_stage_evidence.py \
  --history-backfill \
  --panel-resume-validation "$PANEL_RESUME_VALIDATION" \
  --continuation-root "$CONTINUATION_ROOT" \
  --output-root "$OUTPUT_ROOT" \
  --business-revision "$BUSINESS_REVISION" \
  --execution-revision "$EXECUTION_REVISION" \
  --interval-contract "$INTERVAL_CONTRACT" \
  --reference-seed-import-guard "$GUARD_ROOT/reference_seed_import.manifest_path" \
  --reference-seed-import-output "$REFERENCE_SEED_IMPORT" \
  --reference-validation-guard "$GUARD_ROOT/reference_validation.manifest_path" \
  --reference-validation-output "$REFERENCE_VALIDATION" \
  --prefix-data-completeness-guard "$GUARD_ROOT/prefix_data_completeness.manifest_path" \
  --prefix-data-completeness-output "$PREFIX_COMPLETENESS" \
  --prefix-quote-tick-audit-guard "$GUARD_ROOT/prefix_quote_tick_audit.manifest_path" \
  --prefix-quote-tick-audit-output "$PREFIX_QUOTE_AUDIT" \
  --prefix-stock-day-absence-audit-guard "$GUARD_ROOT/prefix_stock_day_absence_audit.manifest_path" \
  --prefix-stock-day-absence-audit-output "$PREFIX_STOCK_DAY_ABSENCE" \
  --prefix-panel-readiness-guard "$GUARD_ROOT/prefix_panel_readiness.manifest_path" \
  --prefix-panel-readiness-output "$PREFIX_PANEL_READINESS" \
  --unified-evidence-guard "$GUARD_ROOT/unified_evidence.manifest_path" \
  --unified-evidence-output "$INTERVAL_CONTRACT" \
  --runtime-handoff-guard "$GUARD_ROOT/runtime_handoff.manifest_path" \
  --runtime-handoff-output "$OUTPUT_ROOT/CALIBRATION_HANDOFF.json" \
  --panel-seed-import-guard "$GUARD_ROOT/panel_seed_import.manifest_path" \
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
  --panel-seed-import "$SEED_MANIFEST" \
  --panel-resume-validation "$PANEL_RESUME_VALIDATION" \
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
sha256sum "$REFERENCE_SEED_IMPORT" "$INTERVAL_CONTRACT" "$SEED_MANIFEST" \
  "$PANEL_RESUME_VALIDATION" "$PANEL_MANIFEST" "$EVALUATION_MANIFEST" \
  "$INTERVAL_REPORT" "$NOTEBOOK_MANIFEST" "$FORMAL_RESULT" "$FINAL_RESULT" \
  "$NOTEBOOK_ARCHIVE_TARGET" > "$CONTINUATION_ROOT/FINAL_SHA256SUMS"
(cd / && sha256sum -c "$CONTINUATION_ROOT/FINAL_SHA256SUMS") \
  > "$CONTINUATION_ROOT/FINAL_SHA256SUMS.check.txt"
printf '{"status":"complete","run_id":"%s","result":"%s"}\n' \
  "$RUN_ID" "$FINAL_RESULT"
