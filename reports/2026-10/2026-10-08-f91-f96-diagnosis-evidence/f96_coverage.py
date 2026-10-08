"""Explain f96 (z11) missingness flips between original and SSE-visibility panels.

z11 is published only when quote-valid time covers >= 80% of the 300 s window
(formal_window_states_v2.py). Read the per-stock window-state telemetry and
show where the flipped stock-days sit relative to that threshold.
"""
from __future__ import annotations

import gzip
import json
import sys

import numpy as np
import pandas as pd

BASE = "/home/wenjie/hdd-store/outputs/sirui"
PROD = f"{BASE}/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02"
EXP = f"{BASE}/old-factor-sse-visibility-20261007"
F96 = "f96_algo_time_weighted_spread_wide__side_buy__den_all_orders__win_0930_0935"
F97 = "f97_algo_time_weighted_two_sided_depth_thinness__side_buy__den_all_orders__win_0930_0935"
KEYS = ("spread_time_coverage", "depth_time_coverage", "time_weighted_spread_ticks", "valid_changes", "path_coverage",
        "trade_count")


def panel(root, day):
    frame = pd.read_parquet(f"{root}/panel_win0930_0935/shards/date={day}.parquet")
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    return frame.set_index("code").sort_index()


def telemetry(root, day):
    data = json.load(gzip.open(f"{root}/panel_win0930_0935/shards/date={day}.telemetry.json.gz"))
    rows = {}
    for entry in data["stock_proxy_bank_telemetry"]:
        code = str(entry.get("code") or entry.get("stock") or entry.get("security_id")).zfill(6)
        ws = entry.get("window_states", {})
        rows[code] = {k: ws.get(k, np.nan) for k in KEYS}
    return pd.DataFrame.from_dict(rows, orient="index").sort_index()


def main(day):
    orig = panel(PROD, day)
    masked = panel(f"{EXP}/masked-{day}", day)
    o, m = orig[F96].to_numpy(float), masked[F96].to_numpy(float)
    flip = np.isfinite(o) != np.isfinite(m)
    out = dict(day=day, f96_finite_orig=int(np.isfinite(o).sum()), f96_finite_masked=int(np.isfinite(m).sum()),
               flips=int(flip.sum()), orig_only=int((np.isfinite(o) & ~np.isfinite(m)).sum()),
               masked_only=int((~np.isfinite(o) & np.isfinite(m)).sum()),
               f97_finite_orig=int(np.isfinite(orig[F97]).sum()))
    tm = telemetry(f"{EXP}/masked-{day}", day)
    codes = orig.index[flip]
    detail = pd.DataFrame(dict(orig_f96=o[flip], masked_f96=m[flip]), index=codes)
    detail = detail.join(tm.add_prefix("masked_"))
    try:
        to = telemetry(f"{EXP}/orig-{day}", day)
        detail = detail.join(to.add_prefix("orig_"))
        both = tm.join(to, lsuffix="_m", rsuffix="_o", how="inner")
        delta = both["spread_time_coverage_m"] - both["spread_time_coverage_o"]
        out["spread_coverage_delta_quantiles"] = [float(q) for q in np.nanquantile(delta, [0.001, 0.01, 0.1, 0.5, 0.9, 0.99, 0.999])]
        out["spread_coverage_changed_share"] = float(np.nanmean(np.abs(delta) > 1e-12))
        dd = both["depth_time_coverage_m"] - both["depth_time_coverage_o"]
        out["depth_coverage_changed_share"] = float(np.nanmean(np.abs(dd) > 1e-12))
        out["spread_coverage_orig_quantiles"] = [float(q) for q in np.nanquantile(both["spread_time_coverage_o"], [0.1, 0.5, 0.9, 0.99])]
        out["depth_coverage_orig_quantiles"] = [float(q) for q in np.nanquantile(both["depth_time_coverage_o"], [0.1, 0.5, 0.9, 0.99])]
        # Stocks within 1 percentage point of the 80% threshold on the original run.
        near = (both["spread_time_coverage_o"] - 0.8).abs() < 0.01
        out["stocks_within_1pp_of_threshold_orig"] = int(near.sum())
    except FileNotFoundError:
        out["orig_telemetry"] = "missing"
    out["masked_spread_coverage_quantiles"] = [float(q) for q in np.nanquantile(tm["spread_time_coverage"], [0.1, 0.5, 0.9, 0.99])]
    out["flipped"] = json.loads(detail.reset_index(names="code").to_json(orient="records"))
    print(json.dumps(out))


if __name__ == "__main__":
    for d in sys.argv[1:]:
        main(d)
