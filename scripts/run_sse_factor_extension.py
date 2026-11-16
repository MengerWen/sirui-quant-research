"""Fit the Shanghai candidate bank on the frozen B0 training and test schedule."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import _bootstrap
import lightgbm
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from threadpoolctl import threadpool_limits

import finish_szse344_d19 as finish
import report_szse344_d19 as report
import run_sse340_search as search
import run_szse344_d19 as d19
import sse340_sources as sources
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.durable_control import durable_json
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_comparison import append_features, deduplicate
from algobench.ml.szse344_runtime import sha256
from prepare_szse344_d24 import daily_slices, fit_sample
from project_sse_extension_inputs import OWNERS, RUN_NAME, SCOPES
from run_baseline_fill_rules import verify_context
from run_factor_model_comparison import g2_members, read_test_predictions
from sse340_evaluation import bind
from sse340_model_inputs import LABEL_SHA, REFERENCE, MarketInputs
from szse344_d24_inventory import ROOT, metadata
from szse344_d24_bins import IsolatedBins

VERSION = 'SSE+'
HORIZONS = ('morning', 'close')
REGISTRY = ROOT / 'reports/2026-11/2026-11-09-model-sse340-baseline-registration.json'


class Candidates:
    def __init__(self, manifests, inventory, days, names=None):
        selected = set(names) if names is not None else set().union(*(r['sources'] for _, r in manifests))
        self.columns = [row for row in inventory['candidates'] if row['variant_id'] in selected]
        self.sources = {}
        self.values = {}
        for directory, receipt in manifests:
            for kind, record in receipt['artifacts'].items():
                columns = [name for name in record['columns'] if name in selected]
                if not columns:
                    continue
                frame = pd.read_parquet(directory / record['path'], columns=[*SCOPES[kind], *columns],
                    filters=[('date', '>=', days[0]), ('date', '<=', days[-1])])
                frame = frame.loc[frame.date.isin(days)].set_index(SCOPES[kind], verify_integrity=True)
                if self.values.keys() & set(columns):
                    raise ContractError('Shanghai candidate sources overlap')
                self.values.update({name: frame[name] for name in columns})
                self.sources.update({name: receipt['sources'][name] for name in columns})
        if set(self.values) != selected or len(self.columns) != len(selected):
            raise ContractError('Shanghai candidate coverage differs')
        self.slices = daily_slices(self.values)
        market = SimpleNamespace(read_json=sources.read_json, sources=sources)
        self.industries, self.industry_snapshots = bind(report.industry_for_days, REFERENCE=REFERENCE,
            w5=SimpleNamespace(v4=market))(days)

    def append(self, panel):
        day = str(panel.date.iloc[0])
        result = {}
        for name, series in self.values.items():
            if name in self.slices:
                result[name] = series.iloc[self.slices[name].get(day, slice(0, 0))]
            else:
                result[name] = series.reindex([day])
        return append_features(panel, result, self.columns, industry=self.industries[day])


def verify_projections(control, dates):
    manifests = []
    for account, expected in OWNERS.items():
        directory = (control / 'projection') if account == 'wenjie' else (control / 'wangly')
        receipt = json.loads((directory / 'manifest.json').read_bytes())
        if (receipt['schema'] != 'sse-factor-projection-v1' or receipt['account'] != account
                or receipt['dates'] != dates or receipt['calendar_sha256'] != sources.CALENDAR_SHA
                or len(receipt['sources']) != expected):
            raise ContractError(f'Shanghai projection manifest differs: {account}')
        for kind, record in receipt['artifacts'].items():
            path = directory / f'{kind}.parquet'
            if (kind not in SCOPES or path.name != record['path'] or path.stat().st_size != record['bytes']
                    or sha256(path) != record['sha256']):
                raise ContractError(f'Shanghai projection payload differs: {account}/{kind}')
        manifests.append((directory, receipt))
    return manifests


def frozen_members(contract, training_scheme, all_columns):
    registry = json.loads(REGISTRY.read_bytes())
    identity = registry['identity']
    references = {r['horizon']: r for r in registry['objects'] if r['kind'] == 'members'}
    if (identity['feature_count'] != 340 or tuple(identity['seeds']) != d19.SEEDS
            or contract.contract_hash() != identity['contract_hash']):
        raise ContractError('Shanghai B0 contract differs')
    selected = {}
    for horizon in HORIZONS:
        source = references[horizon]
        original = sources.read_json(source['path'], source['sha256'])
        if logical_hash(original) != identity['horizons'][horizon]['members_logical_hash']:
            raise ContractError(f'Shanghai B0 members differ: {horizon}')
        rows = original['members'][horizon]
        if [(r['tree_id'], r['iteration']) for r in rows] != [
                (r['tree_id'], r['iteration']) for r in identity['horizons'][horizon]['members']]:
            raise ContractError(f'Shanghai B0 rounds differ: {horizon}')
        selected[horizon] = rows
    members = dict(schema='sse-factor-extension-members-v1', members=selected, input_hash=LABEL_SHA,
        seeds=list(d19.SEEDS), contract_hash=contract.contract_hash(),
        baseline_members={h: r['sha256'] for h, r in references.items()})
    return g2_members(members, training_scheme, training_scheme['input_hash'], all_columns, version_id=VERSION)


def prepare(inputs, contract, manifests, inventory):
    candidates = Candidates(manifests, inventory, inputs.collection['development'])
    names = [r['variant_id'] for r in candidates.columns]
    data, folds, receipt = inputs.development(contract, append_day=candidates.append, added_columns=names)
    if (len(inputs.columns) != 340 or len(names) != 165 or len(receipt['development_dates']) != 425
            or len(receipt['validation_dates']) != 308 or len(folds) != 15):
        raise ContractError('Shanghai Development schedule or feature coverage differs')
    blocks = list(data['morning'].values())
    for offset, row in enumerate(candidates.columns, start=340):
        if not any(np.isfinite(block.features[:, offset]).any() for block in blocks):
            raise ContractError(f'No usable Development values: {row["variant_id"]}')
    with threadpool_limits(limits=16, user_api='blas'):
        dedup = deduplicate(blocks, inputs.columns, candidates.columns,
                            inventory['dedup_order'], inventory['preferred'])
    chosen = set(dedup['retained'])
    if not chosen:
        raise ContractError('No Shanghai candidate remains after deduplication')
    columns = [r for r in candidates.columns if r['variant_id'] in chosen]
    retained = [r['variant_id'] for r in columns]
    positions = [*range(340), *(340 + i for i, n in enumerate(names) if n in chosen)]
    for day, morning in data['morning'].items():
        matrix = np.ascontiguousarray(morning.features[:, positions])
        for horizon in HORIZONS:
            data[horizon][day] = replace(data[horizon][day], features=matrix)
    receipt.update(columns=[*inputs.columns, *retained])
    scheme = dict(scheme=VERSION, baseline_feature_sha256=sources.COLLECTION_SHA, baseline_label_sha256=LABEL_SHA,
        columns=columns, sources={n: candidates.sources[n] for n in retained}, dedup=dedup,
        categorical_indices=[340 + i for i, r in enumerate(columns) if r['type'] == 'categorical'],
        industry_snapshots=candidates.industry_snapshots)
    return data, folds, receipt, dict(scheme, input_hash=logical_hash(scheme))


def stage_predictions(decisions, inputs, readback, frozen, oof_dates, target):
    rows = []
    for horizon in HORIZONS:
        members = [r for r in decisions['receipts'] if r['horizon'] == horizon]
        if len(members) != 25 or len({(r['tree_id'], r['seed']) for r in members}) != 25:
            raise ContractError('Shanghai OOF requires 25 distinct members per horizon')
        first = sources.read_frame(members[0]['prediction'])
        keys = first[['date', 'code']]
        if keys.duplicated().any() or sorted(set(keys.date)) != oof_dates:
            raise ContractError('Shanghai OOF keys or calendar differ')
        expected = pa.Table.from_pandas(keys, preserve_index=False)
        read_oof = bind(report.read_oof, w5=SimpleNamespace(v4=SimpleNamespace(sources=sources)))
        with ThreadPoolExecutor(max_workers=8) as pool:
            members_scores = list(pool.map(lambda row: read_oof(row, expected), members))
        rows.append(keys.assign(score=np.mean(members_scores, axis=0, dtype=np.float64), horizon=horizon))
    frozen_hash = logical_hash(frozen)
    model_by_id = {r['id']: r for r in frozen['models']}
    def test_member(row):
        # The compact Test receipt binds member IDs through the frozen manifest hash.
        if set(row) == {'id'}:
            return {k: model_by_id[row['id']][k] for k in ('id', 'tree_id', 'seed', 'iteration')}
        return row
    full_test = dict(readback, rows=[dict(part, models=[test_member(r) for r in part['models']])
                                     for part in readback['rows']])
    rows.append(read_test_predictions(full_test, expected_frozen_hash=frozen_hash,
        dates=inputs.test_dates, read_frame=sources.read_frame, frozen_models=frozen['models']))
    result = pd.concat(rows, ignore_index=True)
    if (result.duplicated(['date', 'code', 'horizon']).any()
            or sorted(set(result.date)) != oof_dates + inputs.test_dates):
        raise ContractError('Shanghai full-window score coverage differs')
    pq.write_table(pa.Table.from_pandas(result, preserve_index=False), target, compression='zstd')
    return dict(path=target.name, sha256=sha256(target), bytes=target.stat().st_size, rows=len(result))


def infer(inputs, manifests, inventory, scheme, frozen, store, monitor):
    frozen_hash = logical_hash(frozen)
    test = store.optional('test.json')
    if test is not None:
        if test['frozen_hash'] != frozen_hash:
            raise ContractError('Shanghai Test frozen identity differs')
        return test
    store.put('test-inputs.json', dict(frozen_hash=frozen_hash, days=inputs.test_dates,
        input_hash=scheme['input_hash']))
    selected = [r['variant_id'] for r in scheme['columns']]
    candidate = Candidates(manifests, inventory, inputs.test_dates, names=selected)
    def read_frame(record):
        frame = inputs.read_frame(record)
        return candidate.append(frame) if 'collection_day' in record else frame

    market = SimpleNamespace(HORIZONS=HORIZONS, v4=SimpleNamespace(sources=SimpleNamespace(read_frame=read_frame)))
    prepare_test = bind(finish.prepare_test, w5=market)
    predict = bind(finish.test_predictions, HOT=store.hot)
    rows = []
    for segment, start, stop in finish.SEGMENTS:
        dates = [day for day in inputs.test_dates if start <= day <= (stop or inputs.test_end)]
        blocks = prepare_test(dates, inputs.feature_rows, inputs.labels, [*inputs.columns, *selected], monitor.check)
        for horizon in HORIZONS:
            name = Path('test') / f'{horizon}-{segment}.json'
            row = store.optional(name)
            if row is None:
                current = [day[horizon] for day in blocks]
                models = [r for r in frozen['models'] if r['horizon'] == horizon]
                scores = [np.asarray(value, dtype=np.float32) for value in predict(models, current, monitor.check)]
                frame = report.keys_for_blocks(current).append_column('ensemble',
                    pa.array(np.mean(scores, axis=0, dtype=np.float64)))
                for model, values in zip(models, scores, strict=True):
                    frame = frame.append_column(model['id'], pa.array(values))
                local = store.hot / f'{horizon}-{segment}.parquet'
                pq.write_table(frame, local, compression='zstd')
                signed = store.publish(local, store.root / 'test' / local.name)
                local.unlink()
                row = dict(horizon=horizon, segment=segment, frozen_hash=frozen_hash, prediction=signed,
                           prediction_rows=frame.num_rows, models=[{k: r[k] for k in ('id', 'tree_id', 'seed', 'iteration')} for r in models])
                store.put(name, row)
            rows.append(row)
    result = dict(status='complete', frozen_hash=frozen_hash, rows=rows, end=inputs.test_end,
                  days=len(inputs.test_dates), training_calls=0, version_id=VERSION)
    store.put('test.json', result)
    return result


def publish_predictions(store, inputs, control, revision, monitor):
    with search.meter('prediction_readback', monitor):
        source = store.read('inputs.json')
        oof = store.read('oof.json')
        frozen = store.read('frozen.json')
        test = store.read('test.json')
        member_hash = logical_hash(source['members'])
        revisions = {r['fit_revision'] for r in frozen['models']}
        if (oof['members_hash'] != member_hash or frozen['member_hash'] != member_hash
                or oof['status'] != 'complete' or frozen['status'] != 'frozen'
                or len(frozen['models']) != 50 or len(revisions) != 1
                or frozen['days'] != source['source']['development_dates']):
            raise ContractError('Shanghai OOF and refit lineage differs')
        artifact = stage_predictions(oof, inputs, test, frozen, source['source']['validation_dates'],
                                     control / 'predictions.parquet')
        signed = store.publish(control / artifact['path'], store.root / artifact['path'])
        scheme = source['scheme']
        complete = dict(schema='sse-factor-extension-result-v1', status='complete', version_id=VERSION,
                        revision=revisions.pop(), readback_revision=revision,
                        input_hash=scheme['input_hash'], retained=len(scheme['columns']),
                        oof_days=308, test_days=258, models=len(frozen['models']),
                        frozen_hash=logical_hash(frozen), scores=signed)
        monitor.check()
        store.put('complete.json', complete)
        durable_json(control / 'model-complete.json', complete)
        print(json.dumps(dict(event='model_complete', **complete)), flush=True)


def isolated_queue(contract, jobs, **options):
    options.update(bin_slots=4, initialization_slots=min(3, len(jobs)))
    return run_cohort_queue(contract, jobs, **options)


def verify_isolated_fold(contract, members, data, fold, training, store, cache, check):
    name = 'isolated-binning-verification.json'
    if store.optional(name) is not None:
        return
    job = next(d19.member_jobs(members, data, [fold], None, comparison=training))
    previous = store.optional(Path('oof') / (job['id'] + '.json'))
    if previous is None:
        return
    observed = {}

    def collect(job, result, states):
        if not result['censored']:
            observed['scores'] = d19.prediction_table(states, result['predictions']).to_pandas()

    run_cohort_queue(contract, [job], workers=16, cohort_window=1, bin_slots=4,
        evaluation_workers=8, dataset_cache=cache, deadline=check, runner=d19.prediction_cohort,
        on_complete=collect)
    expected = sources.read_frame(previous['prediction'])
    keys = observed['scores'][['date', 'code']]
    exact = expected.set_index(['date', 'code'], verify_integrity=True).reindex(pd.MultiIndex.from_frame(keys))
    np.testing.assert_array_equal(observed['scores'].score.to_numpy(), exact.score.to_numpy())
    store.put(name, dict(rows=len(keys), fold=fold.fold_id, member=job['id'],
        reference=previous['prediction'], input_hash=training['input_hash'], equality='float32_exact'))
    print(json.dumps(dict(event='isolated_bin_verified', rows=len(keys), fold=fold.fold_id)), flush=True)


def run(args):
    account, control, output, _, admission = verify_context(args, run_name=RUN_NAME, output_limit=6 << 30)
    if (account != 'wenjie' or admission['cores'] != 16 or admission['hot_free'] < 16 << 30
            or os.environ.get('MALLOC_ARENA_MAX') != '2' or sha256(Path(lightgbm.basic._LIB._name)) != search.w5.v4.LIBRARY_SHA):
        raise ContractError('Shanghai fit scope, allocator, native library or space differs')
    hot = control / 'hot'
    hot.mkdir(exist_ok=True)
    search.w5.queue.CONTROL = control / 'attempts'
    search.w5.queue.CONTROL.mkdir(exist_ok=True)
    monitor = search.w5.queue.Monitor()
    monitor.sample()
    monitor.thread.start()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    # The registered Shanghai contract provides the scientific identity.
    contract = search.load_contract(close_only=True)
    if args.readback_only:
        store = search.Store(output, control / 'receipts', hot)
        publish_predictions(store, MarketInputs(hot), control, args.revision, monitor)
        monitor.finish()
        return
    with search.meter('development_inputs', monitor):
        inputs = MarketInputs(hot)
        manifests = verify_projections(control, inputs.dates)
        inventory = metadata()
        data, folds, receipt, scheme = prepare(inputs, contract, manifests, inventory)
        members = frozen_members(contract, scheme, receipt['columns'])
    probe_path = control / 'native-probe.json'
    if args.probe or not probe_path.exists():
        with search.meter('native_probe', monitor):
            measures = [fit_sample(contract, members, h, folds[-1], data[h], scheme,
                list(range(len(receipt['columns']))), hot, monitor.group, memory_limit=45 << 30)
                for h in HORIZONS]
        peak = int((monitor.group / 'memory.peak').read_text())
        if peak >= 45 << 30:
            raise ContractError('Shanghai probe exceeds reserved memory')
        durable_json(probe_path, dict(revision=args.revision, input_hash=scheme['input_hash'],
            member_hash=logical_hash(members), measures=measures, admission=admission, peak_bytes=peak))
        print(json.dumps(dict(event='probe_complete', retained=len(scheme['columns']),
                              measures=measures, peak_bytes=peak), ensure_ascii=False), flush=True)
        if args.probe:
            monitor.finish()
            return

    probe = json.loads(probe_path.read_bytes())
    if (probe['input_hash'] != scheme['input_hash']
            or probe['member_hash'] != logical_hash(members) or probe['peak_bytes'] >= 45 << 30):
        raise ContractError('Shanghai native probe identity differs')

    store = search.Store(output, control / 'receipts', hot)
    store.put('inputs.json', dict(source=receipt, scheme=scheme, members=members, probe=probe))
    recover = bind(d19.recover, OUTPUT=store.root)
    check = monitor.check
    market = SimpleNamespace(HORIZONS=HORIZONS, first=search.w5.first, W5TimeLimit=search.w5.W5TimeLimit,
        v4=SimpleNamespace(prepare_subsets=lambda _: (None, {})))
    with TemporaryDirectory(dir=hot, prefix='training-bins-') as directory:
        cache = IsolatedBins(data, Path(directory), input_hash=scheme['input_hash'])
        training = {k: scheme[k] for k in ('scheme', 'input_hash', 'categorical_indices')}
        try:
            with search.meter('isolated_bin_verification', monitor):
                verify_isolated_fold(contract, members, data, folds[-1], training, store, cache, check)
            with search.meter('oof', monitor):
                train_oof = bind(d19.train_oof, w5=market, recover=recover, CONTROL=control,
                                 run_cohort_queue=isolated_queue)
                train_oof(contract, members, store, cache, monitor, check,
                          prepared=(data, folds, receipt), comparison=training)
            with search.meter('final_refits', monitor):
                refit = bind(finish.final_refits, HOT=hot, CONTROL=control, OUTPUT=output,
                    optional=lambda _, name: store.optional(name), run_cohort_queue=isolated_queue,
                    run=SimpleNamespace(recover=recover, fixed_cohort=d19.fixed_cohort))
                frozen = refit(contract, members, store, cache, monitor, check, data,
                               receipt['development_dates'], args.revision)
        finally:
            cache.close()
        print(json.dumps(dict(event='isolated_bin_usage', **cache.summary())), flush=True)
    data.clear()
    with search.meter('test_inference', monitor):
        test = infer(inputs, manifests, inventory, scheme, frozen, store, monitor)
    publish_predictions(store, inputs, control, args.revision, monitor)
    monitor.finish()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--probe', action='store_true')
    mode.add_argument('--readback-only', action='store_true')
    run(parser.parse_args())
