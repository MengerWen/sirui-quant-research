"""Blend the two limit-price conventions at panel level and score against the formal panel.

value(p) = (1 - p) * value(worst execution price) + p * value(one tick beyond).
Count-aggregated factors are sums of order scores, so this equals the expected
score under "a fraction p of orders executed on entry had a limit one tick
beyond" when pairing and candidate sets do not change between conventions.
"""
from __future__ import annotations

import json
import sys

import numpy as np
import pandas as pd

PROD = "/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02"
EXP = "/home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008"


def load(root, day):
    f = pd.read_parquet(f"{root}/panel_win0930_0935/shards/date={day}.parquet")
    f["code"] = f["code"].astype(str).str.zfill(6)
    return f.set_index("code").sort_index()


def spearman(a, b):
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 3 or np.std(a[ok]) == 0 or np.std(b[ok]) == 0:
        return np.nan
    return float(pd.Series(a[ok]).rank().corr(pd.Series(b[ok]).rank()))


def main(day, classification):
    cls = pd.read_csv(classification).set_index("column")
    cols = cls.index[cls.model]
    prod, base, off = load(PROD, day), load(f"{EXP}/rt-{day}", day), load(f"{EXP}/rt-off1-{day}", day)
    grid = [0.0, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0]
    rows = []
    for col in cols:
        p0, b, o = (frame[col].to_numpy(float) for frame in (prod, base, off))
        rows.append(dict(column=col, category=cls.category[col],
                         **{f"p{p:.1f}": spearman(p0, (1 - p) * b + p * o) for p in grid}))
    table = pd.DataFrame(rows).set_index("column")
    table.to_csv(f"blend-{day}.csv")
    out = {}
    for category, g in table.groupby("category"):
        out[category] = {k: dict(min=round(float(g[k].min()), 4), median=round(float(g[k].median()), 4),
                                 ge99=int((g[k] >= 0.99).sum())) for k in table.columns if k != "category"}
    out["all_ge99"] = {k: int((table[k] >= 0.99).sum()) for k in table.columns if k != "category"}
    focus = table[table.category.str.startswith(("C", "D"))].drop(columns="category").round(4)
    print(json.dumps(out, indent=1))
    print(focus.to_string())


if __name__ == "__main__":
    main(*sys.argv[1:])
