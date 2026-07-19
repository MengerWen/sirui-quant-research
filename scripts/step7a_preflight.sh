#!/usr/bin/env bash
set -Eeuo pipefail

: "${SIRUI_REPO_ROOT:?SIRUI_REPO_ROOT is not set}"
: "${EXPECTED_REVISION:?EXPECTED_REVISION is not set}"
cd "$SIRUI_REPO_ROOT"
source scripts/server-env.sh

REVISION="$(git rev-parse HEAD)"
test "$REVISION" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain)"
test "$SIRUI_L1_DB_NAME" = l1
test "$SIRUI_DB_NAME" = l2
command -v jq >/dev/null
command -v flock >/dev/null
test -x /usr/bin/time
python scripts/run_guarded.py --help >/dev/null

PREFLIGHT_DIR="${STEP7A_PREFLIGHT_DIR:-/tmp/step7a-preflight-$REVISION}"
test ! -e "$PREFLIGHT_DIR"
mkdir -p "$(dirname "$PREFLIGHT_DIR")"
mkdir "$PREFLIGHT_DIR"
REFERENCE_VALIDATION="$PREFLIGHT_DIR/l1_reference_validation.json"
PREFLIGHT_JSON="$PREFLIGHT_DIR/step7a_preflight.json"

python scripts/validate_reference_cache.py \
  --config 因子/algobench/configs/default.yaml --json \
  | tee "$REFERENCE_VALIDATION"
jq -e '
  (.passed == true)
  and (.datasets.trading_calendar.date_min <= "2020-01-02")
  and (.datasets.trading_calendar.date_max >= "2022-12-31")
' "$REFERENCE_VALIDATION" >/dev/null

python - "$PREFLIGHT_JSON" <<'PY'
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys

target = Path(sys.argv[1])
repo = Path(os.environ["SIRUI_REPO_ROOT"]).resolve()
sys.path.insert(0, str(repo / "因子" / "algobench" / "src"))

from algobench.config import load_config
from algobench.formal_reference import load_formal_dates, load_formal_universe
from algobench.formal_panel import _universe_identity

cfg = load_config(repo / "因子" / "algobench" / "configs" / "default.yaml")
dates = load_formal_dates(
    cfg,
    start_date="2020-01-02",
    end_date="2022-12-31",
)
assert len(dates) == 728, len(dates)
assert dates[0] == "2020-01-02", dates[0]
assert dates[-1] == "2022-12-30", dates[-1]
first = load_formal_universe(cfg, [dates[0]])
assert not first.empty, f"formal universe is empty on {dates[0]}"
assert not first.duplicated(["date", "code"]).any()
assert first["exchange"].astype(str).eq("XSHE").all()
assert first["security_type"].astype(str).eq("CS").all()
assert first["code"].astype(str).map(
    lambda value: re.fullmatch(r"[03]\d{5}", value) is not None
).all()
identity = _universe_identity(first)
assert identity["code_count"] == int(first["code"].nunique())
assert len(str(identity["fingerprint"])) == 64
payload = {
    "status": "PASS",
    "revision": os.environ["EXPECTED_REVISION"],
    "source": "accepted DorisL1 cache only",
    "training_date_count": len(dates),
    "training_first": dates[0],
    "training_last": dates[-1],
    "first_universe_date": dates[0],
    "first_universe_code_count": int(first["code"].nunique()),
    "first_universe_fingerprint": identity["fingerprint"],
    "availability_prerequisite": False,
    "l2_queries": 0,
    "rqdata_access": False,
}
temporary = target.with_suffix(".json.tmp")
temporary.write_text(
    json.dumps(payload, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
temporary.replace(target)
PY
jq -e '
  (.status == "PASS")
  and (.revision == $revision)
  and (.training_date_count == 728)
  and (.training_first == "2020-01-02")
  and (.training_last == "2022-12-30")
  and (.l2_queries == 0)
  and (.rqdata_access == false)
' --arg revision "$REVISION" "$PREFLIGHT_JSON" >/dev/null

mkdir -p "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"
for target in "$SIRUI_OUTPUT_ROOT" "$SIRUI_SCRATCH_ROOT"; do
  probe="$(mktemp "$target/.step7a-preflight.XXXXXX")"
  rm -f "$probe"
done
ACCEPT="$SIRUI_OUTPUT_ROOT/algobench/reports/acceptance"
mkdir -p "$ACCEPT"
(
  exec 8>"$ACCEPT/acceptance-chain.lock"
  flock -n 8
  test -s "$PREFLIGHT_JSON"
)

printf 'STEP7A_PREFLIGHT=PASS revision=%s evidence=%s\n' \
  "$REVISION" "$PREFLIGHT_JSON"
