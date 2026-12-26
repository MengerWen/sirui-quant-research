#!/usr/bin/env bash
set -euo pipefail
umask 077
W=/tmp/wenjie-t0ia-exec-w26
test "$(id -un)" = wenjie
test "$(pwd -P)" = "$W/repo"
test "$(git rev-parse HEAD)" = "$2"
test -z "$(git status --porcelain)"
export TMPDIR="$W" SIRUI_OUTPUT_ROOT="$W" PYTHONDONTWRITEBYTECODE=1 GIT_NO_LAZY_FETCH=1
v=/tmp/wenjie-sirui-server-environment/$(sha256sum requirements/server-py314.lock |cut -c1-16)
test -s "$v/COMPLETE.json"
source scripts/server-env.sh
test "$(command -v python)" = "$v/venv/bin/python"
test "$SIRUI_DB_NAME" = l2 && test "$SIRUI_DB_LOGIN_PATH" = l2
export PYTHONPATH="$PWD:$PWD/scripts"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
rev=$2
hash(){ sha256sum "$W/$1" | cut -d' ' -f1; }
guard(){
  local stage=$1
  shift
  local remain=$(( $(TZ=Asia/Shanghai date -d '2026-12-27 03:13:00' +%s) - $(date +%s) ))
  test "$remain" -gt 25
  test ! -e "$W/$stage.guard.json"
  timeout -k 5 "$remain" python -B scripts/run_guarded.py --name "exec-w26-$stage" --repo-root "$PWD" \
    --memory-max 100G --memory-swap-max 0 --cpu-quota 1600% --poll-interval 0.2 \
    --manifest-out "$W/$stage.guard.json" --log "$W/$stage.log" -- python -B -m research.t0_index_alpha.exec.primary_run "$stage" "$rev" "$@"
}
case "$1" in
  register) guard register; exit ;;
  precheck) guard precheck "$3"; exit ;;
  run|resume) ;;
  *) exit 4 ;;
esac
plan=$3
test "$(hash plan.json)" = "$plan"
days=(2024-08-07 2025-01-03 2025-06-04 2025-09-04)
if [[ "$1" = run ]]; then
  guard gate "$plan"
  first=$(hash 2024-08-07/daily.json)
  guard check "$plan" "$first"
  read -r n total < <(python -B -c 'import json,sys; p=json.load(open(sys.argv[1]));print(*(x["pages"]-x["reuse"] for x in (p["days"]["2024-08-07"],p["counts"])))' "$W/plan.json")
  python -B scripts/verify_guard_efficiency.py --guard-json "$W/gate.guard.json" \
    --workers 1 --threads-per-worker 1 --target-wall-seconds 1900 --max-memory-gib 85 \
    --memory-scaling resident_linear --gate-memory-units 1 --full-memory-units 4 \
    --gate-train-units "$n" --full-train-units "$total" --out-json "$W/admission.json"
fi
args=("$plan" "$(hash admission.json)" "$(hash 2024-08-07/daily.json)")
for i in 1 2 3; do
  if [[ "$1" = run ]];then
    guard "day$i" "${args[@]}"
  fi
  args+=("$(hash "${days[i]}/daily.json")")
done
if [[ "$1" = run ]];then
  guard verify "${args[@]}"
  summary=$(hash summary.json)
else
  summary=$4
fi
guard resume "${args[@]}" "$summary"
test "$(hash summary.json)" = "$summary"
