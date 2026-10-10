#!/usr/bin/env bash
set -uo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
expected=bd17442012de096c5220487a0cce7d4a1837812d
base=/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1
suite="$base/throughput-bd174420-20261010T0500Z"
test "$(git rev-parse HEAD)" = "$expected" && test -z "$(git status --porcelain=v1)" || exit 2
run="$base/f40-pipeline-bd174420-20261010T0500Z"
hot=/tmp/wangly-f40-pipeline-bd174420-20261010
test ! -e "$run" && test ! -e "$hot" || exit 2
mkdir -p "$run/evidence" "$hot/tmp" "$hot/telemetry"
cp "$suite/launcher.sh" "$run/launcher.sh"
export TMPDIR="$hot/tmp" SIRUI_F40_TEMP_ROOT="$hot/tmp" SIRUI_F40_TELEMETRY_DIR="$hot/telemetry"
export PYTHONPYCACHEPREFIX=/tmp/wangly-structural-normal-3184ee9f-20261010/pycache
python scripts/run_guarded.py --name f40-pipeline-bd174420 --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot" --watchdog-cpu-progress --manifest-out "$run/guard_manifest.path" --log "$run/formal.log" -- python scripts/benchmark_open5m_f40_resource_pipeline.py --collection-root "$base/collect-normal-20250402-c3b70dc9-20261010T0440Z/collection" --collection-root "$base/collect-extreme-20241230-c3b70dc9-20261010T0440Z/collection" --r19-runtime /home/wangly/hdd-store/outputs/sirui/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs/runtime_parameters.json --source-revision c3b70dc926fa218dd305d5a158cfd7f4f1e6d0ae --expected-revision "$expected" --output-root "$run/benchmark" --progress-path "$hot/progress.json"
status=$?
printf '{"guard_exit_code":%s}\n' "$status" > "$run/launcher_exit.json"
if test -f "$run/guard_manifest.path"; then cp "$(cat "$run/guard_manifest.path")" "$run/evidence/guard_manifest.actual.json"; fi
if test -f "$hot/progress.json"; then cp "$hot/progress.json" "$run/progress.json"; fi
if test "$status" != 0; then printf '{"exit_code":%s,"phase":"f40"}\n' "$status" > "$suite/launcher_exit.json"; exit "$status"; fi
run="$base/collect-overlap-bd174420-20261010T0500Z"
scratch=/home/wangly/hdd-store/scratch/sirui/structural-calibration-grouped-v1/collect-overlap-bd174420-20261010T0500Z
hot=/tmp/wangly-structural-overlap-bd174420-20261010
test ! -e "$run" && test ! -e "$scratch" && test ! -e "$hot" || exit 2
mkdir -p "$run/evidence" "$scratch" "$hot/tmp"
cp "$base/collect-normal-20250402-c3b70dc9-20261010T0440Z/kernel_table_reference.json" "$run/kernel_table_reference.json"
cp "$suite/launcher.sh" "$run/launcher.sh"
export TMPDIR="$hot/tmp"
unset SIRUI_F40_TEMP_ROOT SIRUI_F40_TELEMETRY_DIR
python scripts/run_guarded.py --name structural-overlap-bd174420 --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot" --watchdog-cpu-progress --manifest-out "$run/guard_manifest.path" --log "$run/formal.log" -- python scripts/run_open5m_selected_date_calibration.py --config 因子/algobench/configs/formal_real_data_calibration_open5m_grouped_601_overlap_v1.yaml --kernel-bundle "$run/kernel_table_reference.json" --dates-file 因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt --expected-dates-sha256 1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1 --expected-date-count 601 --output-root "$run/collection" --scratch-root "$scratch" --expected-revision "$expected" --progress-path "$hot/progress.json" --max-day-attempts 1 --collection-day-concurrency 2 --collection-only-dates 2024-12-30 2025-04-02 --mode selected-date-calibration
status=$?
printf '{"guard_exit_code":%s}\n' "$status" > "$run/launcher_exit.json"
if test -f "$run/guard_manifest.path"; then cp "$(cat "$run/guard_manifest.path")" "$run/evidence/guard_manifest.actual.json"; fi
if test -f "$hot/progress.json"; then cp "$hot/progress.json" "$run/progress.json"; fi
if test "$status" != 0; then printf '{"exit_code":%s,"phase":"collection"}\n' "$status" > "$suite/launcher_exit.json"; exit "$status"; fi
for day in 2024-12-30 2025-04-02; do
if test "$day" = 2024-12-30; then kind=extreme; compact=20241230; else kind=normal; compact=20250402; fi
python scripts/compare_open5m_structural_observations.py --reference "$base/collect-$kind-$compact-c3b70dc9-20261010T0440Z/collection/daily_supports/date=$day" --actual "$run/collection/daily_supports/date=$day" --output "$run/observation_comparison-$day.json" || exit $?
done
printf '{"exit_code":0}\n' > "$suite/launcher_exit.json"
