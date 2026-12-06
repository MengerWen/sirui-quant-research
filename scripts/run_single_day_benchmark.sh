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
            if (path != "scripts/run_single_day_benchmark.sh" &&
                path != "scripts/single_day_benchmark.py" &&
                path !~ /\/algobench\/tests\/fixtures\/formal_perf_generation_full_20200102.json$/ &&
                path !~ /\/algobench\/src\/algobench\/formal_panel.py$/ &&
                path !~ /\/algobench\/src\/algobench\/formal\/(panel|run_spec).py$/) {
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
BENCHMARK_BASELINE_REVISION="${BENCHMARK_BASELINE_REVISION:-72ff7d27d0878f8259937241e430bf202e717084}"
BENCHMARK_FAILED_GENERATION_REVISION="${BENCHMARK_FAILED_GENERATION_REVISION:-7878bea1a7beedad57cea15b4b88ab8dedb4266f}"
BENCHMARK_TRAIN_ARTIFACT_MODE="${BENCHMARK_TRAIN_ARTIFACT_MODE:-full}"
BENCHMARK_PAIR_SCORING_MODE="${BENCHMARK_PAIR_SCORING_MODE:-store}"
BENCHMARK_EVENT_REPLAY_MODE="${BENCHMARK_EVENT_REPLAY_MODE:-legacy}"
BENCHMARK_MEMORY_MAX="${BENCHMARK_MEMORY_MAX:-100G}"
BENCHMARK_SAMPLE_SECONDS="${BENCHMARK_SAMPLE_SECONDS:-5}"
BENCHMARK_WATCHDOG_SECONDS="${BENCHMARK_WATCHDOG_SECONDS:-7200}"
python - "$BENCHMARK_DATE" "$BENCHMARK_MEMORY_MAX" \
  "$BENCHMARK_SAMPLE_SECONDS" "$BENCHMARK_WATCHDOG_SECONDS" <<'PY'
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
PY
case "$BENCHMARK_TRAIN_ARTIFACT_MODE" in
  full|shadow|sufficient) ;;
  *) echo "BENCHMARK_TRAIN_ARTIFACT_MODE must be full, shadow, or sufficient" >&2; exit 2 ;;
esac
case "$BENCHMARK_PAIR_SCORING_MODE" in
  store|shadow|stream) ;;
  *) echo "BENCHMARK_PAIR_SCORING_MODE must be store, shadow, or stream" >&2; exit 2 ;;
esac
case "$BENCHMARK_EVENT_REPLAY_MODE" in
  legacy|shadow|fused) ;;
  *) echo "BENCHMARK_EVENT_REPLAY_MODE must be legacy, shadow, or fused" >&2; exit 2 ;;
esac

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
  "$0" \
  scripts/single_day_benchmark.py \
  scripts/run_formal_panel.py \
  scripts/run_guarded.py \
  scripts/server-env.sh \
  因子/algobench/src/algobench/formal_panel.py \
  因子/algobench/src/algobench/formal/*.py \
  因子/algobench/src/algobench/prescreen_runtime.py \
  因子/algobench/src/algobench/artifact_io.py \
  因子/algobench/configs/attention_ic_1d3d.yaml \
  因子/algobench/tests/fixtures/formal_perf_baseline_20200102.json \
  因子/algobench/tests/fixtures/formal_perf_generation_full_20200102.json \
  因子/algobench/tests/fixtures/formal_perf_reverted_full_20200102.json \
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
  --manifest-pointer --manifest-out "$GUARD_POINTER" \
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
      --pair-scoring-mode "$BENCHMARK_PAIR_SCORING_MODE" \
      --event-replay-mode "$BENCHMARK_EVENT_REPLAY_MODE" \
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
  --failed-generation-revision "$BENCHMARK_FAILED_GENERATION_REVISION" \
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
  --summary-md "$SUMMARY_MD"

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
