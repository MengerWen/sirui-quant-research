"""Recompute D20 from signed predictions and quote labels without fitting models."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import ModuleType, SimpleNamespace

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import report_szse344_d19 as report
import run_szse344_d19 as d19
from run_szse344_d19 import w5
from select_szse344_d19 import SOURCE_EVIDENCE, source_payload, THRESHOLD
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
from algobench.durable_control import durable_json
from algobench.ml.cohort_scheduler import EvaluationWorkers
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_contract import V2_CONFIG, load_contract
from algobench.ml.szse344_data import index_members
from algobench.ml.szse344_evaluation import (
    accumulator, checkpoint_summary, evaluate_checkpoint, metrics,
)
from sirui_trading_window import active_monotonic


TASK = 'szse344-absolute-returns-20261108'
CONTROL = d19.CONTROL.with_name(TASK)
HOT = d19.HOT.with_name('wangly-'+TASK)
OUTPUT = d19.OUTPUT.with_name(TASK)
EVIDENCE = w5.costs.REPORTS/'2026-11-07-model-szse344-selection-test-evidence.json'
PERSISTENT_LIMIT = 96 << 20


def emit(event, **values):
    row = dict(event=event, utc=datetime.now(timezone.utc).isoformat(), **values)
    print(json.dumps(row, ensure_ascii=False, allow_nan=False), flush=True)
    durable_json(CONTROL/'progress.json', row)


def scope_sample():
    group = w5.queue.scope_path()
    cpu = dict(line.split() for line in (group/'cpu.stat').read_text().splitlines())
    events = dict(line.split() for line in (group/'memory.events').read_text().splitlines())
    return dict(cpu_seconds=int(cpu['usage_usec'])/1e6,
        memory_current_bytes=int((group/'memory.current').read_text()),
        memory_peak_bytes=int((group/'memory.peak').read_text()), memory_events=events)


@contextmanager
def phase(name, ledger):
    start, before = active_monotonic(), scope_sample()
    emit('phase_start', phase=name, resources=before)
    try:
        yield
    finally:
        after = scope_sample()
        wall = active_monotonic()-start
        row = dict(phase=name, active_seconds=wall, **after)
        row['cpu_seconds'] = after['cpu_seconds']-before['cpu_seconds']
        row['effective_cores'] = row['cpu_seconds']/wall if wall else None
        ledger.append(row)
        emit('phase_end', **row)


def admission():
    account = w5.first.client('wangly').account()
    quota = account['details']['quota']['quota']
    # The accepted W5 floor is deliberately more conservative than a lagging summary.
    baseline = max(account['size'], w5.first.CAPACITY_FLOOR)
    projected = baseline+PERSISTENT_LIMIT+(1 << 30)
    if projected > quota:
        raise ContractError('S3 capacity admission failed')
    output = subprocess.check_output(['quota', '-w'], text=True, stderr=subprocess.DEVNULL)
    fields = next(line.split() for line in output.splitlines() if '/dev/' in line)
    free = (int(fields[3])-int(fields[1]))*1024
    if free < SYSTEM_FREE_RESERVE_BYTES+(32 << 20):
        raise ContractError('Personal ext4 headroom failed')
    hot_free = shutil.disk_usage('/tmp').free
    if hot_free < (4 << 30)+(256 << 20):
        raise ContractError('Hot filesystem admission failed')
    if w5.v4.other_computations(task=TASK):
        raise ContractError('Another research computation occupies wangly')
    probe = json.loads((CONTROL/'storage-probe.json').read_text())
    target = Path(probe['path'])
    if (target.parent != OUTPUT or not target.name.startswith('capacity-probe-')
            or not probe['available'] or not probe['readback_sha256'] == probe['sha256']
            or not w5.first.client('wangly').absent(target.relative_to('/home/wangly/hdd-store').as_posix())):
        raise ContractError('Task write/readback/delete probe is not complete')
    return dict(account=account, conservative_floor=baseline, projected_bytes=projected,
        persistent_limit_bytes=PERSISTENT_LIMIT, other_pending_bytes=0,
        failure_reserve_bytes=1 << 30, personal_free_bytes=free,
        quota_output=output, hot_free_bytes=hot_free, write_probe=probe)


def block_from_labels(labels, keys, day, horizon):
    if (labels.empty or not labels['date'].eq(day).all() or not labels['horizon'].eq(horizon).all()
            or labels['code'].duplicated().any()):
        raise ContractError('Signed labels have invalid date/horizon/stock identity')
    selected = labels.loc[labels['selection_eligible']].set_index('code')
    codes = keys.loc[keys['date'].eq(day), 'code'].to_numpy()
    if not len(codes) or len(codes) != len(set(codes)) or set(codes) != set(selected.index):
        raise ContractError('Prediction universe differs from signed eligible labels')
    selected = selected.reindex(codes)
    flags = {k: selected[k].to_numpy(bool) for k in ('new_listing', 'delisting')}
    for k in ('no_long', 'no_short', 'new_listing', 'delisting'):
        if not selected[k].isin([True, False]).all():
            raise ContractError('Unknown signed eligibility/security state')
    return SimpleNamespace(trade_date=date.fromisoformat(day), size=len(codes), stock_codes=codes,
        **{k: selected[k].to_numpy(float) for k in ('raw_return', 'short_return', 'mid_return')},
        **{k: selected[k].to_numpy(bool) for k in ('no_long', 'no_short')}, security_flags=flags)


def load_blocks(keys, dates, horizon, labels):
    if keys.duplicated(['date', 'code']).any() or list(keys['date'].drop_duplicates()) != dates:
        raise ContractError('Prediction days differ from the frozen calendar')
    def one(day):
        frame = w5.v4.sources.read_frame(labels[day]['artifacts'][horizon])
        return block_from_labels(frame, keys, day, horizon)
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(one, dates))


def imbalance(daily):
    frame = pd.DataFrame(daily)
    rows = []
    for (subset, q), group in frame.loc[frame.strategy.eq('A')].groupby(['subset', 'q'], sort=True):
        delta = (group['L_trades']-group['S_trades']).to_numpy(dtype=int)
        rows.append(dict(subset=subset, q=float(q), leg_quantile=float(q)/2, days=len(group),
            unequal_days=int(np.count_nonzero(delta)), long_more_days=int(np.count_nonzero(delta > 0)),
            short_more_days=int(np.count_nonzero(delta < 0)),
            difference_distribution={str(int(k)): int(v) for k, v in sorted(Counter(delta).items())},
            min_difference=int(delta.min()), max_difference=int(delta.max()),
            absolute_difference_p50=float(np.quantile(np.abs(delta), .5)),
            absolute_difference_p95=float(np.quantile(np.abs(delta), .95))))
    return rows


def summarize_evaluation(records, daily):
    rows = checkpoint_summary(records)
    for row in rows:
        row['status'] = '待定口径' if row.get('A_pending') else 'complete'
        row['posthoc'] = {name: metrics(row[key]) for name, key in (
            ('benchmark', 'benchmark'), ('excess_L', 'excess_long'), ('mid_L', 'mid_long'))}
    return dict(metrics=rows, imbalance=imbalance(daily))


def evaluate_models(blocks, predictions, identities, subsets):
    def one(pair):
        identity, scores = pair
        records, daily = evaluator.evaluate({'family': 'regression'},
            report.split_scores(scores, blocks), blocks, subsets=subsets)
        return dict(**identity, **summarize_evaluation(records, daily)), [dict(model=identity['id'], **r) for r in daily]
    with EvaluationWorkers(4, 4, evaluator=evaluate_checkpoint) as evaluator, ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(one, zip(identities, predictions, strict=True)))
    return [r for r, _ in results], [r for _, rows in results for r in rows]


def verify_saved_originals(receipts, predictions, blocks, folds, subsets):
    by_day = {str(b.trade_date): (b, score) for b, score in
              zip(blocks, report.split_scores(predictions, blocks), strict=True)}
    observed, reference = [], []
    legacy = excess_reference()
    for fold in folds:
        selected = [by_day[str(d)] for d in fold.validation_dates]
        rows, _ = evaluate_checkpoint({'family': 'regression'}, [s for _, s in selected],
            [b for b, _ in selected], subsets=subsets, return_basis='excess')
        observed += [dict(**r, fold_id=fold.fold_id, iteration=receipts['iteration']) for r in rows]
        original, _ = legacy.evaluate_checkpoint({'family': 'regression'}, [s for _, s in selected],
            [b for b, _ in selected], subsets=subsets)
        reference += [dict(**r, fold_id=fold.fold_id, iteration=receipts['iteration']) for r in original]
    bound = receipts['totals']
    expected = w5.v4.read_json(Path(bound['path']), bound['sha256'])
    identical = d19.verify_replay(reference, observed, receipts['iteration'])
    native, saved = [d19.accumulation_rows(rows, receipts['iteration']) for rows in (expected, observed)]
    if native.keys() != saved.keys():
        raise ContractError('Saved OOF evaluation lacks native accumulator coverage')
    differences = []
    for key, row in native.items():
        for field, value in row.items():
            if field not in saved[key] or w5.first.encoded(value) != w5.first.encoded(saved[key][field]):
                differences.append(dict(fold_id=key[0], subset=key[1], strategy=key[2], q=key[3],
                    field=field, native=value, saved=saved[key].get(field)))
    return dict(saved_float32_vs_8cc53ec2_rows=identical, native_rows=len(native),
        native_matching_rows=len(native)-len({(r['fold_id'], r['subset'], r['strategy'], r['q']) for r in differences}),
        native_full_market_L5_totals_match=not any((r['subset'], r['strategy'], r['q'], r['field']) ==
            ('all', 'L', .05, 'total') for r in differences), native_differences=differences)


@lru_cache(maxsize=1)
def excess_reference():
    """The published historical evaluator provides a same-input numerical reference."""
    path = '因子/algobench/src/algobench/ml/szse344_evaluation.py'
    source = subprocess.check_output(['git', 'show', '8cc53ec2:'+path])
    module = ModuleType('algobench.ml._d20_excess_reference')
    module.__package__ = 'algobench.ml'
    sys.modules[module.__name__] = module
    exec(compile(source, '<8cc53ec2:'+path+'>', 'exec'), module.__dict__)
    return module


def evaluate_ensemble(blocks, scores, subsets, controls):
    predictions = report.split_scores(scores, blocks)
    records, daily = evaluate_checkpoint({'family': 'regression'}, predictions, blocks, subsets=subsets)
    result = summarize_evaluation(records, daily)
    industries, caps, _ = controls
    neutral = [report.neutralized_scores(b, score, industries[str(b.trade_date)], caps.loc[str(b.trade_date)])
               for b, score in zip(blocks, predictions, strict=True)]
    neutral_blocks, residuals = zip(*neutral, strict=True)
    benchmarks = [float(b.mid_return[np.isfinite(b.mid_return)].mean()) for b in blocks]
    nr, nd = evaluate_checkpoint({'family': 'regression'}, residuals, neutral_blocks,
                                 subsets=subsets, benchmark_returns=benchmarks)
    result['neutralized'] = summarize_evaluation(nr, nd)
    result['neutralization_coverage'] = dict(eligible=sum(b.size for b in blocks),
        complete=sum(b.size for b in neutral_blocks), days=len(blocks))
    daily = [dict(model='ensemble', neutralized=False, **r) for r in daily]
    daily += [dict(model='ensemble', neutralized=True, **r) for r in nd]
    return result, daily


def publish_group(store, name, identity, blocks, predictions, identities, subsets, controls):
    receipt_path = OUTPUT/(name+'.json')
    if not store.absent(receipt_path):
        old = store.read(name+'.json')
        if old['identity'] != identity:
            raise ContractError('Completed D20 group has another input identity')
        record = old['daily']
        if w5.ObjectPublication.for_path(Path(record['path'])).readback_sha256(record['path']) != record['sha256']:
            raise ContractError('Completed D20 daily sequence is corrupt')
        emit('group_recovered', group=name)
        return old
    models, daily = evaluate_models(blocks, predictions, identities, subsets)
    ensemble = np.mean(predictions, axis=0, dtype=np.float64)
    result, ensemble_daily = evaluate_ensemble(blocks, ensemble, subsets, controls)
    daily = [dict(neutralized=False, **r) for r in daily]+ensemble_daily
    frame = pd.DataFrame(daily).drop(columns=['s7'], errors='ignore')
    local = HOT/(name+'.parquet')
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), local, compression='zstd')
    if local.stat().st_size > 16 << 20:
        raise ContractError('Daily output exceeds the group envelope')
    bound = store.publish(local, OUTPUT/local.name)
    local.unlink()
    result = dict(identity=identity, days=len(blocks), rows=sum(b.size for b in blocks),
        models=models, ensemble=result, daily=bound, daily_rows=len(frame))
    store.put(name+'.json', result)
    emit('group_signed', group=name, days=len(blocks), models=len(models), daily_rows=len(frame), bytes=bound['bytes'])
    return result


def checkpoint_audit(records, benchmarks_by_fold, selected, fifth_mean):
    grouped = defaultdict(list)
    for row in records:
        if (row['subset'], row['strategy'], row['q']) == ('all', 'L', .05):
            grouped[row['iteration']].append(row)
    curve, affected = [], []
    for iteration, rows in sorted(grouped.items()):
        score, = checkpoint_summary(rows)
        if (set(r['fold_id'] for r in rows) != set(benchmarks_by_fold)
                or any(r['total']['n'] != len(benchmarks_by_fold[r['fold_id']]) for r in rows)):
            raise ContractError('W5 checkpoint benchmark calendar is incomplete')
        benchmark = np.mean([v for r in rows for v in benchmarks_by_fold[r['fold_id']]])*1e4
        row = dict(iteration=iteration, days=score['days'], excess_mean_bp=score['mean_bp'],
            absolute_mean_bp=score['mean_bp']+float(benchmark), old_sharpe=score['sharpe'])
        curve.append(row)
        boundary = selected['mean_bp'] if selected is not None else fifth_mean
        if (score['sharpe'] is None or score['sharpe'] < THRESHOLD) and score['mean_bp'] > boundary:
            affected.append(dict(**row, kind='member_round' if selected else 'nonmember',
                                 comparison_excess_mean_bp=boundary))
    return curve, affected


def audit_d18(members, oof, development, folds, benchmark_maps):
    evidence = w5.costs.read_json(SOURCE_EVIDENCE)
    result = dict(selected=[], checkpoints=[], affected_checkpoints=[], cpu_estimates=[], unchanged=False)
    by_model = {r['id']: r for group in development.values() for r in group['models']}
    for horizon in w5.HORIZONS:
        signed = {r['tree_id']: r for r in members['members'][horizon]}
        selected = [r for r in oof['receipts'] if r['horizon'] == horizon and r['seed'] == d19.SEEDS[0]]
        if len(selected) != 5 or any(r['replay_rows'] != 540 for r in selected):
            raise ContractError('Original-seed prediction receipts lack T2 replay')
        for receipt in selected:
            row = report.l5(by_model[receipt['id']]['metrics'])
            result['selected'].append(dict(horizon=horizon, tree_id=receipt['tree_id'],
                iteration=receipt['iteration'], seed=receipt['seed'],
                **{k: row[k] for k in ('days', 'mean_bp', 'sharpe', 't')},
                qualified=row['sharpe'] is not None and row['sharpe'] >= THRESHOLD))
        benchmarks = {f.fold_id: [benchmark_maps[horizon][str(d)] for d in f.validation_dates] for f in folds}
        sources = evidence['latest_metrics'][horizon]
        if len(sources) != 31:
            raise ContractError('D18 audit requires all 31 stage-two trees')
        with ThreadPoolExecutor(max_workers=4) as pool:
            values = list(pool.map(source_payload, sources.values()))
        for binding, value in zip(sources.values(), values, strict=True):
            tree = binding['tree']
            curve, affected = checkpoint_audit(value['records'], benchmarks, signed.get(tree),
                                              min(r['mean_bp'] for r in signed.values()))
            result['checkpoints'].append(dict(horizon=horizon, tree_id=tree,
                source_sha256=binding['payload_sha256'], curve=curve))
            result['affected_checkpoints'] += [dict(horizon=horizon, tree_id=tree, **r) for r in affected]
            if affected:
                receipt = w5.ObjectPublication.for_path(Path(binding['path'])).read_json(binding['path'])
                cost = receipt.get('cost', {})
                rounds = max(r['iteration'] for r in affected)
                cpu = cost.get('raw_cpu_seconds', cost.get('worker_cpu_seconds'))
                model_rounds = cost.get('model_rounds')
                result['cpu_estimates'].append(dict(horizon=horizon, tree_id=tree,
                    required_checkpoints=[r['iteration'] for r in affected], train_through=rounds,
                    folds=15, cpu_hours=None if not cpu or not model_rounds else cpu/model_rounds*rounds*15/3600,
                    measured_cost=cost, basis='latest signed W5 CPU per model-round, 15 folds, original seed'))
    result['unchanged'] = all(r['qualified'] for r in result['selected']) and not result['affected_checkpoints']
    result['status'] = 'unchanged' if result['unchanged'] else 'stop_d18_members_or_rounds'
    result['threshold'] = THRESHOLD
    result['training_calls'] = 0
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if (os.getuid() != 1007 or revision != args.revision or
            subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'], text=True).strip()):
        raise ContractError('D20 requires the published clean wangly main revision')
    group = w5.queue.scope_path()
    quota, period = map(int, (group/'cpu.max').read_text().split())
    if quota > 4*period or int((group/'memory.max').read_text()) > 16 << 30 or int((group/'memory.swap.max').read_text()):
        raise ContractError('D20 guard exceeds 4 cores / 16 GiB / swap 0')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    CONTROL.mkdir(parents=True, exist_ok=True)
    (HOT/'reads').mkdir(parents=True, exist_ok=True)
    w5.v4.sources.HOT = HOT
    ledger = []
    with w5.first.coordination_lock(Path(os.environ['SIRUI_SCRATCH_ROOT'])/'locks/heavy_task.lock'):
        capacity = admission()
        durable_json(CONTROL/'admission.json', capacity)
        store = w5.first.Store(root=OUTPUT, control=CONTROL, hot=HOT)
        proof = w5.costs.read_json(EVIDENCE)['summary']
        docs = {name: w5.v4.read_json(d19.OUTPUT/name, sha) for name, sha in proof['documents'].items()}
        members, oof, frozen, test = [docs[k] for k in ('members.json', 'oof.json', 'frozen.json', 'test.json')]
        if (logical_hash(members) != proof['member_hash'] or oof['members_hash'] != proof['member_hash']
                or oof['status'] != 'complete' or test['status'] != 'complete'
                or test['frozen_hash'] != logical_hash(frozen) or len(oof['receipts']) != 50):
            raise ContractError('Signed D19 completion identities differ')
        expected_oof = {f'{h}-{m["tree_id"]}-{seed}': (h, m['tree_id'], m['iteration'], seed)
            for h, rows in members['members'].items() for m in rows for seed in d19.SEEDS}
        actual_oof = {r['id']: (r['horizon'], r['tree_id'], r['iteration'], r['seed']) for r in oof['receipts']}
        if (actual_oof != expected_oof or len(actual_oof) != 50
                or any(r['member_hash'] != proof['member_hash'] for r in oof['receipts'])):
            raise ContractError('OOF model members, rounds or seeds differ from frozen D19')
        source_identity = dict(documents=proof['documents'], collection_sha256=w5.v4.COLLECTION_SHA,
                               members_hash=proof['member_hash'], return_basis='absolute', schema='d20-v1')
        store.put('inputs.json', source_identity)
        durable_json(CONTROL/'execution.json', dict(revision=revision, argv=sys.argv,
            interpreter=sys.executable, python=sys.version, numpy=np.__version__, pandas=pd.__version__,
            pyarrow=pa.__version__, environment={k: os.environ.get(k) for k in
                ('SIRUI_VENV', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MALLOC_ARENA_MAX')},
            cpu_max=(group/'cpu.max').read_text(), memory_max=(group/'memory.max').read_text(),
            memory_swap_max=(group/'memory.swap.max').read_text()))
        collection = w5.v4.read_json(w5.v4.V3/'collection.json', w5.v4.COLLECTION_SHA)
        if not collection['complete'] or collection['contract_publication']:
            raise ContractError('Accepted quote-label collection is incomplete')
        labels = {r['date']: r for r in collection['days']}
        contract = load_contract(V2_CONFIG)
        folds = contract.folds(collection['development'])
        days = [str(d) for f in folds for d in f.validation_dates]
        if len(days) != 308 or len(set(days)) != 308:
            raise ContractError('D20 Development must contain 308 OOF days')
        with phase('controls', ledger):
            old = w5.v4.read_json(w5.v4.sources.OUTPUT/'inputs.json',
                '58d62d684e50c19cef59b1a6bb043905b081196842b56f075fefdcc1ca0a0b2c')
            test_days = [d for d in old['calendar'] if '2025-10-09' <= d <= test['end']]
            if len(test_days) != 258:
                raise ContractError('Signed test calendar must contain 258 days')
            controls = report.industry_and_size(sorted(set(days+test_days)))
            subsets, _ = w5.v4.prepare_subsets(folds)
        development, benchmark_maps, legacy_replay = {}, {}, {}
        for horizon in w5.HORIZONS:
            with phase('development-'+horizon, ledger):
                receipts = [r for r in oof['receipts'] if r['horizon'] == horizon]
                first = w5.v4.sources.read_frame(receipts[0]['prediction'])
                keys = first[['date', 'code']]
                blocks = load_blocks(keys, days, horizon, labels)
                benchmark_maps[horizon] = {str(b.trade_date): float(b.mid_return[np.isfinite(b.mid_return)].mean()) for b in blocks}
                expected = report.keys_for_blocks(blocks)
                with ThreadPoolExecutor(max_workers=4) as pool:
                    predictions = list(pool.map(lambda r: report.read_oof(r, expected), receipts))
                replay = {r['id']: verify_saved_originals(r, p, blocks, folds, subsets)
                          for r, p in zip(receipts, predictions, strict=True) if r['seed'] == d19.SEEDS[0]}
                legacy_replay[horizon] = replay
                emit('saved_oof_excess_verified', horizon=horizon,
                    rows={key: {k: v for k, v in row.items() if k != 'native_differences'} for key, row in replay.items()})
                identities = [{k: r[k] for k in ('id', 'tree_id', 'iteration', 'seed')} for r in receipts]
                identity = dict(source_identity, horizon=horizon, segment='development')
                development[horizon] = publish_group(store, 'development-'+horizon, identity,
                    blocks, predictions, identities, subsets, controls)
                del blocks, predictions, first
        results = []
        with phase('test-inputs', ledger):
            bound = old['constituents']
            snapshots = w5.v4.sources.read_frame(dict(bound, path=bound.get('persistent_path', bound['path'])))
        for source in test['rows']:
            horizon, segment = source['horizon'], source['segment']
            with phase('test-'+horizon+'-'+segment, ledger):
                frame = w5.v4.sources.read_frame(source['prediction'])
                dates = list(frame['date'].drop_duplicates())
                if (len(frame) != source['prediction_rows'] or len(dates) != source['days']
                        or dates != [d for d in test_days if source['start'] <= d <= source['end']]
                        or dates[0] != source['start'] or dates[-1] != source['end']):
                    raise ContractError('Signed test prediction coverage differs')
                blocks = load_blocks(frame[['date', 'code']], dates, horizon, labels)
                identities = [{k: r[k] for k in ('id', 'tree_id', 'iteration', 'seed')} for r in source['models']]
                if {r['id'] for r in identities} != {r['id'] for r in frozen['models'] if r['horizon'] == horizon}:
                    raise ContractError('Test prediction columns differ from frozen models')
                predictions = [frame[r['id']].to_numpy() for r in identities]
                if (len(identities) != 25 or any(v.dtype != np.float32 or not np.isfinite(v).all() for v in predictions)
                        or not np.array_equal(np.mean(predictions, axis=0, dtype=np.float64), frame['ensemble'].to_numpy())):
                    raise ContractError('Frozen test model scores or ensemble identity differs')
                subsets = {name: {day: index_members(snapshots, day, code) for day in dates}
                           for name, code in (('zz500', '000905.XSHG'), ('zz1000', '000852.XSHG'))}
                identity = dict(source_identity, horizon=horizon, segment=segment)
                results.append(publish_group(store, 'test-'+horizon+'-'+segment, identity,
                    blocks, predictions, identities, subsets, controls))
                del blocks, predictions, frame
        with phase('D18-audit', ledger):
            audit = audit_d18(members, oof, development, folds, benchmark_maps)
            store.put('d18-audit.json', audit)
        result = dict(status='complete' if audit['unchanged'] else audit['status'], revision=revision,
            inputs=source_identity, development=development, test=results, d18=audit,
            controls=controls[2], legacy_replay=legacy_replay, resources=ledger, capacity=capacity, training_calls=0,
            model_prediction_calls=0, SQL_queries=0, published_bytes=store.published_bytes)
        store.put('result.json', result)
        durable_json(CONTROL/'outcome.json', dict(status=result['status'], revision=revision,
            result_sha256=logical_hash(result), output=str(OUTPUT)))
        emit('finished', status=result['status'], output=str(OUTPUT), published_bytes=store.published_bytes)


if __name__ == '__main__':
    main()
