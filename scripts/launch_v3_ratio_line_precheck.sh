#!/usr/bin/env bash
# Launch one guarded single-day V3 ratio-line precheck from the account's runtime checkout.
set -euo pipefail
revision=${1:?exact revision required}
day=${2:?precheck date required}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
[[ "$day" == 2026-04-01 || "$day" == 2025-04-01 ]]
repo="$HOME/src/sirui-quant-research"
cd "$repo"
test "$(git rev-parse HEAD)" = "$revision"
test -z "$(git status --porcelain=v1)"
source scripts/server-env.sh
test "$SIRUI_VENV" = "$HOME/hdd-store/.venvs/sirui"
test "$SIRUI_OUTPUT_ROOT" = "$HOME/hdd-store/outputs/sirui"
test "$(python -c 'import platform; print(platform.python_version())')" = 3.14.4
timeout 15s mysql --login-path="$SIRUI_DB_LOGIN_PATH" --batch --skip-column-names -e 'SELECT 1' > /dev/null
account=$(id -un)
run_id="v3-ratio-${day//-/}-${revision:0:8}-$(date -u +%Y%m%dT%H%M%SZ)"
root="$SIRUI_OUTPUT_ROOT/published/v3-ratio-line-precheck/$run_id"
test ! -e "$root"
mkdir -p "$root"
hot=$(mktemp -d "/tmp/${account}-v3-ratio-${day//-/}-XXXXXXXX")
test "$(findmnt -n -o FSTYPE -T "$hot")" != fuse.s3fs
numba_cache="/tmp/${account}-v3-ratio-numba-py314"
python_cache="/tmp/${account}-v3-ratio-pycache-py314"
mkdir -p "$numba_cache" "$python_cache" "$hot/tmp"
test "$(stat -c %u "$numba_cache")" = "$(id -u)"
test "$(stat -c %u "$python_cache")" = "$(id -u)"
chmod 700 "$numba_cache" "$python_cache"
printf '%s\n' "$hot" > "$root/hot_root.txt"
cat > "$root/launcher.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd "$repo"
source scripts/server-env.sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMBA_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export PYTHONPYCACHEPREFIX="$python_cache" NUMBA_CACHE_DIR="$numba_cache" TMPDIR="$hot/tmp"
export SIRUI_GUARD_RUNTIME_ROOT="$hot/guard-runtime"
test "\$(git rev-parse HEAD)" = "$revision"
test -z "\$(git status --porcelain=v1)"
launcher_start=\$(date +%s%N)
set +e
python scripts/run_guarded.py --name "$run_id" --memory-max 100G \\
  --manifest-out "$root/guard_manifest.path" --log "$root/formal.log" --lock-name heavy_task \\
  --watchdog-timeout 900 --watchdog-check-interval 30 --watchdog-path "$hot/progress.json" --watchdog-cpu-progress \\
  -- python scripts/run_v3_ratio_line_precheck.py --date "$day" --expected-revision "$revision" \\
  --output-root "$root" --hot-root "$hot" --workers 12 --parser-threads 4
guard_exit=\$?
set -e
if test -f "$root/guard_manifest.path"; then cp -- "\$(cat "$root/guard_manifest.path")" "$root/guard_manifest.json"; fi
launcher_end=\$(date +%s%N)
python -c 'import json,sys; json.dump(dict(launcher_wall_seconds=(int(sys.argv[3])-int(sys.argv[2]))/1e9,guard_exit_code=int(sys.argv[4])),open(sys.argv[1],"w"))' "$root/launcher_timing.json" "\$launcher_start" "\$launcher_end" "\$guard_exit"
if (( guard_exit == 0 )); then printf 'COMPLETE\\n' > "$root/STATUS"; else printf 'FAILED\\n' > "$root/STATUS"; fi
exit \$guard_exit
EOF
printf 'RUNNING\n' > "$root/STATUS"
nohup bash "$root/launcher.sh" > "$root/launcher.log" 2>&1 < /dev/null &
pid=$!
printf '%s\n' "$pid" > "$root/launcher.pid"
printf 'PID=%s\nRUN_ROOT=%s\nHOT=%s\nREVISION=%s\n' "$pid" "$root" "$hot" "$revision"
