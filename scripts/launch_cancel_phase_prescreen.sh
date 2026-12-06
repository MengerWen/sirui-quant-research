#!/usr/bin/env bash
set -euo pipefail
revision=${1:?exact revision required}
run_id=${2:?run id required}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
[[ "$run_id" =~ ^day-20260630-[a-zA-Z0-9_-]+$ ]]
cd /home/wangly/src/sirui-quant-research
test "$(git rev-parse HEAD)" = "$revision"
test -z "$(git status --porcelain=v1)"
source scripts/server-env.sh
test "$SIRUI_VENV" = "$(/usr/bin/python3.14 -I -S scripts/prepare_server_environment.py)"
test "$SIRUI_OUTPUT_ROOT" = /home/wangly/hdd-store/outputs/sirui
test "$SIRUI_SCRATCH_ROOT" = /home/wangly/hdd-store/scratch/sirui
test "$(python -c 'import platform; print(platform.python_version())')" = 3.14.4
test "$(cat /sys/fs/cgroup/user.slice/user-$(id -u).slice/memory.high)" = 128849018880
timeout 15s mysql --login-path="$SIRUI_DB_LOGIN_PATH" --batch --skip-column-names -e 'SELECT 1'
root="$SIRUI_OUTPUT_ROOT/published/mechanical-cancel-prescreen/$run_id"
scratch="$SIRUI_SCRATCH_ROOT/mechanical-cancel-prescreen/$run_id"
test ! -e "$root"
test ! -e "$scratch"
mkdir -p "$root" "$scratch"
hot=$(mktemp -d "/tmp/sirui-mechanical-cancel-$run_id-XXXXXXXX")
numba_cache="/tmp/sirui-mechanical-cancel-numba-py314"
mkdir -p "$numba_cache"
test "$(stat -c %u "$numba_cache")" = "$(id -u)"
chmod 700 "$numba_cache"
python_cache="/tmp/sirui-mechanical-pycache-py314"
mkdir -p "$python_cache"
test "$(stat -c %u "$python_cache")" = "$(id -u)"
chmod 700 "$python_cache"
printf '{"path":"%s","files_before":%s,"validation":"CPython source timestamp, size, interpreter magic and full source path","business_results_reused":false}\n' "$python_cache" "$(find "$python_cache" -type f | wc -l)" > "$root/python_bytecode_cache_identity.json"
printf '{"path":"%s","revision":"%s","files_before":%s,"file_count_scope":"recursive","business_results_reused":false,"validation":"Numba source identity, compiler and Python version"}\n' "$numba_cache" "$revision" "$(find "$numba_cache" -type f | wc -l)" > "$root/numba_cache_identity.json"
findmnt -T "$hot" > "$root/hot_filesystem.txt"
findmnt -T "$root" > "$root/output_filesystem.txt"
df -h "$hot" "$root" > "$root/free_space.txt"
test "$(findmnt -n -o FSTYPE -T "$hot")" != fuse.s3fs
test -w "$hot"
printf '%s\n' "$hot" > "$root/hot_root.txt"
printf 'RUNNING\n' > "$root/STATUS"
audit_start=$(date +%s%N)
python scripts/run_cancel_phase_prescreen.py --audit-only --expected-revision "$revision" \
  --output "$root/output" --scratch "$scratch" --progress-hot-path "$hot/progress.json" --input-audit "$root/input_identities.json"
audit_end=$(date +%s%N)
printf '{"input_audit_wall_seconds":%s}\n' "$(python -c 'import sys; print((int(sys.argv[2])-int(sys.argv[1]))/1e9)' "$audit_start" "$audit_end")" > "$root/input_audit_timing.json"
cat > "$root/launcher.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMBA_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export JE_ARROW_MALLOC_CONF=background_thread:false
export PYTHONPYCACHEPREFIX="$python_cache"
export SIRUI_GUARD_RUNTIME_ROOT="$hot/guard-runtime" NUMBA_CACHE_DIR="$numba_cache" TMPDIR="$hot/tmp"
mkdir -p "$hot/tmp"
test "\$(git rev-parse HEAD)" = "$revision"
test -z "\$(git status --porcelain=v1)"
launcher_start=\$(date +%s%N)
set +e
python scripts/run_guarded.py --name "$run_id" --memory-max 100G \\
  --manifest-pointer --manifest-out "$root/guard_manifest.path" --log "$root/formal.log" --lock-name heavy_task \\
  --watchdog-timeout 900 --watchdog-check-interval 30 --watchdog-path "$hot/progress.json" --watchdog-cpu-progress \\
  -- python scripts/run_cancel_phase_prescreen.py --mode day --date 2026-06-30 \\
  --expected-revision "$revision" --output "$root/output" --scratch "$scratch" \\
  --progress-hot-path "$hot/progress.json" --input-audit "$root/input_identities.json"
guard_exit=\$?
set -e
if test -f "$root/guard_manifest.path"; then cp -- "\$(cat "$root/guard_manifest.path")" "$root/guard_manifest.json"; fi
if test -f "$hot/progress.json"; then cp -- "$hot/progress.json" "$root/progress.json"; fi
launcher_end=\$(date +%s%N)
python -c 'import json,sys; json.dump(dict(launcher_wall_seconds=(int(sys.argv[3])-int(sys.argv[2]))/1e9,guard_exit_code=int(sys.argv[4])),open(sys.argv[1],"w"))' "$root/launcher_timing.json" "\$launcher_start" "\$launcher_end" "\$guard_exit"
if (( guard_exit == 0 )); then printf 'BUSINESS_EXITED_PENDING_VERIFICATION\\n' > "$root/STATUS"; else printf 'FAILED\\n' > "$root/STATUS"; fi
exit \$guard_exit
EOF
nohup bash "$root/launcher.sh" > "$root/launcher.log" 2>&1 < /dev/null &
pid=$!
printf '%s\n' "$pid" > "$root/launcher.pid"
printf 'PID=%s\nRUN_ROOT=%s\nSCRATCH=%s\nHOT=%s\nREVISION=%s\n' "$pid" "$root" "$scratch" "$hot" "$revision"
