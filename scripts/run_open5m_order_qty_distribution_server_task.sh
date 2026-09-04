#!/usr/bin/env bash
set -Eeuo pipefail

EXPECTED_REVISION=''
OUTPUT_ROOT=''
SCRATCH_ROOT=''
CONFIG='因子/algobench/configs/open5m_order_qty_distribution_szse_2024_2026q2_v1.yaml'

while (($#)); do
  case "$1" in
    --expected-revision) EXPECTED_REVISION="$2"; shift 2 ;;
    --output-root) OUTPUT_ROOT="$2"; shift 2 ;;
    --scratch-root) SCRATCH_ROOT="$2"; shift 2 ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 64 ;;
  esac
done

[[ "$EXPECTED_REVISION" =~ ^[0-9a-f]{40}$ ]]
[[ "$OUTPUT_ROOT" == /home/wangly/hdd-store/outputs/sirui/published/open5m-order-qty-distribution/* ]]
[[ "$SCRATCH_ROOT" == /home/wangly/hdd-store/scratch/sirui/open5m-order-qty-distribution/* ]]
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
if (
    manifest.get("revision") != sys.argv[2]
    or manifest.get("config_hash") != sys.argv[3]
    or manifest.get("analysis_mode") != "actual_only"
):
    raise SystemExit("resume identity mismatch")
PY
fi

mkdir -p "$SCRATCH_ROOT"
python -u scripts/run_open5m_order_qty_distribution.py \
  --config "$CONFIG" \
  --output-root "$OUTPUT_ROOT" \
  --scratch-root "$SCRATCH_ROOT" \
  --expected-revision "$EXPECTED_REVISION" \
  --progress-path "$OUTPUT_ROOT/progress.json"
