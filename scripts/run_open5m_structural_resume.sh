#!/usr/bin/env bash
set -euo pipefail
expected=${1:?expected revision is required}
source_root=${2:?immutable calibration source is required}
run_id=${3:?run identifier is required}
shift 3
[[ "$run_id" =~ ^[a-zA-Z0-9-]+$ ]]
cd /home/wangly/src/sirui-quant-research
test "$(id -un)" = wangly
test "$(git branch --show-current)" = main
test "$(git rev-parse HEAD)" = "$expected"
test -z "$(git status --porcelain=v1 --untracked-files=all)"
source scripts/server-env.sh
source_root=$(realpath -e "$source_root")
[[ "$source_root" = "$SIRUI_OUTPUT_ROOT"/published/structural-calibration-grouped-v1/*/calibration ]]
test -f "$source_root/daily_supports/manifest.json"
f40_args=()
for prior in "$@"; do
  prior=$(realpath -e "$prior")
  [[ "$prior" = "$SIRUI_OUTPUT_ROOT"/published/structural-calibration-grouped-v1/*/calibration ]]
  test -d "$prior/f40_stages"
  f40_args+=(--reuse-f40-root "$prior")
done
run="$SIRUI_OUTPUT_ROOT/published/structural-calibration-grouped-v1/$run_id"
hot="/tmp/wangly-structural-resume-$run_id"
test ! -e "$run"
test ! -e "$hot"
cache=${SIRUI_STRUCTURAL_DEP_CACHE:-/tmp/wangly-normal-60s-f010bbbc-20261010T1035Z/site-packages}
test -d "$cache"
kernel="$SIRUI_OUTPUT_ROOT/published/structural-calibration-grouped-v1/final-canary-01c81273-20261010T0920Z/kernel_table_reference.json"
r19="$SIRUI_OUTPUT_ROOT/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs/runtime_parameters.json"
test "$(sha256sum "$r19" | cut -d ' ' -f 1)" = d7d50a0d5535ba8ef4536720985e468b7f721bc439ba8b3a21f04e94580637cc
mkdir -p "$run" "$hot/tmp" "$hot/progress"
export TMPDIR="$hot/tmp"
export SIRUI_F40_TEMP_ROOT="$hot/tmp"
export SIRUI_PROGRESS_HOT_ROOT="$hot/progress"
export SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY=14
export SIRUI_STRUCTURAL_CPU_SLOT_ROOT="$hot/cpu-slots"
export PYTHONPYCACHEPREFIX=/tmp/wangly-structural-normal-3184ee9f-20261010/pycache
export PYTHONPATH="$PWD/因子/algobench/src:$PWD/lv2_snapshot_workspace/src:$PWD/因子/lowlat/src:$PWD/scripts:$cache"
/usr/bin/python3.14 - "$run" "$expected" "$source_root" "$run_id" "$$" "${f40_args[@]}" <<'PY'
import json,sys
from datetime import datetime,timezone
from pathlib import Path
root,revision,source,run_id,pid,*extra=sys.argv[1:]
roots=[extra[index+1] for index in range(0,len(extra),2)]+[source]
(Path(root)/'resume_identity.json').write_text(json.dumps({
    'run_id':run_id,'business_revision':revision,'immutable_source_root':source,
    'immutable_f40_reuse_roots':list(dict.fromkeys(roots)),
    'launcher_pid':int(pid),'started_at_utc':datetime.now(timezone.utc).isoformat(),
    'scope':'structural_parameters_only','readiness_trials_enabled':False},sort_keys=True)+'\n')
PY
phase=structural_calibration
finish() {
  code=$?
  printf '{"exit_code":%s,"phase":"%s","business_revision":"%s","scope":"structural_parameters_only"}\n' "$code" "$phase" "$expected" > "$run/launcher_exit.json"
}
trap finish EXIT
/usr/bin/python3.14 scripts/run_guarded.py \
  --name "structural-resume-$run_id" --memory-max 100G --cpu-quota 1600% \
  --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 \
  --watchdog-path "$hot" --watchdog-cpu-progress \
  --manifest-pointer --manifest-out "$run/guard_manifest.path" --log "$run/formal.log" -- \
  /usr/bin/python3.14 scripts/run_open5m_selected_date_calibration.py \
  --config 因子/algobench/configs/formal_real_data_calibration_open5m_grouped_601_elastic_v1.yaml \
  --kernel-bundle "$kernel" --r19-runtime "$r19" \
  --dates-file 因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt \
  --expected-dates-sha256 1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1 \
  --expected-date-count 601 --output-root "$run/calibration" \
  --scratch-root "$hot/collection-scratch" --reuse-completed-root "$source_root" \
  "${f40_args[@]}" \
  --expected-revision "$expected" --progress-path "$hot/progress/structural.json" \
  --max-day-attempts 1 --collection-day-concurrency 1 \
  --f40-workers 12 --f40-day-concurrency 2 --f40-component-workers 1 \
  --mode selected-date-calibration
cp "$(cat "$run/guard_manifest.path")" "$run/guard_manifest.json"
phase=publication_acceptance
/usr/bin/python3.14 scripts/build_open5m_selected_date_calibration_result.py \
  --output-root "$run/calibration" --guard-manifest "$run/guard_manifest.json" \
  --expected-revision "$expected"
/usr/bin/python3.14 - "$run/calibration" <<'PY'
import json,sys
from pathlib import Path
from algobench.formal_runtime_v2 import validate_runtime_document
root=Path(sys.argv[1])
assert json.loads((root/'result.json').read_text())['passed']
assert json.loads((root/'business_correctness.json').read_text())['passed']
assert json.loads((root/'run_summary.json').read_text())['completed_date_count']==601
validate_runtime_document(json.loads((root/'runtime_parameters_v2.json').read_text()))
PY
phase=parameters_published
