"""Evaluate the accepted 344-column collection with three observational returns."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import gzip
import hashlib
import json
import multiprocessing as mp
from pathlib import Path
import subprocess
import time

import evaluate_szse_model328_factors as core
from build_factor_result_collection import load_collection
from szse683_atlas_prices import CONTRACT, HORIZONS, sha
from atlas_market import market_settings, market_metadata, evaluation_manifest_sha256
from algobench.formal_corrected344_manifest import CURRENT_METHOD_REGISTRY, CURRENT_METHOD_SCOPE, load_corrected344_manifest
from algobench.formal_factor_collection import validate_factor_panel
from algobench.formal_model328_sources import source_panel_frame
from algobench.depth_match_run import json_safe
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

COLLECTION_SHA = '3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6'
SLOTS = 4096
STATE = {}


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.partial')
    temporary.write_text(json.dumps(json_safe(value), ensure_ascii=False, separators=(',', ':'), allow_nan=False), encoding='utf-8')
    temporary.replace(path)


def period_list(dates):
    result = [dict(id='full', start=dates[0], end=dates[-1])]
    for frequency in ('Y', 'Q', 'M'):
        groups = {}
        for day in dates:
            groups.setdefault(str(pd.Period(day, freq=frequency)), []).append(day)
        result.extend(dict(id=k, start=v[0], end=v[-1]) for k, v in groups.items())
    return result


def mean_daily_correlation(correlations):
    count=np.isfinite(correlations).sum(axis=0)
    mean=np.divide(np.nansum(correlations,axis=0),count,
        out=np.full(count.shape,np.nan),where=count>0)
    return dict(mean=mean.tolist(),valid_days=count.tolist())


def matrix_day(i):
    day = STATE['dates'][i]
    slots = STATE.get('slots', SLOTS)
    collection, scratch = STATE['collection'], STATE['scratch']
    store = collection.store_for(day)
    base = store._base(day, 'model328')
    marker = store.read_json(base / 'COMMIT.json')
    receipt, receipt_sha = store.publisher.read_json(store.root / base / 'receipt.json', with_sha256=True)
    if (marker['receipt_sha256'] != receipt_sha or marker['run_identity_sha256'] != store.identity_hash
            or receipt['run_identity_sha256'] != store.identity_hash or receipt['status'] != 'accepted'
            or receipt['date'] != day or receipt['columns'] != collection.columns
            or not receipt['business_correctness_passed'] or not receipt['resource_passed']):
        raise ValueError('accepted panel receipt identity differs')
    artifact, = [r for r in receipt['artifacts'] if r['role'] == 'panel']
    historical = getattr(collection, 'campaign_days', {}).get(day)
    if historical and (receipt_sha != historical['receipt_sha256'] or artifact['sha256'] != historical['panel_sha256']):
        raise ValueError('沪市历史收据或面板与联合凭证不同')
    target = scratch / 'matrix-days' / f'{day}.json'
    matrix = np.load(scratch / 'matrix.npy', mmap_mode='r+')
    if target.exists():
        previous = json.loads(target.read_text())
        x = np.array(matrix[i*slots:i*slots+previous['rows']])
        if previous['panel_sha256'] != artifact['sha256'] or sha(x.tobytes()) != previous['matrix_sha256']:
            raise ValueError('matrix resume identity differs')
        return previous
    store.hot_root.mkdir(parents=True, exist_ok=True)
    panel = validate_factor_panel(source_panel_frame(store, artifact), collection.columns, exchange=STATE.get('exchange', 'XSHE'),
        day=day, stock_keys_sha256=store.identity['stock_keys_sha256'][day])
    if len(panel) > slots:
        raise ValueError('daily matrix capacity exceeded')
    if historical and len(panel) != historical['stock_days']:
        raise ValueError('沪市历史股票日数量与联合凭证不同')
    x = panel[collection.columns].to_numpy(float)
    matrix[i*slots:i*slots+len(panel)] = x
    matrix.flush()
    codes = panel[['date', 'code']]
    path = scratch / 'keys' / f'{day}.parquet'
    codes.to_parquet(path, index=False)
    result = dict(date=day, rows=len(panel), panel_sha256=artifact['sha256'], receipt_sha256=receipt_sha,
        matrix_sha256=sha(x.tobytes()), keys_sha256=sha(path.read_bytes()))
    write(target, result)
    return result


def evaluate_day(i):
    slots = STATE.get('slots', SLOTS)
    day, scratch = STATE['dates'][i], STATE['scratch']
    target = scratch / 'daily' / f'{day}.npz'
    label_row = STATE['price_days'][day]
    binding = dict(panel=STATE['matrix_days'][i]['panel_sha256'], label=label_row['sha256'], contract=STATE.get('contract', CONTRACT))
    binding_sha = sha(json.dumps(binding, sort_keys=True).encode())
    receipt_path = target.with_suffix('.json')
    n = STATE['matrix_days'][i]['rows']
    values = np.array(np.load(scratch / 'matrix.npy', mmap_mode='r')[i*slots:i*slots+n])
    if sha(values.tobytes()) != STATE['matrix_days'][i]['matrix_sha256']:
        raise ValueError('shared matrix day bytes changed')
    if receipt_path.exists():
        previous = json.loads(receipt_path.read_text())
        if previous['binding_sha256'] != binding_sha or sha(target.read_bytes()) != previous['arrays_sha256']:
            raise ValueError('daily evaluation resume differs')
        for h in HORIZONS:
            y = np.array(np.load(scratch / f'labels-{h}.npy', mmap_mode='r')[i*slots:i*slots+n])
            if sha(y.tobytes()) != previous['shared_label_sha256'][h]:
                raise ValueError('shared label bytes changed')
        return previous
    key_path = scratch / 'keys' / f'{day}.parquet'
    if sha(key_path.read_bytes()) != STATE['matrix_days'][i]['keys_sha256']:
        raise ValueError('daily keys changed')
    keys = pd.read_parquet(key_path)
    n = len(keys)
    panel = pd.concat([keys, pd.DataFrame(values, columns=STATE['columns'])], axis=1)
    path = STATE['prices'] / 'labels' / f'{day}.parquet'
    raw = path.read_bytes()
    if sha(raw) != label_row['sha256']:
        raise ValueError('price label SHA differs')
    labels = pd.read_parquet(path)
    labels['code'] = labels['code'].astype(str).str.zfill(6)
    # The production factor universe controls the report; RQData may contain extra listings.
    labels = keys.merge(labels, on=['date', 'code'], how='left', validate='one_to_one')
    arrays, valid, checks, shared_label_sha = {}, {}, {}, {}
    # Pairwise complete Pearson correlation measures linear overlap of raw factors.
    # It is independent of the return horizon and is not an incremental-alpha test.
    arrays['factor_correlations'] = panel[STATE['columns']].corr(method='pearson', min_periods=30).to_numpy()
    for j, k in ((0, 1), (0, 272), (272, 320)):
        pair = np.isfinite(values[:, j]) & np.isfinite(values[:, k])
        if pair.sum() >= 30:
            np.testing.assert_allclose(arrays['factor_correlations'][j, k], core.centered_corr(values[pair, j], values[pair, k]),
                atol=1e-10, rtol=1e-9, equal_nan=True)
    for h in HORIZONS:
        selected = labels[['date', 'code', f'ret_{h}']].rename(columns={f'ret_{h}': core.LABEL})
        result, _, y, check = core.daily_arrays(panel, selected, STATE['metadata'])
        arrays.update({f'{h}__{k}': v for k, v in result.items()})
        mmap = np.load(scratch / f'labels-{h}.npy', mmap_mode='r+')
        mmap[i*slots:i*slots+n] = y
        mmap.flush()
        valid[h], checks[h] = int(np.isfinite(y).sum()), check
        shared_label_sha[h] = sha(y.tobytes())
    np.savez_compressed(target, **arrays)
    result = dict(date=day, rows=n, valid_labels=valid, checks=checks, binding_sha256=binding_sha,
        arrays_sha256=sha(target.read_bytes()), shared_label_sha256=shared_label_sha)
    write(receipt_path, result)
    return result


def factor_output(j):
    factor = core.factor_worker(j)
    path = STATE['dataset_output'] / 'factors' / f'{j:03}.json.gz'
    with gzip.open(path, 'wt', encoding='utf-8', compresslevel=6) as f:
        json.dump(json_safe(factor), f, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return dict(index=j, path=str(path.relative_to(STATE['dataset_output'])), sha256=sha(path.read_bytes()),
        metadata=factor['metadata'], diagnostic=False, distribution=factor['distribution'],
        periods=[{k: r[k] for k in ('ic', 'spread')} for r in factor['periods']])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--collection', type=Path, required=True)
    parser.add_argument('--exchange', choices=('XSHE', 'XSHG'), default='XSHE')
    parser.add_argument('--collection-sha256')
    parser.add_argument('--date-file', type=Path)
    parser.add_argument('--trial', action='store_true', help='显式10日临时贯通，最多4进程')
    parser.add_argument('--prices', type=Path)
    parser.add_argument('--scratch', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--phase', choices=('matrix', 'evaluate'), required=True)
    parser.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    parser.add_argument('--limit-days', type=int)
    parser.add_argument('--daily-only', action='store_true', help='qualify daily arrays without factor summaries')
    parser.add_argument('--ready-only', action='store_true', help='evaluate signed price days and retain resumable daily arrays')
    a = parser.parse_args()
    market = market_settings(a.exchange, a.collection_sha256)
    contract = market['contract']
    ncol = market['columns']
    slots = market['slots']
    collection_sha = market['collection_sha256']
    if a.trial and (a.workers > 4 or a.limit_days or a.date_file is None
                    or not a.output.resolve().is_relative_to('/tmp') or not a.scratch.resolve().is_relative_to('/tmp')):
        raise ValueError('试运行必须用显式10日、最多4进程及独立/tmp根')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    if sha(a.collection.read_bytes()) != collection_sha:
        raise ValueError('collection file SHA differs')
    collection = load_collection(a.collection, hot_root=a.scratch / 'collection-hot')
    if ((not a.trial and len(collection.dates) != 683) or len(collection.columns) != ncol
            or collection.exchange != a.exchange):
        raise ValueError('collection coverage differs')
    records = market_metadata(a.exchange)
    if [r['factor_id'] for r in records] != collection.columns:
        raise ValueError('registry order differs')
    dates = (json.loads(a.date_file.read_text()) if a.date_file else
             collection.dates[:a.limit_days] if a.limit_days else collection.dates)
    if not dates or dates != sorted(set(dates)) or not set(dates) <= set(collection.dates):
        raise ValueError('评价日期不在集合内或重复')
    if a.trial and (len(dates) != 10 or dates[-1] > '2026-06-30'):
        raise ValueError('试运行必须取原601日中的10日')
    a.scratch.mkdir(parents=True, exist_ok=True)
    a.output.mkdir(parents=True, exist_ok=True)
    identity = dict(collection_sha256=collection_sha, slots=slots, dates=dates, columns=collection.columns, contract=contract)
    identity_path = a.scratch / 'identity.json'
    if identity_path.exists() and json.loads(identity_path.read_text()) != identity:
        raise ValueError('scratch identity differs')
    write(identity_path, identity)
    for directory in ('matrix-days', 'keys', 'daily'):
        (a.scratch / directory).mkdir(exist_ok=True)
    shape = len(dates)*slots
    for filename, dimensions in [('matrix.npy', (shape, ncol)), *[(f'labels-{h}.npy', (shape,)) for h in HORIZONS]]:
        path = a.scratch / filename
        if not path.exists():
            mmap = np.lib.format.open_memmap(path, mode='w+', dtype='float64', fortran_order=True, shape=dimensions)
            mmap[:] = np.nan
            mmap.flush()
    STATE.update(collection=collection, scratch=a.scratch, dates=dates, columns=collection.columns, metadata=records, exchange=a.exchange, contract=contract, slots=slots)
    started = time.monotonic()
    context = mp.get_context('fork')
    price_acceptance = None
    if a.phase == 'matrix':
        worker = matrix_day
    else:
        price = json.loads((a.prices / 'labels.json').read_text())
        if (price['contract'] != contract or not a.trial and not set(price['dates']) <= set(collection.dates)
                or len(price['dates']) != len(set(price['dates']))
                or not a.ready_only and not set(dates) <= set(price['dates'])
                or not a.limit_days and not a.trial and not a.ready_only and (not price['complete'] or price['dates'] != collection.dates)):
            raise ValueError('price input incomplete or different')
        if not a.ready_only and not a.limit_days and not a.trial:
            price_acceptance=json.loads((a.prices/'consumer-acceptance.json').read_text())
            if (not price_acceptance['passed'] or price_acceptance['kind']!='prices' or price_acceptance['guard_exit_code']!=0
                    or not price_acceptance['scope_absent'] or price_acceptance['source_document_sha256']!=sha((a.prices/'labels.json').read_bytes())):
                raise ValueError('native price consumer acceptance differs')
        STATE.update(prices=a.prices, price_days={r['date']: r for r in price['days']},
            matrix_days=[json.loads((a.scratch / 'matrix-days' / f'{d}.json').read_text()) for d in dates])
        worker = evaluate_day
    rows = []
    indices = [i for i,d in enumerate(dates) if not a.ready_only or d in STATE.get('price_days',{})]
    if a.ready_only and (not a.daily_only or a.phase != 'evaluate'):
        raise ValueError('ready-only requires evaluate daily-only')
    with ProcessPoolExecutor(a.workers, mp_context=context) as pool:
        for future in as_completed([pool.submit(worker, i) for i in indices]):
            rows.append(future.result())
            if len(rows) % 10 == 0 or len(rows) == len(indices):
                print(json.dumps(dict(phase=a.phase, completed=len(rows), total=len(indices), seconds=time.monotonic()-started)), flush=True)
                if sum(p.stat().st_size for p in a.scratch.rglob('*') if p.is_file()) > 10*1024**3:
                    raise ValueError('scratch storage budget exceeded')
    rows.sort(key=lambda r: r['date'])
    write(a.output / f'{a.phase}-days.json', rows)
    if a.phase == 'matrix':
        print('MATRIX_COMPLETE', sum(r['rows'] for r in rows), flush=True)
        return
    if a.daily_only:
        write(a.output / 'daily-qualification.json', dict(dates=len(rows), workers=a.workers,
            seconds=time.monotonic()-started, arrays=[(r['date'],r['arrays_sha256']) for r in rows],
            independent_checks={h:sum(r['checks'][h] for r in rows) for h in HORIZONS}))
        return
    if not a.limit_days and not a.trial and sum(r['rows'] for r in rows) != market['stock_days']:
        raise ValueError('stock-day total differs')
    matrix_days = STATE['matrix_days']
    correlations = np.stack([np.load(a.scratch / 'daily' / f'{d}.npz')['factor_correlations'] for d in dates])
    overlap = dict(columns=collection.columns, method='daily_equal_pairwise_complete_Pearson_min30', segments={})
    for segment in ('full', 'base', 'increment'):
        selected = np.array([segment == 'full' or (d <= '2026-06-30' if segment == 'base' else d >= '2026-07-01') for d in dates])
        overlap['segments'][segment] = mean_daily_correlation(correlations[selected])
    write(a.output / 'factor-overlap.json', overlap)
    del correlations
    datasets = []
    for h in HORIZONS:
        daily = [dict(np.load(a.scratch / 'daily' / f'{d}.npz')) for d in dates]
        arrays = {k.removeprefix(h+'__'): np.stack([r[k] for r in daily]) for k in daily[0] if k.startswith(h+'__')}
        del daily
        for segment in ('full', 'base', 'increment'):
            selected = np.array([segment == 'full' or (d <= '2026-06-30' if segment == 'base' else d >= '2026-07-01') for d in dates])
            chosen = [d for d, yes in zip(dates, selected) if yes]
            if not chosen:
                continue
            row_mask = np.zeros(shape, bool)
            for i, yes in enumerate(selected):
                if yes:
                    row_mask[i*slots:i*slots+matrix_days[i]['rows']] = True
            periods = period_list(chosen)
            core.STATE.clear()
            core.STATE.update(scratch=a.scratch, metadata=records, daily={k:v[selected] for k,v in arrays.items()},
                label_path=a.scratch / f'labels-{h}.npy', row_mask=row_mask,
                masks=[np.array([p['start'] <= d <= p['end'] for d in chosen]) for p in periods])
            dataset = f'{segment}-{h}'
            output = a.output / dataset
            (output / 'factors').mkdir(parents=True, exist_ok=True)
            STATE['dataset_output'] = output
            factors = [None]*ncol
            with ProcessPoolExecutor(a.workers, mp_context=context) as pool:
                for n, future in enumerate(as_completed({pool.submit(factor_output,j):j for j in range(ncol)}), 1):
                    item = future.result()
                    factors[item['index']] = item
                    if n % 48 == 0:
                        print(json.dumps(dict(dataset=dataset, factors=n)), flush=True)
            alignment = [dict(date=r['date'], rows=r['rows'], valid_labels=r['valid_labels'][h]) for r in rows if r['date'] in chosen]
            report = dict(dates=chosen, periods=periods, factors=factors, label=f'ret_{h}', label_contract=contract,
                label_alignment=alignment, segment=segment, horizon=h, statistics_schema=['mean','ordinary_se','nw_se_lag1','nw_t','valid_days','icir','positive_fraction'])
            with gzip.open(output / 'summary.json.gz', 'wt', encoding='utf-8') as f:
                json.dump(json_safe(report), f, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            datasets.append(dict(id=dataset, dates=len(chosen), stock_days=int(row_mask.sum()),
                valid_label_stock_days=sum(r['valid_labels'] for r in alignment),
                summary_sha256=sha((output/'summary.json.gz').read_bytes())))
            print('DATASET_COMPLETE', dataset, flush=True)
        del arrays
    proof = dict(passed=True, dates=len(dates), columns=ncol, stock_days=sum(r['rows'] for r in rows),
        datasets=datasets, collection_sha256=collection_sha, label_manifest_sha256=sha((a.prices/'labels.json').read_bytes()),
        feature_manifest_sha256=evaluation_manifest_sha256(a.exchange,collection.science), scientific_identity=collection.science,
        price_acceptance=price_acceptance,
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        independent_daily_ic_checks={h:sum(r['checks'][h] for r in rows) for h in HORIZONS},
        group_mean_checks=len(dates)*ncol*10*3, density_count_checks=len(datasets)*ncol,
        workers=a.workers, elapsed_seconds=time.monotonic()-started)
    if a.exchange == 'XSHG':
        proof['exchange'] = a.exchange
    if a.trial:
        proof['trial'] = True
    write(a.output / 'evaluation-result.json', proof)
    print('EVALUATION_COMPLETE', flush=True)


if __name__ == '__main__':
    main()
