"""完整响应动作编码的合成诊断，包含撤单和替换动作。"""
import cProfile
import hashlib
import json
import os
from pathlib import Path
import pstats
import statistics
import sys
import time

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "因子/algobench/src"))
import numpy as np
import pandas as pd
from algobench.formal_response_templates import build_response_action_table


def inputs(size=20000):
    ids = np.arange(size, dtype=np.int64) + 1
    seq = ids * 3
    start = pd.Timestamp("2026-01-13 09:30:00")
    ts = start + pd.to_timedelta(seq, unit="ms")
    side = np.where(ids % 2, "B", "S")
    lifecycle = pd.DataFrame(dict(order_id=ids, submit_seq=seq, submit_ts=ts, side=side,
        ord_type=np.where(ids % 11, "L", "M"), effective_price_tick_pre=10000 + ids % 20,
        terminal_seq=seq + 100, cancel_events=[[
            dict(seq=int(s + 20), ts=t + pd.Timedelta(milliseconds=20), qty=50., remaining_before=100.)
        ] if i % 3 else [] for i, s, t in zip(ids, seq, ts)]))
    prestate = pd.DataFrame(dict(action_order_id=ids, event_leg="order", best_ask_tick_pre=10020.,
        best_bid_tick_pre=10000., qty_ahead_pre=100.))
    old = np.tile(ids[:-2], 2)
    new = old + 2
    edges = pd.DataFrame(dict(cancel_order_id=old, replacement_order_id=new, side=side[new-1],
        replacement_submit_seq=seq[new-1], replacement_submit_ts=ts[new-1],
        abs_delta_t_seconds=.03, abs_delta_event_count=2., replacement_submit_qty=100.,
        cancel_remaining_before=100., directed_price_change_ticks=np.where(old % 2, 2., -2.),
        abs_log_qty_ratio_residual=0.))
    return lifecycle, prestate, edges


if __name__ == "__main__":
    arguments = inputs()
    kwargs = dict(theta_wall_seconds=1., theta_events=10., theta_qty=.3, encoded_only=True)
    samples = []
    for iteration in range(4):
        started = time.perf_counter()
        actual = build_response_action_table(*arguments, **kwargs)
        if iteration:
            samples.append(time.perf_counter() - started)
    profile = cProfile.Profile()
    profile.runcall(build_response_action_table, *arguments, **kwargs)
    stats = pstats.Stats(profile)
    rows = []
    for (filename, line, function), (primitive, calls, own, cumulative, callers) in stats.stats.items():
        rows.append(dict(file=filename, line=line, function=function, calls=calls,
            self_seconds=own, cumulative_seconds=cumulative))
    identities = [hashlib.sha256(value.tobytes()).hexdigest() for value in actual.action_arrays]
    result = dict(scope="complete synthetic action preparation", rows=len(actual), seconds=samples,
        median_seconds=statistics.median(samples), numeric_identities=identities,
        functions=sorted(rows, key=lambda row:-row["cumulative_seconds"])[:80])
    Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({key:result[key] for key in ("rows", "seconds", "median_seconds")}))
