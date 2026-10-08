"""Synthetic SZSE day: the round trip must reproduce the 2026-10-07 masking rules."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for sub in ("因子/algobench/src", "因子/lowlat/src", "lv2_snapshot_workspace/src"):
    sys.path.insert(0, str(REPO / sub))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "reports/2026-10/2026-10-07-old-factor-sse-visibility-evidence"))

import pandas as pd

from algobench.cancel_phase_panel import WINDOW
from sse_visibility_mask import mask_tables
from szse_sse_roundtrip import roundtrip_tables

D = "2026-06-30"
T = lambda t: pd.Timestamp(f"{D} {t}")
O, TR, C = [], [], []


def order(seq, t, oid, side, qty, price, kind="L"):
    O.append(dict(seq=seq, channel_no=2011, code="000001", qty=qty, price=price, data_time=T(t), received_time=T(t),
                  side=side, order_id=oid, ord_type=kind))


def trade(seq, t, bid, ask, qty, price):
    TR.append(dict(seq=seq, channel_no=2011, code="000001", qty=qty, price=price, data_time=T(t), received_time=T(t),
                   side="", bid_id=bid, ask_id=ask))


def cancel(seq, t, oid, side, qty):
    C.append(dict(seq=seq, channel_no=2011, code="000001", qty=qty, data_time=T(t), received_time=T(t),
                  side=side, order_id=oid))


order(10, "09:15:00", 1, "B", 500, 9.99); order(13, "09:15:00", 2, "S", 600, 10.00)
order(16, "09:15:01", 3, "S", 2000, 10.01); order(19, "09:15:02", 4, "S", 1000, 10.02)
order(22, "09:16:00", 5, "B", 100, 10.00)
trade(40, "09:25:00", 5, 2, 100, 10.00)                                          # call auction
order(60, "09:30:00", 10, "B", 500, 10.00); trade(61, "09:30:00", 10, 2, 500, 10.00)   # empties level
order(70, "09:30:01", 11, "B", 2500, 10.02)
trade(71, "09:30:01", 11, 3, 2000, 10.01); trade(72, "09:30:01", 11, 4, 500, 10.02)    # two levels
order(80, "09:30:02", 12, "B", 800, 10.02); trade(81, "09:30:02", 12, 4, 500, 10.02)   # residual 300
order(90, "09:30:03", 13, "B", 200, 0.0, "M"); cancel(91, "09:30:03", 13, "B", 200)   # zero-fill market
order(100, "09:30:04", 14, "S", 1000, 10.05)
cancel(105, "09:30:05", 12, "B", 100)
order(110, "09:30:06", 15, "B", 1500, 0.0, "M"); trade(111, "09:30:06", 15, 14, 1000, 10.05)
cancel(112, "09:30:06", 15, "B", 500)                                            # hidden IOC remainder
order(120, "09:30:07", 16, "B", 300, 0.0, "U")                                   # own best 10.02
order(130, "09:30:08", 17, "S", 400, 10.02)
trade(131, "09:30:08", 12, 17, 200, 10.02); trade(132, "09:30:08", 16, 17, 200, 10.02)

o, t, c = pd.DataFrame(O), pd.DataFrame(TR), pd.DataFrame(C)
ro, rt, rc, stats = roundtrip_tables(o, t, c, window_spec=WINDOW)
mo, mt, mc, mstats = mask_tables(o, t, c)
print("stats", stats)
key = ["order_id", "side", "qty", "price", "ord_type"]
rk, mk = ro[key + ["seq"]].set_index("order_id"), mo[key + ["seq"]].set_index("order_id")
both = rk.join(mk, lsuffix="_rt", rsuffix="_mask", how="outer")
print(both.to_string())
print("trades rt", rt[["seq", "bid_id", "ask_id", "qty", "price"]].values.tolist())
print("trades mk", mt[["seq", "bid_id", "ask_id", "qty", "price"]].values.tolist())
print("cancels rt", rc[["seq", "order_id", "qty"]].values.tolist())
print("cancels mk", mc[["seq", "order_id", "qty"]].values.tolist())
# Attributes must agree except the own-best order, which SSE shows as a limit at its resting price.
diff = both.loc[[i for i in both.index if i != 16]]
for col in ("qty", "price", "side"):
    assert (diff[f"{col}_rt"] == diff[f"{col}_mask"]).all(), col
assert (diff.ord_type_rt == "L").all()
assert both.loc[16, "price_rt"] == 10.02 and both.loc[16, "ord_type_rt"] == "L"
assert rt[["bid_id", "ask_id", "qty", "price"]].values.tolist() == mt[["bid_id", "ask_id", "qty", "price"]].values.tolist()
assert rc[["order_id", "qty"]].values.tolist() == mc[["order_id", "qty"]].values.tolist()
# Sequence: identical until the first removed slot (zero-fill market order at 90).
early = both.loc[[1, 2, 3, 4, 5, 10, 11, 12]]
assert (early.seq_rt == early.seq_mask).all(), early
print("round trip matches masking rules")

# Production extraction: no received_time, string columns may arrive as bytes.
enc = lambda f, cols: f.drop(columns="received_time").assign(**{c: f[c].map(lambda v: str(v).encode()) for c in cols})
po, pt, pc = enc(o, ["code", "side", "ord_type"]), enc(t, ["code", "side"]), enc(c, ["code", "side"])
qo, qt, qc, _ = roundtrip_tables(po, pt, pc, window_spec=WINDOW)
assert list(qo.columns) == list(po.columns) and list(qt.columns) == list(pt.columns) and list(qc.columns) == list(pc.columns)
assert qo.code.eq(b"000001").all() and qt.side.tolist() == pt.sort_values("seq").side.tolist()
assert qo.set_index("order_id")[["qty", "price"]].equals(ro.set_index("order_id")[["qty", "price"]])
print("production-like schema round trip ok")
