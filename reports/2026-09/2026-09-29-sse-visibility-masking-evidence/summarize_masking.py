"""Summarise original versus SSE-visible SZSE factor values by column."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "results" / "017-masking.jsonl"
records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
ok = [r for r in records if "error" not in r]
print(f"stock-days {len(records)}, computed {len(ok)}, errors {len(records) - len(ok)}")
for r in records:
    if "error" in r:
        print("error", r["date"], r["code"], r["error"][:160])

stats = pd.DataFrame([dict(date=r["date"], code=r["code"], **r["stats"]) for r in ok])
totals = stats.drop(columns=["date", "code"]).sum()
print("\nmasking counts (all sampled stock-days, pre-09:35 events)")
print(totals.to_string())
print("share of aggressive orders that are execution-only:", round(totals.execution_only / totals.aggressive, 4))
print("share of execution-only orders whose true limit/type differs from the convention:",
      round(totals.execution_only_limit_changed / totals.execution_only, 4))

rows = []
columns = list(ok[0]["original"])
for column in columns:
    for day, group in pd.DataFrame([dict(date=r["date"], o=r["original"][column], m=r["masked"][column])
                                    for r in ok]).groupby("date"):
        o, m = group.o.to_numpy(float), group.m.to_numpy(float)
        both = np.isfinite(o) & np.isfinite(m)
        nan_mismatch = int(np.sum(np.isfinite(o) != np.isfinite(m)))
        equal = np.isclose(o, m, rtol=0, atol=1e-12) | (~np.isfinite(o) & ~np.isfinite(m))
        spearman = pd.Series(o[both]).rank().corr(pd.Series(m[both]).rank()) if both.sum() > 2 else np.nan
        scale = np.nanstd(o[both]) if both.any() else np.nan
        rows.append(dict(column=column, date=day, n=int(both.sum()), equal_share=float(equal.mean()),
                         nan_mismatch=nan_mismatch, spearman=float(spearman),
                         median_abs_diff_over_std=float(np.median(np.abs(o[both] - m[both])) / scale)
                         if scale and np.isfinite(scale) and scale > 0 else np.nan))
table = pd.DataFrame(rows)
summary = table.groupby("column").agg(min_spearman=("spearman", "min"), mean_spearman=("spearman", "mean"),
                                      equal_share=("equal_share", "mean"), nan_mismatch=("nan_mismatch", "sum"),
                                      median_diff_std=("median_abs_diff_over_std", "mean"))
pd.set_option("display.width", 200)
print("\nper-column agreement across dates (Spearman across sampled stocks, per date)")
print(summary.sort_values("min_spearman").to_string(float_format=lambda v: f"{v:.4f}"))
out = path.with_name(path.stem + "-column-summary.csv")
summary.to_csv(out)
table.to_csv(path.with_name(path.stem + "-column-by-date.csv"), index=False)
print("\nwritten", out)
