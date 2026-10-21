"""核查深市全预期股票池的限价撤单紧邻分布与002409第二档笼子。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
import hashlib
import json
import multiprocessing
from pathlib import Path
import subprocess
import time

import _bootstrap  # noqa: F401
import pandas as pd

from algobench.cancel_lag_distribution import load_cancel_lag_universe
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_calibration_lineage import scientific_code_identity
from diagnose_open5m_replay_rejections import diagnose_source, validate_classification_evidence
from algobench.replay_options import ReplayOptions, CORRECTED_REPLAY
from run_open5m_kernel_calibration_szse_history import build_calibration_query_plan
from snapshot.query_plan import iter_raw_day_by_code
from snapshot.replay.szse import ReplayPlan, SZSEReplayBook, ChannelClosureEvidence
from snapshot.replay.visible import szse_cancel_adjacency, szse_next_level_within_cage
from snapshot.snapshot import apply_native_snapshot_event

DAY = '2025-04-02'


def inspect_second_level(source):
    plan = ReplayPlan.from_tables(*source, day=DAY)
    from run_open5m_kernel_calibration_szse_history import build_calibration_event_block
    events = build_calibration_event_block(*source, date=DAY, code='002409', include_preopen_context=True)
    targets = {oid for oid, row in plan.classifications.items() if row.label == 'R_c'}
    book = SZSEReplayBook(plan, validate=True, sample_limit=0)
    checks = []
    for event in events.frame.itertuples(index=False):
        if event.etype == 'order' and int(event.order_id) in targets:
            meta = plan.orders[int(event.order_id)]
            opposite = 'S' if meta.side == 'B' else 'B'
            prices, quantities = book.depth(opposite)
            has_second = len(prices) >= 2
            best = int(prices[0]) if prices else 0
            following = int(prices[1]) if has_second else 0
            checks.append(dict(label='R_c', side=meta.side, opposite_levels=len(prices),
                first_level_fully_executed=bool(quantities and int(meta.initial_quantity) == int(quantities[0])),
                second_level_within_cage=szse_next_level_within_cage(meta.side, prices),
                second_level_distance_ticks=abs(following-best)//100 if has_second else None,
                second_level_relative_distance=abs(following-best)/best if has_second and best else None,
                cage_width_ticks=max(best*.02/100, 10) if best else None,
                reference_prefix_invariants_passed=not book.counts))
        apply_native_snapshot_event(book, event)
    if len(checks) != 1:
        raise ValueError('002409 must contain exactly the registered R_c event')
    return checks[0]


def summarize_stock(item):
    rows = sum(len(frame) for frame in (item.order, item.trade, item.cancel))
    if rows == 0:
        return dict(code=item.code, rows=0, statistics=None, status='no_data')
    result = szse_cancel_adjacency(item.order, item.trade, item.cancel, day=DAY)
    if result['unknown_cancel_references'] or result['unknown_trade_references']:
        raise ValueError('adjacency distribution has unknown native references')
    return dict(code=item.code, rows=rows, statistics=result, status='complete')


def run(args):
    begin = time.perf_counter()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('adjacency audit revision differs from admission')
    args.output_root.mkdir(parents=True, exist_ok=False)
    universe = load_cancel_lag_universe(args.reference_root, (DAY,))
    codes = sorted(universe.loc[universe.market.eq('szse') & universe.code.str.fullmatch(r'[03]\d{5}'), 'code'].astype(str).unique())
    if len(codes) != 2863:
        raise ValueError('ordinary-day expected stock pool differs from the registered 2863 stocks')
    telemetry = []
    def measured(row):
        telemetry.append(asdict(row))
        if sum(x['query_count'] for x in telemetry) > 160 or sum(x['bytes_read'] for x in telemetry) > 16*1024**3:
            raise ValueError('adjacency audit query budget exceeded')
    query = build_calibration_query_plan(DAY, codes, include_preopen_context=True)
    items = list(iter_raw_day_by_code(query, arrow_threads=4, telemetry_sink=measured))
    read_seconds = time.perf_counter()-begin
    target = next(item for item in items if item.code == '002409')
    source = (target.order, target.trade, target.cancel)
    closure = ChannelClosureEvidence.from_tables(*source, cutoff=DAY+' 09:35:00', start=DAY+' 09:30:00')
    target_proof = diagnose_source(DAY, '002409', source, closure,
        replay_options=ReplayOptions(CORRECTED_REPLAY, True))
    validate_classification_evidence(target_proof)
    cage = inspect_second_level(source)
    (args.output_root/'input-proof.json').write_text(json.dumps(dict(target_cage=cage,
        target_independent_proof=target_proof, queries=telemetry, read_seconds=read_seconds),indent=2)+'\n')
    compute_start = time.perf_counter()
    with ProcessPoolExecutor(max_workers=16, mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(summarize_stock, items, chunksize=4))
    totals = Counter()
    bins = Counter()
    for record in records:
        if record['statistics'] is None:
            continue
        row = record['statistics']['L']
        totals.update({key: row[key] for key in ('messages', 'orders', 'native_adjacent', 'same_timestamp',
            'adjacent_same_initial_block', 'adjacent_same_order', 'adjacent_same_execution_block',
            'adjacent_same_full_remainder', 'full_remainder')})
        bins.update(row['native_gap_bins'])
    covered = {row['code'] for row in records}
    if not covered <= set(codes) or len(covered) != len(records):
        raise ValueError('adjacency audit universe differs from expected stock pool')
    result = dict(schema_version='open5m-cancel-adjacency-audit-v1', date=DAY,
        business_revision=revision, scientific_code=scientific_code_identity(),
        audit_script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        expected_codes=codes, expected_stock_count=len(codes),
        data_stock_count=sum(row['status'] == 'complete' for row in records),
        no_data_codes=sorted(set(codes)-covered | {row['code'] for row in records if row['status'] == 'no_data'}),
        window='[09:30:00,09:35:00)',
        context='same-day preopen only', limit_cancel_totals=dict(totals), native_gap_bins=dict(bins),
        stocks_with_adjacent_same_limit_cancel=sum(row['statistics']['L']['adjacent_same_initial_block'] > 0 for row in records if row['statistics'] is not None),
        target_cage=cage, target_independent_proof=target_proof, stock_summaries=records,
        both_checks_pass=bool(cage['second_level_within_cage'] and cage['first_level_fully_executed']
            and cage['reference_prefix_invariants_passed'] and totals['adjacent_same_initial_block'] > 0),
        queries=telemetry, read_seconds=read_seconds,
        compute_seconds=time.perf_counter()-compute_start, wall_seconds=time.perf_counter()-begin,
        scope_resources=observe_scope_resources(), raw_rows_persisted=False, future_messages_read=False)
    (args.output_root/'result.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps({key:result[key] for key in ('expected_stock_count','data_stock_count','limit_cancel_totals','native_gap_bins','target_cage','both_checks_pass','wall_seconds')}),flush=True)
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--reference-root', type=Path, required=True)
    parser.add_argument('--output-root', type=Path, required=True)
    raise SystemExit(run(parser.parse_args()))
