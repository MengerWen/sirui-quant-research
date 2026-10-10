#!/usr/bin/env bash
set -euo pipefail
expected=${1:?expected revision is required}
run_id=${2:?run identifier is required}
[[ "$run_id" =~ ^[a-zA-Z0-9-]+$ ]]
cd /home/wangly/src/sirui-quant-research
test "$(git branch --show-current)" = main
test "$(git rev-parse HEAD)" = "$expected"
test -z "$(git status --porcelain=v1 --untracked-files=all)"
source scripts/server-env.sh
run="$SIRUI_OUTPUT_ROOT/published/structural-calibration-grouped-v1/$run_id"
ready="$SIRUI_OUTPUT_ROOT/published/old-factor-readiness-grouped-v1/$run_id"
hot="/tmp/wangly-grouped-formal-$run_id"
cache=/tmp/wangly-normal-60s-f010bbbc-20261010T1035Z/site-packages
quote="$SIRUI_OUTPUT_ROOT/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs/quote-cache"
kernel="$SIRUI_OUTPUT_ROOT/published/structural-calibration-grouped-v1/final-canary-01c81273-20261010T0920Z/kernel_table_reference.json"
r19="$SIRUI_OUTPUT_ROOT/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs/runtime_parameters.json"
test -d "$cache"
test -d "$quote"
test -f "$r19"
test "$(sha256sum "$r19" | cut -d ' ' -f 1)" = d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc
mkdir -p "$hot/tmp" "$hot/locks" "$hot/bulk" "$hot/progress" "$ready"
export TMPDIR="$hot/tmp"
export SIRUI_F40_TEMP_ROOT="$hot/tmp"
export SIRUI_PROGRESS_HOT_ROOT="$hot/progress"
export SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY=14
export SIRUI_STRUCTURAL_CPU_SLOT_ROOT="$hot/cpu-slots"
export PYTHONPYCACHEPREFIX=/tmp/wangly-structural-normal-3184ee9f-20261010/pycache
export PYTHONPATH="$PWD/因子/algobench/src:$PWD/lv2_snapshot_workspace/src:$PWD/因子/lowlat/src:$PWD/scripts:$cache"
phase=structural_calibration
finish() {
  code=$?
  printf '{"exit_code":%s,"phase":"%s","business_revision":"%s"}\n' "$code" "$phase" "$expected" > "$run/launcher_exit.json"
}
trap finish EXIT
run_case() {
  name="$1"; target="$2"; shift 2
  mkdir -p "$target"
  /usr/bin/python3.14 scripts/run_guarded.py --name "grouped-formal-$name-$run_id" --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot" --watchdog-cpu-progress --manifest-out "$target/guard_manifest.path" --log "$target/formal.log" -- "$@"
  cp "$(cat "$target/guard_manifest.path")" "$target/guard_manifest.json"
}
run_case structural "$run" /usr/bin/python3.14 scripts/run_open5m_selected_date_calibration.py --config 因子/algobench/configs/formal_real_data_calibration_open5m_grouped_601_elastic_v1.yaml --kernel-bundle "$kernel" --r19-runtime "$r19" --dates-file 因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt --expected-dates-sha256 1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1 --expected-date-count 601 --output-root "$run/calibration" --scratch-root "$hot/collection-scratch" --expected-revision "$expected" --progress-path "$hot/progress/structural.json" --max-day-attempts 1 --collection-day-concurrency 1 --f40-workers 12 --f40-day-concurrency 2 --f40-component-workers 1 --mode selected-date-calibration
/usr/bin/python3.14 - "$run/calibration" <<'PY'
import json,sys
from pathlib import Path
from algobench.formal_runtime_v2 import validate_runtime_document
p=Path(sys.argv[1])
assert json.loads((p/'result.json').read_text())['passed']
assert json.loads((p/'business_correctness.json').read_text())['passed']
assert json.loads((p/'run_summary.json').read_text())['completed_date_count']==601
validate_runtime_document(json.loads((p/'runtime_parameters_v2.json').read_text()))
PY
for day in 2026-04-22 2026-01-13; do
  phase="readiness_$day"
  run_case "readiness-$day" "$ready/date=$day" /usr/bin/python3.14 scripts/run_open5m_raw_bank.py --config 因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml --runtime-parameters "$run/calibration/runtime_parameters_v2.json" --output-root "$ready/date=$day" --scratch-root "$SIRUI_SCRATCH_ROOT/old-factor-readiness-grouped-v1/$run_id/date=$day" --expected-revision "$expected" --date "$day" --quote-tick-validation-root "$quote" --extract-workers 1 --compute-workers 12 --compute-queue-depth 24 --parser-threads 4 --materialized-day-limit 1 --publication-workers 4 --compute-memory-budget-gib 80 --compute-memory-bytes-per-input-row 20000 --local-temp-root "$hot/locks" --local-spool-root "$hot/bulk" --local-derived-scratch --f40-candidate-spool --compress-day-manifests
  /usr/bin/python3.14 - "$ready/date=$day/result.json" <<'PY'
import json,sys
assert json.load(open(sys.argv[1]))['passed']
PY
done
phase=calculations_complete
