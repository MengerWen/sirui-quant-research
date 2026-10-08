"""dm03/dm04 information beyond dm01, and a price-based dm03 approximation (SZSE truth)."""
import json
from pathlib import Path

import numpy as np
import pandas as pd

base = Path(__file__).parent / "results"
recs = [json.loads(line) for line in (base / "017-masking.jsonl").read_text(encoding="utf-8").splitlines()]
prices = pd.read_csv(base / "020-result.tsv", sep="\t", dtype={"code": str})
prices = prices[prices.dt.str.startswith("20")].rename(columns={"dt": "date"})
prices["vwap"] = prices.vwap.astype(float)
rows = []
for r in recs:
    o, m = r["original"], r["masked"]
    for side in ("buy", "sell"):
        rows.append(dict(date=r["date"], code=r["code"], side=side,
                         dm01=o[f"depth:dm01_exact_{side}"], dm03=o[f"depth:dm03_price_room_{side}"],
                         dm04=o[f"depth:dm04_price_cap_{side}"], dm04_masked=m[f"depth:dm04_price_cap_{side}"]))
d = pd.DataFrame(rows).merge(prices[["date", "code", "vwap"]], on=["date", "code"])
d["room"] = d.dm03 / d.dm01.replace(0, np.nan)
rank_corr = lambda a, b: pd.Series(np.asarray(a)).rank().corr(pd.Series(np.asarray(b)).rank())
out = []
for (day, side), g in d.groupby(["date", "side"]):
    known = g[np.isfinite(g.room)]
    train = d[(d.date != day) & (d.side == side) & np.isfinite(d.room)]
    edges = np.quantile(train.vwap, np.linspace(0, 1, 11)); edges[0], edges[-1] = -np.inf, np.inf
    mapping = train.groupby(pd.cut(train.vwap, edges), observed=False).room.mean()
    imputed = known.dm01 * pd.cut(known.vwap, edges).map(mapping).astype(float)
    out.append(dict(date=day, side=side, stocks=len(known),
                    dm03_vs_dm01=rank_corr(known.dm03, known.dm01),
                    dm04_vs_dm01=rank_corr(g.dm04, g.dm01), masked_dm04_vs_dm01=rank_corr(g.dm04_masked, g.dm01),
                    room_share_vs_price=rank_corr(known.room, known.vwap),
                    dm03_vs_price_imputed=rank_corr(known.dm03, imputed),
                    room_share_p10=known.room.quantile(.1), room_share_p90=known.room.quantile(.9)))
print(pd.DataFrame(out).round(3).to_string(index=False))
