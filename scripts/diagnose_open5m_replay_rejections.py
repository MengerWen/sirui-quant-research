"""在服务器内存中核对拒绝来源，只保存汇总诊断和不可逆身份。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
import gc
import hashlib
import json
import multiprocessing
from pathlib import Path
import subprocess
import time

import _bootstrap  # noqa: F401
import pandas as pd

from algobench.config import load_config
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_reference import load_formal_universe
from algobench.replay_options import ReplayOptions, validate_replay_plan
from algobench.szse_replay import ChannelClosureEvidence, ReplayPlan
from certify_native_replay_foundation import raw_ledger
from run_open5m_kernel_calibration_szse_history import (
    build_calibration_event_block, build_calibration_query_plan,
)
from snapshot.query_plan import iter_raw_day_by_code


_INPUTS = {}
_CLOSURES = None


def verdict(plan, replay_options=None):
    try:
        validate_replay_plan(replay_options or ReplayOptions.corrected(), plan)
        return {"accepted": True, "error": None}
    except ValueError as exc:
        return {"accepted": False, "error": str(exc)}


def source_price_hypothesis(price, side, opposite_prices, execution_prices):
    """只检验源价格作为约束的数值可行性，不为字段补充未证实语义。"""
    tick = int(round(float(price)*10000))
    executions = [int(round(float(value)*10000)) for value in execution_prices]
    allows = (lambda value: value <= tick) if side == 'B' else (lambda value: value >= tick)
    return dict(source_price_positive=tick > 0,
        equals_opposite_best=bool(opposite_prices and tick == opposite_prices[0]),
        equals_every_execution_price=bool(executions and all(value == tick for value in executions)),
        would_allow_all_observed_fills=bool(tick > 0 and executions and all(allows(value) for value in executions)),
        would_block_next_opposite_level=bool(tick > 0 and len(opposite_prices) > 1 and not allows(opposite_prices[1])),
        used_for_classification=False)


def classification_evidence(source, plan, events):
    """用独立前缀数量账本和原生参考簿核对规则矛盾，输出布尔证据。"""
    from collections import defaultdict
    from snapshot.replay.szse import SZSEReplayBook
    from snapshot.snapshot import apply_native_snapshot_event
    targets = {oid for oid, row in plan.classifications.items()
        if row.label in ('R_b', 'R_c', 'immediate_no_residual')}
    if not targets:
        return []
    book = SZSEReplayBook(plan, validate=True, sample_limit=0)
    result = []
    for event in events.itertuples(index=False):
        if event.etype == 'order' and int(event.order_id) in targets:
            oid = int(event.order_id)
            meta = plan.orders[oid]
            prefix = tuple(frame.loc[frame.seq.lt(event.seq)] for frame in source)
            ledger, live = raw_ledger(prefix)
            expected = {'B': defaultdict(int), 'S': defaultdict(int)}
            native_limits = {'B': defaultdict(int), 'S': defaultdict(int)}
            nonlimit_live = Counter()
            for other, qty in live.items():
                if qty <= 0:
                    continue
                order = plan.orders[int(other)]
                if order.ord_type == 'L':
                    native_limits[order.side][int(round(float(order.price)*10000))] += int(qty)
                else:
                    nonlimit_live[order.side] += 1
                row = plan.classifications[int(other)]
                if row.automatic or not row.has_visible_add:
                    continue
                price = (plan.market_prices.get(int(other), 0) if order.ord_type == 'M'
                    else int(row.resting_price_tick))
                expected[order.side][price] += int(qty)
            equal = True
            for side in ('B', 'S'):
                prices, quantities = book.depth(side)
                equal &= dict(zip(prices, quantities)) == dict(expected[side])
            opposite = 'S' if meta.side == 'B' else 'B'
            prices, quantities = book.depth(opposite)
            fills = source[1].loc[source[1].seq.gt(meta.seq) & source[1].seq.le(meta.initial_end_seq)]
            cancels = source[2].loc[source[2].order_id.eq(oid)].sort_values('seq')
            first = cancels.iloc[0] if len(cancels) else None
            result.append({'label': plan.classifications[oid].label,
                'source_price_hypothesis': source_price_hypothesis(meta.price, meta.side, prices, fills.price),
                'native_reference_prefix_invariants_passed': not book.counts,
                'independent_prefix_ledger_known_nonnegative': not ledger['unknown_references'] and not ledger['negative_remaining_orders'],
                'independent_full_depth_equal': bool(equal), 'market_source_type': meta.ord_type == 'M',
                'opposite_live_nonlimit_orders': nonlimit_live[opposite],
                'native_limit_opposite_depth_equal': dict(native_limits[opposite]) == dict(zip(prices, quantities)),
                'single_execution_level': int(meta.initial_levels) == 1,
                'initial_block_contiguous': bool(meta.initial_block_contiguous),
                'opposite_single_level': len(prices) == 1,
                'opposite_multiple_levels': len(prices) > 1,
                'first_level_fully_executed': bool(quantities and int(meta.initial_quantity) == quantities[0]),
                'executions_at_opposite_best': bool(prices and len(fills) and fills.price.eq(prices[0]/10000.).all()),
                'cancel_native_adjacent': first is not None and int(first.seq) == int(meta.initial_end_seq)+1,
                'cancel_same_timestamp': first is not None and pd.Timestamp(first.data_time) == pd.Timestamp(meta.initial_end_time),
                'cancel_full_remainder': first is not None and int(first.qty) == int(meta.qty)-int(meta.initial_quantity)})
            targets.remove(oid)
            if not targets:
                break
        apply_native_snapshot_event(book, event)
    return result


def diagnose_source(day, code, source, closures, *, replay_options=None):
    begin, cpu = time.perf_counter(), time.process_time()
    options = replay_options or ReplayOptions.corrected()
    construction = dict(cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure)
    ledger, _ = raw_ledger(source)
    plan = ReplayPlan.from_tables(*source, day=day, **construction)
    block = build_calibration_event_block(*source, date=day, code=code, include_preopen_context=True)
    canonical = ReplayPlan.from_events(block.frame, **construction)
    if plan.source_identity != canonical.source_identity or plan.classifications != canonical.classifications:
        raise ValueError("规范化改变了回放身份或分类")
    closed = plan.with_channel_closures(closures)
    flags = Counter(row.label for row in plan.classifications.values() if row.uncertain or row.ambiguous)
    terminal = [row for row in plan.classifications.values() if row.terminal_incomplete]
    unclosed = [row for row in closed.classifications.values() if row.terminal_incomplete]
    return {"date": day, "code": code, "input_rows": sum(map(len, source)),
        "source_identity": plan.source_identity, "canonical_identity_equal": True,
        "replay_options": options.metadata(),
        "raw_ledger": ledger, "before": verdict(plan, options), "with_channel_evidence": verdict(closed, options),
        "classification_labels": dict(flags), "terminal_before": len(terminal),
        "classification_evidence": classification_evidence(source, plan, block.frame),
        "terminal_after": len(unclosed), "closure_diagnostics": closed.closure_diagnostics,
        "terminal_types": dict(Counter(plan.orders[row.order_id].ord_type for row in terminal)),
        "unclosed_types": dict(Counter(plan.orders[row.order_id].ord_type for row in unclosed)),
        "wall_seconds": time.perf_counter()-begin, "cpu_seconds": time.process_time()-cpu}


def validate_classification_evidence(diagnosis):
    """核对原始数量账本和前缀参考簿，保持分类与准入决定分离。"""
    ledger = diagnosis['raw_ledger']
    if any(ledger[key] for key in ('duplicate_order_ids', 'unknown_references', 'negative_remaining_orders')):
        raise ValueError('independent quantity ledger is inconsistent')
    if ledger['submitted_quantity'] != sum(ledger[key] for key in (
        'executed_legs_quantity', 'cancelled_quantity', 'remaining_quantity')):
        raise ValueError('independent quantity conservation failed')
    checks = ('native_reference_prefix_invariants_passed', 'independent_prefix_ledger_known_nonnegative',
        'independent_full_depth_equal', 'native_limit_opposite_depth_equal',
        'cancel_native_adjacent', 'cancel_same_timestamp', 'cancel_full_remainder')
    evidence = diagnosis['classification_evidence']
    if not diagnosis['canonical_identity_equal'] or diagnosis['terminal_after'] or not evidence:
        raise ValueError('classification evidence is not independently closed and normalized')
    if not all(all(row[key] for key in checks) for row in evidence):
        raise ValueError('classification evidence differs from independent reference book')


def _worker(key):
    day, code = key
    return diagnose_source(day, code, _INPUTS[code], _CLOSURES)


def run(args):
    global _INPUTS, _CLOSURES
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != args.expected_revision or not 1 <= args.workers <= 12:
        raise ValueError("诊断提交或进程数不符合准入")
    resources = observe_scope_resources()
    previous = json.loads(args.rejections.read_text(encoding="utf-8"))
    cfg = load_config(args.config)
    args.output_root.mkdir(parents=True, exist_ok=False)
    result = {"business_revision": revision, "scientific_code": scientific_code_identity(),
        "rejections_file_sha256": hashlib.sha256(args.rejections.read_bytes()).hexdigest(),
        "raw_data_persisted": False, "future_messages_read": False,
        "closure_evidence_scope": ("classification-only rejected stock input" if args.classification_only else
            "complete point-in-time stock universe before exclusive 09:35 cutoff"),
        "scope_resources": resources, "days": []}
    for day in args.date:
        begin = time.perf_counter()
        wanted = next(row for row in previous["days"] if row["date"] == day)
        codes = sorted(load_formal_universe(cfg, (day,)).code.astype(str).str.zfill(6).unique())
        targets = sorted(row["code"] for row in wanted["rejected"])
        if args.classification_only:
            targets = sorted(row["code"] for row in wanted["rejected"] if 'uncertain or ambiguous' in row['error'])
            if not targets:
                raise ValueError("当日没有已知类型拒绝可供核对")
        if not set(targets) <= set(codes):
            raise ValueError("拒绝清单不属于当日原股票池")
        query = build_calibration_query_plan(day, targets if args.classification_only else codes, include_preopen_context=True)
        parts, telemetry = [], []
        def measured(row):
            telemetry.append(asdict(row))
            if sum(row.get('query_count', 1) for row in telemetry) > args.max_sql:
                raise ValueError("诊断查询数超过准入")
            if sum(row['bytes_read'] for row in telemetry) > args.max_returned_bytes:
                raise ValueError("诊断返回字节超过准入")
        for item in iter_raw_day_by_code(query, arrow_threads=4, telemetry_sink=measured):
            source = (item.order, item.trade, item.cancel)
            parts.append(source)
            if item.code in targets:
                _INPUTS[item.code] = source
        read_seconds = time.perf_counter()-begin
        if set(_INPUTS) != set(targets):
            raise ValueError("拒绝股票日输入不完整")
        tables = tuple(pd.concat([source[i] for source in parts if len(source[i])], ignore_index=True) for i in range(3))
        del parts
        _CLOSURES = ChannelClosureEvidence.from_tables(*tables, cutoff=day+" 09:35:00", start=day+" 09:30:00")
        rows = sum(map(len, tables))
        del tables
        gc.collect()
        with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context("fork")) as pool:
            records = list(pool.map(_worker, [(day, code) for code in targets]))
        receipt = {"date": day, "expected_stocks": len(codes), "diagnosed_stocks": len(records),
            "queried_stocks": len(targets) if args.classification_only else len(codes),
            "channel_input_rows": rows, "channel_evidence": _CLOSURES.source_diagnostics,
            "read_seconds": read_seconds, "wall_seconds": time.perf_counter()-begin,
            "queries": telemetry, "records": records}
        result["days"].append(receipt)
        (args.output_root/"result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
        print(json.dumps({"date": day, "diagnosed_stocks": len(records),
            "accepted_with_evidence": sum(row["with_channel_evidence"]["accepted"] for row in records),
            "remaining_labels": dict(Counter(label for row in records for label in row["classification_labels"]))}), flush=True)
        _INPUTS, _CLOSURES = {}, None
        gc.collect()
    return 0


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "rejections", "output-root"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--date", action="append", required=True)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--max-sql", type=int, default=160)
    parser.add_argument("--max-returned-bytes", type=int, default=16*1024**3)
    parser.add_argument("--classification-only", action="store_true")
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(run(parse_args()))
