"""用冻结参数核对57成员及活跃G1投影的无特殊订单退化一致。"""
from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import ROOT
from algobench.audits.visible_factors import save_receipt
from algobench.audits.visibility_reuse import DAY, LEGACY, PARAMETERS
from algobench.config import BenchConfig
from algobench.data import events_from_tables
from algobench.formal_engine import EngineConfig, FormalFactorEngine, PreregisterCatalog, load_frozen_gate_bundle
from algobench.formal_scorers import build_formal_scorer_registry
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.visible_order_flow import szse_visible_tables
from algobench.visible_candidate_policy import VisibleCandidatePolicy
from algobench.sse_visible_definitions import visible_union_inventory
from algobench.historical_baselines import load_hist_baseline_bundle
from algobench.depth_match_panel import project_depth_match_events
from algobench.depth_match_factors import aggregate_depth_match
from algobench.visible_depth_match import visible_depth_values


def synthetic_tables():
    import pandas as pd
    orders, trades, cancels = [], [], []
    seq = 0
    def order(oid, side, quantity, price, milliseconds):
        nonlocal seq
        seq += 1
        orders.append((seq, oid, side, quantity, price, 'L', stamp(milliseconds)))
    def cancel(oid, side, quantity, milliseconds):
        nonlocal seq
        seq += 1
        cancels.append((seq, oid, side, quantity, stamp(milliseconds)))
    def stamp(ms):
        return pd.Timestamp(DAY+' 09:30:00') + pd.Timedelta(milliseconds=ms)
    order(1, 'B', 100000, 9.98, -1000)
    order(2, 'S', 100000, 10.04, -999)
    for i in range(40):
        side = 'B' if i % 2 == 0 else 'S'
        opposite = 'S' if side == 'B' else 'B'
        base = i * 500
        quote, active, old, new = (100+i*4+j for j in range(4))
        hit = 10.03 if side == 'B' else 9.99
        resting = (9.99 + (i % 3)*.01) if side == 'B' else (10.03-(i%3)*.01)
        order(old, side, 1000, resting, base)
        cancel(old, side, 1000, base+5)
        order(quote, opposite, 100, hit, base+6)
        order(active, side, 1000, hit, base+7)
        seq += 1
        trades.append((seq, active if side == 'B' else quote, quote if side == 'B' else active,
            100, hit, 'N', stamp(base+7)))
        cancel(active, side, 900, base+10)
        order(new, side, 900, resting, base+11)
        cancel(new, side, 900, base+15)
    columns = (
        ['seq','order_id','side','qty','price','ord_type','data_time'],
        ['seq','bid_id','ask_id','qty','price','side','data_time'],
        ['seq','order_id','side','qty','data_time'])
    values = []
    for records, names in zip((orders,trades,cancels), columns, strict=True):
        f = pd.DataFrame(records, columns=names)
        f['channel_no'], f['code'] = 1, '000001'
        values.append(f)
    return tuple(values)


def bit_differences(left, right):
    import numpy as np
    a, b = np.asarray(left, dtype=np.float64), np.asarray(right, dtype=np.float64)
    equal = (a.view(np.uint64) == b.view(np.uint64)) | (np.isnan(a) & np.isnan(b))
    return int(np.count_nonzero(~equal))


def main():
    import pandas as pd
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--execution',choices=('memory','stream'),default='memory')
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('requires wenjie and its existing frozen parameter bundle')
    from algobench.event_prestate_accel import NUMBA_EVENT_PRESTATE_AVAILABLE
    if not NUMBA_EVENT_PRESTATE_AVAILABLE:
        raise ValueError('requires compiled replay')
    cfg = BenchConfig(raw={'runtime': {'price_scale':10000}}, path=Path(__file__),
        output_root=LEGACY/f'orig-{DAY}', lowlat_src=ROOT/'因子/lowlat/src',
        snapshot_src=ROOT/'lv2_snapshot_workspace/src', config_hash='g1-synthetic-degeneracy')
    window = load_formal_evaluation_specs(ROOT/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    gate = load_frozen_gate_bundle(PARAMETERS, window_spec=window)
    catalog = PreregisterCatalog.from_path(ROOT/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml',
        frozen_parameters_path=PARAMETERS, window_spec=window)
    config = EngineConfig(phase='score', train_artifact_mode='sufficient', pair_scoring_mode='stream',
        event_replay_mode='fused', response_execution_mode='optimized', window_spec=window,
        output_root=cfg.output_root, pair_candidate_window_seconds=gate.gate.pair_horizon_seconds,
        pair_candidate_window_events=gate.gate.event_horizon, quantity_gate_fraction=gate.gate.quantity_gate_fraction,
        limit_price_gate_ticks=gate.gate.limit_price_gate_ticks, response_lookback_seconds=gate.gate.response_lookback_seconds,
        frozen_gate_bundle_hash=gate.bundle_sha256)
    baseline_engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(), config=config)
    baselines = load_hist_baseline_bundle(cfg.output_root, date=DAY, code='000001', window_spec=window,
        required_kinds=baseline_engine.historical_baseline_kinds)
    raw = synthetic_tables()
    visible = szse_visible_tables(*raw, day=DAY, capture_price_context=True)
    policy = VisibleCandidatePolicy(visible, day=DAY, code='000001', metadata=dict(prev_close=10., limit_down=9., limit_up=11.))
    policy.pair_execution=args.execution
    if policy.pure_ids or any(visible.diagnostics['counts'].get(k,0) for k in ('Z','R_a','R_b','R_c','R_d')):
        raise ValueError('synthetic contract contains a special order')
    events = events_from_tables(*raw, cfg, continuous_only=False, passthrough_vendor_side=True)
    started = time.perf_counter()
    original = baseline_engine.run_stock_day(events, date=DAY, code='000001', historical_baselines=baselines)
    with policy.activate():
        changed_events = events_from_tables(policy.replay_order(visible.order), visible.trade, visible.cancel, cfg,
            continuous_only=False, passthrough_vendor_side=True)
        changed = baseline_engine.run_stock_day(changed_events, date=DAY, code='000001', historical_baselines=baselines)
    original_depth, _ = aggregate_depth_match(project_depth_match_events(events))
    changed_depth, _ = visible_depth_values(changed_events, visible)
    for column, value in changed_depth.items():
        original.row[column] = original_depth[column]
        changed.row[column] = value
    reference = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-visible-g1-v2-definitions.csv')
    columns = [c for c in reference.column if c in original.row]
    if len(columns) != 270:
        raise ValueError('degeneracy inventory must include all 270 active G1 columns')
    mismatches = [c for c in columns if bit_differences(original.row[c], changed.row[c])]
    # Capture the unaggregated 57 member arrays in a separate existing engine mode.
    members = [name for item in visible_union_inventory().values() for name in item['G1_visible']]
    capture_engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
        config=replace(config, capture_order_scores=True))
    left = capture_engine.run_stock_day(events, date=DAY, code='000001', historical_baselines=baselines)
    with policy.activate():
        right = capture_engine.run_stock_day(changed_events, date=DAY, code='000001', historical_baselines=baselines)
    missing_members = [m for m in members if m not in left.order_scores or m not in right.order_scores]
    member_mismatches = [m for m in members if m not in missing_members and (
        bit_differences(left.order_scores[m], right.order_scores[m]) or
        not (left.order_observable[m] == right.order_observable[m]).all())]
    result = dict(schema='visible-g1-degeneracy-v1', date=DAY,
        status='stopped_degeneracy' if mismatches or member_mismatches or missing_members else 'passed',
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        pure_orders=len(policy.pure_ids), synthetic_orders=len(raw[0]), synthetic_trades=len(raw[1]),
        member_count=len(members), members=members, columns=columns, column_count=len(columns),
        member_mismatches=member_mismatches, missing_members=missing_members, column_mismatches=mismatches,
        source_telemetry=[dict(specification_id=t.specification_id,status=t.status) for t in changed.telemetry],
        phase_seconds=dict(original=dict(original.phase_seconds), visible=dict(changed.phase_seconds)),
        elapsed_seconds=time.perf_counter()-started, new_queries=0, persisted_detail_rows=0)
    for r in (original,changed,left,right):
        if r.pair_candidates is not None:
            r.pair_candidates.close()
    save_receipt(args.output,result)
    print(json.dumps({k:result[k] for k in ('status','column_count','member_count','column_mismatches','member_mismatches','missing_members')}),flush=True)
    return 2 if result['status'] != 'passed' else 0


if __name__ == '__main__':
    raise SystemExit(main())
