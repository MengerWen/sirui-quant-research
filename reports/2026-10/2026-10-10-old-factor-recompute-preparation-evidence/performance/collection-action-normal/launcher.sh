#!/usr/bin/env bash
set -uo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
expected=c3b70dc926fa218dd305d5a158cfd7f4f1e6d0ae
base=/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1
suite="$base/action-projection-c3b70dc9-20261010T0440Z"
test "$(git rev-parse HEAD)" = "$expected" || exit 2
test -z "$(git status --porcelain=v1)" || exit 2
for kind in normal extreme; do
 if test "$kind" = normal; then day=2025-04-02; compact=20250402; oldstamp=0246; else day=2024-12-30; compact=20241230; oldstamp=0250; fi
 run="$base/collect-$kind-$compact-c3b70dc9-20261010T0440Z"
 scratch="/home/wangly/hdd-store/scratch/sirui/structural-calibration-grouped-v1/collect-$kind-$compact-c3b70dc9-20261010T0440Z"
 hot="/tmp/wangly-structural-$kind-c3b70dc9-20261010"
 test ! -e "$run" && test ! -e "$scratch" && test ! -e "$hot" || exit 2
 mkdir -p "$run/evidence" "$scratch" "$hot/tmp"
 prior="$base/collect-$kind-$compact-3184ee9f-20261010T${oldstamp}Z"
 cp "$prior/kernel_table_reference.json" "$run/kernel_table_reference.json"
 cp "$suite/launcher.sh" "$run/launcher.sh"
 export TMPDIR="$hot/tmp"
 export PYTHONPYCACHEPREFIX=/tmp/wangly-structural-normal-3184ee9f-20261010/pycache
 python scripts/run_guarded.py --name "structural-collect-$kind-c3b70dc9" --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot" --watchdog-cpu-progress --manifest-out "$run/guard_manifest.path" --log "$run/formal.log" -- python scripts/run_open5m_selected_date_calibration.py --config 因子/algobench/configs/formal_real_data_calibration_open5m_grouped_601_v1.yaml --kernel-bundle "$run/kernel_table_reference.json" --dates-file 因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt --expected-dates-sha256 1f270570e942e41441d6182a68bb0122703fbffcf6052255e440f90c8c1a68b1 --expected-date-count 601 --output-root "$run/collection" --scratch-root "$scratch" --expected-revision "$expected" --progress-path "$hot/progress.json" --max-day-attempts 1 --f40-workers 4 --f40-component-workers 3 --f40-day-concurrency 1 --collection-only-date "$day" --mode selected-date-calibration
 status=$?
 printf '{"guard_exit_code":%s}\n' "$status" > "$run/launcher_exit.json"
 if test -f "$run/guard_manifest.path"; then cp "$(cat "$run/guard_manifest.path")" "$run/evidence/guard_manifest.actual.json"; fi
 if test -f "$hot/progress.json"; then cp "$hot/progress.json" "$run/progress.json"; fi
 test "$status" = 0 || exit "$status"
 python scripts/compare_open5m_structural_observations.py --reference "$prior/collection/daily_supports/date=$day" --actual "$run/collection/daily_supports/date=$day" --output "$run/observation_comparison.json" || exit $?
done
printf '{"exit_code":0}\n' > "$suite/launcher_exit.json"
