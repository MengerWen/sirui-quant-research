"""Bounded P1 factor smoke using signed Wangly inputs and in-memory L2 range pages."""
from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import datetime
from itertools import batched
from multiprocessing import get_context
from pathlib import Path
from time import process_time

import _bootstrap
import numpy as np
import pandas as pd

from algobench.cancel_phase_panel import WINDOW
from algobench.depth_match_factors import depth_match_columns
from algobench.durable_control import durable_json
from algobench.formal_sse_depth import score_public_depth
from algobench.formal_sse_order_ledger_native import order_ledger_build
from algobench.public_aggressiveness import aggregate_public_aggressiveness, public_aggressiveness_orders
from algobench.sse_public_adapter import public_order_facts
from algobench.sse_reconstruction import reconstruct_sse_orders
from algobench.sse_truth_mask import CANCEL_COLUMNS, ORDER_COLUMNS, TRADE_COLUMNS, szse_to_sse_publication
from cleanup_precheck_prediction_exports import VersioningObjects
from prepare_szse344_model_inputs import L1_MANIFEST_SHA, L1_ROOT
from run_baseline_base_position import verified_payload
from run_intraday_r05_attribution import prior_controls, signed_frame, signed_json
from run_intraday_execution_pilot import MANIFESTS
from run_p1_sse_degradation_ablation import ROOT, indexed, load_schedule, native_columns, opening_prefix, signal_rows, DEFAULT_CONFIG
from sirui_trading_window import active_monotonic
from snapshot.account_sql import account_sql_limit
from snapshot.events import build_event_stream
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
from snapshot.replay.options import NATIVE_SSE_CUTOFF_REPLAY, ReplayOptions


DAYS = ('2024-12-30', '2026-01-14', '2026-10-13')
HORIZONS = ('morning', 'close')
SOURCE = Path('/home/wangly/hdd-store/outputs/sirui')
FEATURES = SOURCE / 'model-szse344-b/20261102-01a1901d/b45-20261103/features.json'
LABELS = SOURCE / 'szse344-quotes-v3-20261104-01a1a0ce/collection.json'
SIGNALS = SOURCE / 'wangly-csi2000-base-position-20261116-01a1e30d/prepare/manifest.json'
TABLES = {'order': ORDER_COLUMNS, 'trade': TRADE_COLUMNS, 'cancel': CANCEL_COLUMNS}
DEPTH = frozenset('depth__' + key for key in depth_match_columns())
LEGACY = frozenset(f'visible_initial_execution_share_{side}' for side in ('buy', 'sell'))
PUBLIC_WINDOW = replace(WINDOW, market='SSE')
FEE_BP = 6.8
HIGH_LEGS = 3


def signed_inputs(days):
    registry = pd.read_json(ROOT / 'reports/2026-11/2026-11-08-model-szse344-baseline-registration.json',
                            typ='series')
    label_sha = registry['identity']['input_hash']
    labels = signed_json(LABELS, label_sha)
    feature_ref = labels['feature_source']
    if Path(feature_ref['path']) != FEATURES:
        raise ValueError('unexpected signed feature collection')
    feature_days = signed_json(FEATURES, feature_ref['sha256'])['days']
    prepare = verified_payload(signed_json(SIGNALS, MANIFESTS['wangly']))
    l1 = signed_json(L1_ROOT / 'manifest.json', L1_MANIFEST_SHA)
    if not l1['complete'] or not labels['complete']:
        raise ValueError('signed input collection incomplete')
    selected = set(days)
    return (
        {r['date']: r['artifacts']['features'] for r in feature_days if r['date'] in selected},
        {r['date']: r['artifacts'] for r in labels['days'] if r['date'] in selected},
        {Path(r['path']).stem[-7:]: r for r in prepare['artifacts']
         if Path(r['path']).stem.startswith('signals-wangly-') and Path(r['path']).stem[-7:] in {d[:7] for d in days}},
        l1,
        dict(features=feature_ref['sha256'], labels=label_sha, scores=MANIFESTS['wangly'], l1=L1_MANIFEST_SHA),
    )


def read_controls(day, l1, objects):
    # R05 uses a trailing 60-session beta with a one-session lag.
    dates = [d for d in l1['days'] if d <= day][-81:]
    if len(dates) < 61 or dates[-1] != day:
        raise ValueError('incomplete lagged L1 control calendar')
    columns = ['date', 'code', 'market', 'close', 'prev_close', 'volume', 'circulation_a']
    months = {d[:7] for d in dates}
    frames = []
    for r in l1['files']:
        if r['month'] in months:
            frame = signed_frame(r, objects, columns)
            frames.append(frame.loc[frame.market.eq('szse') & frame.date.astype(str).str[:10].isin(dates)])
    size, beta, *_ = prior_controls(pd.concat(frames, ignore_index=True), dates)
    return pd.DataFrame(dict(log_float_cap=np.log(size.loc[day]), beta=beta.loc[day]))


def read_day_sources(day, inputs, objects):
    features, labels, scores, l1, _ = inputs
    feature = features[day]
    native = signed_frame(dict(feature, path=feature['persistent_path']), objects)
    native['code'] = native.code.astype(str)
    if set(native) != native_columns() | {'code', 'date'} or not native.date.astype(str).str[:10].eq(day).all():
        raise ValueError('signed native feature schema or date differs')
    native = native.drop(columns='date').set_index('code', verify_integrity=True).sort_index()
    targets = []
    for horizon in HORIZONS:
        target = signed_frame(labels[day][horizon], objects,
                              ['code', 'date', 'horizon', 'label_valid', 'raw_return'])
        if not target.horizon.eq(horizon).all():
            raise ValueError('signed horizon differs')
        target['gross_bp'] = 10_000 * target.raw_return.where(target.label_valid)
        targets.append(target.drop(columns=['raw_return', 'label_valid']))
    base = indexed(pd.concat(targets, ignore_index=True).assign(fee_bp=FEE_BP), day)
    base = base.join(read_controls(day, l1, objects), on='code', validate='many_to_one')
    signal = signed_frame(scores[day[:7]], objects, ['date', 'code', 'horizon', 'score'])
    frozen = indexed(signal.loc[signal.date.astype(str).eq(day)], day)
    return native, base, frozen, dict(features=feature['sha256'],
        labels={h: labels[day][h]['sha256'] for h in HORIZONS}, scores=scores[day[:7]]['sha256'])


def sample_codes(codes, size):
    """Deterministic range blocks across the sorted axis to bound Doris overread."""
    if size >= len(codes):
        return tuple(codes)
    blocks = min(8, size)
    quotient, remainder = divmod(size, blocks)
    chosen = []
    for block, indices in enumerate(np.array_split(np.arange(len(codes)), blocks)):
        count = quotient + (block < remainder)
        start = (len(indices) - count) // 2
        chosen.extend(codes[index] for index in indices[start:start + count])
    return tuple(chosen)


def public_columns(replay, public_order):
    strict, _ = score_public_depth(replay, collect_diagnostics=False, depth_mode='strict')
    qv, _ = score_public_depth(replay, collect_diagnostics=False, depth_mode='public_qv')
    facts = public_order_facts(replay)
    start = pd.Timestamp.combine(replay.day.date(), replay.window_spec.evidence_start)
    window = facts.loc[facts.first_time.ge(start)]
    legacy = {}
    for side, label in (('B', 'buy'), ('S', 'sell')):
        selected = window.loc[window.side.eq(side)]
        legacy[f'visible_initial_execution_share_{label}'] = selected.initial_quantity.gt(0).mean()
    atoms = public_aggressiveness_orders(replay)
    pure = atoms.loc[~atoms.order_id.isin(public_order.order_id)]
    new = aggregate_public_aggressiveness(pure, tick_size=100, high_legs=HIGH_LEGS)
    strict = {'depth__' + name: value for name, value in strict.items()}
    qv = {'depth__' + name: value for name, value in qv.items()}
    return {'b': {**strict, **legacy}, 'c': {**qv, **legacy},
            'd': {**qv, **{'pure_t__' + name: value for name, value in new.items()}}}


def stock_public(raw):
    """One prefix and one native public ledger for all three public projections."""
    cpu = process_time()
    stage = 'prefix'
    try:
        _, cutoff = raw.date, pd.Timestamp(raw.date + ' 09:35:00')
        prefix = opening_prefix([getattr(raw, name) for name in TABLES], raw.code, cutoff)
        kept = sum(map(len, prefix))
        if not kept:
            return raw.code, {}, dict(status='no_prefix', rows=raw.input_rows, prefix_rows=0)
        if prefix[0].empty:
            return raw.code, {}, dict(status='no_orders', rows=raw.input_rows, prefix_rows=kept)
        stage = 'mask'
        t = process_time()
        order, trade, cancel, masking = szse_to_sse_publication(*prefix)
        mask_cpu = process_time() - t
        if order.empty and trade.empty and cancel.empty:
            return raw.code, {}, dict(status='no_public_events', rows=raw.input_rows, prefix_rows=kept)
        stage = 'replay'
        t = process_time()
        # The temporary code selects SSE semantics and never becomes a result key.
        fake = ('688' if raw.code.startswith('30') else '600') + '001'
        events = build_event_stream(*(f.assign(code=fake) for f in (order, trade, cancel)))
        replay = reconstruct_sse_orders(events, window_spec=PUBLIC_WINDOW,
            replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True),
            compact_public_depth=True, materialize_orders=False, capture_public_aggressiveness=True)
        replay_cpu = process_time() - t
        stage = 'reduce'
        factors = public_columns(replay, order)
        return raw.code, factors, dict(status='ok', rows=raw.input_rows, prefix_rows=kept,
            mask_cpu_seconds=mask_cpu, replay_cpu_seconds=replay_cpu, worker_cpu_seconds=process_time()-cpu,
            masking=masking)
    except (ValueError, KeyError) as exc:
        # Do not emit order identities or event payloads in study evidence.
        return raw.code, {}, dict(status=f'{stage}:{type(exc).__name__}', rows=raw.input_rows,
                                 worker_cpu_seconds=process_time()-cpu)


def run_replay(day, codes, pool, workers):
    started = active_monotonic()
    plan = QueryPlan.for_research(day, codes, tables=tuple(TABLES), columns_by_table=TABLES,
                                 data_time_upper_bound=day + ' 09:35:00')
    telemetry = []
    source = iter_raw_day_by_code(plan, group_arrow_pages=True, telemetry_sink=telemetry.append)
    banks = {arm: {} for arm in 'bcd'}
    statuses, masking, sums = Counter(), Counter(), Counter()
    try:
        for batch in batched(source, 2 * workers):
            for code, factors, stats in pool.map(stock_public, batch):
                statuses[stats.pop('status')] += 1
                masking.update(stats.pop('masking', {}))
                sums.update(stats)
                for arm in 'bcd':
                    banks[arm][code] = factors.get(arm, {})
    finally:
        source.close()
    if set(banks['b']) != set(codes) or not statuses['ok']:
        raise RuntimeError(f'incomplete public processing for {day}: {dict(statuses)}')
    return banks, dict(statuses=dict(statuses), masking=dict(masking), totals=dict(sums),
        replay_pipeline_seconds=active_monotonic()-started,
        sql_queries=sum(r.query_count for r in telemetry),
        sql_read_rows=sum(r.read_rows for r in telemetry),
        sql_bytes=sum(r.bytes_read for r in telemetry),
        sql_max_page_rows=max(r.max_completed_query_rows for r in telemetry))


def whitelist(left, right, allowed):
    shared = left.columns.intersection(right.columns)
    changed = {column for column in shared if not left[column].equals(right[column])}
    changed.update(left.columns.symmetric_difference(right.columns))
    if changed - allowed:
        raise ValueError(f'unexpected public feature differences: {sorted(changed - allowed)}')
    return dict(changed=sorted(changed), identical=sorted(set(shared) - changed))


def summarize(native, base, banks, codes):
    frames = {'a': native.loc[list(codes)]}
    for arm, by_code in banks.items():
        frame = pd.DataFrame.from_dict(by_code, orient='index')
        # Failed stocks stay on the common key axis with unknown factors.
        frames[arm] = frame.reindex(index=codes)
    checks = {
        'bc': whitelist(frames['b'], frames['c'], DEPTH),
        'cd': whitelist(frames['c'], frames['d'], LEGACY | frozenset(
            column for column in frames['d'] if column.startswith('pure_t__'))),
    }
    coverage = {}
    for arm, frame in frames.items():
        values = np.isfinite(frame.to_numpy(dtype=float))
        depths = frame.reindex(columns=sorted(DEPTH)).to_numpy(dtype=float)
        coverage[arm] = dict(columns=len(frame.columns), finite_cells=int(values.sum()),
                             depth_finite_cells=int(np.isfinite(depths).sum()),
                             depth_cells=depths.size, rows=len(frame))
    rows = []
    for horizon in HORIZONS:
        targets = base.xs(horizon, level='horizon').reindex(codes)
        # Preserve individual coverage/IC even when strict has no paired rows.
        comparison = {arm: part.loc[:, part.columns.intersection(DEPTH)] if arm == 'a' else part
                      for arm, part in frames.items()}
        rows.extend(dict(horizon=horizon, **r) for r in signal_rows(
            targets, comparison, ['log_float_cap', 'beta'], minimum=30))
        for arm, part in comparison.items():
            rows.extend(dict(horizon=horizon, **(r | {'comparison': 'individual'}))
                        for r in signal_rows(targets, {arm: part}, ['log_float_cap', 'beta'], minimum=30))
    return dict(coverage=coverage, whitelist=checks, factor_metrics=rows)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--day', action='append', choices=DAYS)
    parser.add_argument('--sample-stocks', required=True, type=int)
    parser.add_argument('--workers', type=int, default=8, choices=range(1, 17))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.sample_stocks < 1:
        parser.error('--sample-stocks must be positive')
    days = tuple(sorted(args.day or DAYS))
    load_schedule(DEFAULT_CONFIG, days)
    limit = account_sql_limit()
    if Path.home() != SOURCE.parents[2] or limit != 2 or order_ledger_build() is None:
        raise RuntimeError('Wangly, account SQL limit 2, and the signed native SSE ledger are required')
    start = active_monotonic()
    inputs = signed_inputs(days)
    result = dict(schema='p1-wangly-opening-factor-smoke-v1', source_sha256=inputs[-1],
                  scoring='factor_only; frozen B0 score inventory uses the signed F2 preparation pool',
                  projection='24 depth columns, visible execution-share diagnostic, and pure-T atoms',
                  fee_bp_scenario=FEE_BP, high_legs_diagnostic=HIGH_LEGS,
                  account_sql_limit=limit, workers=args.workers,
                  native_ledger=order_ledger_build()[1], days={})
    objects = VersioningObjects()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=get_context('spawn')) as pool:
        for day in days:
            t = active_monotonic()
            native, base, frozen, refs = read_day_sources(day, inputs, objects)
            codes = sample_codes(native.index, args.sample_stocks)
            input_seconds = active_monotonic() - t
            banks, receipt = run_replay(day, codes, pool, args.workers)
            summary = summarize(native, base, banks, codes)
            result['days'][day] = dict(**receipt, **summary, source_sha256=refs, pool_stocks=len(native),
                sample_stocks=len(codes), pool_finite_b0_rows=int(np.isfinite(frozen.score).sum()),
                eligible_label_rows=int(base.gross_bp.notna().sum()),
                complete_control_rows=int(base[['log_float_cap', 'beta']].notna().all(axis=1).sum()),
                rule_version='2026' if day >= '2026-07-06' else '2023',
                signed_inputs_seconds=input_seconds, day_seconds=active_monotonic()-t)
            result['elapsed_seconds'] = active_monotonic() - start
            durable_json(args.output, result)
            print(f'{day} stock statuses {receipt["statuses"]}', flush=True)


if __name__ == '__main__':
    main()
