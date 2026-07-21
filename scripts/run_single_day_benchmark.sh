#!/usr/bin/env bash
set -Eeuo pipefail
trap 'echo "SINGLE_DAY_BENCHMARK=FAIL line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

: "${SIRUI_REPO_ROOT:?SIRUI_REPO_ROOT is not set}"
: "${EXPECTED_REVISION:?EXPECTED_REVISION is not set}"

cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh

REVISION="$(git rev-parse HEAD)"
test "$REVISION" = "$EXPECTED_REVISION"
BENCHMARK_ALLOW_DIRTY="${BENCHMARK_ALLOW_DIRTY:-0}"
case "$BENCHMARK_ALLOW_DIRTY" in
  0) test -z "$(git status --porcelain)" ;;
  1)
    git -c core.quotepath=false status --porcelain \
      | awk '
          {
            path=substr($0,4)
            if (
              path != "scripts/run_single_day_benchmark.sh"
              && path != "scripts/single_day_benchmark.py"
            ) {
              print
              bad=1
            }
          }
          END { exit bad }
        '
    ;;
  *) echo "BENCHMARK_ALLOW_DIRTY must be 0 or 1" >&2; exit 2 ;;
esac
test "$SIRUI_DB_NAME" = l2
test "$SIRUI_L1_DB_NAME" = l1

BENCHMARK_DATE="${BENCHMARK_DATE:-2020-01-02}"
BENCHMARK_BASELINE_REVISION="${BENCHMARK_BASELINE_REVISION:-0f96bd77649760e0342e39482f830a0b57d08179}"
BENCHMARK_MEMORY_MAX="${BENCHMARK_MEMORY_MAX:-100G}"
BENCHMARK_SAMPLE_SECONDS="${BENCHMARK_SAMPLE_SECONDS:-5}"
BENCHMARK_WATCHDOG_SECONDS="${BENCHMARK_WATCHDOG_SECONDS:-7200}"
BENCHMARK_TRAIN_ARTIFACT_MODE="${BENCHMARK_TRAIN_ARTIFACT_MODE:-full}"
BENCHMARK_TRAIN_ARTIFACT_APPROVAL_ID="${BENCHMARK_TRAIN_ARTIFACT_APPROVAL_ID:-}"
BENCHMARK_PAIR_SCORING_MODE="${BENCHMARK_PAIR_SCORING_MODE:-store}"
BENCHMARK_COMMIT_LAYOUT="${BENCHMARK_COMMIT_LAYOUT:-day-v2}"
python - "$BENCHMARK_DATE" "$BENCHMARK_MEMORY_MAX" \
  "$BENCHMARK_SAMPLE_SECONDS" "$BENCHMARK_WATCHDOG_SECONDS" \
  "$BENCHMARK_TRAIN_ARTIFACT_MODE" "$BENCHMARK_PAIR_SCORING_MODE" \
  "$BENCHMARK_COMMIT_LAYOUT" <<'PY'
from datetime import date
import re
import sys

date.fromisoformat(sys.argv[1])
if re.fullmatch(r"[1-9][0-9]*[KMGT]?", sys.argv[2], re.IGNORECASE) is None:
    raise ValueError("BENCHMARK_MEMORY_MAX must be an integer plus K/M/G/T")
for label, raw in (
    ("BENCHMARK_SAMPLE_SECONDS", sys.argv[3]),
    ("BENCHMARK_WATCHDOG_SECONDS", sys.argv[4]),
):
    if float(raw) <= 0:
        raise ValueError(f"{label} must be positive")
combination = (sys.argv[5], sys.argv[6], sys.argv[7])
allowed = {
    ("full", "store", "day-v2"),
    ("shadow", "shadow", "day-v2"),
    ("sufficient", "stream", "compacted-day-v2"),
}
if combination not in allowed:
    raise ValueError(f"unsupported final benchmark configuration: {combination}")
PY

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
SHORT_REVISION="$(git rev-parse --short HEAD)"
DATE_TOKEN="${BENCHMARK_DATE//-/}"
DEFAULT_BASE="$SIRUI_OUTPUT_ROOT/algobench-benchmark/single-day"
DEFAULT_BASE="$DEFAULT_BASE/$STAMP-$SHORT_REVISION-$DATE_TOKEN"
BENCHMARK_BASE="${BENCHMARK_BASE:-$DEFAULT_BASE}"
case "$BENCHMARK_BASE" in /*) ;; *) echo "BENCHMARK_BASE must be absolute" >&2; exit 2 ;; esac
test ! -e "$BENCHMARK_BASE"
mkdir -p "$(dirname "$BENCHMARK_BASE")"
mkdir "$BENCHMARK_BASE"

OUTPUT_ROOT="$BENCHMARK_BASE/output"
RUN_DIR="$BENCHMARK_BASE/run"
mkdir "$OUTPUT_ROOT" "$RUN_DIR"
mkdir "$RUN_DIR/evidence"

printf '%s\n' "$REVISION" > "$RUN_DIR/revision.txt"
git -c core.quotepath=false status --short --branch \
  > "$RUN_DIR/git_status.txt"
sha256sum \
  scripts/run_single_day_benchmark.sh \
  scripts/single_day_benchmark.py \
  scripts/run_formal_panel.py \
  scripts/run_guarded.py \
  scripts/server-env.sh \
  因子/algobench/configs/attention_ic_1d3d.yaml \
  > "$RUN_DIR/input_files.sha256"

GUARD_POINTER="$RUN_DIR/guard.manifest_path"
FORMAL_LOG="$RUN_DIR/formal.log"
METRICS_JSON="$RUN_DIR/process_metrics.json"
SAMPLES_JSONL="$RUN_DIR/resource_samples.jsonl"
SCHEDULER_MANIFEST="$OUTPUT_ROOT/panel_win0930_1030/scheduler"
SCHEDULER_MANIFEST="$SCHEDULER_MANIFEST/scheduler_${BENCHMARK_DATE}_${BENCHMARK_DATE}.jsonl"
RESULT_JSON="$RUN_DIR/single_day_benchmark_result.json"
SUMMARY_MD="$RUN_DIR/SUMMARY.md"

printf 'SINGLE_DAY_BENCHMARK_START date=%s revision=%s base=%s\n' \
  "$BENCHMARK_DATE" "$REVISION" "$BENCHMARK_BASE"

if python scripts/run_guarded.py \
  --name "single_day_${DATE_TOKEN}_${SHORT_REVISION}" \
  --memory-max "$BENCHMARK_MEMORY_MAX" \
  --manifest-out "$GUARD_POINTER" \
  --log "$FORMAL_LOG" \
  --lock-name heavy_task \
  --watchdog-timeout "$BENCHMARK_WATCHDOG_SECONDS" \
  --watchdog-path "$OUTPUT_ROOT/performance/query_telemetry.jsonl" \
  --watchdog-path "$OUTPUT_ROOT/panel_win0930_1030/shards" -- \
  python -u scripts/single_day_benchmark.py monitor \
    --metrics-json "$METRICS_JSON" \
    --samples-jsonl "$SAMPLES_JSONL" \
    --sample-interval "$BENCHMARK_SAMPLE_SECONDS" -- \
    python -u scripts/run_formal_panel.py \
      --start "$BENCHMARK_DATE" \
      --end "$BENCHMARK_DATE" \
      --phase train \
      --workers "$SIRUI_EXTRACT_WORKERS" \
      --compute-workers "$SIRUI_COMPUTE_WORKERS" \
      --compute-queue-depth "$SIRUI_COMPUTE_QUEUE_DEPTH" \
      --parser-threads "$SIRUI_PARSER_THREADS_PER_STREAM" \
      --materialized-day-limit "$SIRUI_MATERIALIZED_DAY_LIMIT" \
      --worker-internal-threads "$SIRUI_WORKER_INTERNAL_THREADS" \
      --train-artifact-mode "$BENCHMARK_TRAIN_ARTIFACT_MODE" \
      --train-artifact-approval-id "$BENCHMARK_TRAIN_ARTIFACT_APPROVAL_ID" \
      --pair-scoring-mode "$BENCHMARK_PAIR_SCORING_MODE" \
      --stock-day-progress \
      --output-root "$OUTPUT_ROOT"; then
  GUARD_RETURNCODE=0
else
  GUARD_RETURNCODE=$?
fi

python scripts/single_day_benchmark.py summarize \
  --date "$BENCHMARK_DATE" \
  --revision "$REVISION" \
  --baseline-revision "$BENCHMARK_BASELINE_REVISION" \
  --memory-max "$BENCHMARK_MEMORY_MAX" \
  --output-root "$OUTPUT_ROOT" \
  --run-dir "$RUN_DIR" \
  --guard-returncode "$GUARD_RETURNCODE" \
  --metrics-json "$METRICS_JSON" \
  --samples-jsonl "$SAMPLES_JSONL" \
  --guard-pointer "$GUARD_POINTER" \
  --formal-log "$FORMAL_LOG" \
  --scheduler-manifest "$SCHEDULER_MANIFEST" \
  --result-json "$RESULT_JSON" \
  --summary-md "$SUMMARY_MD" \
  --commit-layout "$BENCHMARK_COMMIT_LAYOUT"

if test -s "$GUARD_POINTER"; then
  GUARD_MANIFEST="$(cat "$GUARD_POINTER")"
  if test -s "$GUARD_MANIFEST"; then
    cp "$GUARD_MANIFEST" "$RUN_DIR/evidence/guard_manifest.json"
  fi
fi
if test -s "$SCHEDULER_MANIFEST"; then
  cp "$SCHEDULER_MANIFEST" "$RUN_DIR/evidence/scheduler_manifest.jsonl"
fi
DAY_TELEMETRY="$OUTPUT_ROOT/panel_win0930_1030/shards"
DAY_TELEMETRY="$DAY_TELEMETRY/date=${BENCHMARK_DATE}.telemetry.json"
if test -s "$DAY_TELEMETRY"; then
  cp "$DAY_TELEMETRY" "$RUN_DIR/evidence/day_telemetry.json"
fi

(
  cd "$RUN_DIR"
  find . -maxdepth 2 -type f ! -name 'evidence.sha256' -print0 \
    | sort -z \
    | xargs -0 -r sha256sum \
    > evidence.sha256
)

ARCHIVE="$BENCHMARK_BASE/single_day_benchmark_evidence.tar.gz"
tar -czf "$ARCHIVE" -C "$RUN_DIR" .
(
  cd "$(dirname "$ARCHIVE")"
  sha256sum "$(basename "$ARCHIVE")" \
    > "$(basename "$ARCHIVE").sha256"
)

STATUS="$(
  python -c \
    'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["status"])' \
    "$RESULT_JSON"
)"
printf 'SINGLE_DAY_BENCHMARK=%s\n' "$STATUS"
printf 'RESULT_JSON=%s\n' "$RESULT_JSON"
printf 'SUMMARY_MD=%s\n' "$SUMMARY_MD"
printf 'EVIDENCE_ARCHIVE=%s\n' "$ARCHIVE"
printf 'OUTPUT_ROOT=%s\n' "$OUTPUT_ROOT"

if test "$STATUS" != PASS; then
  exit "$(( GUARD_RETURNCODE == 0 ? 1 : GUARD_RETURNCODE ))"
fi
