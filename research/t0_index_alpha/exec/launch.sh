#!/usr/bin/env bash
# Run from the temporary checkout after sourcing the locked server environment.
set -euo pipefail
umask 077
base=/tmp/wenjie-t0ia-exec
test "$(id -un)" = wenjie
test "$(pwd -P)" = "$base/repo"
test -z "$(git status --porcelain=v1 --untracked-files=all)"
src=research/t0_index_alpha/exec
work=$base/$(git rev-parse HEAD)
mkdir -p "$work"
export TMPDIR="$work" PYTHONDONTWRITEBYTECODE=1 SIRUI_GUARD_RUNTIME_ROOT="$work"
export SIRUI_REPO_ROOT="$PWD" SIRUI_OUTPUT_ROOT="$work"
guard=(python scripts/run_guarded.py --name t0ia-exec --memory-max 100G --cpu-quota 1600% --repo-root "$PWD")
case "${1:-}" in
    transport)
        "${guard[@]}" --manifest-out "$work/transport.guard.json" -- bash -ec '
            bash "$1/build.sh" "$2"
            python "$1/gate.py" "$2" --transport-only
        ' _ "$src" "$work"
        ;;
    engineering|engineering-raw-r-v1)
        test -s "$work/transport.guard.json"
        python -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))["exit_code"])' "$work/transport.guard.json"
        tag=$(date +%Y%m%dT%H%M%S)
        receipt="$work/$tag.guard.json"
        "${guard[@]}" --manifest-out "$receipt" -- bash -ec '
            if [[ "$3" == engineering-raw-r-v1 ]]; then
                python "$1/gate.py" "$2" --raw-r-v1
                python "$1/verify.py" "$2/$3" > "$2/checks-raw-r-v1.json"
            else
                python "$1/gate.py" "$2"
                python "$1/verify.py" "$2/engineering-v4" > "$2/checks.json"
            fi
        ' _ "$src" "$work" "$1"
        python scripts/verify_guard_efficiency.py --guard-json "$receipt" --mode doris_io \
            --workers 2 --threads-per-worker 4 --memory-scaling streaming_bounded \
            --gate-memory-units 3 --full-memory-units 3 --has-stage-checkpoint \
            --out-json "$work/$tag.efficiency.json"
        ;;
    *) exit 2 ;;
esac
