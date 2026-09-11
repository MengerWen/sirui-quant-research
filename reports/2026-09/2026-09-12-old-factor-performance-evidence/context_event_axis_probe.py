"""完整合成事件轴和撤单价格关联的耗时与数值身份。"""
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "因子/algobench/src"))
import numpy as np
import pandas as pd
from algobench.formal_contexts import _build_event_axis
from algobench.algorithm_purpose_factors import _cancel_price_association


def inputs(count=200000):
    index = np.arange(count, dtype=np.int64)
    times = pd.Timestamp("2026-01-13 09:30:00") + pd.to_timedelta(index, unit="ms")
    events = pd.DataFrame(dict(event_pos=index, seq=index + 1, ts=times,
        event_leg=np.where(index % 3 == 0, "cancel", np.where(index % 3 == 1, "trade_buy", "order")),
        action_order_id=index + 2**54, action_side=np.where(index % 2, "B", "S"),
        price_tick=10000. + index % 10, spread_ticks_pre=2.,
        microprice_tick_pre=10000.5 + np.sin(index / 100.),
        best_bid_tick_pre=10000. + index // 11 % 10, best_ask_tick_pre=10002. + index // 13 % 10,
        best_bid_qty_pre=1000. + index % 17, best_ask_qty_pre=900. + index % 19,
        last_trade_direction_pre=np.where(index % 2, 1., -1.)))
    for name in ("bid_prices_topn_pre", "bid_qty_topn_pre", "ask_prices_topn_pre", "ask_qty_topn_pre"):
        events[name] = [[100., 90., 80., 70., 60.]] * count
    for i in range(20):
        events[f"unrelated_{i}"] = index % (i + 1)
    selected = index[::3]
    lifecycle = pd.DataFrame(dict(order_id=selected + 2**54, first_cancel_seq=selected + 1,
        first_cancel_ts=times[selected]))
    impacts = pd.DataFrame(dict(shock_event_pos=index[::19], volatility_jump_strength=(index[::19] % 7) / 7.))
    return events, lifecycle, impacts


if __name__ == "__main__":
    events, lifecycle, impacts = inputs()
    result = dict(rows=len(events), cancellation_orders=len(lifecycle), scope="complete synthetic event axis and cancellation association")
    for name, fn in (("axis", lambda: _build_event_axis(events, impacts)),
                     ("cancel", lambda: _cancel_price_association(lifecycle, events, tick_size=1.))):
        samples = []
        for _ in range(3):
            started = time.perf_counter()
            value = fn()
            samples.append(time.perf_counter() - started)
        arrays = value if isinstance(value, tuple) else tuple(v for key, v in vars(value).items()
            if isinstance(v, np.ndarray) and key not in ("trade_mask", "trade_sign"))
        result[name] = dict(seconds=samples, median_seconds=statistics.median(samples),
            identities=[hashlib.sha256(array.tobytes()).hexdigest() for array in arrays])
    Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
