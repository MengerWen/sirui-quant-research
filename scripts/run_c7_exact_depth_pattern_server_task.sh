#!/usr/bin/env bash
set -Eeuo pipefail

EXPECTED_REVISION=''
OUTPUT_ROOT=''
SCRATCH_ROOT=''
RUN_KIND=''
PERFORMANCE_GATE=''
FULL_RUN_AUTHORIZED='false'
CONFIG='因子/algobench/configs/c7_exact_depth_pattern_szse_2024_2026q2_v1.yaml'

while (($#)); do
  case "$1" in
    --run-kind) RUN_KIND="$2"; shift 2 ;;
    --expected-revision) EXPECTED_REVISION="$2"; shift 2 ;;
    --output-root) OUTPUT_ROOT="$2"; shift 2 ;;
    --scratch-root) SCRATCH_ROOT="$2"; shift 2 ;;
    --performance-gate) PERFORMANCE_GATE="$2"; shift 2 ;;
    --full-run-authorized) FULL_RUN_AUTHORIZED="$2"; shift 2 ;;
    --resume) printf '%s\n' '--resume is forbidden for this entrypoint' >&2; exit 64 ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 64 ;;
  esac
done

[[ "$EXPECTED_REVISION" =~ ^[0-9a-f]{40}$ ]]
[[ "$OUTPUT_ROOT" == /home/wangly/hdd-store/outputs/sirui/published/c7-exact-depth-pattern/* ]]
[[ "$SCRATCH_ROOT" == /home/wangly/hdd-store/scratch/sirui/c7-exact-depth-pattern/* ]]
[[ "$OUTPUT_ROOT" != "$SCRATCH_ROOT" ]]
test -d "$OUTPUT_ROOT"
test -f "$CONFIG"
test -n "${SIRUI_DB_LOGIN_PATH:-}"
test -n "${SIRUI_DB_NAME:-}"
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain=v1)"

CONFIG_HASH="$(sha256sum "$CONFIG" | awk '{print $1}')"
if [[ -f "$OUTPUT_ROOT/run_manifest.json" ]]; then
  python - "$OUTPUT_ROOT/run_manifest.json" "$EXPECTED_REVISION" "$CONFIG_HASH" <<'PY'
import json
from pathlib import Path
import sys
manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if manifest.get("revision") != sys.argv[2] or manifest.get("config_sha256") != sys.argv[3]:
    raise SystemExit("resume identity mismatch")
PY
fi

case "$RUN_KIND" in
  single_day_gate)
    [[ "$FULL_RUN_AUTHORIZED" == false ]]
    test -z "$PERFORMANCE_GATE"
    mkdir -p "$SCRATCH_ROOT"
    python -u scripts/run_c7_exact_depth_performance_gate.py \
      --expected-revision "$EXPECTED_REVISION" \
      --config "$CONFIG" \
      --output-root "$OUTPUT_ROOT" \
      --scratch-root "$SCRATCH_ROOT"
    ;;
  full_history)
    [[ "$FULL_RUN_AUTHORIZED" == true ]] || { printf '%s\n' 'full_history requires explicit human approval' >&2; exit 77; }
    test -f "$PERFORMANCE_GATE"
    python - "$PERFORMANCE_GATE" "$EXPECTED_REVISION" "$CONFIG_HASH" <<'PY'
import hashlib
import json
from pathlib import Path
import sys
gate_path = Path(sys.argv[1])
gate = json.loads(gate_path.read_text(encoding="utf-8"))
run_result = Path(gate["run_result_path"])
if (
    gate.get("status") != "awaiting_human_approval"
    or gate.get("performance_passed") is not True
    or gate.get("correctness_passed") is not True
    or gate.get("revision") != sys.argv[2]
    or gate.get("config_sha256") != sys.argv[3]
    or gate.get("date") != "2026-04-01"
    or float(gate.get("run_wall_seconds", 31.0)) > 30.0
    or not run_result.is_file()
    or hashlib.sha256(run_result.read_bytes()).hexdigest() != gate.get("run_result_sha256")
):
    raise SystemExit("performance gate identity or hash mismatch")
PY
    mkdir -p "$OUTPUT_ROOT/evidence" "$SCRATCH_ROOT"
    cp -- "$PERFORMANCE_GATE" "$OUTPUT_ROOT/evidence/approved_performance_gate.json"
    python -u scripts/run_c7_exact_depth_pattern.py \
      --config "$CONFIG" \
      --output-root "$OUTPUT_ROOT" \
      --scratch-root "$SCRATCH_ROOT" \
      --expected-revision "$EXPECTED_REVISION" \
      --date '2024-01-01' \
      --end '2026-06-30' \
      --progress-path "$OUTPUT_ROOT/progress.json"
    ;;
  *) printf '%s\n' 'run kind must be single_day_gate or full_history' >&2; exit 64 ;;
esac
