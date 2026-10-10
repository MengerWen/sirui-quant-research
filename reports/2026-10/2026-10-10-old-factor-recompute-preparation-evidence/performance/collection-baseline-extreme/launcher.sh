#!/usr/bin/env bash
set -uo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
expected=3184ee9f8a5e115dfa600224883d00710bda7208
test "$(git rev-parse HEAD)" = "$expected" || exit 2
test -z "$(git status --porcelain=v1)" || exit 2
run=/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1/collect-extreme-20241230-3184ee9f-20261010T0250Z
scratch=/home/wangly/hdd-store/scratch/sirui/structural-calibration-grouped-v1/collect-extreme-20241230-3184ee9f-20261010T0250Z
hot=/tmp/wangly-structural-extreme-3184ee9f-20261010
export TMPDIR="$hot/tmp"
export PYTHONPYCACHEPREFIX=/tmp/wangly-structural-normal-3184ee9f-20261010/pycache
python scripts/run_guarded.py --name structural-collect-extreme-3184ee9f --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot" --watchdog-cpu-progress --manifest-out "$run/guard_manifest.path" --log "$run/formal.log" -- python scripts/run_open5m_selected_date_calibration.py --config 因子/algobench/configs/formal_real_data_calibration_open5m_grouped_601_v1.yaml --kernel-bundle "$run/kernel_table_reference.json" --dates-file 因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt --expected-dates-sha256 1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1 --expected-date-count 601 --output-root "$run/collection" --scratch-root "$scratch" --expected-revision "$expected" --progress-path "$hot/progress.json" --max-day-attempts 1 --f40-workers 12 --f40-day-concurrency 1 --collection-only-date 2024-12-30 --mode selected-date-calibration
status=$?
printf '{"guard_exit_code":%s}\n' "$status" > "$run/launcher_exit.json"
if test -f "$run/guard_manifest.path"; then cp "$(cat "$run/guard_manifest.path")" "$run/evidence/guard_manifest.actual.json"; fi
if test -f "$hot/progress.json"; then cp "$hot/progress.json" "$run/progress.json"; fi
exit "$status"
