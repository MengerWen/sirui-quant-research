"""Bounded P1 factor smoke using signed Wangly inputs and in-memory L2 range pages."""
from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from hashlib import sha256
from itertools import batched
from json import dumps, loads
from multiprocessing import get_context
from pathlib import Path
import platform
import subprocess
from time import process_time
from traceback import extract_tb
from urllib.error import HTTPError

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa

from algobench.cancel_phase_panel import WINDOW
from algobench.depth_match_factors import depth_match_columns
from algobench.durable_control import durable_json
from algobench.formal_sse_depth import score_public_depth
from algobench.formal_sse_order_ledger_native import order_ledger_build
from algobench.ml.artifacts import sha256_file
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
from snapshot.io import DorisQueryError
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
DAY_SCHEMA = 'p1-wangly-full-pool-day-v1'
STUDY_SCHEMA = 'p1-wangly-72day-ablation-v1'
SPEED_CAP_SECONDS = 3.2 * 3600
GIB = 1 << 30
ORDINARY_NO_REPLAY = {'no_prefix', 'no_orders', 'no_public_events'}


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


def control_window(day, l1):
    dates = [d for d in l1['days'] if d <= day][-81:]
    if len(dates) < 61 or dates[-1] != day:
        raise ValueError('incomplete lagged L1 control calendar')
    months = {d[:7] for d in dates}
    records = [r for r in l1['files'] if r['month'] in months]
    if {r['month'] for r in records} != months:
        raise ValueError('signed L1 control months are incomplete')
    return dates, records


def read_controls(day, l1, objects):
    # R05 consumes the previous 60 sessions and shifts the result one session.
    dates, records = control_window(day, l1)
    columns = ['date', 'code', 'market', 'close', 'prev_close', 'volume', 'circulation_a']
    frames = []
    for record in records:
        frame = signed_frame(record, objects, columns)
        frames.append(frame.loc[frame.market.eq('szse') & frame.date.astype(str).str[:10].isin(dates)])
    size, beta, *_ = prior_controls(pd.concat(frames, ignore_index=True), dates)
    return pd.DataFrame(dict(log_float_cap=np.log(size.loc[day]), beta=beta.loc[day]))


def day_source_hashes(day, inputs):
    features, labels, scores, l1, _ = inputs
    dates, records = control_window(day, l1)
    return dict(features=features[day]['sha256'],
                labels={h: labels[day][h]['sha256'] for h in HORIZONS},
                scores=scores[day[:7]]['sha256'],
                l1=dict(first_session=dates[0], previous_session=dates[-2],
                        files=[dict(month=r['month'], sha256=r['sha256']) for r in records]))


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
    return native, base, frozen, day_source_hashes(day, inputs)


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
            masking={**masking, 'public_orders': len(order), 'public_cancels': len(cancel)})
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
    if not DEPTH <= set(checks['cd']['identical']):
        raise ValueError('the complete public depth projection is required in c and d')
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
    pure_t = {}
    for column in sorted(frames['d'].filter(like='pure_t__')):
        values = frames['d'][column].to_numpy(dtype=float)
        finite = values[np.isfinite(values)]
        pure_t[column] = dict(finite_stock_days=len(finite), sum=float(finite.sum()))
    return dict(coverage=coverage, whitelist=checks, factor_metrics=rows, pure_t=pure_t)


def full_schedule():
    _, schedule = load_schedule(DEFAULT_CONFIG)
    if (len(schedule) != 72 or schedule[0]['date'] != '2024-07-03'
            or schedule[-1]['date'] != '2026-10-27'
            or Counter(row['cohort'] for row in schedule) != dict.fromkeys(
                ('2024_oof', '2025_oof', 'historical_176', 'historical_82'), 18)):
        raise ValueError('the frozen 72 representative days are required')
    # Exercise pressure and non-pressure dates in every cohort before scaling.
    gate = []
    for cohort in dict.fromkeys(row['cohort'] for row in schedule):
        part = [row for row in schedule if row['cohort'] == cohort]
        ordinary = [row for row in part if row['stratum'].split('/')[1] != 'extreme']
        pressure = [row for row in part if row['stratum'].split('/')[1] == 'extreme']
        gate.extend((ordinary[0], max(pressure, key=lambda row: row['full_rows'])))
    return schedule, gate + [row for row in schedule if row not in gate]


def digest(document):
    return sha256(dumps(document, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def read_checkpoint(path, identity, sources):
    receipt = loads(path.read_bytes())
    payload = receipt['summary']
    if (receipt['schema'] != DAY_SCHEMA or receipt['date'] != path.stem
            or receipt['identity_sha256'] != identity or payload['source_sha256'] != sources
            or receipt['summary_sha256'] != digest(payload)
            or payload['sample_stocks'] != payload['pool_stocks']):
        raise ValueError(f'checkpoint integrity or input identity differs: {path.name}')
    return payload


def cgroup_sample():
    relative, = [line.removeprefix('0::') for line in Path('/proc/self/cgroup').read_text().splitlines()
                 if line.startswith('0::')]
    scope = Path('/sys/fs/cgroup') / relative.lstrip('/')
    if not scope.name.startswith('guard-') or scope.suffix != '.scope':
        raise RuntimeError('the full study must run inside a run_guarded.py scope')
    fields = dict(line.split() for line in (scope / 'memory.events').read_text().splitlines())
    cpu = dict(line.split() for line in (scope / 'cpu.stat').read_text().splitlines())
    return dict(scope=scope.name, current_bytes=int((scope / 'memory.current').read_text()),
                peak_bytes=int((scope / 'memory.peak').read_text()),
                cpu_seconds=int(cpu['usage_usec']) / 1e6,
                memory_events={key: int(value) for key, value in fields.items()})


def speed_gate(receipts, total_days, initial_sample, setup_seconds):
    samples = [receipt['cgroup'] for receipt in receipts]
    current = [sample['current_bytes'] for sample in samples]
    wall = sum(day['day_seconds'] for day in receipts)
    projected = setup_seconds + wall / len(receipts) * total_days
    # Worker warmup occurs in the first half. A sustained increase must exceed
    # both the absolute noise allowance and half the early working set.
    early, late = np.median(current[:4]), np.median(current[4:])
    growing = late - early > max(GIB, early * .5) and current[-1] > early + GIB
    memory_hit = any(memory_limit_hit(sample) for sample in samples)
    admitted = projected <= SPEED_CAP_SECONDS and not growing and not memory_hit and max(current) < 70 * GIB
    return dict(passed=bool(admitted), projected_seconds=projected, limit_seconds=SPEED_CAP_SECONDS,
                observed_day_seconds=wall, setup_seconds=setup_seconds,
                observed_cpu_seconds=sum(day['scoped_cpu_seconds'] for day in receipts),
                initial_cgroup=initial_sample, cgroup_samples=samples,
                first_half_median_bytes=int(early), second_half_median_bytes=int(late),
                sustained_growth=bool(growing), memory_limit_event=memory_hit)


def memory_limit_hit(sample):
    return any(sample['memory_events'].get(event, 0) for event in ('max', 'oom', 'oom_kill'))


def compute_day(day, inputs, objects, pool, workers, sample_size=None):
    started = active_monotonic()
    native, base, frozen, refs = read_day_sources(day, inputs, objects)
    codes = tuple(native.index) if sample_size is None else sample_codes(native.index, sample_size)
    input_seconds = active_monotonic() - started
    banks, replay = run_replay(day, codes, pool, workers)
    if sample_size is None:
        unexpected = set(replay['statuses']) - ORDINARY_NO_REPLAY - {'ok'}
        if unexpected:
            raise ValueError(f'{day}: unexpected per-stock replay failures {sorted(unexpected)}')
        if not np.isfinite(base[['log_float_cap', 'beta']].to_numpy()).all(axis=1).any():
            raise ValueError(f'{day}: no complete lagged controls')
    summary = summarize(native, base, banks, codes)
    return dict(**replay, **summary, source_sha256=refs, pool_stocks=len(native),
                sample_stocks=len(codes), pool_finite_b0_rows=int(np.isfinite(frozen.score).sum()),
                eligible_label_rows=int(base.gross_bp.notna().sum()),
                complete_control_rows=int(np.isfinite(base[['log_float_cap', 'beta']]).all(axis=1).sum()),
                rule_version='2026' if day >= '2026-07-06' else '2023',
                signed_inputs_seconds=input_seconds, day_seconds=active_monotonic()-started)


def run_full_study(root, schedule, queue, inputs, workers, ledger, started):
    initial = cgroup_sample()
    identity = dict(config_sha256=sha256_file(DEFAULT_CONFIG), source_sha256=inputs[-1],
                    git_sha=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                    native_ledger=ledger, python=platform.python_version(), pandas=pd.__version__,
                    numpy=np.__version__, pyarrow=pa.__version__, workers=workers, account_sql_limit=2,
                    cutoff='09:35:00', minimum=30, high_legs=HIGH_LEGS)
    identity_sha = digest(identity)
    dates = [row['date'] for row in schedule]
    sources = {day: day_source_hashes(day, inputs) for day in dates}
    daily = root / 'daily_receipts'
    verified, hashes = {}, {}
    for day in dates:
        path = daily / f'{day}.json'
        if path.exists():
            verified[day] = read_checkpoint(path, identity_sha, sources[day])
            hashes[day] = sha256_file(path)
    unexpected = {path.stem for path in daily.glob('*.json')} - set(dates)
    if unexpected:
        raise ValueError('unexpected checkpoint dates')
    gate_days = [row['date'] for row in queue[:8]]
    run = dict(schema=STUDY_SCHEMA, identity=identity, identity_sha256=identity_sha,
               schedule=schedule, dispatch_order=[row['date'] for row in queue],
               gate_days=gate_days, receipt_sha256=hashes, reused_days=sorted(verified),
               failures=[], complete=False, scope=initial['scope'])
    setup = active_monotonic() - started

    def publish():
        run['active_seconds'] = active_monotonic() - started
        durable_json(root / 'study.json', run)

    def check_gate():
        if 'speed_gate' in run or not all(day in verified for day in gate_days):
            return
        run['speed_gate'] = speed_gate([verified[day] for day in gate_days], len(dates), initial, setup)
        publish()
        print('Speed gate', dumps({key: run['speed_gate'][key] for key in
              ('passed', 'projected_seconds', 'first_half_median_bytes', 'second_half_median_bytes')}), flush=True)
        if not run['speed_gate']['passed']:
            raise RuntimeError('eight-day wall-clock or memory gate failed')

    publish()
    check_gate()
    objects = VersioningObjects()
    prior_error = None
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context('spawn')) as pool:
        # A recoverable transport failure gets one retry before dispatching more dates.
        for row in queue:
            day = row['date']
            if day in verified:
                continue
            for attempt in (1, 2):
                phase = 'compute'
                try:
                    before = cgroup_sample()
                    summary = compute_day(day, inputs, objects, pool, workers)
                    after = cgroup_sample()
                    summary.update(cgroup=after, scoped_cpu_seconds=after['cpu_seconds'] - before['cpu_seconds'])
                    phase = 'checkpoint'
                    path = daily / f'{day}.json'
                    durable_json(path, dict(schema=DAY_SCHEMA, date=day, identity_sha256=identity_sha,
                                            summary_sha256=digest(summary), summary=summary))
                    verified[day] = read_checkpoint(path, identity_sha, sources[day])
                    hashes[day] = sha256_file(path)
                    if memory_limit_hit(after) or after['current_bytes'] >= 70 * GIB:
                        phase = 'memory_admission'
                        raise RuntimeError('memory safety margin exhausted')
                    break
                except Exception as exc:
                    transient = phase == 'compute' and (
                        isinstance(exc, (TimeoutError, ConnectionError))
                        or isinstance(exc, HTTPError) and exc.code in (429, 502, 503, 504)
                        or isinstance(exc, DorisQueryError) and any(
                            f'ERROR {code} ' in str(exc) for code in (2003, 2006, 2013)))
                    fingerprint = (phase, type(exc).__name__)
                    run['failures'].append(dict(date=day, attempt=attempt, phase=phase, transient=transient,
                        kind=fingerprint[1], stack=[dict(file=Path(f.filename).name, line=f.lineno,
                                                          function=f.name) for f in extract_tb(exc.__traceback__)]))
                    publish()
                    if not transient or attempt == 2 or prior_error == fingerprint:
                        raise RuntimeError(f'{day}: {phase} failed ({type(exc).__name__})') from None
                    prior_error = fingerprint
            if attempt == 1:
                prior_error = None
            print(f'{day} {len(verified)}/{len(dates)} stocks={summary["pool_stocks"]} '
                  f'seconds={summary["day_seconds"]:.2f} SQL={summary["sql_queries"]} '
                  f'resident_GiB={after["current_bytes"] / GIB:.2f}', flush=True)
            check_gate()
            if len(verified) % 10 == 0:
                remaining = (len(dates) - len(verified)) * np.mean(
                    [day['day_seconds'] for day in verified.values()])
                print(f'Progress {len(verified)}/{len(dates)} remaining_minutes={remaining / 60:.1f}', flush=True)
                publish()
    run['complete'] = len(verified) == len(dates)
    publish()


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--day', action='append', choices=DAYS)
    parser.add_argument('--sample-stocks', type=int)
    parser.add_argument('--full-study', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--workers', type=int, default=8, choices=range(1, 17))
    parser.add_argument('--output', type=Path, help='smoke JSON file or full-study directory')
    args = parser.parse_args(argv)
    if args.full_study:
        if args.sample_stocks is not None or args.day:
            parser.error('full study requires the entire date and stock pool')
        schedule, queue = full_schedule()
        days = tuple(row['date'] for row in schedule)
    else:
        if args.sample_stocks is None or args.sample_stocks < 1:
            parser.error('--sample-stocks must be positive for a bounded smoke')
        days = tuple(sorted(args.day or DAYS))
        _, schedule = load_schedule(DEFAULT_CONFIG, days)
        queue = schedule
    if args.dry_run:
        print(dumps(dict(days=list(days), dispatch_order=[row['date'] for row in queue],
                         full_pool=args.full_study, queries=0)))
        return
    if args.output is None:
        parser.error('--output is required for a live run')
    limit = account_sql_limit()
    if Path.home() != SOURCE.parents[2] or limit != 2 or order_ledger_build() is None:
        raise RuntimeError('Wangly, account SQL limit 2, and the signed native SSE ledger are required')
    start = active_monotonic()
    inputs = signed_inputs(days)
    if args.full_study:
        run_full_study(args.output, schedule, queue, inputs, args.workers, order_ledger_build()[1], start)
        return
    result = dict(schema='p1-wangly-opening-factor-smoke-v1', source_sha256=inputs[-1],
                  scoring='factor_only; frozen B0 score inventory uses the signed F2 preparation pool',
                  projection='24 depth columns, visible execution-share diagnostic, and pure-T atoms',
                  fee_bp_scenario=FEE_BP, high_legs_diagnostic=HIGH_LEGS,
                  account_sql_limit=limit, workers=args.workers,
                  native_ledger=order_ledger_build()[1], days={})
    objects = VersioningObjects()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=get_context('spawn')) as pool:
        for day in days:
            receipt = compute_day(day, inputs, objects, pool, args.workers, args.sample_stocks)
            result['days'][day] = receipt
            result['elapsed_seconds'] = active_monotonic() - start
            durable_json(args.output, result)
            print(f'{day} stock statuses {receipt["statuses"]}', flush=True)


if __name__ == '__main__':
    main()
