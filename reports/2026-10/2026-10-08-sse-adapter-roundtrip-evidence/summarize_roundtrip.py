"""Summarise round-trip panels against the formal panel, by 2026-10-07 reuse class."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
PRIOR = HERE.parent / "2026-10-07-old-factor-sse-visibility-evidence" / "results"
RESULTS = HERE / "results"


def load(name, comparison="original_vs_masked"):
    t = pd.read_csv(name)
    return t[t.comparison == comparison].set_index("column")


def main(day="2026-06-30"):
    cls = pd.read_csv(PRIOR / "reuse-classification.csv").set_index("column")
    model = cls[cls.model]
    runs = {
        "masked_1007": PRIOR / f"compare-{day}-full.csv",
        "seq62_1007": PRIOR / f"compare-{day}-seq62.csv",
        "rt": RESULTS / f"compare-rt-{day}.csv",
        "rt_c62": RESULTS / f"compare-rt-c62-{day}.csv",
        "rt_c62_fixed": RESULTS / f"compare-rt-c62-fixed-{day}.csv",
        "rt_off1": RESULTS / f"compare-rt-off1-{day}.csv",
        "rt_tv": RESULTS / f"compare-rt-tv-{day}.csv",
        "rt_tv1s_fix10": RESULTS / f"compare-rt-tv1s-fix10-{day}.csv",
        "rt_tv_fix10": RESULTS / f"compare-rt-tv-fix10-{day}.csv",
        "rt_tv100ms_fix1s": RESULTS / f"compare-rt-tv100ms-fix1s-{day}.csv",
        "rt_tv100ms_v2": RESULTS / f"compare-rt-tv100ms-v2-{day}.csv",
    }
    table = pd.DataFrame({name: load(path).spearman for name, path in runs.items() if path.exists()})
    table = table.reindex(model.index)
    table["category"] = model.category
    lines = []
    for category, group in table.groupby("category"):
        lines.append(f"\n{category} ({len(group)} columns)")
        for run in [c for c in table.columns if c != "category"]:
            s = group[run]
            lines.append(f"  {run:14s} min {s.min():.4f}  median {s.median():.4f}  >=0.99 {int((s >= 0.99).sum())}")
    counts = {run: int((table[run] >= 0.99).sum()) for run in table.columns if run != "category"}
    lines.append(f"\nmodel columns >= 0.99: {counts}")
    b = table[table.category.str.startswith("B")].drop(columns="category")
    lines.append("\nB-class columns:\n" + b.round(4).to_string())
    worst = table.drop(columns="category").min(axis=1).sort_values().head(15)
    lines.append("\nlowest columns (any run):\n" + table.loc[worst.index].round(4).to_string())
    if (RESULTS / f"compare-rt-vs-masked-{day}.csv").exists():
        rm = load(RESULTS / f"compare-rt-vs-masked-{day}.csv").reindex(model.index)
        lines.append(f"\nrt vs 2026-10-07 masked panel, model columns: min spearman {rm.spearman.min():.5f}, "
                     f"median {rm.spearman.median():.6f}, equal share median {rm.equal_share.median():.4f}, "
                     f"nan mismatches {int(rm.nan_mismatch.sum())}")
    text = "\n".join(line.rstrip() for block in lines for line in block.split("\n"))
    print(text)
    (RESULTS / f"roundtrip-summary-{day}.txt").write_text(text + "\n", encoding="utf-8")
    table.to_csv(RESULTS / f"roundtrip-model-columns-{day}.csv")


if __name__ == "__main__":
    main(*sys.argv[1:])
