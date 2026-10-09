set -e
cd /home/wenjie/src/sirui-quant-research
source scripts/server-env.sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
hot=/tmp/wenjie-trading-hardening-20261009T135300Z
out=/home/wenjie/hdd-store/outputs/sirui/trading-window-hardening-20261009T135300Z
test ! -e "$hot"
mkdir -m 700 "$hot"
mkdir -p "$out"
df -h /tmp
stat -c '%U %a %n' "$hot"
export SIRUI_SCRATCH_ROOT="$hot/scratch"
unset SIRUI_GUARD_RUNTIME_ROOT
ulimit -f 32768
python scripts/run_guarded.py --name twfh-linux-tests --memory-max 2G --cpu-quota 400% --watchdog-timeout 120 --watchdog-check-interval 5 --log "$out/linux-tests.log" --manifest-out "$out/linux-tests.pointer" -- python -m pytest 因子/algobench/tests/test_run_guarded.py 因子/algobench/tests/test_trading_freeze.py 因子/algobench/tests/test_trading_window_hardening.py lv2_snapshot_workspace/tests/test_trading_window.py lv2_snapshot_workspace/tests/test_doris_io.py lv2_snapshot_workspace/tests/test_bounded_page_io.py -q --tb=short
python scripts/validate_trading_window_hardening.py --output "$hot/hardening"
python scripts/validate_trading_window_integration.py --output "$hot/original"
cp -a "$hot/hardening" "$out/hardening"
cp -a "$hot/original" "$out/original"
exit $? #
