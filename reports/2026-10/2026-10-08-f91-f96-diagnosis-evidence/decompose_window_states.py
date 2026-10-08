"""Split window-state column changes into attention and state-value parts.

Every raw-bank window-state column equals attention(side) * z_k for the same
stock-day and side (formal_proxy_bank.py). So for two columns k, j:
    (masked_k / orig_k) / (masked_j / orig_j) = (z_k ratio) / (z_j ratio)
and the attention ratio cancels. Columns whose z is book-based act as the
attention reference.
"""
from __future__ import annotations

import json
import sys

import numpy as np
import pandas as pd

PROD = "/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02"
MASK = "/home/wenjie/hdd-store/outputs/sirui/old-factor-sse-visibility-20261007/masked-{day}"
ORIG_RERUN = "/home/wenjie/hdd-store/outputs/sirui/old-factor-sse-visibility-20261007/orig-2026-06-30"
SUFFIX = "__den_all_orders__win_0930_0935"
STATES = {
    "f87": "f87_algo_return_excess_kurtosis", "f88": "f88_algo_realized_semivariance_balance",
    "f89": "f89_algo_contiguous_path_efficiency", "f90": "f90_algo_max_drawdown_strength",
    "f135": "f135_algo_max_runup_strength", "f91": "f91_algo_trade_price_concentration",
    "f92": "f92_algo_trade_direction_price_change_alignment",
    "f93": "f93_algo_spread_normalized_realized_volatility", "f94": "f94_algo_detected_jump_path_share",
    "f95": "f95_algo_trade_count_impact_illiquidity", "f96": "f96_algo_time_weighted_spread_wide",
    "f97": "f97_algo_time_weighted_two_sided_depth_thinness",
}


def load(root, day):
    frame = pd.read_parquet(f"{root}/panel_win0930_0935/shards/date={day}.parquet")
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    return frame.set_index("code").sort_index()


def col(short, side):
    return f"{STATES[short]}__side_{side}{SUFFIX}"


def spearman(a, b):
    ok = np.isfinite(a) & np.isfinite(b)
    return float(pd.Series(a[ok]).rank().corr(pd.Series(b[ok]).rank())) if ok.sum() > 2 else float("nan")


def main(day):
    orig, masked = load(PROD, day), load(MASK.format(day=day), day)
    if not orig.index.equals(masked.index):
        raise ValueError("stock sets differ")
    out = dict(day=day, stocks=len(orig))
    if day == "2026-06-30":
        rerun = load(ORIG_RERUN, day).reindex(orig.index)
        out["rerun_equals_production_window_states"] = bool(all(
            np.array_equal(rerun[col(k, s)].to_numpy(float), orig[col(k, s)].to_numpy(float), equal_nan=True)
            for k in STATES for s in ("buy", "sell")))
    for side in ("buy", "sell"):
        o = {k: orig[col(k, side)].to_numpy(float) for k in STATES}
        m = {k: masked[col(k, side)].to_numpy(float) for k in STATES}
        ref = "f97"
        base = np.isfinite(o[ref]) & np.isfinite(m[ref]) & (o[ref] != 0) & (m[ref] != 0)
        attention_ratio = np.where(base, m[ref] / np.where(base, o[ref], 1), np.nan)
        res = dict(reference=ref, reference_rows=int(base.sum()))
        # Cross-check the reference against every other column that is finite on both sides.
        for k in ("f96", "f93", "f87", "f88", "f89", "f90", "f135", "f94", "f95"):
            ok = base & np.isfinite(o[k]) & np.isfinite(m[k]) & (o[k] != 0)
            if ok.any():
                rel = (m[k][ok] / o[k][ok]) / attention_ratio[ok]
                res[f"{k}_vs_ref"] = dict(rows=int(ok.sum()), max_abs_dev=float(np.max(np.abs(rel - 1))))
        for k in ("f91", "f92"):
            ok = base & np.isfinite(o[k]) & np.isfinite(m[k]) & (o[k] != 0)
            z_ratio = (m[k][ok] / o[k][ok]) / attention_ratio[ok]
            only_attention = o[k][ok] * attention_ratio[ok]   # z unchanged, attention as masked
            only_state = o[k][ok] * z_ratio                     # attention unchanged, z as masked
            res[k] = dict(
                rows=int(ok.sum()),
                z_ratio_quantiles=[float(q) for q in np.quantile(z_ratio, [0.01, 0.1, 0.25, 0.5, 0.75, 0.9, 0.99])],
                z_unchanged_share=float(np.mean(np.abs(z_ratio - 1) < 1e-9)),
                spearman_full=spearman(o[k][ok], m[k][ok]),
                spearman_attention_only=spearman(o[k][ok], only_attention),
                spearman_state_only=spearman(o[k][ok], only_state),
                cv_log_attention_ratio=float(np.std(np.log(attention_ratio[ok]))),
                sd_log_z_ratio=float(np.std(np.log(np.abs(z_ratio)))),
                sd_log_orig=float(np.std(np.log(np.abs(o[k][ok])))),
            )
        res["attention_ratio_quantiles"] = [float(q) for q in np.nanquantile(attention_ratio, [0.01, 0.1, 0.5, 0.9, 0.99])]
        out[side] = res
    print(json.dumps(out))


if __name__ == "__main__":
    for day in sys.argv[1:]:
        main(day)
