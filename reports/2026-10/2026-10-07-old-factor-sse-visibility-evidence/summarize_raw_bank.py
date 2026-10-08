"""Aggregate per-date old-factor comparisons into per-column and per-factor tables."""
from __future__ import annotations

from pathlib import Path
import re
import sys

import numpy as np
import pandas as pd

BOTH = {"f87", "f88", "f89", "f90", "f93", "f94", "f95", "f129", "f130", "f135"}
SINGLE = {("f110", "sell"), ("f111", "buy"), ("f112", "sell"), ("f113", "buy"), ("f114", "sell"), ("f115", "buy")}


def model_column(column: str) -> bool:
    token = re.match(r"^(f\d+)_", column).group(1)
    if "__status_diagnostic__" in column or token in BOTH:
        return False
    side = re.search(r"__side_(buy|sell)__", column)
    return not (side and (token, side.group(1)) in SINGLE)


def band(row) -> str:
    if row.min_equal_share == 1:
        return "identical"
    if row.degenerate:
        return "degenerate"
    if not np.isfinite(row.min_spearman):
        return "rank_undefined"
    if row.min_spearman >= 0.99:
        return "spearman>=0.99"
    if row.min_spearman >= 0.95:
        return "0.95-0.99"
    if row.min_spearman >= 0.80:
        return "0.80-0.95"
    return "<0.80"


base = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "results"
registry = __import__("json").loads((base / "registry-columns.json").read_text(encoding="utf-8"))
factor_columns = set(registry["factor_ids"])
frames = [pd.read_csv(path) for path in sorted(base.glob("compare-*-full.csv"))]
table = pd.concat(frames, ignore_index=True)
table = table[table.column.isin(factor_columns)]
check = table[table.comparison == "production_vs_original"]
if not check.empty:
    print("production vs original (full universe):",
          check.groupby("date").apply(lambda g: f"{int((g.equal_share == 1).sum())}/{len(g)} columns identical",
                                      include_groups=False).to_dict())
masked = table[table.comparison == "original_vs_masked"].copy()
masked["degenerate"] = masked.right_constant & ~masked.left_constant
per_column = masked.groupby("column").agg(
    dates=("date", "nunique"), stocks=("stocks", "min"), min_spearman=("spearman", "min"),
    mean_spearman=("spearman", "mean"), min_equal_share=("equal_share", "min"),
    mean_equal_share=("equal_share", "mean"), nan_mismatch=("nan_mismatch", "sum"),
    degenerate=("degenerate", "any")).reset_index()
per_column["model"] = per_column.column.map(model_column)
per_column["factor"] = per_column.column.str.extract(r"^(f\d+)_")[0]
per_column["alias"] = per_column.column.str.extract(r"^(f\d+_[^_]+(?:_[^_]+)?)")[0]
per_column["band"] = per_column.apply(band, axis=1)
order = ["identical", "spearman>=0.99", "0.95-0.99", "0.80-0.95", "<0.80", "degenerate", "rank_undefined"]
counts = pd.crosstab(per_column.band, per_column.model).reindex(order).fillna(0).astype(int)
counts.columns = ["not_in_model" if not c else "model" for c in counts.columns]
print("\ncolumns by agreement band (minimum over dates)")
print(counts.to_string())
per_factor = per_column.groupby("factor").agg(
    columns=("column", "size"), model_columns=("model", "sum"), min_spearman=("min_spearman", "min"),
    median_spearman=("min_spearman", "median"), min_equal_share=("min_equal_share", "min"),
    nan_mismatch=("nan_mismatch", "sum")).reset_index()
per_factor["number"] = per_factor.factor.str[1:].astype(int)
per_factor = per_factor.sort_values("number").drop(columns="number")
pd.set_option("display.width", 220)
print("\nper factor (minimum over its columns and dates)")
print(per_factor.to_string(index=False, float_format=lambda v: f"{v:.4f}"))
per_column.sort_values(["min_spearman"]).to_csv(base / "raw-bank-column-summary.csv", index=False)
per_factor.to_csv(base / "raw-bank-factor-summary.csv", index=False)
