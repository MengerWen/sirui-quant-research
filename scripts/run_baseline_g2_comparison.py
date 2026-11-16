"""将已签收的沪市或深市候选预测接入中证2000扣费账簿。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import asdict
import json
import multiprocessing as mp
from pathlib import Path
import time

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_comparison_metrics import paired_hac, holm
from baseline_base_evaluation import HORIZONS, WEIGHTS, base_path, evaluate, ratio_metrics, verify_rows
from baseline_base_sources import build_price_days, model_days, read_price_sources, schedule_inputs
from baseline_fill_inputs import FillInputs
from replay_baseline_d2e_fills import ROOT, publish, scope_sample
from run_baseline_base_position import (
    configurations, digest, emit, load_market, previous_checkpoint, read_artifact, seal_json, verified_payload,
)
from run_baseline_fill_rules import verify_context

D24 = ROOT / 'reports/2026-11/2026-11-10-model-szse344-factor-comparison.json'
END = '2025-09-30'
WORK = None


def member_records(document, registry, horizon):
    rows = [r for r in document['signed_oof_inventory']['receipts']
            if r['comparison']['scheme'] == 'G2' and r['horizon'] == horizon]
    baseline = [r for r in registry['objects'] if r['kind'] == 'oof_prediction' and r['horizon'] == horizon]
    expected = {(r['tree_id'], r['seed']): r for r in baseline}
    found = {(r['tree_id'], r['seed']): r for r in rows}
    input_hash = document['dedup']['frozen']['schemes']['G2']['input_hash']
    if len(expected) != 25 or len(rows) != 25 or set(found) != set(expected):
        raise ContractError('G2 requires the registered five-tree by five-seed grid')
    for key, row in found.items():
        if (row['iteration'] != expected[key]['iteration']
                or row['comparison']['input_hash'] != input_hash):
            raise ContractError('G2 input or iteration identity differs')
    return [found[key] for key in sorted(found)]


def read_g2(inputs, document, dates):
    tables, receipts = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for horizon in HORIZONS:
            rows = member_records(document, inputs.registry, horizon)
            first = inputs.read_frame(rows[0]['prediction'])
            keys = first[['date', 'code']]
            if (keys.duplicated().any() or sorted(set(keys.date)) != dates
                    or len(keys) != rows[0]['prediction_rows']):
                raise ContractError('G2 development keys or calendar differ')
            expected = pa.Table.from_pandas(keys, preserve_index=False)
            # 每个成员都经已有读取入口核对完整SHA、float32和日股键。
            arrays = list(pool.map(lambda row: inputs.read_member(row, expected), rows))
            tables.append(keys.assign(score=np.mean(arrays, axis=0, dtype=np.float64), horizon=horizon))
            receipts.extend(rows)
    return pd.concat(tables, ignore_index=True), receipts


def replace_scores(signals, predictions, market_codes):
    keys = ['date', 'horizon', 'code']
    if signals.duplicated(keys).any() or predictions.duplicated(keys).any():
        raise ContractError('Duplicate factor comparison keys')
    result = signals.copy()
    selected = result.code.isin(market_codes)
    source = predictions.set_index(keys, verify_integrity=True).score
    wanted = pd.MultiIndex.from_frame(result.loc[selected, keys])
    scores = source.reindex(wanted).to_numpy(float)
    if not np.isfinite(scores).all():
        raise ContractError('Candidate misses an admitted baseline stock-day')
    result.loc[selected, 'score'] = scores
    return result


def read_sse_model(model_source, directory, dates):
    reference = model_source['complete']
    local = directory / 'complete.json'
    if digest(local) != reference['sha256']:
        raise ContractError('Shanghai model completion SHA differs')
    record = json.loads(local.read_bytes())
    if (record['schema'] != 'sse-factor-extension-result-v1' or record['version_id'] != 'SSE+'
            or record['status'] != 'complete' or record['oof_days'] != 308 or record['test_days'] != 258
            or record['models'] != 50 or not 0 < record['retained'] <= 165
            or str(Path(reference['path']).parent / 'predictions.parquet') != record['scores']['path']):
        raise ContractError('Shanghai model completion identity differs')
    table = read_artifact(record['scores'], directory)
    if (list(table.columns) != ['date', 'code', 'score', 'horizon']
            or table.duplicated(['date', 'code', 'horizon']).any() or set(table.horizon) != set(HORIZONS)
            or any(sorted(part.date.unique()) != dates for _, part in table.groupby('horizon'))
            or table.score.dtype != np.float64 or not np.isfinite(table.score).all()):
        raise ContractError('Shanghai model scores do not match the replay')
    return table, record


def paired_signal(baseline, carry, predictions, dates):
    from baseline_fill_evaluation import signal
    from run_sse_candidate_diagnostics import merged_returns

    keys = ['date', 'horizon', 'code']
    paired = merged_returns(baseline, carry).merge(
        predictions.rename(columns={'score': 'candidate_score'}),
        on=keys, how='left', validate='one_to_one')
    if not np.isfinite(paired[['score', 'candidate_score', 'label']]).all().all():
        raise ContractError('Shanghai matched signal or outcome is absent')
    rows = {name: {} for name in ('B0', 'SSE+')}
    for horizon in HORIZONS:
        parts = {day: part for day, part in paired.loc[paired.horizon.eq(horizon)].groupby('date')}
        if sorted(parts) != dates:
            raise ContractError('Shanghai matched signal calendar differs')
        for name, field in (('B0', 'score'), ('SSE+', 'candidate_score')):
            rows[name][horizon] = [
                signal(part[field].to_numpy(), part.label.to_numpy(), np.ones(len(part), dtype=bool))
                for part in (parts[day] for day in dates)]
    return rows


def baseline_gate(rows, config, signed, count):
    if [r['date'] for r in rows] != signed['dates'][:count]:
        raise ContractError('Baseline gate calendar differs')
    for i, row in enumerate(rows):
        base, addition, fills = row['markets']
        expected = signed['series'][config.key][i]
        np.testing.assert_allclose(base, signed['base'][config.weight][i], rtol=1e-10, atol=1e-12)
        np.testing.assert_allclose(addition, expected[:2], rtol=1e-10, atol=1e-12)
        if [row['selected_sh'], row['selected_sz'], *fills] != expected[2:]:
            raise ContractError('Baseline gate selection or execution differs')


def run_one(job):
    name, config = job
    days, books, models, shanghai = WORK
    started = time.process_time()
    rows = evaluate(config, days, books[config.weight], models[name][config.horizon],
                    shanghai, 1., fee_rates=(BUY_FEE, SELL_FEE))
    return rows, time.process_time() - started


def period_metrics(rows, initial, *, periods=('oof', 'test_seen', 'test_unseen', 'all')):
    result = {}
    base = np.asarray([row['markets'][0] for row in rows])
    addition = np.asarray([row['markets'][1] for row in rows])
    initial = np.asarray(initial)
    for period in periods:
        positions = [i for i, row in enumerate(rows) if period == 'all' or row['stage'] == period]
        if not positions:
            continue
        start, stop = positions[0], positions[-1] + 1
        if positions != list(range(start, stop)):
            raise ContractError('Comparison periods must be continuous in the frozen calendar')
        before_b = base[start-1] if start else initial
        before_a = addition[start-1] if start else np.zeros(2)
        metrics = {}
        for market, columns in (('sh', [0]), ('sz', [1]), ('all', [0, 1])):
            start_wealth = float((before_b + before_a)[columns].sum())
            segment_wealth = (base[start:stop, columns] + addition[start:stop, columns]).sum(axis=1)
            metrics[market] = dict(absolute=float(segment_wealth[-1] / start_wealth - 1),
                excess=float((addition[stop-1] - before_a)[columns].sum() / before_b[columns].sum()),
                max_drawdown=ratio_metrics(segment_wealth, start_wealth)['max_drawdown'])
        result[period] = dict(start=rows[start]['date'], end=rows[stop-1]['date'], days=len(positions), markets=metrics)
    return result


def export_market(cfg, control):
    source = Path(cfg['east_source']) / 'prepare/manifest.json'
    local = control / 'export'
    local.mkdir(exist_ok=True)
    publication = ObjectPublication.for_path(source)
    manifest = local / 'manifest-wenjie.json'
    publication.stage_verified(source, manifest, expected_sha256=cfg['wenjie_manifest_sha256'],
                               maximum_bytes=1 << 20)
    value = verified_payload(json.loads(manifest.read_bytes()))
    total = manifest.stat().st_size
    for record in value['artifacts']:
        item = Path(record['path'])
        total += record['bytes']
        if total > 100 << 20:
            raise ContractError('Market transfer exceeds its budget')
        publication.stage_verified(item, local / item.name, expected_sha256=record['sha256'],
                                   maximum_bytes=100 << 20)
    emit('export_complete', files=len(value['artifacts']) + 1, bytes=total)


def run(cfg, control, output, objects, revision):
    full_dates, members, snapshots, plan, _ = schedule_inputs()
    oof_dates = [day for day in full_dates if day <= END]
    if len(oof_dates) != 308:
        raise ContractError('Expected 308 Development sessions')
    model_source = cfg.get('candidate_model')
    version = model_source['version_id'] if model_source else 'G2'
    if version not in ('G2', 'SSE+'):
        raise ContractError('Unsupported candidate model version')
    dates = full_dates if model_source else oof_dates
    origin = Path(cfg['attribution_source'])
    signed, source_sha = ObjectPublication.for_path(origin).read_json(origin / 'aggregate.json', with_sha256=True)
    if source_sha != cfg['aggregate_sha256']:
        raise ContractError('Prepared aggregate hash differs')
    prepared = signed['identity']['science']
    prepared_control = Path(cfg.get('prepared_control', str(control)))
    if (prepared_control.parent != control.parent or not prepared_control.name.startswith(('wangly-factor-strategy-comparison-', 'wangly-baseline-g2-'))
            or prepared_control.resolve() != prepared_control):
        raise ContractError('Unexpected prepared market control root')
    west, west_sha, ws, wc = load_market(cfg, 'wangly', prepared_control, origin, full_dates, prepared, pilot=False)
    east, east_sha, es, ec = load_market(cfg, 'wenjie', prepared_control, origin, full_dates, prepared, pilot=False)
    if west['stages'] != east['stages'] or any(west['stages'][day] != 'oof' for day in oof_dates):
        raise ContractError('The two markets use different Development coverage')
    stages = [west['stages'][day] for day in dates]
    if model_source and stages != ['oof'] * 308 + ['test_seen'] * 176 + ['test_unseen'] * 82:
        raise ContractError('Full candidate requires 308/176/82 signed sessions')
    old_path = Path(cfg['baseline_result']['path'])
    old, old_sha = ObjectPublication.for_path(old_path).read_json(old_path, with_sha256=True)
    if old_sha != cfg['baseline_result']['sha256'] or old['fees'] != dict(buy=BUY_FEE, sell=SELL_FEE):
        raise ContractError('Fee baseline identity differs')
    identity = dict(schema='csi2000-versioned-comparison-v1' if model_source else 'csi2000-g2-development-v1',
                    revision=revision,
                    baseline_sha256=old_sha, prepared_sha256=source_sha,
                    manifests=dict(wangly=west_sha, wenjie=east_sha), dates=dates,
                    fees=dict(buy=BUY_FEE, sell=SELL_FEE), trade_fractions=cfg['trade_fractions'])
    if version == 'G2':
        identity['d24_sha256'] = digest(D24)
    shanghai_model = version == 'SSE+'
    signal_rows = None
    if model_source:
        identity['candidate_model'] = model_source
        identity['versions'] = [dict(version_id='B0', parent_version_id=None,
            markets=dict(sse='sse340', szse='szse344')),
            dict(version_id=version, parent_version_id='B0', markets=(
                dict(sse=version, szse='szse344') if shanghai_model else dict(sse='sse340', szse=version)))]
    if shanghai_model:
        predictions, completed_model = read_sse_model(model_source, control / 'model', dates)
        signal_rows = paired_signal(es, ec, predictions, dates)
        identity['sse_model'] = completed_model
    jobs = [(name, c) for name in ('baseline', version) for c in configurations(cfg)]
    results, todo = {}, []
    for name, config in jobs:
        prior = previous_checkpoint(output, name, config.key, identity)
        if prior is None:
            todo.append((name, config))
        else:
            verify_rows(prior['rows'], dates, config, 1.)
            results[name, config.key] = prior['rows']
    cpu = 0.
    if todo:
        inputs = FillInputs('wangly', control)
        receipts = []
        if not shanghai_model:
            predictions, receipts = read_g2(inputs, json.loads(D24.read_bytes()), oof_dates)
        if model_source and not shanghai_model:
            from run_factor_model_comparison import read_test_predictions
            from algobench.ml.contracts import logical_hash

            def verified(name):
                record = model_source[name]
                path = Path(record['path'])
                value, actual = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
                if actual != record['sha256']:
                    raise ContractError(f'{name} source SHA differs')
                return value

            frozen = verified('frozen')
            test = read_test_predictions(verified('test'), expected_frozen_hash=logical_hash(frozen),
                dates=dates[len(oof_dates):], read_frame=inputs.read, frozen_models=frozen['models'])
            predictions = pd.concat([predictions, test], ignore_index=True)
        full_codes = sorted(set().union(*members.values()))
        codes = [name[:6] for name in full_codes]
        plan = [row for row in plan if row['execution_date'] <= dates[-1]]
        prices, _ = read_price_sources(inputs, sorted(set(dates) | {r['snapshot_date'] for r in plan}), codes)
        days = build_price_days(prices, codes, dates, members, snapshots, plan, dict(zip(dates, stages, strict=True)))
        shanghai = np.asarray([code.endswith('.XSHG') for code in full_codes])
        books = {weight: base_path(days, weight, 1., market=(~shanghai).astype(np.int8),
                                  fee_rates=(BUY_FEE, SELL_FEE)) for weight in WEIGHTS}
        signals = pd.concat([ws, es], ignore_index=True)
        signals = signals.loc[signals.date.isin(dates)].copy()
        carry = pd.concat([wc, ec], ignore_index=True)
        carry = carry.loc[carry.date.isin(dates)].copy()
        market = shanghai if shanghai_model else ~shanghai
        changed = replace_scores(signals, predictions, set(np.asarray(codes)[market]))
        models = {name: model_days(frame, carry, days, codes)
                  for name, frame in (('baseline', signals), (version, changed))}
        global WORK
        WORK = days, books, models, shanghai
        with ProcessPoolExecutor(max_workers=cfg['workers'], mp_context=mp.get_context('fork')) as pool:
            active = {pool.submit(run_one, job): job for job in todo}
            for future in as_completed(active):
                name, config = active[future]
                rows, seconds = future.result()
                verify_rows(rows, dates, config, 1.)
                if name == 'baseline':
                    baseline_gate(rows, config, old, len(dates))
                value = dict(identity=identity, rows=rows, cpu_seconds=seconds)
                seal_json(control / 'checkpoint.json', output / name / (config.key + '.json'), value, objects)
                results[name, config.key] = rows
                cpu += seconds
        emit('computed', paths=len(todo), cpu_seconds=cpu, prediction_members=len(receipts), scope=scope_sample())
    else:
        emit('resumed', reused=len(results), recomputed=0)
    result = dict(identity=identity, dates=dates, configurations=[dict(key=c.key, **asdict(c)) for c in configurations(cfg)],
                  base=old['base'], initial=old['initial'], series={}, statistics={}, primary={})
    if model_source:
        result.update(stages=stages, trading={}, statistics_by_period={}, metrics_by_period={})
    if signal_rows is not None:
        result['paired_signal'] = signal_rows
    result['base'] = {key: value[:len(dates)] for key, value in result['base'].items()}
    for config in configurations(cfg):
        left, right = (results[name, config.key] for name in ('baseline', version))
        baseline_gate(left, config, old, len(dates))
        for name, rows in (('baseline', left), (version, right)):
            result['series'].setdefault(name, {})[config.key] = [
                [*r['markets'][1], r['selected_sh'], r['selected_sz'], *r['markets'][2]] for r in rows]
            result['statistics'].setdefault(name, {})[config.key] = dict(
                cumulative=rows[-1]['addition'], daily_enhancement_bp=float(np.mean([r['enhancement'] for r in rows])) * 1e4)
            if model_source:
                result['trading'].setdefault(name, {})[config.key] = [r['trading'] for r in rows]
                result['metrics_by_period'].setdefault(name, {})[config.key] = period_metrics(
                    rows, old['initial'][config.weight])
        if config.q == 5 and config.trade_fraction == .1:
            result['primary'][config.key] = paired_hac([r['enhancement'] for r in left], [r['enhancement'] for r in right])
            if model_source:
                for stage in ('oof', 'test_seen', 'test_unseen', 'all'):
                    keys = [i for i, label in enumerate(stages) if stage == 'all' or label == stage]
                    result['statistics_by_period'].setdefault(stage, {})[config.key] = paired_hac(
                        [left[i]['enhancement'] for i in keys], [right[i]['enhancement'] for i in keys])
    adjusted = holm({key: value['lags']['5']['p_normal'] for key, value in result['primary'].items()})
    for key, value in result['primary'].items():
        value['holm_p'] = adjusted[key]
    if model_source:
        for primary in result['statistics_by_period'].values():
            observed = {key: row['lags']['5']['p_normal'] for key, row in primary.items()}
            reserved = () if shanghai_model else ('H01', 'H02', 'H03', 'H04', 'HALL')
            missing = {f'{candidate}/{key}': None for candidate in reserved for key in primary}
            adjusted = holm({**observed, **missing})
            for key, row in primary.items():
                row['holm_p'] = adjusted[key]
                row['holm_family_size'] = len(adjusted)
    durable_json(control / 'comparison.json', result)
    record = publish(control / 'comparison.json', output / 'comparison.json', objects)
    emit('complete', artifact=record, identity=identity, paths=len(results), rows=len(results)*len(dates))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--export-market', action='store_true')
    args = parser.parse_args()
    cfg = json.loads(args.config.read_bytes())
    args.control = Path(cfg['control'])
    run_name = 'factor-strategy-comparison' if cfg.get('candidate_model') else 'baseline-g2'
    output_limit = (1 << 30) if cfg.get('candidate_model') else (250 << 20)
    account, control, output, objects, admission = verify_context(args, run_name=run_name, output_limit=output_limit)
    control.mkdir(exist_ok=True)
    pa.set_cpu_count(4)
    pa.set_io_thread_count(1)
    if account != cfg['account'] or not 1 <= cfg['workers'] <= admission['cores']:
        raise ContractError('Account or worker budget differs')
    emit('admitted', account=account, revision=args.revision, admission=admission)
    if args.export_market and account == 'wenjie':
        export_market(cfg, control)
    elif not args.export_market and account == 'wangly':
        run(cfg, control, output, objects, args.revision)
    else:
        raise ContractError('Use wenjie for export and wangly for comparison')


if __name__ == '__main__':
    main()
