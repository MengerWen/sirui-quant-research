#!/usr/bin/env bash
set -euo pipefail
MAIN=/home/wenjie/src/sirui-quant-research
TMP=/tmp/wenjie-sse-r9-20261010
OUT=/home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008/rt-tv100ms-sealed-v2-2026-06-30
source "$MAIN/scripts/server-env.sh"
cd "$TMP"
printf 'R9 estimated full call: 1300 seconds; measured v2 computation 1121.179208 seconds plus publication, compatible F40 reuse.\n' > "$OUT/estimate.log"
git diff --binary HEAD > "$OUT/r9-overlay.diff"
python - <<'PY'
from pathlib import Path
import hashlib,json
out=Path('/home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008/rt-tv100ms-sealed-v2-2026-06-30');p=out/'identity.json';d=json.loads(p.read_text())
for f in ['lv2_snapshot_workspace/src/snapshot/order_semantics.py','因子/algobench/src/algobench/szse_sse_roundtrip.py','因子/algobench/src/algobench/formal_panel.py']:
 d['source_files'].append(dict(path=f,sha256=hashlib.sha256(Path(f).read_bytes()).hexdigest()))
d['overlay_sha256']=hashlib.sha256((out/'r9-overlay.diff').read_bytes()).hexdigest();p.write_text(json.dumps(d,indent=2)+'\n')
PY
exec python "$MAIN/scripts/run_guarded.py" --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --name sse-r9-v2 --watchdog-timeout 900 --watchdog-check-interval 30 --watchdog-cpu-progress --watchdog-path "$OUT" --manifest-out "$OUT/guard.path" --log "$OUT/business.log" -- env SIRUI_REPO_ROOT="$TMP" SIRUI_SSE_ROUNDTRIP=1 SIRUI_SSE_VISIBILITY_MASK=1 SIRUI_SSE_ROUNDTRIP_V2=1 SIRUI_SSE_ROUNDTRIP_RECORD_ROOT=/tmp/wenjie-sse-r9-records-20261010 SIRUI_SSE_VISIBILITY_MASK_LOG="$OUT/mask.jsonl" SIRUI_SSE_ROUNDTRIP_CLOCK_PROFILE=/home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008/run-logs/clock-profile-100ms-2026-06-30.json python "$TMP/scripts/run_open5m_raw_bank.py" --config "$TMP/因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml" --runtime-parameters /home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json --output-root "$OUT" --scratch-root /home/wenjie/hdd-store/scratch/sirui/sse-r9-v2-20261010 --expected-revision 9b32837fa3f7fb6f2fa707b76fd56f3b1bd90b56 --date 2026-06-30 --local-temp-root /tmp/wenjie-sse-r9-local-20261010 --local-spool-root /tmp/wenjie-sse-r9-spool-20261010 --extract-workers 1 --compute-workers 12 --compute-queue-depth 24 --parser-threads 4 --materialized-day-limit 1 --execution-variant optimized --local-derived-scratch --compute-memory-budget-gib 80 --compute-memory-bytes-per-input-row 20000 --publication-workers 4 --release-worker-memory --worker-reclaim-threshold-mib 1536 --f40-reuse-root /home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008/rt-tv100ms-boundary-v2-2026-06-30/f40_matches --f40-candidate-spool --streaming-dispatch-after-extraction --compress-day-manifests
