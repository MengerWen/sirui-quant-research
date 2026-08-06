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
  single_day_fixed_policy|five_day_kernel_calibration|\
  frozen_single_day|evaluation_smoke|evaluation_single_day_full|evaluation_full) ;;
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
mapfile -t STUDY_BINDINGS < <(
  python - "$STUDY_CONFIG" <<'PY'
from pathlib import Path
import sys
import yaml

path = Path(sys.argv[1])
document = yaml.safe_load(path.read_text(encoding="utf-8"))
if not isinstance(document, dict):
    raise SystemExit("study config must contain a mapping")
for key in ("evaluation_config", "registry"):
    value = str(document.get(key, "")).strip()
    if not value:
        raise SystemExit(f"study config is missing {key}")
    target = Path(value)
    if not target.is_file():
        raise SystemExit(f"study binding does not exist: {key}={value}")
    print(value)
evaluation_ids = document.get("evaluation_ids")
if not isinstance(evaluation_ids, list) or len(evaluation_ids) != 1:
    raise SystemExit("study must bind exactly one evaluation")
evaluation_id = str(evaluation_ids[0])
window_id = str(document.get("factor_window_id", "")).strip()
window_token = str(document.get("factor_window_token", "")).strip()
if not evaluation_id or not window_id or not window_token:
    raise SystemExit("study evaluation/window identity is incomplete")
evaluation = yaml.safe_load(Path(document["evaluation_config"]).read_text(encoding="utf-8"))
bindings = evaluation.get("evaluations") if isinstance(evaluation, dict) else None
matching = [
    row for row in bindings or ()
    if isinstance(row, dict) and row.get("id") == evaluation_id
]
if len(matching) != 1:
    raise SystemExit("evaluation binding is missing or duplicated")
label_family_id = str(matching[0].get("label_family_id", "")).strip()
if not label_family_id:
    raise SystemExit("evaluation label family is missing")
print(evaluation_id)
print(window_id)
print(window_token)
print(label_family_id)
PY
)
[[ "${#STUDY_BINDINGS[@]}" -eq 6 ]] ||
  die "study config bindings are incomplete"
EVALUATION_CONFIG="${STUDY_BINDINGS[0]}"
REGISTRY="${STUDY_BINDINGS[1]}"
EVALUATION_ID="${STUDY_BINDINGS[2]}"
WINDOW_ID="${STUDY_BINDINGS[3]}"
WINDOW_TOKEN="${STUDY_BINDINGS[4]}"
LABEL_FAMILY_ID="${STUDY_BINDINGS[5]}"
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
  --evaluation-config "$EVALUATION_CONFIG"
  --evaluation-id "$EVALUATION_ID"
  --registry "$REGISTRY"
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
        + f" AND data_time>='{day} 09:30:00'"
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

prepare_calibration_runtime_inputs() {
  local reference_output_root
  reference_output_root="${SIRUI_REFERENCE_OUTPUT_ROOT:-${SIRUI_OUTPUT_ROOT:?}/algobench}"
  [[ "$reference_output_root" = /* && -d "$reference_output_root" ]] ||
    die "formal reference output root is unavailable"
  local liquidity_root="$ALGOBENCH_ROOT/calibration/liquidity"
  local turnover_root="$liquidity_root/input"
  python -u scripts/fetch_l1_turnover.py \
    --output-root "$turnover_root" \
    --start 2026-03-23 \
    --end 2026-03-27
  python -u scripts/build_liquidity_groups.py \
    --reference-output-root "$reference_output_root" \
    --turnover-manifest "$turnover_root/MANIFEST.json" \
    --output-root "$liquidity_root"
  test -s "$liquidity_root/liquidity_group_2026q2_calibweek_v1.parquet"
  test -s "$liquidity_root/liquidity_group_2026q2_dates_v1.parquet"
  test -s "$liquidity_root/MANIFEST.json"
  mkdir -p "$ALGOBENCH_ROOT/anchors/raw"
  test ! -e "$ALGOBENCH_ROOT/anchors/raw/reference"
  ln -s \
    "$reference_output_root/anchors/raw/reference" \
    "$ALGOBENCH_ROOT/anchors/raw/reference"
  test -d "$ALGOBENCH_ROOT/anchors/raw/reference"
}

ACTIVE_FROZEN_PARAMETERS_ROOT="$FROZEN_PARAMETERS_ROOT"

prepare_frozen_runtime() {
  local input_root="$FROZEN_PARAMETERS_ROOT"
  local parameter_file="$input_root/parameters.yaml"
  if [[ -s "$input_root/RUNTIME_BUNDLE.json" ]]; then
    ACTIVE_FROZEN_PARAMETERS_ROOT="$input_root"
  else
    test -s "$parameter_file"
    local source_values
    source_values="$(python - "$parameter_file" <<'PY'
from pathlib import Path
import sys
import yaml

path = Path(sys.argv[1]).resolve()
payload = yaml.safe_load(path.read_text(encoding="utf-8"))
if not isinstance(payload, dict):
    raise SystemExit("frozen parameter payload must be a mapping")
candidate = Path(payload["provenance"]["candidate_root"]).resolve()
if (candidate / "algobench" / "derived_day_buckets").is_dir():
    source = candidate / "algobench"
elif (candidate / "derived_day_buckets").is_dir():
    source = candidate
else:
    source = next(
        (parent.parent for parent in (candidate, *candidate.parents)
         if parent.name == "derived_day_buckets"),
        None,
    )
if source is None or not source.is_dir():
    raise SystemExit("cannot resolve Task 15 algobench source root")
revision = str(payload.get("revision", ""))
if len(revision) != 40:
    raise SystemExit("frozen calibration revision is invalid")
print(source)
print(source.parent.name)
print(revision)
PY
)"
    local source_root source_run_id source_revision
    source_root="$(printf '%s\n' "$source_values" | sed -n '1p')"
    source_run_id="$(printf '%s\n' "$source_values" | sed -n '2p')"
    source_revision="$(printf '%s\n' "$source_values" | sed -n '3p')"
    local runtime_staging="$PERSISTENT_SCRATCH_ROOT/runtime-staging"
    local runtime_root="$PERSISTENT_SCRATCH_ROOT/runtime-bundle"
    test ! -e "$runtime_staging"
    test ! -e "$runtime_root"
    python -u scripts/prepare_intraday_response_acceptance_runtime.py \
      --source-output-root "$source_root" \
      --source-run-id "$source_run_id" \
      --source-revision "$source_revision" \
      --target-revision "$BUSINESS_REVISION" \
      --local-staging-root "$runtime_staging" \
      --runtime-bundle-root "$runtime_root" \
      --study-config "$STUDY_CONFIG" \
      --evaluation-config "$EVALUATION_CONFIG" \
      --registry "$REGISTRY" \
      --frozen-parameters "$parameter_file"
    ACTIVE_FROZEN_PARAMETERS_ROOT="$runtime_root"
  fi

  python - \
    "$ACTIVE_FROZEN_PARAMETERS_ROOT" \
    "$ALGOBENCH_ROOT" \
    "$FROZEN_PARAMETERS_ROOT" \
    "$BUSINESS_REVISION" \
    "$WINDOW_ID" \
    "$WINDOW_TOKEN" <<'PY'
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

runtime = Path(sys.argv[1])
output = Path(sys.argv[2])
frozen = Path(sys.argv[3])
revision = sys.argv[4]
window_id = sys.argv[5]
window_token = sys.argv[6]
manifest_path = runtime / "RUNTIME_BUNDLE.json"
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
if (
    manifest.get("status") != "complete"
    or manifest.get("target_revision") != revision
    or manifest.get("pending_parameter_set_count") != 0
    or manifest.get("pending_calibration_specification_count") != 0
):
    raise SystemExit("runtime bundle contract failed")
baseline_relative = manifest["baseline_manifest"]["relative_path"]
baseline_root = (runtime / baseline_relative).parent
if not baseline_root.is_dir():
    raise SystemExit("runtime baseline root is missing")
liquidity_rows = manifest.get("source_liquidity_artifacts", ())
liquidity_file = next(
    Path(row["path"])
    for row in liquidity_rows
    if str(row.get("relative_path", "")).endswith(
        "liquidity_group_2026q2_dates_v1.parquet"
    )
)
liquidity_root = liquidity_file.parent
reference_root = Path(manifest["source_reference"]["path"])
links = {
    output / "hist_baselines" / "hist_baseline_v1"
    / window_token / "frozen": baseline_root,
    output / "calibration" / "liquidity": liquidity_root,
    output / "anchors" / "raw" / "reference": reference_root,
    output / "RUNTIME_BUNDLE.json": manifest_path,
}
for target, source in links.items():
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    target.symlink_to(source, target_is_directory=source.is_dir())
    if target.resolve() != source.resolve():
        raise RuntimeError(f"runtime link mismatch: {target}")

def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()

handoff = {
    "schema_version": "intraday_calibration_handoff_v2",
    "status": "complete",
    "created_at": datetime.now(timezone.utc).isoformat(),
    "revision": revision,
    "return_labels_read": False,
    "imports": {
        "window_id": window_id,
        "window_token": window_token,
        "runtime_bundle": str(runtime),
        "runtime_manifest_sha256": sha(manifest_path),
    },
    "source": {
        "run_id": manifest.get("source_run_id"),
        "revision": manifest.get("source_revision"),
        "output_root": manifest.get("source_output_root"),
    },
    "frozen_parameters_root": str(frozen),
    "frozen_parameter_sha256": manifest["source_frozen_parameters"]["sha256"],
    "interday_calibration_artifacts": {"imported": False},
}
target = output / "CALIBRATION_HANDOFF.json"
temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
temporary.write_text(
    json.dumps(handoff, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
os.replace(temporary, target)
PY
}

STAGE_LEDGER="$OUTPUT_ROOT/EVALUATION_STAGES.json"

stage_begin() {
  local stage="$1"
  python scripts/record_intraday_evaluation_stage.py \
    --event begin \
    --stage "$stage" \
    --ledger "$STAGE_LEDGER" \
    --business-revision "$BUSINESS_REVISION" \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$REGISTRY" \
    --frozen-parameters-root "$FROZEN_PARAMETERS_ROOT" \
    --guard-pointer "${SIRUI_TASK_GUARD_POINTER:?}"
}

stage_end() {
  local stage="$1"
  local exit_code="$2"
  local root="$3"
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
    --frozen-parameters-root "$FROZEN_PARAMETERS_ROOT" \
    --guard-pointer "${SIRUI_TASK_GUARD_POINTER:?}" \
    --output-root "$root" \
    "${include_args[@]}" \
    --exit-code "$exit_code"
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
  single_day_sweep|single_day_fixed_policy)
    [[ "$MODE" = sufficient_stream ]] ||
      die "$TASK requires sufficient_stream"
    [[ "$START_DATE" = "$END_DATE" ]] ||
      die "$TASK requires exactly one day"
    [[ "$BUILD_LABELS" = false ]] ||
      die "$TASK cannot build labels"
    run_panel calibration sufficient stream
    ;;
  five_day_calibration|five_day_kernel_calibration)
    [[ "$MODE" = sufficient_stream ]] ||
      die "$TASK requires sufficient_stream"
    [[ "$START_DATE" = 2026-03-23 && "$END_DATE" = 2026-03-27 ]] ||
      die "$TASK dates are frozen"
    [[ "$BUILD_LABELS" = false ]] ||
      die "$TASK cannot build labels"
    run_panel calibration sufficient stream
    prepare_calibration_runtime_inputs
    if [[ "$TASK" = five_day_calibration ]]; then
      GATE_REPORT_ROOT="$ALGOBENCH_ROOT/candidate_gate_calibration/candidate_gate_calibration_v2"
      python scripts/calibrate_candidate_gates.py \
        --study-config "$STUDY_CONFIG" \
        --candidate-root "$ALGOBENCH_ROOT/derived_day_buckets/formal_derived_day_buckets_v1/$WINDOW_TOKEN" \
        --selection-dates 2026-03-23,2026-03-24,2026-03-25 \
        --stability-dates 2026-03-26,2026-03-27 \
        --quantity-grid 0.05,0.10,0.20,0.30,0.50,1.00 \
        --price-grid 0,1,2,3,5,10 \
        --output-root "$GATE_REPORT_ROOT" \
        --report-output "$GATE_REPORT_ROOT/candidate_gate_report.md" \
        --matrix-output "$GATE_REPORT_ROOT/candidate_gate_matrix.parquet" \
        --json-output "$GATE_REPORT_ROOT/candidate_gate_summary.json"
      read -r APPROVED_XQ APPROVED_XP < <(
        python - "$GATE_REPORT_ROOT/candidate_gate_summary.json" <<'PY'
import json
import sys

payload = json.load(open(sys.argv[1], encoding="utf-8"))
if payload.get("recommendation_status") != "freezable":
    raise SystemExit("candidate-gate recommendation is not freezable")
print(
    payload["recommended_quantity_gate_fraction"],
    payload["recommended_limit_price_gate_ticks"],
)
PY
      )
      python scripts/calibrate_kernel_scales.py \
        --candidate-root "$ALGOBENCH_ROOT/derived_day_buckets/formal_derived_day_buckets_v1/$WINDOW_TOKEN" \
        --quantity-gate-fraction "$APPROVED_XQ" \
        --limit-price-gate-ticks "$APPROVED_XP" \
        --calibration-dates 2026-03-23,2026-03-24,2026-03-25,2026-03-26,2026-03-27 \
        --json-output "$GATE_REPORT_ROOT/kernel_scale_summary.json" \
        --report-output "$GATE_REPORT_ROOT/kernel_scale_report.md"
    else
      KERNEL_LOCAL_ROOT="$HOT_SCRATCH_ROOT/kernel-calibration"
      KERNEL_LOCAL_SPOOL_ROOT="$KERNEL_LOCAL_ROOT/spool"
      KERNEL_LOCAL_JSON="$KERNEL_LOCAL_ROOT/kernel_scales.json"
      KERNEL_LOCAL_REPORT="$KERNEL_LOCAL_ROOT/kernel_scales.md"
      KERNEL_LOCAL_HASHES="$KERNEL_LOCAL_ROOT/KERNEL_SCALE_SHA256SUMS"
      KERNEL_PERSISTENT_HASHES="$PERSISTENT_SCRATCH_ROOT/KERNEL_SCALE_SHA256SUMS"
      [[ "$KERNEL_LOCAL_ROOT" = /tmp/* ]] ||
        die "kernel calibration spool root must be run-scoped local /tmp"
      mkdir "$KERNEL_LOCAL_ROOT" "$KERNEL_LOCAL_SPOOL_ROOT"
      KERNEL_LOCAL_FS_TYPE="$(stat -f -c %T "$KERNEL_LOCAL_SPOOL_ROOT")"
      case "$KERNEL_LOCAL_FS_TYPE" in
        fuse*|s3fs)
          die "kernel calibration spool root must not use FUSE/object storage"
          ;;
      esac
      python scripts/calibrate_kernel_scales.py \
        --candidate-root "$ALGOBENCH_ROOT/derived_day_buckets/formal_derived_day_buckets_v1/$WINDOW_TOKEN" \
        --selection-dates 2026-03-23,2026-03-24,2026-03-25 \
        --stability-dates 2026-03-26,2026-03-27 \
        --scratch-root "$KERNEL_LOCAL_SPOOL_ROOT" \
        --json-output "$KERNEL_LOCAL_JSON" \
        --report-output "$KERNEL_LOCAL_REPORT"
      test -z "$(
        find "$KERNEL_LOCAL_SPOOL_ROOT" -mindepth 1 -print -quit
      )"
      (
        cd "$KERNEL_LOCAL_ROOT"
        sha256sum kernel_scales.json kernel_scales.md \
          > KERNEL_SCALE_SHA256SUMS
      )
      cp -- "$KERNEL_LOCAL_JSON" "$OUTPUT_ROOT/kernel_scales.json"
      cp -- "$KERNEL_LOCAL_REPORT" "$OUTPUT_ROOT/kernel_scales.md"
      cp -- "$KERNEL_LOCAL_HASHES" "$KERNEL_PERSISTENT_HASHES"
      (
        cd "$OUTPUT_ROOT"
        sha256sum -c "$KERNEL_PERSISTENT_HASHES"
      )
      rm -- "$KERNEL_LOCAL_JSON" "$KERNEL_LOCAL_REPORT" "$KERNEL_LOCAL_HASHES"
      rmdir "$KERNEL_LOCAL_SPOOL_ROOT" "$KERNEL_LOCAL_ROOT"
    fi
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
    prepare_frozen_runtime
    run_panel evaluation sufficient stream \
      --frozen-parameters-root "$ACTIVE_FROZEN_PARAMETERS_ROOT" \
      --capture-exactness-evidence \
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
    CANARY_CODES="$(python - \
      "$CANARY_MANIFEST" "$BUSINESS_REVISION" "$START_DATE" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1], encoding="utf-8"))
codes = payload.get("selected_codes")
if payload.get("status") != "complete":
    raise SystemExit("evaluation_smoke canary manifest is incomplete")
if (
    payload.get("business_revision") != sys.argv[2]
    or payload.get("date") != sys.argv[3]
):
    raise SystemExit("evaluation_smoke canary manifest identity mismatch")
if not isinstance(codes, list) or len(codes) != 3 or len(set(codes)) != 3:
    raise SystemExit("evaluation_smoke canary manifest must contain three distinct codes")
print(",".join(codes))
PY
)"
    prepare_frozen_runtime
    run_panel evaluation sufficient stream \
      --frozen-parameters-root "$ACTIVE_FROZEN_PARAMETERS_ROOT" \
      --codes "$CANARY_CODES"
    ;;
  evaluation_single_day_full)
    [[ "$MODE" = sufficient_stream ]] ||
      die "evaluation_single_day_full requires sufficient_stream"
    [[ -d "$FROZEN_PARAMETERS_ROOT" ]] ||
      die "evaluation_single_day_full requires a frozen parameters root"
    [[ "$START_DATE" = "$END_DATE" ]] ||
      die "evaluation_single_day_full requires exactly one day"
    [[ "$BUILD_LABELS" = true ]] ||
      die "evaluation_single_day_full requires --build-labels"
    prepare_frozen_runtime
    run_panel evaluation sufficient stream \
      --frozen-parameters-root "$ACTIVE_FROZEN_PARAMETERS_ROOT"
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
    prepare_frozen_runtime
    stage_begin panel_labels
    set +e
    run_panel evaluation sufficient stream \
      --frozen-parameters-root "$ACTIVE_FROZEN_PARAMETERS_ROOT"
    PANEL_EXIT_CODE="$?"
    set -e
    stage_end \
      panel_labels \
      "$PANEL_EXIT_CODE" \
      "$ALGOBENCH_ROOT" \
      "panel_${WINDOW_TOKEN/win_/win}/shards/date=*.telemetry.json" \
      "panel_${WINDOW_TOKEN/win_/win}/shards/date=*.parquet" \
      "intraday_labels/**/*"
    [[ "$PANEL_EXIT_CODE" -eq 0 ]]

    stage_begin factor_evaluation
    set +e
    python -u scripts/evaluate_formal_factors.py \
      --start 2026-04-01 \
      --end 2026-06-30 \
      --output-root "$ALGOBENCH_ROOT" \
      --evaluation-config "$EVALUATION_CONFIG" \
      --registry "$REGISTRY" \
      --revision "$BUSINESS_REVISION"
    EVALUATION_EXIT_CODE="$?"
    set -e
    stage_end \
      factor_evaluation \
      "$EVALUATION_EXIT_CODE" \
      "$ALGOBENCH_ROOT" \
      "evaluations/evaluation=$EVALUATION_ID/**/*"
    [[ "$EVALUATION_EXIT_CODE" -eq 0 ]]

    stage_begin output_validation
    set +e
    python -u scripts/validate_intraday_study_outputs.py \
      --output-root "$ALGOBENCH_ROOT" \
      --study-config "$STUDY_CONFIG" \
      --revision "$BUSINESS_REVISION" \
      --json-output "$OUTPUT_ROOT/INTRADAY_VALIDATION.json"
    VALIDATION_EXIT_CODE="$?"
    set -e
    stage_end \
      output_validation \
      "$VALIDATION_EXIT_CODE" \
      "$OUTPUT_ROOT" \
      "INTRADAY_VALIDATION.json"
    [[ "$VALIDATION_EXIT_CODE" -eq 0 ]]
    ;;
esac

printf '%s\n' \
  "{\"status\":\"complete\",\"task\":\"$TASK\",\"revision\":\"$BUSINESS_REVISION\"}" \
  > "$OUTPUT_ROOT/SERVER_TASK_RESULT.json"
