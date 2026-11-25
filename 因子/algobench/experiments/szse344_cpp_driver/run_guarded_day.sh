#!/usr/bin/env bash
set -euo pipefail

dry=()
if [[ ${1:-} == --dry-run ]]; then
    dry=(--dry-run)
    shift
fi
command=run
if [[ ${1:-} == --campaign ]]; then
    command=campaign
    shift
fi
if [[ $# != 4 ]]; then
    printf 'Usage: %s [--dry-run] [--campaign] ABS_BUILD ABS_CONFIG ATTEMPT ABS_CONTROL\n' "$0" >&2
    exit 2
fi
build=$1
config=$2
attempt=$3
control=$4
[[ $build == /* && $config == /* && $control == /* && $attempt =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$ ]]
[[ -x $build/szse344_driver && -x $build/guard/sirui_guard && -f $config ]]
: "${SIRUI_SCRATCH_ROOT:?set the account shared scratch root}"
: "${SIRUI_OUTPUT_ROOT:?set the account shared output root}"
if [[ ${#dry[@]} == 0 ]]; then
    mkdir -p -- "$control"
fi
argv=("$build/szse344_driver" "$command" "$config")
if [[ $command == run ]]; then
    argv+=(--attempt "$attempt")
fi
exec "$build/guard/sirui_guard" run "${dry[@]}" --name b2-szse344 \
    --lock-name heavy_task --trading-window freeze --cpu-quota 1600% \
    --memory-max 100G --memory-high 90G --memory-swap-max 0 \
    --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-cpu-progress \
    --watchdog-path "$control" --manifest-out "$control/$attempt.guard.path" \
    --log "$control/$attempt.log" -- "${argv[@]}"
