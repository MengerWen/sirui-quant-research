"""Run the authorized SZSE diagnostic using the frozen D19 training entry."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import traceback
import uuid

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from threadpoolctl import threadpool_limits

import run_szse344_d19 as t2
from run_szse344_d19 import w5
from report_szse344_d19 import read_oof, keys_for_blocks
from _market_diagnostics import (column_groups, spearman_matrix, rank_ic, spectral_summary,
    freeze_clusters, group_indices, sampling_indices, bitwise_float32, signed_reduction,
    share_summary, choose_sample)
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_contract import load_contract, V2_CONFIG
from algobench.ml.szse344_runtime import sha256, check_memory
from algobench.ml.cohort_scheduler import run_cohort_queue
from sirui_trading_window import ActiveTimer, active_monotonic


TASK = 'szse344-collinearity-shap-20261108'
CONTROL = Path('/home/wangly/.local/state/sirui')/TASK
HOT = Path('/tmp/wangly-' + TASK)
OUTPUT = Path('/home/wangly/hdd-store/outputs/sirui')/TASK
REPO = Path(__file__).resolve().parents[1]
REGISTRATION = REPO/'reports/2026-11/2026-11-08-model-szse344-baseline-registration.json'
ACCEPTED_CONTRACT = '2d813985066d575f231032f8d25379eafcea45b88a2e9962ea668b16c4b21527'
SEED, LIMIT, MARKET = 20260918, 5*3600, 'XSHE'
PERSISTENT_LIMIT = 128 << 20


def emit(event, **fields):
    print(json.dumps(dict(event=event, utc=datetime.now(timezone.utc).isoformat(), **fields)), flush=True)


def validate_inputs(contract):
    registration = json.loads(REGISTRATION.read_text(encoding='utf-8'))
    identity = registration['identity']
    if contract.contract_hash() != ACCEPTED_CONTRACT:
        raise ContractError('Input identity: unaccepted current contract hash')
    source = next(r for r in registration['provenance']['source_documents']
                  if r['path'].endswith('/members.json'))
    members = w5.v4.read_json(Path(source['path']), source['sha256'])
    if (logical_hash(members) != identity['members_logical_hash']
            or members['input_hash'] != identity['input_hash']
            or members['contract_hash'] != identity['contract_hash']
            or identity['input_hash'] != w5.v4.COLLECTION_SHA):
        raise ContractError('Input identity: registered member or collection identity differs')
    collection = w5.v4.read_json(w5.v4.V3/'collection.json', identity['input_hash'])
    if not collection['complete'] or len(collection['development']) != 425:
        raise ContractError('Input identity: incomplete Development')
    return registration, members


@contextmanager
def execution(args):
    import lightgbm as lgb
    if (os.getuid() != 1007 or Path.home() != Path('/home/wangly')
            or subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() != args.revision
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'], text=True).strip()):
        raise ContractError('Execution requires the published clean wangly checkout')
    if (os.environ.get('MALLOC_ARENA_MAX') != '2'
            or sha256(lgb.basic._LIB._name) != w5.v4.LIBRARY_SHA):
        raise ContractError('Native library or allocator identity differs')
    contract = load_contract(V2_CONFIG)
    registration, members = validate_inputs(contract)
    group = w5.queue.scope_path()
    quota, period = map(int, (group/'cpu.max').read_text().split())
    if (quota != 16*period or int((group/'memory.max').read_text()) != 100 << 30
            or int((group/'memory.swap.max').read_text())):
        raise ContractError('Actual guard must be 16 cores, 100GiB and swap0')
    for path in (CONTROL, HOT):
        if any(p.is_symlink() for p in (path, *path.parents)) or path.exists() and path.stat().st_uid != os.getuid():
            raise ContractError('Task path owner or boundary differs')
        path.mkdir(mode=0o700, exist_ok=True)
    started, expired = active_monotonic(), threading.Event()
    if not 0 <= args.prior_seconds < LIMIT:
        raise w5.W5TimeLimit()
    timer = ActiveTimer(LIMIT-args.prior_seconds, expired.set)
    timer.start()
    w5.queue.CONTROL = CONTROL
    monitor = w5.queue.Monitor()
    monitor.sample()
    monitor.thread.start()
    cache, store, error, status = None, None, None, 'failed'
    attempt = uuid.uuid4().hex[:12]
    def check():
        monitor.check()
        check_memory(w5.MEMORY_LINE)
        if expired.is_set():
            raise w5.W5TimeLimit()
        return False
    try:
        # The shared admission retains its conservative account floor and other-job check.
        w5.first.PERSISTENT_LIMIT = PERSISTENT_LIMIT
        capacity = w5.first.admission(task=TASK)
        baseline = w5.costs.read_json(t2.SOURCE_EVIDENCE)['resident_admission']
        resident = w5.resident_admission(baseline['observed_peak_bytes'], baseline['reference_window'],
                                       int((group/'memory.current').read_text()))
        if resident['cohort_window'] < 3:
            raise ContractError('Memory admission does not support the signed three-cohort schedule')
        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        store = w5.first.Store(root=OUTPUT, control=CONTROL/'published', hot=HOT)
        page = store.objects.page(OUTPUT.relative_to('/home/wangly/hdd-store').as_posix()+'/', limit=1000)
        if not page['complete']:
            raise ContractError('Task object count exceeds the bounded inventory')
        store.published_bytes = sum(r['bytes'] for r in page['rows'])
        w5.v4.sources.HOT = HOT
        cache = w5.DatasetCache(HOT/'bins', members['input_hash'], budget_bytes=4 << 30,
                               bin_threads=8, temporary_root=HOT, temporary_budget=8 << 30)
        cache.check_fields = w5.restore_current_weights
        identity = dict(schema='market-diagnostics-v1', market=MARKET,
            contract_hash=ACCEPTED_CONTRACT, frozen_contract_hash=members['contract_hash'],
            input_hash=members['input_hash'], member_hash=logical_hash(members),
            diagnostic_source_sha256=sha256(REPO/'scripts/_market_diagnostics.py'))
        durable_json(CONTROL/'active-start.json', dict(started=started, prior_seconds=args.prior_seconds))
        store.put('identity.json', identity)
        store.put(f'attempts/{attempt}-admission.json', dict(revision=args.revision,
            executable=sys.executable, library_sha256=w5.v4.LIBRARY_SHA, argv=sys.argv,
            capacity=capacity, resident=resident, prior_seconds=args.prior_seconds,
            training=dict(cpu_slots=16, cohorts=3, bin_slots=8, resident_models=45, threads_per_model=1),
            shap=dict(workers=2, threads_per_model=8), identity=identity))
        with threadpool_limits(limits=1, user_api='blas'):
            yield dict(contract=contract, registration=registration, members=members, store=store,
                cache=cache, monitor=monitor, check=check, identity=identity, attempt=attempt)
        check()
        status = 'complete'
    except w5.W5TimeLimit:
        status, error = 'time_limit_stop', traceback.format_exc()
        raise
    except BaseException:
        error = traceback.format_exc()
        raise
    finally:
        timer.cancel()
        timer.join(2)
        if cache is not None:
            cache.close()
        monitor.stop.set()
        monitor.thread.join(10)
        resources = monitor.sample(final=True)
        wall = active_monotonic()-started
        outcome = dict(status=status, revision=args.revision, error=error, resources=resources,
            active_wall_seconds=wall, cumulative_active_seconds=args.prior_seconds+wall,
            effective_cores=resources['cpu_seconds']/max(wall, 1e-9))
        durable_json(CONTROL/f'{attempt}-outcome.json', outcome)
        if store is not None:
            store.publish(CONTROL/f'{attempt}-outcome.json', OUTPUT/f'attempts/{attempt}-outcome.json')
        emit('outcome', **outcome)


def put_arrays(store, name, **arrays):
    local = HOT/(uuid.uuid4().hex+'.npz')
    try:
        np.savez_compressed(local, **arrays)
        return store.publish(local, OUTPUT/name)
    finally:
        local.unlink(missing_ok=True)


def arrays_from(record):
    local = HOT/(uuid.uuid4().hex+'.npz')
    try:
        ObjectPublication.for_path(record['path']).stage_verified(record['path'], local,
            expected_sha256=record['sha256'], maximum_bytes=32 << 20)
        with np.load(local, allow_pickle=False) as loaded:
            return {key: loaded[key].copy() for key in loaded.files}
    finally:
        local.unlink(missing_ok=True)


def phase_start(monitor):
    return active_monotonic(), monitor.read_cpu()


def phase_end(monitor, start):
    wall, cpu = active_monotonic()-start[0], monitor.read_cpu()-start[1]
    return dict(active_wall_seconds=wall, scope_cpu_seconds=cpu, effective_cores=cpu/max(wall, 1e-9))


def s1(resources, data, source):
    store, check, monitor = (resources[k] for k in ('store', 'check', 'monitor'))
    if not store.absent(OUTPUT/'s1.json'):
        result = store.read('s1.json')
        if result['identity_hash'] != logical_hash(resources['identity']):
            raise ContractError('S1 recovery identity differs')
        for record in result['artifacts'].values():
            if ObjectPublication.for_path(record['path']).readback_sha256(record['path']) != record['sha256']:
                raise ContractError('S1 signed artifact changed')
        return result, store.read('groups.json')
    started = phase_start(monitor)
    columns, dates = source['columns'], source['development_dates']
    groups = column_groups(columns, market=MARKET)
    counts = {category: sum(r['category'] == category for r in groups['rows'])
              for category in ('algorithm', 'cancel_phase', 'depth_match')}
    if counts != dict(algorithm=272, cancel_phase=48, depth_match=24):
        raise ContractError('Input identity: feature category counts differ')
    total = np.zeros((len(columns), len(columns)))
    days_count = np.zeros_like(total, dtype=np.int32)
    ic = {h: [] for h in w5.HORIZONS}
    coverage = []
    def one(day):
        check()
        block = data['morning'][day]
        corr = spearman_matrix(block.features)
        values = {h: rank_ic(data[h][day].features, data[h][day].raw_return) for h in w5.HORIZONS}
        return corr, values, dict(date=day, stocks=block.size,
            missing_feature_cells=int((~np.isfinite(block.features)).sum()),
            undefined_pairs=int((~np.isfinite(corr)).sum()))
    with ThreadPoolExecutor(max_workers=16) as pool:
        for index, (corr, values, cov) in enumerate(pool.map(one, dates), 1):
            valid = np.isfinite(corr)
            total += np.where(valid, corr, 0.)
            days_count += valid
            for h in ic:
                ic[h].append(values[h])
            coverage.append(cov)
            if index % 25 == 0:
                durable_json(CONTROL/'progress.json', dict(stage='S1', completed=index, expected=len(dates)))
                emit('s1_day', completed=index, expected=len(dates))
    mean = np.divide(total, days_count, out=np.zeros_like(total), where=days_count > 0)
    groups, clusters, tree = freeze_clusters(groups, mean)
    group_record = store.put('groups.json', groups)
    matrix_record = put_arrays(store, 'mean-correlation.npz', correlation=mean,
                              pair_day_counts=days_count, linkage=tree, columns=np.array(columns))
    pca = dict(all=spectral_summary(mean))
    for category in counts:
        indices = [r['index'] for r in groups['rows'] if r['category'] == category]
        pca[category] = spectral_summary(mean[np.ix_(indices, indices)])
    ic_pca, artifacts = {}, dict(groups=group_record, correlation=matrix_record)
    for horizon in w5.HORIZONS:
        values = np.asarray(ic[horizon])
        frame = pd.DataFrame(values, columns=columns)
        corr = frame.corr().to_numpy()
        undefined = int((~np.isfinite(corr)).sum())
        corr = np.nan_to_num(corr)
        ic_pca[horizon] = dict(**spectral_summary(corr), undefined_correlation_pairs=undefined,
                               missing_ic_cells=int((~np.isfinite(values)).sum()))
        local = HOT/(horizon+'-ic.parquet')
        pq.write_table(pa.Table.from_pandas(frame.assign(date=dates), preserve_index=False), local,
                       compression='zstd')
        artifacts['ic_'+horizon] = store.publish(local, OUTPUT/local.name)
        local.unlink()
    result = dict(status='complete', identity_hash=logical_hash(resources['identity']), days=len(dates),
        columns=len(columns), category_counts=counts, groups_hash=logical_hash(groups),
        feature_pca=pca, ic_pca=ic_pca, clusters=clusters, coverage=coverage,
        pairwise_averaging='each pair averaged across defined daily Spearman correlations; never-defined pairs zero',
        artifacts=artifacts, resources=phase_end(monitor, started))
    store.put('s1.json', result)
    return result, groups


def train_verified(resources, data, folds):
    members, store, check, monitor, cache = (resources[k] for k in ('members', 'store', 'check', 'monitor', 'cache'))
    subsets, _ = w5.v4.prepare_subsets(folds)
    jobs = [j for j in t2.member_jobs(members, data, folds, subsets) if j['seed'] == SEED]
    if len(jobs) != 10 or sum(len(j['folds']) for j in jobs) != 150:
        raise ContractError('Only the 150 seed-zero fold models are authorized')
    registered = {r['id']: r for r in resources['registration']['objects']
                  if r['kind'] == 'oof_prediction' and r['seed'] == SEED}
    manifest_source = next(r for r in resources['registration']['provenance']['source_documents']
                           if r['path'].endswith('/oof.json'))
    old_oof = w5.v4.read_json(Path(manifest_source['path']), manifest_source['sha256'])
    references = {r['id']: r for r in old_oof['receipts']}
    models, comparisons, timings = {}, {}, {}
    lock = threading.Lock()
    ledger = w5.first.CpuLedger({j['id']: j['id'] for j in jobs}, check, resident_limit=45)
    start = phase_start(monitor)
    def complete(job, result, states):
        check()
        if result['censored']:
            raise w5.W5TimeLimit()
        uid = job['id']
        reference = references[uid]
        registered_record = registered[uid]
        if any(reference['prediction'][key] != registered_record[key] for key in ('path', 'sha256')):
            raise ContractError('Input identity: OOF reference differs from registration')
        table = t2.prediction_table(states, result['predictions'])
        expected = read_oof(reference, keys_for_blocks([b for _, blocks, _ in states for b in blocks]))
        observed = table['score'].to_numpy()
        comparison = bitwise_float32(expected, observed)
        replay = t2.source_payload(job['member']['source'])
        comparison['signed_accumulator_rows'] = t2.verify_replay(replay['records'], result['records'], job['fixed_rounds'])
        texts = {fold.fold_id: paths[0].booster.model_to_string() for fold, _, paths in states}
        with lock:
            comparisons[uid] = dict(id=uid, **comparison)
            models[uid] = texts
            timings[uid] = dict(wall_seconds=result['wall_seconds'], path_progress=result['path_progress'],
                               measured=ledger.completed(uid, result))
            monitor.completed += 1
            monitor.rounds += result['model_rounds']
            durable_json(CONTROL/'progress.json', dict(stage='S2 training', completed=len(comparisons),
                expected=10, fold_models=len(comparisons)*15, last=uid))
            emit('oof_verified', id=uid, completed=len(comparisons), **comparison)
    run_cohort_queue(resources['contract'], jobs, workers=16, evaluation_workers=8, cohort_window=3,
        bin_slots=8, fold_parallel=True, path_factory=ledger.path_factory(), dataset_cache=cache,
        deadline=check, on_complete=complete, event=ledger.event, runner=t2.fixed_cohort)
    if set(comparisons) != set(registered) or sum(len(v) for v in models.values()) != 150:
        raise ContractError('OOF gate lacks all 150 fold models')
    verification = dict(status='passed', seed=SEED, fold_models=150, files=10,
        identity_hash=logical_hash(resources['identity']), comparisons=[comparisons[j['id']] for j in jobs],
        dtype='float32', comparison='uint32 equality including signed zero')
    store.put('oof-verification.json', verification)
    measured = dict(resources=phase_end(monitor, start), jobs=timings, peak_models=ledger.peak_models)
    store.put(f'attempts/{resources["attempt"]}-training.json', measured)
    return jobs, models, measured, verification


def model_contribution(text, blocks, indices, *, threads=8, check=lambda: None):
    import lightgbm as lgb
    booster = lgb.Booster(model_str=text)
    result = []
    for block, selected in zip(blocks, indices, strict=True):
        check()
        features = block.features[selected]
        # Bound output allocation independently of the stock count.
        chunks = []
        for start in range(0, len(features), 4096):
            x = features[start:start+4096]
            values = booster.predict(x, pred_contrib=True, num_threads=threads)
            predictions = booster.predict(x, raw_score=True, num_threads=threads)
            np.testing.assert_allclose(values.sum(axis=1), predictions, rtol=1e-10, atol=1e-10)
            chunks.append(values[:, :-1])
        result.append(np.concatenate(chunks))
    return result


def shap(resources, data, folds, groups, jobs, models, training, verification):
    if verification['status'] != 'passed' or verification['fold_models'] != 150:
        raise ContractError('SHAP requires the complete OOF bitwise gate')
    store, monitor, check = (resources[k] for k in ('store', 'monitor', 'check'))
    started = phase_start(monitor)
    systems = group_indices(groups)
    # Two heavy complete fold models, one per horizon, bound the per-work SHAP cost.
    probes = []
    for h in w5.HORIZONS:
        job = max((j for j in jobs if j['horizon'] == h),
                  key=lambda j: j['fixed_rounds']*j['unit']['candidates'][0]['num_leaves'])
        fold = max(folds, key=lambda f: sum(data[h][str(d)].size for d in f.validation_dates))
        blocks = [data[h][str(d)] for d in fold.validation_dates]
        probes.append((job, fold, blocks))
    cache = {}
    probe_start = phase_start(monitor)
    def probe(item):
        job, fold, blocks = item
        key = job['id'], fold.fold_id
        values = model_contribution(models[job['id']][fold.fold_id], blocks,
                                     [np.arange(b.size) for b in blocks], check=check)
        return key, values
    with ThreadPoolExecutor(max_workers=2) as pool:
        for key, values in pool.map(probe, probes):
            cache[key] = values
    probe_measure = phase_end(monitor, probe_start)
    def proxy(job, fold):
        return job['fixed_rounds']*job['unit']['candidates'][0]['num_leaves']*sum(
            data[job['horizon']][str(d)].size for d in fold.validation_dates)
    measured_proxy = sum(proxy(job, fold) for job, fold, _ in probes)
    all_proxy = sum(proxy(job, fold) for job in jobs for fold in folds)
    effective = max(1., min(16., probe_measure['effective_cores']))
    shap_cpu = probe_measure['scope_cpu_seconds']*all_proxy/measured_proxy
    train_seconds = training['resources']['active_wall_seconds']
    full_projection = train_seconds + shap_cpu/effective + 1800.
    oof_days = [str(d) for f in folds for d in f.validation_dates]
    full_rows = sum(data['morning'][d].size for d in oof_days)
    sample = choose_sample(full_projection, train_seconds, full_rows=full_rows,
                           dates=len(oof_days), minimum_daily=min(data['morning'][d].size for d in oof_days))
    policy_hash = logical_hash(dict(groups=logical_hash(groups), identity=resources['identity']))
    if not store.absent(OUTPUT/'sampling.json'):
        policy = store.read('sampling.json')
        if policy['policy_hash'] != policy_hash or policy['seed'] != SEED:
            raise ContractError('Sampling recovery identity differs')
        sample = policy['daily_count']
    else:
        store.put('sampling.json', dict(policy_hash=policy_hash, seed=SEED, daily_count=sample,
            key='SHA256(seed|market|date|code), smallest hashes; ties by code'))
    projected_sample_rows = sum(min(sample, data['morning'][d].size) for d in oof_days) if sample else full_rows
    sampled_projection = (train_seconds + probe_measure['active_wall_seconds']
        + shap_cpu/effective*projected_sample_rows/full_rows + 1800.)
    gate = dict(full_projected_seconds=full_projection, selected_projected_seconds=sampled_projection,
        threshold_seconds=3*3600, sample_daily=sample, sample_seed=SEED,
        sample_key='SHA256(seed|market|date|code), smallest hashes; ties by code',
        full_rows_per_horizon=full_rows, selected_rows_per_horizon=projected_sample_rows,
        probe_models=[dict(id=j['id'], fold=f.fold_id, rounds=j['fixed_rounds'],
            training_path=training['jobs'][j['id']]['path_progress'][folds.index(f)]) for j, f, _ in probes],
        probe_resources=probe_measure, proxy='rounds*num_leaves*validation_rows',
        measured_proxy=measured_proxy, total_proxy=all_proxy, estimated_shap_cpu_seconds=shap_cpu,
        extrapolation_caveat='two heavy models; proxy and subsequent throughput remain empirical estimates',
        output_and_uncertainty_reserve_seconds=1800.)
    clock = json.loads((CONTROL/'active-start.json').read_text())
    spent = active_monotonic()-clock['started']+clock['prior_seconds']
    gate['cumulative_projected_seconds'] = spent + max(0., sampled_projection-train_seconds-probe_measure['active_wall_seconds'])
    store.put(f'attempts/{resources["attempt"]}-speed-gate.json', gate)
    emit('speed_gate', **gate)
    if gate['cumulative_projected_seconds'] > LIMIT:
        raise w5.W5TimeLimit()
    receipts = {}
    def one(item):
        h, fold = item
        check()
        name = f'shap/{h}-{fold.fold_id}.json'
        sample_identity = logical_hash(dict(groups=logical_hash(groups), daily=sample, seed=SEED,
                                          identity=resources['identity']))
        if not store.absent(OUTPUT/name):
            receipt = store.read(name)
            if receipt['sample_identity'] != sample_identity:
                raise ContractError('SHAP recovery identity differs')
            arrays_from(receipt['artifact'])
            return h, fold.fold_id, receipt
        blocks = [data[h][str(d)] for d in fold.validation_dates]
        selected = [sampling_indices(str(b.trade_date), b.stock_codes, sample, seed=SEED, market=MARKET)
                    for b in blocks]
        ensemble = [np.zeros((len(i), len(groups['columns']))) for i in selected]
        current_jobs = [j for j in jobs if j['horizon'] == h]
        for job in current_jobs:
            check()
            key = job['id'], fold.fold_id
            values = cache.pop(key, None)
            if values is None:
                values = model_contribution(models[job['id']][fold.fold_id], blocks, selected, check=check)
            elif sample is not None:
                values = [v[i] for v, i in zip(values, selected, strict=True)]
            for target, value in zip(ensemble, values, strict=True):
                target += value/len(current_jobs)
        feature_means, grouped = [], {system: [] for system in systems}
        for values in ensemble:
            feature, totals = signed_reduction(values, systems)
            feature_means.append(feature)
            for system in grouped:
                grouped[system].append(totals[system])
        arrays = dict(dates=np.array([str(b.trade_date) for b in blocks]),
            rows=np.array([len(i) for i in selected]), feature_mean_abs=np.asarray(feature_means),
            **{'groups_'+system: np.asarray(values) for system, values in grouped.items()})
        artifact = put_arrays(store, f'shap/{h}-{fold.fold_id}.npz', **arrays)
        receipt = dict(horizon=h, fold=fold.fold_id, sample_identity=sample_identity, artifact=artifact,
                       rows=int(arrays['rows'].sum()), days=len(blocks))
        store.put(name, receipt)
        emit('shap_fold_signed', horizon=h, fold=fold.fold_id, rows=receipt['rows'])
        return h, fold.fold_id, receipt
    with ThreadPoolExecutor(max_workers=2) as pool:
        for h, fold, receipt in pool.map(one, [(h, f) for f in folds for h in w5.HORIZONS]):
            receipts[h, fold] = receipt
            durable_json(CONTROL/'progress.json', dict(stage='S2 SHAP', completed=len(receipts), expected=30))
    summaries = {}
    for h in w5.HORIZONS:
        arrays = [arrays_from(receipts[h, f.fold_id]['artifact']) for f in folds]
        dates = np.concatenate([a['dates'] for a in arrays])
        rows = np.concatenate([a['rows'] for a in arrays])
        if dates.tolist() != oof_days:
            raise ContractError('SHAP OOF date coverage differs')
        feature = np.concatenate([a['feature_mean_abs'] for a in arrays])
        feature_mean = np.sum(feature*rows[:, None], axis=0)/rows.sum()
        top_columns = sorted([dict(column=c, mean_abs=float(v)) for c, v in zip(groups['columns'], feature_mean)],
                             key=lambda r: (-r['mean_abs'], r['column']))[:20]
        by_system = {}
        for system, mapping in systems.items():
            totals = np.concatenate([a['groups_'+system] for a in arrays])
            overall = share_summary(totals.sum(axis=0), mapping)
            months = {month: share_summary(totals[np.char.startswith(dates, month)].sum(axis=0), mapping)
                      for month in sorted(set(d[:7] for d in dates))}
            for row in overall['groups']:
                row['columns'] = [groups['columns'][i] for i in row['indices']]
            top = [r['id'] for r in overall['groups'][:5]]
            volatility = {}
            for name in top:
                series = {m: next(r['share'] for r in doc['groups'] if r['id'] == name) for m, doc in months.items()}
                values = list(series.values())
                volatility[name] = dict(months=series, minimum=min(values), maximum=max(values),
                                        sample_sd=float(np.std(values, ddof=1)))
            by_system[system] = dict(**overall, monthly=months, top5_monthly_volatility=volatility)
        summaries[h] = dict(days=len(dates), rows=int(rows.sum()), top20_columns=top_columns, systems=by_system)
    result = dict(status='complete', identity_hash=logical_hash(resources['identity']),
        groups_hash=logical_hash(groups), seed=SEED, gate=gate, horizons=summaries,
        receipts=[receipts[h, f.fold_id] for h in w5.HORIZONS for f in folds],
        resources=phase_end(monitor, started), row_shap_saved=0, fold_models_saved=0,
        reduction='five signed tree SHAP vectors averaged per row, grouped signed sums, then absolute and row mean')
    store.put('s2.json', result)
    return result


def run(args):
    with execution(args) as resources:
        start = phase_start(resources['monitor'])
        data, folds, source = w5.v4.prepare(resources['contract'], full_development=True)
        data.pop('m10', None)
        resources['store'].put('inputs.json', source)
        load_cost = phase_end(resources['monitor'], start)
        resources['store'].put(f'attempts/{resources["attempt"]}-input-cost.json', load_cost)
        first, groups = s1(resources, data, source)
        jobs, models, trained, verification = train_verified(resources, data, folds)
        second = shap(resources, data, folds, groups, jobs, models, trained, verification)
        resources['store'].put('result.json', dict(status='complete', market=MARKET,
            identity=resources['identity'], s1=first['artifacts'], groups_hash=logical_hash(groups),
            oof_verification=verification, s2_receipts=second['receipts'],
            test_payloads_read=0, training_seed=SEED, training_fold_models=150))


def cleanup():
    from cleanup_calibration_storage import checked_stat, no_references
    if os.getuid() != 1007 or HOT != Path('/tmp/wangly-szse344-collinearity-shap-20261108'):
        raise ContractError('Cleanup account or root differs')
    pub = ObjectPublication.for_path(OUTPUT)
    result = pub.read_json(OUTPUT/'result.json')
    if result['status'] != 'complete':
        raise ContractError('Cleanup requires the complete retained result')
    retained = [*result['s1'].values(), *[r['artifact'] for r in result['s2_receipts']]]
    for record in retained:
        if pub.readback_sha256(record['path']) != record['sha256']:
            raise ContractError('Retained source failed cleanup readback')
    no_references([str(HOT)])
    files = {p: checked_stat(p, HOT) for p in HOT.rglob('*') if p.is_file() or p.is_symlink()}
    prepared = dict(root=str(HOT), retained=retained,
                    files=[dict(path=str(p), **s) for p, s in files.items()])
    durable_json(CONTROL/'cleanup-prepared.json', prepared)
    pub.upload(CONTROL/'cleanup-prepared.json', OUTPUT/'cleanup-prepared.json')
    if pub.readback_sha256(OUTPUT/'cleanup-prepared.json') != sha256(CONTROL/'cleanup-prepared.json'):
        raise ContractError('Cleanup preparation readback differs')
    for path, expected in files.items():
        if checked_stat(path, HOT) != expected:
            raise ContractError('Hot file changed during cleanup')
        path.unlink()
    directories = sorted((p for p in HOT.rglob('*') if p.is_dir()), key=lambda p: len(p.parts), reverse=True)
    for path in directories:
        if path.is_symlink() or path.stat().st_dev != HOT.stat().st_dev:
            raise ContractError('Cleanup directory boundary differs')
        path.rmdir()
    HOT.rmdir()
    for record in retained:
        if pub.readback_sha256(record['path']) != record['sha256']:
            raise ContractError('Retained source changed after cleanup')
    receipt = dict(removed_files=len(files), removed_logical_bytes=sum(s['bytes'] for s in files.values()),
        removed_allocated_bytes=sum(s['allocated_bytes'] for s in files.values()), hot_root_absent=not HOT.exists(),
        retained_artifacts_verified=len(retained), row_shap_saved=0, fold_models_saved=0)
    durable_json(CONTROL/'cleanup.json', receipt)
    pub.upload(CONTROL/'cleanup.json', OUTPUT/'cleanup.json')
    emit('cleanup', **receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('run', 'cleanup'))
    parser.add_argument('--revision', required=True)
    parser.add_argument('--prior-seconds', type=float, default=0.)
    args = parser.parse_args()
    if args.phase == 'run':
        run(args)
    else:
        cleanup()


if __name__ == '__main__':
    main()
