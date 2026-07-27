#!/usr/bin/env bash
set -Eeuo pipefail

TASK=""
BUSINESS_REVISION=""
STUDY_CONFIG=""
OUTPUT_ROOT=""
PERSISTENT_SCRATCH_ROOT=""
HOT_SCRATCH_ROOT=""
START_DATE=""
END_DATE=""
MODE=""
BUILD_LABELS=""
CANARY_MANIFEST=""
FROZEN_PARAMETERS_ROOT=""
NO_RESUME=0

die() {
  printf 'intraday feasibility task: %s\n' "$*" >&2
  exit 2
}

need_value() {
  [[ "$#" -ge 2 && -n "$2" ]] || die "$1 requires a non-empty value"
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --task) need_value "$@"; TASK="$2"; shift 2 ;;
    --business-revision)
      [[ "$#" -ge 2 && -n "$2" ]] ||
        die "business revision requires a non-empty value"
      BUSINESS_REVISION="$2"
      shift 2
      ;;
    --study-config) need_value "$@"; STUDY_CONFIG="$2"; shift 2 ;;
    --output-root) need_value "$@"; OUTPUT_ROOT="$2"; shift 2 ;;
    --persistent-scratch-root)
      need_value "$@"; PERSISTENT_SCRATCH_ROOT="$2"; shift 2 ;;
    --hot-scratch-root) need_value "$@"; HOT_SCRATCH_ROOT="$2"; shift 2 ;;
    --start) need_value "$@"; START_DATE="$2"; shift 2 ;;
    --end) need_value "$@"; END_DATE="$2"; shift 2 ;;
    --mode) need_value "$@"; MODE="$2"; shift 2 ;;
    --build-labels) BUILD_LABELS=true; shift ;;
    --no-build-labels) BUILD_LABELS=false; shift ;;
    --canary-manifest) need_value "$@"; CANARY_MANIFEST="$2"; shift 2 ;;
    --frozen-parameters-root)
      need_value "$@"; FROZEN_PARAMETERS_ROOT="$2"; shift 2 ;;
    --no-resume) NO_RESUME=1; shift ;;
    --resume) die "resume is forbidden" ;;
    *) die "unknown argument: $1" ;;
  esac
done

case "$TASK" in
  canary_select|canary|single_day_sweep|five_day_calibration|\
  frozen_single_day|evaluation_smoke|evaluation_full) ;;
  *) die "unknown task: $TASK" ;;
esac
[[ "$BUSINESS_REVISION" =~ ^[0-9a-f]{40}$ ]] ||
  die "business revision must be a full lowercase Git SHA"
[[ "$START_DATE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] ||
  die "start must be YYYY-MM-DD"
[[ "$END_DATE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] ||
  die "end must be YYYY-MM-DD"
[[ "$START_DATE" < "$END_DATE" || "$START_DATE" = "$END_DATE" ]] ||
  die "start must not follow end"
case "$MODE" in bounded_debug|sufficient_stream) ;; *) die "unknown mode: $MODE" ;; esac
[[ "$BUILD_LABELS" = true || "$BUILD_LABELS" = false ]] ||
  die "one of --build-labels/--no-build-labels is required"
[[ "$NO_RESUME" -eq 1 ]] || die "explicit --no-resume is required"
[[ -n "$STUDY_CONFIG" ]] || die "study config is required"
for root in "$OUTPUT_ROOT" "$PERSISTENT_SCRATCH_ROOT" "$HOT_SCRATCH_ROOT"; do
  [[ "$root" = /* ]] || die "run roots must be absolute"
done
[[ "$OUTPUT_ROOT" != "$PERSISTENT_SCRATCH_ROOT" ]] ||
  die "run roots must be distinct"
[[ "$OUTPUT_ROOT" != "$HOT_SCRATCH_ROOT" ]] || die "run roots must be distinct"
[[ "$PERSISTENT_SCRATCH_ROOT" != "$HOT_SCRATCH_ROOT" ]] ||
  die "run roots must be distinct"

# The launcher creates these roots without overwrite and leaves an ownership
# token.  Direct invocation against an arbitrary pre-existing root is rejected.
[[ -f "$OUTPUT_ROOT/.launcher-owned" ]] ||
  die "output root already exists without launcher ownership"
[[ "$(cat "$OUTPUT_ROOT/.launcher-owned")" = "$BUSINESS_REVISION" ]] ||
  die "output root ownership revision mismatch"
[[ -d "$PERSISTENT_SCRATCH_ROOT" && -d "$HOT_SCRATCH_ROOT" ]] ||
  die "launcher-created scratch roots are required"
[[ "$(git branch --show-current)" = main ]] || die "server branch is not main"
[[ -z "$(git status --porcelain)" ]] || die "server checkout is dirty"
[[ "$(git rev-parse HEAD)" = "$BUSINESS_REVISION" ]] ||
  die "server HEAD differs from business revision"
[[ "$(git rev-parse origin/main)" = "$BUSINESS_REVISION" ]] ||
  die "origin/main differs from business revision"
[[ -f "$STUDY_CONFIG" ]] || die "study config does not exist"

ALGOBENCH_ROOT="$OUTPUT_ROOT/algobench"
DERIVED_ROOT="$HOT_SCRATCH_ROOT/derived"
mkdir -p "$DERIVED_ROOT" "$OUTPUT_ROOT/performance"

resource_args=(
  --workers "${SIRUI_EXTRACT_WORKERS:?}"
  --compute-workers "${SIRUI_COMPUTE_WORKERS:?}"
  --compute-queue-depth "${SIRUI_COMPUTE_QUEUE_DEPTH:?}"
  --parser-threads "${SIRUI_PARSER_THREADS_PER_STREAM:?}"
  --materialized-day-limit "${SIRUI_MATERIALIZED_DAY_LIMIT:?}"
  --worker-internal-threads "${SIRUI_WORKER_INTERNAL_THREADS:?}"
)
study_args=(
  --study-config "$STUDY_CONFIG"
  --evaluation-config \
    "因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
  --evaluation-id intraday_open3m_vwap0944_0945_v1
  --registry PLAN/factor_preregister_2026q2_intraday_feasibility_v2.yaml
)

select_canary() {
  [[ "$START_DATE" = "$END_DATE" ]] ||
    die "canary selection requires exactly one calibration day"
  [[ "$BUILD_LABELS" = false ]] || die "canary selection cannot build labels"
  python - "$START_DATE" "$OUTPUT_ROOT/CANARY_MANIFEST.json" \
    "$BUSINESS_REVISION" <<'PY'
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

day, output, revision = sys.argv[1:]
login = os.environ.get("SIRUI_DB_LOGIN_PATH", "l2")
database = os.environ.get("SIRUI_DB_NAME", "l2")
counts: dict[str, dict[str, int]] = {}
for table in ("order", "trade", "cancel"):
    sql_table = "`order`" if table == "order" else table
    sql = (
        "SELECT code,COUNT(*) FROM " + sql_table
        + f" WHERE date='{day}'"
        + f" AND data_time<'{day} 09:33:00'"
        + " AND code REGEXP '^[03][0-9]{5}$'"
        + " GROUP BY code ORDER BY code"
    )
    result = subprocess.run(
        [
            "mysql",
            f"--login-path={login}",
            f"--database={database}",
            "--batch",
            "--raw",
            "--skip-column-names",
            "--execute",
            sql,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    for line in result.stdout.splitlines():
        code, value = line.split("\t")
        if len(code) != 6 or not code.isdigit():
            raise ValueError(f"invalid aggregate code {code!r}")
        counts.setdefault(code, {})[table] = int(value)
rows = [
    {
        "code": code,
        "order_rows": values.get("order", 0),
        "trade_rows": values.get("trade", 0),
        "cancel_rows": values.get("cancel", 0),
        "event_rows": sum(values.values()),
    }
    for code, values in counts.items()
    if sum(values.values()) > 0
]
rows.sort(key=lambda row: (row["event_rows"], row["code"]))
if len(rows) < 3:
    raise RuntimeError("fewer than three positive-event SZSE stocks")
indices = (0, (len(rows) - 1) // 2, len(rows) - 1)
selected = [rows[index] for index in indices]
if len({row["code"] for row in selected}) != 3:
    raise RuntimeError("small/medium/heavy selection is not distinct")
selected_rows = [
    {**row, "category": category}
    for category, row in zip(("small", "medium", "heavy"), selected, strict=True)
]
payload = {
    "schema_version": "intraday_canary_selection_v1",
    "status": "complete",
    "date": day,
    "business_revision": revision,
    "selection_rule": "positive event rows min/lower-median/max before 09:33",
    "selected_codes": [row["code"] for row in selected_rows],
    "selected": selected_rows,
    "universe_count": len(rows),
    "universe_hash": hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest(),
    "raw_rows_persisted": False,
}
target = Path(output)
temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
temporary.write_text(
    json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
os.replace(temporary, target)
PY
}

run_panel() {
  local phase="$1"
  local train_mode="$2"
  local pair_mode="$3"
  local response_mode=fused_scan
  shift 3
  if [[ "$phase" = evaluation ]]; then
    response_mode=optimized
  fi
  local label_arg=--no-build-labels
  if [[ "$BUILD_LABELS" = true ]]; then label_arg=--build-labels; fi
  python -u scripts/run_formal_panel.py \
    --start "$START_DATE" \
    --end "$END_DATE" \
    --phase "$phase" \
    "${resource_args[@]}" \
    --train-artifact-mode "$train_mode" \
    --pair-scoring-mode "$pair_mode" \
    --event-replay-mode fused \
    --response-execution-mode "$response_mode" \
    "${study_args[@]}" \
    "$label_arg" \
    --output-root "$ALGOBENCH_ROOT" \
    --derived-scratch-root "$DERIVED_ROOT" \
    --stock-day-progress \
    --study-date-subset \
    "$@"
}

case "$TASK" in
  canary_select)
    [[ "$MODE" = sufficient_stream ]] ||
      die "canary_select requires sufficient_stream"
    select_canary
    ;;
  canary)
    [[ "$MODE" = bounded_debug ]] || die "canary requires bounded_debug"
    [[ "$START_DATE" = "$END_DATE" ]] ||
      die "canary requires exactly one day"
    [[ "$BUILD_LABELS" = false ]] || die "canary cannot build labels"
    [[ -f "$CANARY_MANIFEST" ]] || die "canary manifest does not exist"
    CANARY_CODES="$(python - "$CANARY_MANIFEST" "$START_DATE" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
codes = payload.get("selected_codes")
if payload.get("status") != "complete" or payload.get("date") != sys.argv[2]:
    raise SystemExit("canary manifest identity mismatch")
if not isinstance(codes, list) or len(codes) != 3 or len(set(codes)) != 3:
    raise SystemExit("canary manifest must contain three distinct codes")
print(",".join(codes))
PY
)"
    ulimit -f $((512 * 1024))
    run_panel calibration full store \
      --capture-exactness-evidence \
      --canary-bounded-debug \
      --canary-debug-max-rows 10000000 \
      --canary-debug-max-bytes 536870912 \
      --codes "$CANARY_CODES"
    ;;
  single_day_sweep)
    [[ "$MODE" = sufficient_stream ]] ||
      die "single_day_sweep requires sufficient_stream"
    [[ "$START_DATE" = "$END_DATE" ]] ||
      die "single_day_sweep requires exactly one day"
    [[ "$BUILD_LABELS" = false ]] ||
      die "single_day_sweep cannot build labels"
    run_panel calibration sufficient stream
    ;;
  five_day_calibration)
    [[ "$MODE" = sufficient_stream ]] ||
      die "five_day_calibration requires sufficient_stream"
    [[ "$START_DATE" = 2026-03-23 && "$END_DATE" = 2026-03-27 ]] ||
      die "five_day_calibration dates are frozen"
    [[ "$BUILD_LABELS" = false ]] ||
      die "five_day_calibration cannot build labels"
    run_panel calibration sufficient stream
    GATE_REPORT_ROOT="$ALGOBENCH_ROOT/candidate_gate_calibration/candidate_gate_calibration_v1"
    python scripts/calibrate_candidate_gates.py \
      --study-config "$STUDY_CONFIG" \
      --candidate-root "$ALGOBENCH_ROOT/derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0933" \
      --selection-dates 2026-03-23,2026-03-24,2026-03-25 \
      --stability-dates 2026-03-26,2026-03-27 \
      --quantity-grid 0.05,0.10,0.20,0.30,0.50,1.00 \
      --price-grid 0,1,2,3,5,10 \
      --output-root "$GATE_REPORT_ROOT" \
      --report-output "$GATE_REPORT_ROOT/candidate_gate_report.md" \
      --matrix-output "$GATE_REPORT_ROOT/candidate_gate_matrix.parquet" \
      --json-output "$GATE_REPORT_ROOT/candidate_gate_summary.json"
    ;;
  frozen_single_day)
    [[ "$MODE" = sufficient_stream ]] ||
      die "$TASK requires sufficient_stream"
    [[ -d "$FROZEN_PARAMETERS_ROOT" ]] ||
      die "$TASK requires a frozen parameters root"
    if [[ "$START_DATE" != "$END_DATE" ]]; then
      die "frozen_single_day requires exactly one day"
    fi
    [[ "$START_DATE" = 2026-03-25 ]] ||
      die "frozen_single_day date is frozen"
    [[ "$BUILD_LABELS" = false ]] ||
      die "frozen_single_day cannot build labels"
    run_panel evaluation sufficient stream \
      --frozen-parameters-root "$FROZEN_PARAMETERS_ROOT" \
      --frozen-calibration-replay
    ;;
  evaluation_smoke)
    [[ "$MODE" = sufficient_stream ]] ||
      die "evaluation_smoke requires sufficient_stream"
    [[ -d "$FROZEN_PARAMETERS_ROOT" ]] ||
      die "evaluation_smoke requires a frozen parameters root"
    [[ "$START_DATE" = "$END_DATE" ]] ||
      die "evaluation_smoke requires exactly one day"
    [[ "$BUILD_LABELS" = true ]] ||
      die "evaluation_smoke requires --build-labels"
    [[ -f "$CANARY_MANIFEST" ]] ||
      die "evaluation_smoke requires a canary manifest"
    CANARY_CODES="$(python - "$CANARY_MANIFEST" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
codes = payload.get("selected_codes")
if payload.get("status") != "complete":
    raise SystemExit("evaluation_smoke canary manifest is incomplete")
if not isinstance(codes, list) or len(codes) != 3 or len(set(codes)) != 3:
    raise SystemExit("evaluation_smoke canary manifest must contain three distinct codes")
print(",".join(codes))
PY
)"
    run_panel evaluation sufficient stream \
      --frozen-parameters-root "$FROZEN_PARAMETERS_ROOT" \
      --codes "$CANARY_CODES"
    ;;
  evaluation_full)
    [[ "$MODE" = sufficient_stream ]] ||
      die "evaluation_full requires sufficient_stream"
    [[ -d "$FROZEN_PARAMETERS_ROOT" ]] ||
      die "evaluation_full requires a frozen parameters root"
    [[ "$START_DATE" = 2026-04-01 && "$END_DATE" = 2026-06-30 ]] ||
      die "evaluation_full dates are frozen"
    [[ "$BUILD_LABELS" = true ]] ||
      die "evaluation_full requires --build-labels"
    run_panel evaluation sufficient stream \
      --frozen-parameters-root "$FROZEN_PARAMETERS_ROOT"
    ;;
esac

printf '%s\n' \
  "{\"status\":\"complete\",\"task\":\"$TASK\",\"revision\":\"$BUSINESS_REVISION\"}" \
  > "$OUTPUT_ROOT/SERVER_TASK_RESULT.json"
