#!/usr/bin/env bash
set -euo pipefail

expected_revision=${1:?expected revision required}
run_id=${2:?run id required}
config=${3:?research config required}
runtime_config=${4:?runtime config required}
[[ "$expected_revision" =~ ^[0-9a-f]{40}$ ]]
[[ "$run_id" =~ ^c33-[a-zA-Z0-9_-]+$ ]]
cd /home/wangly/src/sirui-quant-research
test "$(git rev-parse HEAD)" = "$expected_revision"
test -z "$(git status --porcelain=v1)"
source scripts/server-env.sh
cpu_quota=$(python -c 'import sys; sys.path.insert(0,"因子/algobench/src"); from algobench.c33_contract import load_c33_config,load_c33_runtime_config; from algobench.runtime_resources import resource_snapshot; load_c33_config(sys.argv[1]); c=load_c33_runtime_config(sys.argv[2]); s=resource_snapshot(task_cpu_limit=c.cpu_limit); assert s["effective_cpu_cores"] >= c.cpu_limit; print(str(int(c.cpu_limit*100))+"%")' "$config" "$runtime_config")
test "$SIRUI_VENV" = "$(/usr/bin/python3.14 -I -S scripts/prepare_server_environment.py)"
test "$SIRUI_OUTPUT_ROOT" = /home/wangly/hdd-store/outputs/sirui
test "$SIRUI_SCRATCH_ROOT" = /home/wangly/hdd-store/scratch/sirui
root="$SIRUI_OUTPUT_ROOT/published/c33-cross-stock-prescreen/$run_id"
scratch="$SIRUI_SCRATCH_ROOT/c33-cross-stock-prescreen/$run_id"
test ! -e "$root"
test ! -e "$scratch"
mkdir -p "$root" "$scratch"
hot="$(mktemp -d /tmp/sirui-c33-XXXXXXXX)"
printf '%s\n' "$hot" > "$root/hot_root.txt"
cat > "$root/launcher.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMBA_NUM_THREADS=1
export SIRUI_GUARD_RUNTIME_ROOT="$hot/guard-runtime" TMPDIR="$hot/tmp"
mkdir -p "$hot/tmp"
test "\$(git rev-parse HEAD)" = "$expected_revision"
test -z "\$(git status --porcelain=v1)"
set +e
python scripts/run_guarded.py --name "$run_id" --memory-max 100G \\
  --cpu-quota "$cpu_quota" \\
  --manifest-pointer --manifest-out "$root/guard_manifest.json" --log "$hot/formal.log" \\
  --lock-name heavy_task --watchdog-timeout 300 --watchdog-check-interval 30 \\
  --watchdog-path "$hot/work/progress.json" --watchdog-cpu-progress \\
  -- python scripts/run_c33_prescreen.py --date 2026-04-01 \\
  --config "$config" --runtime-config "$runtime_config" \\
  --expected-revision "$expected_revision" --output-root "$root" \\
  --scratch-root "$scratch" --hot-root "$hot" --workers 16
guard_exit=\$?
reconcile_output=\$(python scripts/reconcile_c33_failure.py --run-root "$root" --hot-root "$hot" 2>&1)
reconcile_exit=\$?
if [ -n "\$reconcile_output" ]; then printf '%s\n' "\$reconcile_output" >> "$root/launcher.log"; fi
if [ "\$reconcile_exit" -ne 0 ]; then exit "\$reconcile_exit"; fi
exit \$guard_exit
EOF
nohup bash "$root/launcher.sh" > "$hot/launcher.log" 2>&1 < /dev/null &
pid=$!
printf '%s\n' "$pid" > "$root/launcher.pid"
printf 'PID=%s\nRUN_ROOT=%s\nSCRATCH=%s\nREVISION=%s\n' "$pid" "$root" "$scratch" "$expected_revision"
