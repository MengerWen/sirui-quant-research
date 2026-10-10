#!/usr/bin/env bash
set -uo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
expected=01c81273934751781a5a8c8ec993b9bdbd0fd67f
base=/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1
run="$base/final-canary-01c81273-20261010T0920Z"
reference_before="$base/final-canary-0135b034-20261010T0910Z/before/collection"
hot=/tmp/wangly-final-canary-01c81273-20261010T0920Z
scratch=/home/wangly/hdd-store/scratch/sirui/structural-calibration-grouped-v1/final-canary-01c81273-20261010T0920Z
r19=/home/wangly/hdd-store/outputs/sirui/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs/runtime_parameters.json
test "$(git rev-parse HEAD)" = "$expected" && test -z "$(git status --porcelain=v1)" || exit 2
export TMPDIR="$hot/tmp"
export SIRUI_F40_TEMP_ROOT="$hot/tmp"
export SIRUI_F40_TELEMETRY_DIR="$hot/telemetry"
export SIRUI_STRUCTURAL_CPU_SLOT_ROOT="$hot/cpu-slots"
export PYTHONPYCACHEPREFIX=/tmp/wangly-structural-normal-3184ee9f-20261010/pycache
export PYTHONPATH="$PWD/因子/algobench/src:$PWD/lv2_snapshot_workspace/src:$PWD/scripts:${PYTHONPATH:-}"
run_case() {
  name="$1"; shift
  mkdir -p "$run/$name/evidence" "$hot/$name"
  printf '%s\n' "$name" > "$run/current-case.txt"
  python scripts/run_guarded.py --name "$name-01c81273" --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot/$name" --watchdog-cpu-progress --manifest-out "$run/$name/guard_manifest.path" --log "$run/$name/formal.log" -- "$@"
  status=$?
  printf '{"guard_exit_code":%s}\n' "$status" > "$run/$name/launcher_exit.json"
  if test -f "$run/$name/guard_manifest.path";then cp "$(cat "$run/$name/guard_manifest.path")" "$run/$name/evidence/guard_manifest.actual.json";fi
  if test -f "$hot/$name/progress.json";then cp "$hot/$name/progress.json" "$run/$name/progress.json";fi
  if test "$status" -ne 0;then printf '{"failed_case":"%s","exit_code":%s}\n' "$name" "$status" > "$run/launcher_exit.json";exit "$status";fi
}
run_case linux-test python -m pytest '因子/algobench/tests/test_formal_engine.py::test_direct_pair_preparation_preserves_structural_supports' 因子/algobench/tests/test_parallel_structural_pairs.py 因子/algobench/tests/test_open5m_f40_resource_pipeline.py 因子/algobench/tests/test_run_open5m_real_data_calibration.py 因子/algobench/tests/test_open5m_selected_date_calibration.py -v --tb=short --basetemp "$hot/pytest"
collect() {
 name="$1"; config="$2"
 run_case "$name" python scripts/run_open5m_selected_date_calibration.py --config "$config" --kernel-bundle "$run/kernel_table_reference.json" --dates-file 因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt --expected-dates-sha256 1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1 --expected-date-count 601 --output-root "$run/$name/collection" --scratch-root "$scratch/$name" --expected-revision "$expected" --progress-path "$hot/$name/progress.json" --max-day-attempts 1 --collection-day-concurrency 2 --collection-only-dates 2024-12-30 2025-04-02 --mode selected-date-calibration
}
for day in 2024-12-30 2025-04-02;do
 if test "$day" = 2024-12-30;then kind=extreme;compact=20241230;else kind=normal;compact=20250402;fi
 run_case "compare-before-$day" python scripts/compare_open5m_structural_observations.py --reference "$base/collect-$kind-$compact-c3b70dc9-20261010T0440Z/collection/daily_supports/date=$day" --actual "$reference_before/daily_supports/date=$day" --output "$run/before/observation_comparison-$day.json"
done
collect after 因子/algobench/configs/formal_real_data_calibration_open5m_grouped_601_accelerated_v1.yaml
for day in 2024-12-30 2025-04-02;do
 run_case "compare-after-$day" python scripts/compare_open5m_structural_observations.py --reference "$reference_before/daily_supports/date=$day" --actual "$run/after/collection/daily_supports/date=$day" --r19-only-supports-disabled --compare-lambda42-positive-counts --output "$run/after/observation_comparison-$day.json"
done
run_case f40 python scripts/benchmark_open5m_f40_resource_pipeline.py --collection-root "$run/after/collection" --collection-root "$run/after/collection" --r19-runtime "$r19" --source-revision "$expected" --expected-revision "$expected" --output-root "$run/f40/benchmark" --progress-path "$hot/f40/progress.json" --hybrid-resources --reference-root "$base/f40-pipeline-bd174420-20261010T0500Z/benchmark/workers12-components1-days2"
run_case f40-reduction python scripts/benchmark_open5m_f40_stage_reduction.py --pipeline-root "$run/f40/benchmark" --source-configuration workers12-components1-hybrid-cache --source-revision "$expected" --expected-revision "$expected" --output-root "$run/f40-reduction/benchmark" --progress-path "$hot/f40-reduction/progress.json"
run_case global-merge python scripts/benchmark_open5m_structural_global_merge.py --collection-root "$run/after/collection" --collection-root "$run/after/collection" --r19-runtime "$r19" --source-revision "$expected" --expected-revision "$expected" --output-root "$run/global-merge/benchmark" --progress-path "$hot/global-merge/progress.json"
run_case f85 python scripts/benchmark_open5m_f85_cross_date.py --collection-root "$run/after/collection" --collection-root "$run/after/collection" --r19-runtime "$r19" --source-revision "$expected" --expected-revision "$expected" --output "$run/f85/result.json"
python - "$base" "$run" <<'PY'
import json, pathlib,sys
base,root=map(pathlib.Path,sys.argv[1:])
a=json.loads((base/'f40-reduction-12b3ef2b-20261010T0535Z/benchmark/result.json').read_text())
b=json.loads((root/'f40-reduction/benchmark/result.json').read_text())
for stage in a['stages']:
 if a['stages'][stage]['supports'] != b['stages'][stage]['supports']:
  raise ValueError('complete F40 cross-date support arrays, counts or quantiles differ')
(root/'f40-reduction/comparison.json').write_text(json.dumps({'passed':True,'support_hashes_counts_quantiles_equal':True}))
PY
status=$?
if test "$status" -ne 0;then printf '{"failed_case":"f40-reduction-comparison","exit_code":%s}\n' "$status" > "$run/launcher_exit.json";exit "$status";fi
cp -a "$hot/telemetry" "$run/f40/evidence/telemetry"
printf '{"guard_exit_code":0,"all_cases_passed":true}\n' > "$run/launcher_exit.json"
