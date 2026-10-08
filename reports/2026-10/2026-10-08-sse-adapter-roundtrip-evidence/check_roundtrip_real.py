"""Round trip real SZSE stock-days (production columns) and reconcile with the 2026-10-07 masking."""
from __future__ import annotations

import json
import sys
import time

import numpy as np
import pandas as pd

from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
from algobench.paths import ensure_reuse_paths
from algobench.sse_visibility_mask import mask_tables
from algobench.szse_sse_roundtrip import roundtrip_tables

ensure_reuse_paths()
from snapshot.io import iter_table_by_code  # noqa: E402
from snapshot.query_plan import QueryPlan  # noqa: E402

day, codes = sys.argv[1], sys.argv[2].split(",")
spec = load_formal_evaluation_specs("因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
window = spec.factor_windows["open5m_v1"]
summary = dict(day=day, stocks=0, failed=[], attr_mismatch=0, orders=0, trades_equal=0)
for code in codes:
    plan = QueryPlan.create(day, (code,), data_time_upper_bound=day + " 09:35:00")
    tables = {}
    for spec_ in plan.specs():
        frames = [f for stock, f in iter_table_by_code(spec_) if stock == code]
        tables[spec_.table] = pd.concat(frames, ignore_index=True)[list(FORMAL_L2_COLUMNS_BY_TABLE[spec_.table])]
    o, t, c = tables["order"], tables["trade"], tables["cancel"]
    started = time.perf_counter()
    try:
        ro, rt, rc, stats = roundtrip_tables(o, t, c, window_spec=window)
    except Exception as error:
        summary["failed"].append(dict(code=code, error=f"{type(error).__name__}: {error}"[:300]))
        continue
    mo, mt, mc, _ = mask_tables(o, t, c)
    a = ro.set_index("order_id")[["qty", "price"]]
    b = mo.set_index("order_id")[["qty", "price"]].astype(float).reindex(a.index)
    kinds = mo.set_index("order_id").ord_type.reindex(a.index).map(lambda v: v.decode() if isinstance(v, bytes) else str(v))
    differ = ~(np.isclose(a.qty, b.qty) & np.isclose(a.price.astype(float), b.price)) & kinds.ne("U")
    summary["stocks"] += 1
    summary["orders"] += len(a)
    summary["attr_mismatch"] += int(differ.sum())
    summary["trades_equal"] += int(rt[["bid_id", "ask_id", "qty"]].values.tolist() == mt.sort_values("seq")[["bid_id", "ask_id", "qty"]].values.tolist())
    print(json.dumps(dict(code=code, seconds=round(time.perf_counter() - started, 2), entries=len(a), mismatched=int(differ.sum()),
                          missing_in_mask=int(b.qty.isna().sum()), **{k: v for k, v in stats.items() if not k.startswith("adapter_c")}),
                     default=str), flush=True)
print(json.dumps(summary, default=str))
