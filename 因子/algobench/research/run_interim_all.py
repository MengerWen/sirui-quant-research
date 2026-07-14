# -*- coding: utf-8 -*-
"""Interim readout: all 27 frozen factors x 9 labels on the completed July days.

Exploratory (outside the PLAN 13 preregistered report). Writes CSVs next to
this script under interim/.
"""
import os

import pandas as pd

import factor_lab as fl

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "interim")
os.makedirs(OUT, exist_ok=True)

panel = fl.load_panel()
days = sorted(panel["date"].unique())
factors = fl.factor_columns(panel)
print(f"panel: {len(panel)} rows, {len(factors)} factors, {len(days)} days ({days[0]}..{days[-1]})")

lab = fl.build_labels(days)
label_cols = [c for c in lab.columns if c.startswith("ret_")]
merged = panel[["code", "date"] + factors].merge(lab, on=["code", "date"], how="left", validate="one_to_one")

rows = []
for day, g in merged.groupby("date"):
    for lc in label_cols:
        y = g[lc]
        for fc in factors:
            x = g[fc]
            ok = x.notna() & y.notna()
            n = int(ok.sum())
            ic = x[ok].corr(y[ok], method="spearman") if n >= fl.MIN_NAMES else float("nan")
            rows.append((day, fc, lc, n, ic))
daily = pd.DataFrame(rows, columns=["date", "factor", "label", "n", "rank_ic"])
daily.to_csv(os.path.join(OUT, "interim_daily_ic.csv"), index=False)


def _summ(g: pd.DataFrame) -> pd.Series:
    ics = g["rank_ic"].dropna()
    std = ics.std(ddof=1)
    ok = len(ics) > 1 and std > 0
    return pd.Series({
        "n_days": len(ics),
        "mean_ic": ics.mean(),
        "icir_raw": ics.mean() / std if ok else float("nan"),
        "pos_share": (ics > 0).mean() if len(ics) else float("nan"),
    })


summary = daily.groupby(["factor", "label"]).apply(_summ, include_groups=False).reset_index()
summary.to_csv(os.path.join(OUT, "interim_ic_summary.csv"), index=False)

pd.set_option("display.width", 220)
cc1 = summary[summary["label"] == "ret_cc_1d"].sort_values("mean_ic")
print("\n=== ret_cc_1d, 27 factors (14 days, interim) ===")
print(cc1.to_string(index=False, float_format=lambda v: f"{v: .4f}"))

pick = ["attn__cancel_any_qty_share", "attn__cancel_any_count_share", "attn__taker_qty_share",
        "attn__fast_cancel_1s_count_share", "attn__sruns_count_share", "attn__ee_qty_share"]
dec = summary[summary["factor"].isin(pick) & summary["label"].str.endswith("_1d")].pivot(
    index="factor", columns="label", values="mean_ic")[["ret_cc_1d", "ret_co_1d", "ret_oc_1d"]]
print("\n=== overnight vs intraday decomposition (mean IC, 1d) ===")
print(dec.round(4).to_string())

fac = panel[["code", "date"]].copy()
fac["value"] = panel["attn__cancel_any_qty_share"] - panel["attn__taker_qty_share"]
res = fl.evaluate(fac, name="cancel_minus_taker", plots=False)
print("\n=== exploratory composite: cancel_any_qty - taker_qty ===")
print(res["summary"].round(4).to_string(index=False))
res["summary"].to_csv(os.path.join(OUT, "composite_cancel_minus_taker.csv"), index=False)
print(f"\nCSV written to {OUT}")
