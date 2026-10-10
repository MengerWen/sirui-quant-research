#!/usr/bin/env bash
set -uo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
expected=12b3ef2bde3ba328f8d5e7ab6a742f826feceb24
base=/home/wangly/hdd-store/outputs/sirui/published/structural-calibration-grouped-v1
suite="$base/global-estimate-12b3ef2b-20261010T0535Z"
test "$(git rev-parse HEAD)" = "$expected" && test -z "$(git status --porcelain=v1)" || exit 2
export PYTHONPYCACHEPREFIX=/tmp/wangly-structural-normal-3184ee9f-20261010/pycache
run="$base/global-merge-12b3ef2b-20261010T0535Z"
hot=/tmp/wangly-global-merge-12b3ef2b-20261010
test ! -e "$run" && test ! -e "$hot" || exit 2
mkdir -p "$run/evidence" "$hot/tmp"
cp "$suite/launcher.sh" "$run/launcher.sh"
export TMPDIR="$hot/tmp"
python scripts/run_guarded.py --name structural-global-merge-12b3ef2b --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot" --watchdog-cpu-progress --manifest-out "$run/guard_manifest.path" --log "$run/formal.log" -- python scripts/benchmark_open5m_structural_global_merge.py --collection-root "$base/collect-normal-20250402-c3b70dc9-20261010T0440Z/collection" --collection-root "$base/collect-extreme-20241230-c3b70dc9-20261010T0440Z/collection" --r19-runtime /home/wangly/hdd-store/outputs/sirui/published/old-factor-binding-regression/regression-20260422-v2-20261010T0213Z/inputs/runtime_parameters.json --source-revision c3b70dc926fa218dd305d5a158cfd7f4f1e6d0ae --expected-revision "$expected" --output-root "$run/benchmark" --progress-path "$hot/progress.json"
status=$?
printf '{"guard_exit_code":%s}\n' "$status" > "$run/launcher_exit.json"
if test -f "$run/guard_manifest.path"; then cp "$(cat "$run/guard_manifest.path")" "$run/evidence/guard_manifest.actual.json"; fi
if test -f "$hot/progress.json"; then cp "$hot/progress.json" "$run/progress.json"; fi
if test "$status" != 0; then printf '{"exit_code":%s,"phase":"global_merge"}\n' "$status" > "$suite/launcher_exit.json"; exit "$status"; fi
run="$base/f40-reduction-12b3ef2b-20261010T0535Z"
hot=/tmp/wangly-f40-reduction-12b3ef2b-20261010
test ! -e "$run" && test ! -e "$hot" || exit 2
mkdir -p "$run/evidence" "$hot/tmp"
cp "$suite/launcher.sh" "$run/launcher.sh"
export TMPDIR="$hot/tmp"
python scripts/run_guarded.py --name f40-reduction-12b3ef2b --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot" --watchdog-cpu-progress --manifest-out "$run/guard_manifest.path" --log "$run/formal.log" -- python scripts/benchmark_open5m_f40_stage_reduction.py --pipeline-root "$base/f40-pipeline-bd174420-20261010T0500Z/benchmark" --source-revision bd17442012de096c5220487a0cce7d4a1837812d --expected-revision "$expected" --output-root "$run/benchmark" --progress-path "$hot/progress.json"
status=$?
printf '{"guard_exit_code":%s}\n' "$status" > "$run/launcher_exit.json"
if test -f "$run/guard_manifest.path"; then cp "$(cat "$run/guard_manifest.path")" "$run/evidence/guard_manifest.actual.json"; fi
if test -f "$hot/progress.json"; then cp "$hot/progress.json" "$run/progress.json"; fi
printf '{"exit_code":%s,"phase":"f40_reduction"}\n' "$status" > "$suite/launcher_exit.json"
exit "$status"
