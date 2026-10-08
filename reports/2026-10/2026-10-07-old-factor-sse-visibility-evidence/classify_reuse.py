"""Join code-level input dependencies with measured agreement for each old-factor model column.

Dependency letters (from the construction code):
  P  original limit price or order type of an order that executes on entry
  Q  original quantity of such an order (differs only with an unpublished IOC remainder)
  C  cancel events, which on SZSE include IOC remainder cancels that SSE does not publish
  E  channel message-count distances (theta_events kernels, F40 event gaps, hybrid clocks)
  U  weighted by the order-level algorithm evidence that combines all scorer families
"""
from __future__ import annotations

import json
from pathlib import Path
import re

import pandas as pd

BASE = Path(__file__).parent / "results"
SOURCE = {
    "f02": ("cancel_fraction", "C"), "f03": ("cancel_urgency", "CE"), "f04": ("subhuman_latency_cancel", "C"),
    "f05": ("fleeting_unfilled", "CE"), "f06": ("near_touch_fleeting", "CE"), "f07": ("partial_fill_exit", "CE"),
    "f10": ("soft_repost", "QCE"), "f11": ("urgent_repost", "PQCE"), "f12": ("residual_size_repost", "QCE"),
    "f13": ("same_level_refresh", "PQCE"), "f14": ("price_saving_repost", "PQCE"),
    "f15": ("aggressive_repost", "PQCE"), "f16": ("queue_priority_component", "PQCE"),
    "f19": ("cancel_to_marketable", "PQCE"), "f26": ("aggressive_burst", "QE"),
    "f27": ("child_execution_sequence", "QE"), "f28": ("liquidity_switching_cycle", "PQCE"),
    "f29": ("soft_run_membership", "QCE"), "f30": ("long_run_saturation", "QCE"),
    "f31": ("high_confidence_run", "QCE"), "f32": ("repricing_run", "PQCE"), "f33": ("bbo_following_run", "PQCE"),
    "f34": ("queue_optimizing_run", "QCE"), "f35": ("cost_saving_run", "PQCE"),
    "f36": ("aggressive_escalation_run", "PQCE"), "f37": ("execution_completing_run", "QCE"),
    "f38": ("state_adaptive_run", "QCE"), "f40": ("iceberg_like_replenishment", "PQE"),
    "f41": ("reactive_nonperiodic_run", "QCE"), "f42": ("best_quote_response / template", "PQCE"),
    "f43": ("queue_dilution_response / template", "PQCE"), "f44": ("depletion_or_large_trade_response / template", "PQCE"),
    "f45": ("spread_regime_response / template", "PQCE"), "f46": ("imbalance_flip_response / template", "PQCE"),
    "f47": ("volatility_jump_response / template", "PQCE"), "f51": ("active_revision_cycle", "PQCE"),
}


def layer(token: str) -> str:
    number = int(token[1:])
    if token in SOURCE:
        return "source"
    if 54 <= number <= 57:
        return "consensus"
    if 58 <= number <= 85:
        return "context"
    if 87 <= number <= 97:
        return "window_state"
    return "purpose"


def category(row) -> str:
    if row.info_equal_all and row.clock_equal_all:
        return "A_reuse"
    worst = min(row.info_min, row.clock_min)
    if worst >= 0.99:
        return "A_reuse"
    if row.info_min >= 0.99:
        return "B_reuse_after_event_scale_calibration"
    if worst >= 0.95:
        return "C_reuse_with_measured_bias"
    return "D_not_reusable_as_is"


formal = set(json.loads((BASE / "registry-columns.json").read_text(encoding="utf-8"))["formal"])
info = pd.read_csv(BASE / "raw-bank-column-summary.csv")
info = info[info.column.isin(formal)][["column", "factor", "model", "min_spearman", "mean_spearman", "min_equal_share"]].rename(
    columns={"min_spearman": "info_min", "mean_spearman": "info_mean", "min_equal_share": "info_equal"})
clock = []
for scale in ("73", "62"):
    table = pd.read_csv(BASE / f"compare-2026-06-30-seq{scale}.csv")
    table = table[table.comparison == "original_vs_masked"][["column", "spearman", "equal_share"]]
    clock.append(table.rename(columns={"spearman": f"clock{scale}", "equal_share": f"clock{scale}_equal"}))
frame = info.merge(clock[0], on="column").merge(clock[1], on="column")
frame["clock_min"] = frame[["clock73", "clock62"]].min(axis=1).fillna(1.0)
frame["info_min"] = frame.info_min.fillna(1.0)
frame["info_equal_all"] = frame.info_equal >= 0.999
frame["clock_equal_all"] = frame[["clock73_equal", "clock62_equal"]].min(axis=1) >= 0.999
frame["layer"] = frame.factor.map(layer)
frame["logic"] = frame.factor.map(lambda t: SOURCE.get(t, ("",))[0])
frame["dependencies"] = frame.factor.map(lambda t: SOURCE[t][1] if t in SOURCE else "U")
frame["category"] = frame.apply(category, axis=1)
frame.sort_values(["category", "info_min"]).to_csv(BASE / "reuse-classification.csv", index=False)
for label, part in (("model", frame[frame.model]), ("formal_all", frame)):
    print(label, len(part), json.dumps(part.category.value_counts().sort_index().to_dict()))
    print(pd.crosstab(part.layer, part.category).to_string())
model = frame[frame.model]
by_factor = model.groupby("factor").category.agg(lambda s: max(s)).value_counts().sort_index()
print("model factors by worst column category", by_factor.to_dict(), "factors", model.factor.nunique())
star = model[model.dependencies.str.contains("C|Q")]
print("model columns whose code depends on cancel events or original quantity (STAR caveat):", len(star))
pd.set_option("display.width", 220)
families = frame[frame.model].groupby(["factor", "layer", "logic", "dependencies"]).agg(
    columns=("column", "size"), info_min=("info_min", "min"), clock73=("clock73", "min"),
    clock62=("clock62", "min"), category=("category", lambda s: "/".join(sorted(set(s))))).reset_index()
families["n"] = families.factor.str[1:].astype(int)
print(families.sort_values("n").drop(columns="n").to_string(index=False, float_format=lambda v: f"{v:.4f}"))
families.sort_values("n").drop(columns="n").to_csv(BASE / "reuse-by-factor.csv", index=False)
