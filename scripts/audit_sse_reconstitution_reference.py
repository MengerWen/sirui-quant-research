"""在公司数据上核验上交所委托还原规则，仅保存汇总证据。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time

from audit_sse_factor_inputs import (
    ROOT, WINDOW, TABLE_COLUMNS, QueryPlan, build_event_stream,
    iter_table_by_code, np, pd, reconstruct_sse_orders, summarize, validate_date,
)


def lifecycle_counts(events, day):
    """全天只用于检查发布结构，不能回填开盘五分钟的因子输入。"""
    if events.channel_no.nunique() != 1 or events.seq.duplicated().any():
        raise ValueError("核验要求单通道且原始序号唯一")
    adds = events.loc[events.etype.eq("order"),
                      ["order_id", "seq", "qty", "ts", "ord_type"]].copy()
    if adds.order_id.duplicated().any():
        raise ValueError("同一委托存在重复新增消息")
    adds = adds.rename(columns={"seq": "add_seq", "qty": "residual_qty", "ts": "add_ts"})
    adds["add_seq"] = adds.add_seq.astype("Int64")
    trades = events.loc[events.etype.eq("trade")].copy()
    cancels = events.loc[events.etype.eq("cancel")].copy()
    clock = trades.ts - pd.Timestamp(day)
    continuous = ((clock >= pd.Timedelta("09:30:00")) & (clock < pd.Timedelta("11:30:00"))) | (
        (clock >= pd.Timedelta("13:00:00")) & (clock < pd.Timedelta("14:57:00")))
    active = trades.loc[continuous & trades.side.isin(["B", "S"])].copy()
    active["order_id"] = np.where(active.side.eq("B"), active.bid_id, active.ask_id)
    active = active.merge(adds[["order_id", "add_seq"]], on="order_id", how="left", validate="many_to_one")
    initial = active.loc[active.add_seq.isna() | active.seq.lt(active.add_seq).fillna(False)]
    initial_groups = initial.groupby("order_id").agg(
        initial_qty=("qty", "sum"), first_trade_ts=("ts", "min"), last_trade_ts=("ts", "max"),
        first_trade_seq=("seq", "min"), last_trade_seq=("seq", "max"), initial_messages=("seq", "size"))
    residual_orders = adds.merge(initial_groups, on="order_id", how="inner", validate="one_to_one")
    legs = pd.concat([trades[["seq", "ts", "qty", name]].rename(columns={name: "order_id"})
                      for name in ("bid_id", "ask_id")], ignore_index=True)
    legs = legs.merge(adds[["order_id", "add_seq"]], on="order_id", how="left", validate="many_to_one")
    later = legs.loc[legs.seq.gt(legs.add_seq).fillna(False)]
    later_qty = later.groupby("order_id").qty.sum()
    residual_later = later_qty.reindex(residual_orders.order_id).fillna(0)
    pure_ids = initial_groups.index.difference(adds.order_id)
    unmatched_legs = legs.loc[legs.add_seq.isna()]
    unmatched_cancels = cancels.loc[~cancels.order_id.isin(adds.order_id)]
    start, cutoff = pd.Timestamp(day + " 09:30:00"), pd.Timestamp(day + " 09:35:00")
    prefix_initial = initial.loc[(initial.ts >= start) & (initial.ts < cutoff)]
    prefix_active_ids = pd.Index(prefix_initial.order_id.unique())
    before_add_ids = adds.loc[adds.add_ts < cutoff, "order_id"]
    prefix_pure_ids = prefix_active_ids.difference(before_add_ids)
    cancelled = cancels.merge(adds[["order_id", "add_ts"]], on="order_id", how="left", validate="many_to_one")
    delays_ms = (cancelled.ts-cancelled.add_ts).dt.total_seconds()*1000
    within = initial_groups.loc[initial_groups.index.intersection(pure_ids)]
    same_stamp = residual_orders.add_ts.eq(residual_orders.first_trade_ts)
    return {
        "source_rows": len(events), "source_counts": events.etype.value_counts().to_dict(),
        "source_ord_type_counts": adds.ord_type.value_counts().to_dict(),
        "channels": int(events.channel_no.nunique()),
        "native_add_orders": len(adds), "initial_active_orders": len(initial_groups),
        "initial_trade_plus_residual_orders": len(residual_orders),
        "initial_trade_plus_residual_qty": int((residual_orders.initial_qty+residual_orders.residual_qty).sum()),
        "residual_add_same_timestamp_as_first_trade": int(same_stamp.sum()),
        "residual_add_later_timestamp_than_first_trade": int((residual_orders.add_ts > residual_orders.first_trade_ts).sum()),
        "residual_orders_with_subsequent_trade": int((residual_later > 0).sum()),
        "all_day_trade_plus_residual_overcount_qty": int(residual_later.sum()),
        "all_add_orders_with_subsequent_trade": len(later_qty),
        "all_add_trade_plus_residual_overcount_qty": int(later_qty.sum()),
        "execution_only_orders_full_day": len(pure_ids),
        "execution_only_observed_trade_qty": int(within.initial_qty.sum()),
        "trade_legs_without_add_or_initial_active": int((~unmatched_legs.order_id.isin(pure_ids)).sum()),
        "cancel_messages_without_any_day_add": len(unmatched_cancels),
        "execution_only_orders_with_cancel": int(unmatched_cancels.order_id.isin(pure_ids).sum()),
        "active_trade_messages_after_native_add": int((active.seq > active.add_seq).fillna(False).sum()),
        "prefix_execution_only_orders": len(prefix_pure_ids),
        "prefix_execution_only_with_later_day_add": int(prefix_pure_ids.isin(adds.order_id).sum()),
        "prefix_execution_only_with_later_day_trade": int(legs.loc[(legs.ts >= cutoff) & legs.order_id.isin(prefix_pure_ids), "order_id"].nunique()),
        "prefix_execution_only_with_later_day_cancel": int(cancels.loc[(cancels.ts >= cutoff) & cancels.order_id.isin(prefix_pure_ids), "order_id"].nunique()),
        "cancel_messages_at_same_timestamp_as_add": int(delays_ms.eq(0).sum()),
        "cancel_messages_within_10ms_of_add": int(delays_ms.between(0, 10).sum()),
        "cancel_messages_within_100ms_of_add": int(delays_ms.between(0, 100).sum()),
        "remainder_cancel_reason_identified": False,
    }


def article_example(events):
    """只比较公开文章的固定实例；输出布尔核验和汇总量。"""
    expected = [
        (984046, "trade", 1500, 62400, "S", 0, 3498889, 761962),
        (984047, "trade", 200, 62400, "S", 0, 3518857, 761962),
        (984048, "trade", 3300, 62400, "S", 0, 4871773, 761962),
        (984282, "trade", 600, 62500, "B", 0, 762134, 643170),
        (1080691, "trade", 100, 62300, "S", 0, 662278, 829709),
        (1080692, "trade", 200, 62300, "S", 0, 790177, 829709),
        (1080693, "order", 81600, 62300, "S", 829709, 0, 0),
        (1081213, "trade", 300, 62300, "B", 0, 830111, 829709),
    ]
    columns = ["seq", "etype", "qty", "price_tick", "side", "order_id", "bid_id", "ask_id"]
    actual = set(events.loc[events.seq.isin([r[0] for r in expected]), columns].itertuples(index=False, name=None))
    selected = events.loc[events.seq.isin([r[0] for r in expected])]
    return dict(expected_public_rows=len(expected), matched_public_rows=sum(row in actual for row in expected),
                all_public_fields_match=all(row in actual for row in expected),
                matching_timestamps=bool(len(selected)==8 and selected.loc[selected.seq.lt(1000000), "ts"].eq(pd.Timestamp("2024-10-09 09:30:02.710")).all()
                                         and selected.loc[selected.seq.gt(1000000), "ts"].eq(pd.Timestamp("2024-10-09 09:30:09.280")).all()),
                correct_partial_original_qty=81900, article_slice_all_trade_plus_residual_qty=82200,
                retaining_both_full_and_residual_add_excess_qty=81600)


def prefix_price_candidates(events):
    replay = reconstruct_sse_orders(events, window_spec=WINDOW)
    candidates = 0
    for order in replay.evidence_orders():
        if order.native_add_seq is not None or not order.initial_trades:
            continue
        prices, quantities = order.pre_ask if order.side == "B" else order.pre_bid
        if len(prices) < 2 or len(quantities) < 2 or min(prices[:2]) <= 0:
            continue
        if sum(t[2] for t in order.initial_trades) == quantities[0] and all(t[3] == prices[0] for t in order.initial_trades):
            candidates += 1
    return dict(execution_only_best_level_exact_observed_qty_candidates=candidates,
                meaning="仅说明存在需核验原始价格的订单；未把成交价填成原始限价")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", required=True, help="YYYY-MM-DD:600000")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("输出路径必须未存在")
    cases = []
    for case in args.case:
        day, code = case.split(":")
        validate_date(day)
        if len(code) != 6 or not code.isdigit() or not code.startswith("6"):
            parser.error("仅支持沪市六位股票代码")
        cases.append((day, code))
    if len(set(cases)) != len(cases):
        parser.error("样本不能重复")
    results, queries = [], []
    started = time.perf_counter()
    for day, code in cases:
        tables = {}
        for spec in QueryPlan.create(day, (code,)).specs():
            frames = [frame for stock, frame in iter_table_by_code(spec) if stock == code]
            tables[spec.table] = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=TABLE_COLUMNS[spec.table])
            queries.append(dict(date=day, code=code, table=spec.table, rows=len(tables[spec.table])))
        events = build_event_stream(*(tables[name] for name in ("order", "trade", "cancel"))).rename(columns={"evtype": "etype", "price_i": "price_tick"})
        result = dict(date=day, code=code)
        if events.empty:
            result["status"] = "no_source_rows"
        else:
            result["full_day_publication_structure"] = lifecycle_counts(events, day)
            prefix = events.loc[events.ts < pd.Timestamp(day+" 09:35:00")].copy()
            result["causal_prefix_factor_audit"] = summarize(prefix, day=day, code=code)
            result["prefix_price_candidates"] = prefix_price_candidates(prefix)
            if (day, code) == ("2024-10-09", "600125"):
                result["article_example"] = article_example(events)
            result["status"] = "audited"
        results.append(result)
        print(json.dumps(result, ensure_ascii=True, default=lambda value: value.item()), flush=True)
    payload = dict(revision=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                   script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   source="company_Doris_L2_via_snapshot_gateway", raw_rows_written=0,
                   full_day_usage="publication_structure_only", factor_cutoff="09:35:00_exclusive",
                   source_queries=queries, cases=results, elapsed_seconds=time.perf_counter()-started)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, default=lambda value: value.item())
        handle.write("\n")


if __name__ == "__main__":
    main()
