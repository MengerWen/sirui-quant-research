#!/usr/bin/env bash
set -euo pipefail
cd /home/wangly/src/calibration-pressure-702325e9-20261010T1245Z
export SIRUI_REPO_ROOT="/home/wangly/src/calibration-pressure-702325e9-20261010T1245Z"
source scripts/server-env.sh
expected=702325e9a8fae6a8762ddc8ac31149324d68742f
run=/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/best-pressure-702325e9-20261010T1245Z
hot=/tmp/wangly-best-pressure-702325e9-20261010T1245Z
cache=/tmp/wangly-normal-60s-f010bbbc-20261010T1035Z/site-packages
test "$(git rev-parse HEAD)" = "$expected"
test -z "$(git status --porcelain=v1)"
export TMPDIR="$hot/tmp"
export SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY=14
export SIRUI_STRUCTURAL_CPU_SLOT_ROOT="$hot/cpu-slots"
export PYTHONPYCACHEPREFIX=/tmp/wangly-structural-normal-3184ee9f-20261010/pycache
export PYTHONPATH="$PWD/因子/algobench/src:$PWD/lv2_snapshot_workspace/src:$PWD/因子/lowlat/src:$PWD/scripts:$cache"
run_case() {
 name="$1"; shift
 mkdir -p "$run/$name" "$hot/$name"
 /usr/bin/python3.14 scripts/run_guarded.py --name "best-pressure-$name" --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot/$name" --watchdog-cpu-progress --manifest-out "$run/$name/guard_manifest.path" --log "$run/$name/formal.log" -- "$@"
 cp "$(cat "$run/$name/guard_manifest.path")" "$run/$name/guard_manifest.json"
}
run_case linux-tests /usr/bin/python3.14 -m pytest 因子/algobench/tests/test_kernel_table_runtime_imports.py 因子/algobench/tests/test_structural_calibration_worker.py 因子/algobench/tests/test_structural_collection_slots.py 因子/algobench/tests/test_parallel_structural_pairs.py 因子/algobench/tests/test_run_open5m_real_data_calibration.py 因子/algobench/tests/test_formal_recovery.py '因子/algobench/tests/test_formal_engine.py::test_direct_pair_preparation_preserves_structural_supports' -q --tb=short --basetemp "$hot/pytest"
for name in pressure; do
 run_case "$name" /usr/bin/python3.14 scripts/run_open5m_selected_date_calibration.py --config 因子/algobench/configs/formal_real_data_calibration_open5m_grouped_601_elastic_v1.yaml --kernel-bundle /home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/final-canary-01c81273-20261010T0920Z/kernel_table_reference.json --dates-file 因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt --expected-dates-sha256 1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1 --expected-date-count 601 --output-root "$run/$name/collection" --scratch-root "$hot/$name/scratch" --expected-revision "$expected" --progress-path "$hot/$name/progress.json" --max-day-attempts 1 --collection-day-concurrency 1 --collection-only-dates 2024-12-30 --mode selected-date-calibration
 run_case "compare-$name" /usr/bin/python3.14 scripts/compare_open5m_structural_observations.py --reference /home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/final-canary-01c81273-20261010T0920Z/after/collection/daily_supports/date=2024-12-30 --actual "$run/$name/collection/daily_supports/date=2024-12-30" --compare-lambda42-positive-counts --output "$run/$name/comparison.json"
done
printf '{"exit_code":0}\n' > "$run/launcher_exit.json"
