"""Show the source context of a round-trip failure for one SZSE stock-day."""
from __future__ import annotations

import sys

import pandas as pd

from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
from algobench.paths import ensure_reuse_paths
from algobench.szse_sse_roundtrip import _text, szse_to_sse_publication

ensure_reuse_paths()
from snapshot.io import iter_table_by_code  # noqa: E402
from snapshot.query_plan import QueryPlan  # noqa: E402

day, code, oid = sys.argv[1], sys.argv[2], int(sys.argv[3])
plan = QueryPlan.create(day, (code,), data_time_upper_bound=day + " 09:35:00")
tables = {}
for spec in plan.specs():
    frames = [f for stock, f in iter_table_by_code(spec) if stock == code]
    tables[spec.table] = pd.concat(frames, ignore_index=True)[list(FORMAL_L2_COLUMNS_BY_TABLE[spec.table])]
o, t, c = tables["order"], tables["trade"], tables["cancel"]
row = o.loc[o.order_id.eq(oid)]
print("source order:\n", row.assign(ord_type=_text(row.ord_type)).to_string())
hits = t.loc[t.bid_id.eq(oid) | t.ask_id.eq(oid)]
print("trades on it:\n", hits.to_string())
side = _text(row.side).iloc[0]
price = float(row.price.iloc[0])
first = hits.seq.min()
window = t.loc[(t.seq >= first - 40) & (t.seq <= first + 5)]
print("trades around its first fill:\n", window.to_string())
same = o.loc[_text(o.side).eq(side) & o.seq.lt(first)]
print("own-side orders priced better than it before that fill:",
      int((same.price.astype(float) > price).sum() if side == "B" else (same.price.astype(float) < price).sum()))
print("ord_type counts:", _text(o.ord_type).value_counts().to_dict())
po, pt, pc, stats, _ = szse_to_sse_publication(o, t, c)
print("publication stats:", stats)
print("publication rows for the order:\n", po.loc[po.order_id.eq(oid)].to_string())
