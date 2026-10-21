"""核对认证缓存内订单引用覆盖；只保存计数与合同诊断。"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import os

import numpy as np
import pandas as pd

import run_sse_visible_substitution as source
from algobench.audits.visible_factors import save_receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codes', nargs='+', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get('USER') != 'wenjie':
        parser.error('只能在 wenjie 执行')
    common = source.common
    identity = common.prepare(codes=args.codes)
    rows = []
    for code in args.codes:
        raw, _, plan, facts, _ = source.stock_inputs(code)
        order, trade, cancel = raw
        ids = set(order.order_id)
        unknown_bid, unknown_ask = ~trade.bid_id.isin(ids), ~trade.ask_id.isin(ids)
        unknown = unknown_bid | unknown_ask
        inside = pd.to_datetime(trade.data_time).between(common.DAY+' 09:30:00', common.DAY+' 09:35:00', inclusive='left')
        diagnostics = {k: v for k, v in plan.diagnostics.items()
                       if isinstance(v, (str, bool, int, float, np.integer, np.floating))}
        row = dict(code=code, source_rows=dict(order=len(order), trade=len(trade), cancel=len(cancel)),
            source_order_types=dict(Counter(order.ord_type.astype(str))),
            unknown_trade_rows=int(unknown.sum()), unknown_bid_legs=int(unknown_bid.sum()),
            unknown_ask_legs=int(unknown_ask.sum()), unknown_trade_rows_in_window=int((unknown & inside).sum()),
            window_trade_rows=int(inside.sum()), public_orders=len(facts),
            positive_published_quantity=int(facts.quantity.sum()), plan=diagnostics,
            raw_data_saved=False)
        rows.append(row)
    save_receipt(args.output, dict(identity=identity, replay=source.REPLAY.metadata(), records=rows,
        closure_evidence_used_for_business=False, new_queries=0, persisted_raw_rows=0))
    print(str(args.output), flush=True)


if __name__ == '__main__':
    main()
