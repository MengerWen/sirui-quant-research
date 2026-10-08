"""Recover z06 and attention directly from 2026-06-30 telemetry (original rerun vs masked)."""
from __future__ import annotations

import gzip
import json

import numpy as np
import pandas as pd

EXP = "/home/wenjie/hdd-store/outputs/sirui/old-factor-sse-visibility-20261007"
DAY = "2026-06-30"
SUFFIX = "__den_all_orders__win_0930_0935"


def load(variant):
    frame = pd.read_parquet(f"{EXP}/{variant}-{DAY}/panel_win0930_0935/shards/date={DAY}.parquet")
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    frame = frame.set_index("code").sort_index()
    data = json.load(gzip.open(f"{EXP}/{variant}-{DAY}/panel_win0930_0935/shards/date={DAY}.telemetry.json.gz"))
    att = {str(e["code"]).zfill(6): e.get("window_state_attention", {}) for e in data["stock_proxy_bank_telemetry"]}
    att = pd.DataFrame.from_dict(att, orient="index").reindex(frame.index)
    return frame, att


def spearman(a, b):
    ok = np.isfinite(a) & np.isfinite(b)
    return float(pd.Series(a[ok]).rank().corr(pd.Series(b[ok]).rank()))


orig, att_o = load("orig")
masked, att_m = load("masked")
out = {}
for side in ("buy", "sell"):
    f91 = f"f91_algo_trade_price_concentration__side_{side}{SUFFIX}"
    f92 = f"f92_algo_trade_direction_price_change_alignment__side_{side}{SUFFIX}"
    a_o, a_m = att_o[side].to_numpy(float), att_m[side].to_numpy(float)
    ok = np.isfinite(a_o) & np.isfinite(a_m) & (a_o != 0) & (a_m != 0)
    z06_o = orig[f91].to_numpy(float) / np.where(ok, a_o, np.nan)
    z06_m = masked[f91].to_numpy(float) / np.where(ok, a_m, np.nan)
    z07_o = orig[f92].to_numpy(float) / np.where(ok, a_o, np.nan)
    z07_m = masked[f92].to_numpy(float) / np.where(ok, a_m, np.nan)
    fin = np.isfinite(z06_o) & np.isfinite(z06_m)
    out[side] = dict(
        rows=int(fin.sum()),
        attention_spearman=spearman(a_o, a_m),
        attention_ratio_quantiles=[float(q) for q in np.nanquantile(a_m[ok] / a_o[ok], [0.01, 0.5, 0.99])],
        z06_spearman=spearman(z06_o, z06_m),
        z06_equal_share=float(np.mean(np.isclose(z06_o[fin], z06_m[fin], rtol=0, atol=1e-12))),
        z06_orig_quantiles=[float(q) for q in np.quantile(z06_o[fin], [0.01, 0.1, 0.5, 0.9, 0.99])],
        z06_masked_quantiles=[float(q) for q in np.quantile(z06_m[fin], [0.01, 0.1, 0.5, 0.9, 0.99])],
        z06_cv_orig=float(np.std(z06_o[fin]) / np.mean(z06_o[fin])),
        attention_cv_orig=float(np.nanstd(a_o[ok]) / np.nanmean(a_o[ok])),
        z07_spearman=spearman(z07_o, z07_m),
        f91_spearman=spearman(orig[f91].to_numpy(float), masked[f91].to_numpy(float)),
        # Rank agreement of f91 with each of its two factors on the original data.
        f91_vs_attention_spearman_orig=spearman(orig[f91].to_numpy(float), a_o),
        f91_vs_z06_spearman_orig=spearman(orig[f91].to_numpy(float), z06_o),
    )
print(json.dumps(out, indent=1))
