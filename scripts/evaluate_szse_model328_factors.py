#!/usr/bin/env python3
"""Evaluate sealed model328 columns with the September 16 daily-equal contract."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import time
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / '因子/algobench/src'), str(ROOT / 'scripts')]
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.stats import spearmanr
from algobench.depth_match_evaluation import centered_corr, ols, periods, QUANTILES
from algobench.depth_match_run import json_safe
from algobench.formal_model328_manifest import load_feature_manifest
from algobench.formal_raw_bank_evaluation import quantile_groups, shape_bins, mean_uncertainty
from algobench.interday_count_comparison import daily_cross_sectional_ics
from cleanup_wangly_s3 import Objects
from evaluate_open5m_raw_bank import factor_metadata

ACCEPTANCE_SHA = 'fc0f323dca7c222f0ec6dbe44e472447b2e4139aee76c67318d42a71c64bbd83'
TRANSFER_SHA = '8e51ac6e93ec1a60ed58953c47a8903efe620d93bae3bfcf2f6b85859f322634'
LABEL = 'ret_intraday_vwap_0944_0945_from_d1_0935_last'
STATE = {}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(json_safe(value), ensure_ascii=False, separators=(',', ':'), allow_nan=False), encoding='utf-8')


def metadata(manifest, *, registry_path=None, expected_count=328):
    _, old = factor_metadata(**({'registry_path': registry_path, 'expected_count': None} if registry_path else {}))
    by_id = {r['factor_id']: r for r in old}
    output = []
    for f in manifest['features']:
        col, source = f['original_column'], f['source']
        if source == 'old':
            row = dict(by_id[col])
            key = col.split('__')[0]
        elif source.startswith('cancel_'):
            from algobench.cancel_phase_registry import parse_cancel_phase_column
            spec = parse_cancel_phase_column(col)
            key = f'{spec.family_id}_T{spec.period_ms}_{spec.kernel}'
            row = dict(layer='CPH', kind='cancel_phase', logical_factor_id=spec.family_id,
                       source_scorer=spec.family_id, source_specification_id=col,
                       denominator=spec.denominator, domain=[-1., 1.],
                       domain_source='Fixed display range; underflow and overflow counted without clipping')
        else:
            from algobench.depth_match_registry import parse_depth_match_column
            key, _ = parse_depth_match_column(col)
            row = dict(layer='DM', kind='depth_match', logical_factor_id=key,
                       source_scorer=key, source_specification_id=col,
                       denominator='all_valid_deduplicated_new_orders', domain=[0., 1.])
        output.append({**row, **f, 'factor_id': f['model_column'],
                       'projection': f['direction'], 'definition_key': key})
    assert len(output) == len({r['factor_id'] for r in output}) == expected_count
    assert len({(r['definition_key'], r['projection']) for r in output}) == expected_count
    return output


def statistics(values):
    r = mean_uncertainty(values, nw_lag=1)
    a = np.asarray(values, float)
    a = a[np.isfinite(a)]
    std = float(a.std(ddof=1)) if len(a) > 1 else np.nan
    mean, nw = r['mean'], r['newey_west_standard_error']
    return [mean, r['standard_error'], nw, mean / nw if nw > 0 else np.nan,
            len(a), mean / std if std > 0 else np.nan,
            float(np.mean(a > 0)) if len(a) else np.nan]


def daily_arrays(panel, labels, records):
    """Same masks, grouping and uncertainty inputs as the published raw-bank evaluator."""
    columns = [r['factor_id'] for r in records]
    for frame in (panel, labels):
        frame['date'] = frame['date'].astype(str)
        frame['code'] = frame['code'].astype(str).str.zfill(6)
        if frame.duplicated(['date', 'code']).any():
            raise ValueError('duplicate date/code keys')
    merged = panel[['date', 'code', *columns]].merge(labels[['date', 'code', LABEL]],
        on=['date', 'code'], how='outer', validate='one_to_one', indicator=True)
    if not merged['_merge'].eq('both').all() or merged['date'].nunique() != 1:
        raise ValueError('factor/label stock-day keys differ')
    y = merged[LABEL].to_numpy(float)
    xall = merged[columns].to_numpy(float)
    m = pd.DataFrame([dict(formal_column=c, record_id=c, short_alias=c, aggregation='count') for c in columns])
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        ic = daily_cross_sectional_ics(merged[['date', 'code', *columns]], merged[['date', 'code', LABEL]],
                m, min_names=30, label_columns=[LABEL]).set_index('formal_column')
    ncol = len(columns)
    result = dict(ic=ic.loc[columns, ['pearson_ic', 'rank_ic']].to_numpy(float),
                  health=np.zeros((ncol, 5)), groups=np.full((ncol, 50, 3), np.nan),
                  spreads=np.full((ncol, 3), np.nan), bins=np.full((ncol, 100, 4), np.nan),
                  under=np.zeros(ncol), over=np.zeros(ncol), diagnostics=np.full((ncol, 10, 7), np.nan))
    checks = 0
    for j, record in enumerate(records):
        x = xall[:, j]
        finite = np.isfinite(x)
        pair = finite & np.isfinite(y)
        xx, yy = x[pair], y[pair]
        n = len(xx)
        result['health'][j] = [len(x), finite.sum(), np.sum(finite & (x == 0)), n, len(np.unique(xx))]
        excess = yy - yy.mean() if n else yy
        pct = pd.Series(xx).rank(method='average', pct=True).to_numpy()
        for k, offset in ((10, 0), (40, 10)):
            ids = quantile_groups(xx, k) if n else np.empty(0, int)
            counts = np.bincount(ids, minlength=k)
            sums = np.bincount(ids, weights=yy, minlength=k)
            esums = np.bincount(ids, weights=excess, minlength=k)
            means = np.divide(sums, counts, out=np.full(k, np.nan), where=counts > 0)
            emean = np.divide(esums, counts, out=np.full(k, np.nan), where=counts > 0)
            assert counts.sum() == n
            result['groups'][j, offset:offset+k] = np.stack([counts, means, emean], axis=1)
            result['spreads'][j, int(k == 40)] = means[-1] - means[0]
            if k == 10:
                ranks = pd.Series(yy).rank(method='average', pct=True).to_numpy()
                lo, hi = np.quantile(yy, [.01, .99]) if n else (np.nan, np.nan)
                winsor = np.clip(yy, lo, hi)
                for g in range(10):
                    mask = ids == g
                    values = yy[mask]
                    result['diagnostics'][j, g, 0] = len(values)
                    if len(values):
                        # Independent reduction verifies the published bincount means.
                        np.testing.assert_allclose(values.mean(), means[g], atol=1e-12, rtol=1e-10)
                        result['diagnostics'][j, g] = [len(values), values.var(ddof=0), ranks[mask].mean(),
                            np.median(values), winsor[mask].mean(), values.mean()-winsor[mask].mean(), np.mean(values > 0)]
        if np.any(pct > .8) and np.any(pct <= .2):
            result['spreads'][j, 2] = yy[pct > .8].mean() - yy[pct <= .2].mean()
        ids, _ = shape_bins(x, record['domain'])
        counts = np.bincount(ids[ids >= 0], minlength=100)
        pi = ids[pair]
        valid = pi >= 0
        pn = np.bincount(pi[valid], minlength=100)
        ps = np.bincount(pi[valid], weights=yy[valid], minlength=100)
        pe = np.bincount(pi[valid], weights=excess[valid], minlength=100)
        result['bins'][j] = np.stack([counts, pn,
            np.divide(ps, pn, out=np.full(100, np.nan), where=pn > 0),
            np.divide(pe, pn, out=np.full(100, np.nan), where=pn > 0)], axis=1)
        under, over = np.sum(finite & (x < record['domain'][0])), np.sum(finite & (x > record['domain'][1]))
        result['under'][j], result['over'][j] = under, over
        assert counts.sum() + under + over + (~finite).sum() == len(x)
        if not checks and n >= 30 and np.ptp(xx) > 0 and np.ptp(yy) > 0:
            np.testing.assert_allclose(result['ic'][j], [centered_corr(xx, yy), spearmanr(xx, yy).statistic],
                                       atol=1e-12, rtol=1e-10)
            checks = 1
    return result, xall, y, checks


def read_object(path, expected):
    key = str(path).removeprefix('/home/wangly/hdd-store/')
    if key == str(path):
        raise ValueError('input outside the authorized wangly mount')
    with Objects(timeout=120).request('GET', '/wangly/' + key) as response:
        raw = response.read(32 * 1024**2 + 1)
    if len(raw) > 32 * 1024**2 or digest(raw) != expected:
        raise ValueError('input size/hash differs: ' + str(path))
    return pq.read_table(io.BytesIO(raw)).to_pandas()


def day_worker(index):
    started, cpu = time.monotonic(), time.process_time()
    entry = STATE['entries'][index]
    panel = read_object(entry['panel'], entry['panel_sha256'])
    labels = read_object(entry['label'], entry['label_sha256'])
    if list(panel.columns) != ['date', 'code', *STATE['columns']]:
        raise ValueError('factor column names/order differ')
    arrays, x, y, checks = daily_arrays(panel, labels, STATE['metadata'])
    begin, end = STATE['offsets'][index:index+2]
    if len(x) != end - begin or not panel['date'].astype(str).eq(entry['date']).all():
        raise ValueError('daily row count or date differs')
    np.load(STATE['scratch'] / 'matrix.npy', mmap_mode='r+')[begin:end] = x
    np.load(STATE['scratch'] / 'labels.npy', mmap_mode='r+')[begin:end] = y
    np.savez_compressed(STATE['scratch'] / 'days' / (entry['date'] + '.npz'), **arrays)
    return dict(date=entry['date'], rows=len(x), valid_labels=int(np.isfinite(y).sum()), checks=checks,
                panel_sha256=entry['panel_sha256'], label_sha256=entry['label_sha256'],
                wall_seconds=time.monotonic()-started, cpu_seconds=time.process_time()-cpu)


def density(x, y, bounds):
    xmin, xmax, ymin, ymax = map(float, bounds)
    if xmin == xmax: xmax = xmin + 1e-8
    if ymin == ymax: ymax = ymin + 1e-8
    counts, _, _ = np.histogram2d(x, y, bins=[128, 96], range=[[xmin, xmax], [ymin, ymax]])
    cells = [[int(a), int(b), int(counts[a, b])] for a, b in zip(*np.nonzero(counts))]
    return dict(bounds=[xmin, xmax, ymin, ymax], bins=[128, 96], cells=cells,
                included=int(counts.sum()), outside=int(len(x)-counts.sum()))


def factor_worker(j):
    data, masks = STATE['daily'], STATE['masks']
    record = STATE['metadata'][j]
    ic, health, groups, spread, bins, diags = [data[k][:, j] for k in ('ic', 'health', 'groups', 'spreads', 'bins', 'diagnostics')]
    summaries, diagnostics = [], []
    for mask in masks:
        summaries.append(dict(ic=[statistics(ic[mask, k]) for k in range(2)],
            spread=[statistics(spread[mask, k]) for k in range(3)],
            groups=[[statistics(groups[mask, g, k]) for k in (1, 2)] for g in range(50)]))
        selected = diags[mask]
        rows = []
        for g in range(10):
            v = selected[:, g]
            v = v[v[:, 0] > 0]
            means = v[:, 1:].mean(axis=0) if len(v) else np.full(6, np.nan)
            rows.append(dict(stock_days=int(v[:, 0].sum()), valid_days=len(v),
                typical_within_std=float(np.sqrt(means[0])), return_percentile=means[1], median_return=means[2],
                winsorized_mean=means[3], tail_contribution=means[4], positive_fraction=means[5]))
        diagnostics.append(rows)
    x = np.array(np.load(STATE['scratch'] / 'matrix.npy', mmap_mode='r')[:, j])
    y = np.load(STATE.get('label_path', STATE['scratch'] / 'labels.npy'), mmap_mode='r')
    if 'row_mask' in STATE:
        x, y = x[STATE['row_mask']], y[STATE['row_mask']]
    finite = x[np.isfinite(x)]
    pair = np.isfinite(x) & np.isfinite(y)
    xx, yy = x[pair], np.array(y[pair])
    fit = ols(xx, yy)
    scatters = {}
    if len(xx):
        scatters['full'] = density(xx, yy, [xx.min(), xx.max(), yy.min(), yy.max()])
        scatters['zoom'] = density(xx, yy, [*np.quantile(xx, [.01, .99]), *np.quantile(yy, [.01, .99])])
        assert scatters['full']['included'] == fit['n'] == int(health[:, 3].sum())
        assert scatters['full']['outside'] == 0
    return dict(metadata=record, diagnostic=False,
        distribution=dict(rows=int(health[:, 0].sum()), finite=int(health[:, 1].sum()), zero=int(health[:, 2].sum()),
            pairs=int(health[:, 3].sum()), constant_days=int(np.sum(health[:, 4] <= 1)),
            under=int(data['under'][:, j].sum()), over=int(data['over'][:, j].sum())),
        daily_ic=ic.tolist(), daily_health=health.tolist(), daily_spread=spread.tolist(), periods=summaries,
        shape=[dict(count=int(bins[:, b, 0].sum()), paired_count=int(bins[:, b, 1].sum()),
                    raw=statistics(bins[:, b, 2]), excess=statistics(bins[:, b, 3])) for b in range(100)],
        details=dict(ols=fit, scatter=scatters, group_diagnostics=diagnostics,
            distribution=dict(mean=float(finite.mean()) if len(finite) else np.nan,
                std=float(finite.std(ddof=1)) if len(finite) > 1 else np.nan,
                quantiles={str(q): float(v) for q, v in zip(QUANTILES, np.quantile(finite, QUANTILES))} if len(finite) else {str(q): np.nan for q in QUANTILES})))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--scratch', type=Path, required=True)
    parser.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    parser.add_argument('--benchmark-days', type=int, default=0)
    args = parser.parse_args()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    config = json.loads(args.config.read_bytes())
    assert config['label'] == LABEL
    assert config['label_spec_hash'] == '638fa8814eaf79199adc1680500ecf1ec9a3e743ad9b5fbf47344b7cb441172c'
    assert sum(d['rows'] for d in config['days']) == 1719612
    args.output.mkdir(parents=True, exist_ok=False)
    args.scratch.mkdir(parents=True, exist_ok=False)
    (args.scratch / 'days').mkdir()
    progress_path = args.scratch / 'progress.json'
    manifest = load_feature_manifest(ROOT / '因子/algobench/configs/szse_model328_feature_manifest_v1.json')
    bank = Path(config['factor_bank'])
    acceptance = (bank / 'final_acceptance.json').read_bytes()
    transfer = (bank / 'TRANSFER_MANIFEST.json').read_bytes()
    assert digest(acceptance) == ACCEPTANCE_SHA and digest(transfer) == TRANSFER_SHA
    files = {x['path']: x for x in json.loads(transfer)['files']}
    records = metadata(manifest)
    dates = [x['date'] for x in config['days']]
    assert len(dates) == 601 and dates == sorted(set(dates))
    if args.benchmark_days:
        indexes = np.linspace(0, 600, args.benchmark_days).astype(int)
        selected = [config['days'][i] for i in indexes]
    else:
        selected = config['days']
    entries = []
    for item in selected:
        relative = f'model328/shards/date={item["date"]}.parquet'
        entries.append(dict(date=item['date'], rows=item['rows'], panel=str(bank / relative),
            panel_sha256=files[relative]['sha256'], label=item['source'], label_sha256=item['source_hash']))
    offsets = np.cumsum([0] + [r['rows'] for r in entries])
    np.lib.format.open_memmap(args.scratch / 'matrix.npy', mode='w+', dtype='float64', fortran_order=True, shape=(int(offsets[-1]), 328))
    np.lib.format.open_memmap(args.scratch / 'labels.npy', mode='w+', dtype='float64', shape=(int(offsets[-1]),))
    STATE.update(entries=entries, offsets=offsets, metadata=records, columns=[f['factor_id'] for f in records], scratch=args.scratch)
    context = mp.get_context('fork')
    started = time.monotonic()
    alignment = []
    with ProcessPoolExecutor(args.workers, mp_context=context) as pool:
        for future in as_completed([pool.submit(day_worker, i) for i in range(len(entries))]):
            alignment.append(future.result())
            write_json(progress_path, dict(phase='daily', completed=len(alignment), total=len(entries), elapsed_seconds=time.monotonic()-started))
            if len(alignment) % 20 == 0 or len(alignment) == len(entries):
                print('DAYS', len(alignment), len(entries), round(time.monotonic()-started, 2), flush=True)
    alignment.sort(key=lambda r: r['date'])
    daily_seconds = time.monotonic()-started
    write_json(args.output / 'label-alignment.json', alignment)
    if args.benchmark_days:
        # Array hashes exclude zip metadata timestamps.
        identity = hashlib.sha256()
        for r in alignment:
            with np.load(args.scratch / 'days' / (r['date'] + '.npz')) as f:
                for name in sorted(f.files): identity.update(f[name].tobytes())
        write_json(args.output / 'benchmark.json', dict(workers=args.workers, dates=len(entries), daily_wall_seconds=daily_seconds,
            worker_cpu_seconds=sum(r['cpu_seconds'] for r in alignment), result_sha256=identity.hexdigest(), stock_days=int(offsets[-1])))
        return
    daily = [dict(np.load(args.scratch / 'days' / (r['date'] + '.npz'))) for r in alignment]
    STATE['daily'] = {k: np.stack([d[k] for d in daily]) for k in daily[0]}
    del daily
    plist = periods()
    STATE['masks'] = [np.array([a <= d <= b for d in dates]) for _, a, b in plist]
    factors = [None] * 328
    summary_started = time.monotonic()
    with ProcessPoolExecutor(args.workers, mp_context=context) as pool:
        pending = {pool.submit(factor_worker, j): j for j in range(328)}
        for n, future in enumerate(as_completed(pending), 1):
            factors[pending[future]] = future.result()
            write_json(progress_path, dict(phase='summaries', completed=n, total=328, elapsed_seconds=time.monotonic()-started))
            if n % 24 == 0: print('FACTORS', n, 328, round(time.monotonic()-started, 2), flush=True)
    summary_seconds = time.monotonic()-summary_started
    report = dict(dates=dates, periods=[dict(id=p, start=a, end=b) for p,a,b in plist],
        statistics_schema=['mean','ordinary_se','nw_se_lag1','nw_t','valid_days','icir','positive_fraction'],
        factors=factors, label=LABEL, label_contract=config['contract'], label_alignment=alignment)
    output = args.output / 'report-data.json.gz'
    with gzip.open(output, 'wt', encoding='utf-8', compresslevel=6) as handle:
        json.dump(json_safe(report), handle, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    proof = dict(passed=True, utc=datetime.now(timezone.utc).isoformat(), dates=601, columns=328,
        stock_days=int(offsets[-1]), valid_label_stock_days=sum(r['valid_labels'] for r in alignment),
        independent_daily_ic_checks=sum(r['checks'] for r in alignment), daily_group_checks=601*328*10,
        full_density_count_checks=328, report_sha256=digest(output.read_bytes()), report_bytes=output.stat().st_size,
        factor_acceptance_sha256=ACCEPTANCE_SHA, transfer_sha256=TRANSFER_SHA,
        label_spec_hash=config['label_spec_hash'], feature_manifest_content_sha256=manifest['content_sha256'],
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        script_sha256=digest(Path(__file__).read_bytes()), workers=args.workers,
        daily_seconds=daily_seconds, summary_seconds=summary_seconds, elapsed_seconds=time.monotonic()-started)
    write_json(args.output / 'evaluation-result.json', proof)
    write_json(progress_path, dict(phase='complete', completed=328, total=328, elapsed_seconds=proof['elapsed_seconds']))
    (args.output / 'progress.json').write_bytes(progress_path.read_bytes())
    print('COMPLETE', json.dumps(proof), flush=True)


if __name__ == '__main__':
    main()
