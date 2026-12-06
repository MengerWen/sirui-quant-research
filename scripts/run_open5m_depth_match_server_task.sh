#!/usr/bin/env bash
set -Eeuo pipefail
trap 'dm_exit=$?; printf "%s\n" "$dm_exit" > "$RUN_ROOT/launcher_exit_code.txt"' EXIT
cd /home/wangly/src/sirui-quant-research
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain=v1)"
source scripts/server-env.sh
test "$SIRUI_VENV" = "$(/usr/bin/python3.14 -I -S scripts/prepare_server_environment.py)"
test "$SIRUI_OUTPUT_ROOT" = /home/wangly/hdd-store/outputs/sirui
test "$SIRUI_SCRATCH_ROOT" = /home/wangly/hdd-store/scratch/sirui
test "$(python -c 'import platform; print(platform.python_version())')" = 3.14.4
python -m pip check
timeout 15s mysql --login-path="$SIRUI_DB_LOGIN_PATH" --batch --skip-column-names -e 'SELECT 1'
findmnt -T "$HOT_ROOT" -o TARGET,SOURCE,FSTYPE > "$RUN_ROOT/storage.txt"
case "$(findmnt -n -T "$HOT_ROOT" -o FSTYPE)" in
  ext4|xfs|btrfs|tmpfs) ;;
  *) printf 'hot storage is not an approved local filesystem\n' >&2; exit 2 ;;
esac
export PYTHONDONTWRITEBYTECODE=1
export NUMBA_CACHE_DIR="$HOT_ROOT/numba/$EXPECTED_REVISION"
export MPLCONFIGDIR="$HOT_ROOT/matplotlib"
export TMPDIR="$HOT_ROOT/tmp"
export NUMBA_NUM_THREADS=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
mkdir -p "$NUMBA_CACHE_DIR" "$MPLCONFIGDIR" "$TMPDIR" "$HOT_ROOT/progress"
guard_stage() {
  local stage="$1"; shift
  python scripts/run_guarded.py --name "dm-${stage}-$(date +%s)" --memory-max 100G \
    --manifest-pointer --manifest-out "$RUN_ROOT/${stage}_guard_manifest.json" --log "$RUN_ROOT/${stage}.log" \
    --lock-name heavy_task --watchdog-timeout 900 --watchdog-check-interval 30 \
    --watchdog-path "$HOT_ROOT/progress/heartbeat.json" --watchdog-cpu-progress -- "$@"
}
if [[ "$MODE" = single-day ]]; then
  python scripts/run_guarded.py --name "dm-single-$(date +%s)" --memory-max 100G \
    --manifest-pointer --manifest-out "$RUN_ROOT/guard_manifest.json" --log "$RUN_ROOT/formal.log" \
    --lock-name heavy_task --watchdog-timeout 900 --watchdog-check-interval 30 \
    --watchdog-path "$HOT_ROOT/progress/heartbeat.json" --watchdog-cpu-progress -- \
    python scripts/run_open5m_depth_match_performance_gate.py --expected-revision "$EXPECTED_REVISION" \
    --config "$CONFIG" --run-root "$RUN_ROOT" --scratch-root "$HOT_ROOT"
else
  guard_stage panel python scripts/run_open5m_depth_match_panel.py --full-history \
    --expected-revision "$EXPECTED_REVISION" --config "$CONFIG" --run-root "$RUN_ROOT" \
    --scratch-root "$HOT_ROOT" --gate "$GATE" --approval-record "$APPROVAL_RECORD"
  guard_stage labels python scripts/build_open5m_depth_match_labels.py --run-root "$RUN_ROOT" \
    --expected-revision "$EXPECTED_REVISION" --hot-root "$HOT_ROOT"
  guard_stage evaluation python scripts/evaluate_open5m_depth_match.py --run-root "$RUN_ROOT" \
    --expected-revision "$EXPECTED_REVISION"
  guard_stage report python scripts/build_open5m_depth_match_report.py --run-root "$RUN_ROOT" \
    --expected-revision "$EXPECTED_REVISION"
fi
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain=v1)"
