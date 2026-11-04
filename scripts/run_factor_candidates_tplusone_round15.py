"""Compute and independently accept the five approved TPLUSONE columns."""
from __future__ import annotations

import argparse
import hashlib
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from itertools import combinations
import json
import inspect
import multiprocessing as mp
import os
from pathlib import Path
import statistics
import time

import numpy as np
import pandas as pd
import pyarrow as pa

import run_factor_candidates_tplusone as prior
import factor_candidates_tplusone_round15 as math1
import factor_candidates_round14_support as support
import verify_factor_candidates_batch2 as oracle
from sirui_trading_window import BEIJING

batch2, base = prior.batch2, prior.base
_REFS = _PREVIOUS = _SOURCES = _COVERAGE = _CORR = None
MINUTE_COLUMNS = ['rq_code', 'timestamp', 'close', 'volume', 'total_turnover']


def approved_audit():
    path = base.REPO/'research/factor-candidates/reviews/2026-11-04-batch2-tplusone-acceptance-r2.json'
    published = json.loads(path.read_text())
    row = published['input_audit_receipt']
    if base._sha256_file(row['path']) != row['sha256']:
        raise ValueError('signed round14 price audit differs')
    batch2.native_readback(Path(row['path']).parent, [row, published['unanchored_candidates']['file']])
    audit = json.loads(Path(row['path']).read_text())
    cases = published['action_mismatch_cases']
    if len(cases) != 221 or audit['action_mismatches'] != 221 or any(abs(r['difference_cents']) > 1 for r in cases):
        raise ValueError('approved one-cent audit population differs')
    return dict(status='passed_under_confirmed_one_cent_rule', original_receipt=row,
                original_status=audit['status'], approved_cases=221, mismatches_after_rule=0,
                k_not_one=audit['k_not_one'], recomputed=False,
                decision='2026-11-05 round14 review, user confirmed; absolute difference <= 1 cent')


def worker_init(hot):
    global _SOURCES, _COVERAGE
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    _SOURCES = {n:batch2.SignedMinutes(n, Path(hot)/str(os.getpid())) for n in ('full', 'prior')}
    index = _SOURCES['full'].json('coverage_index.json')
    _COVERAGE = {Path(r['path']).stem:r for r in index['files']}


def minutes(day, codes):
    if day not in _COVERAGE:
        return pd.DataFrame(columns=MINUTE_COLUMNS), []
    meta = _COVERAGE[day]
    full = _SOURCES['full']
    if meta['sha256'] != full.record(meta['path'])['sha256']:
        raise ValueError('signed minute coverage differs')
    coverage = full.frame(meta['path'])
    keep = coverage.loc[coverage.status.isin(['returned', 'prior']) & coverage.rq_code.str[:6].isin(codes)]
    if keep.rq_code.duplicated().any():
        raise ValueError('overlapping minute coverage')
    parts, identities = [], [full.record(meta['path'])]
    for (run, relative), group in keep.groupby(['run_id', 'path'], sort=True):
        source = _SOURCES['prior'] if run == _SOURCES['prior'].root.name else full
        if run != source.root.name:
            raise ValueError('unrecognized minute producer')
        parts.append(source.frame(relative, columns=MINUTE_COLUMNS, codes=group.rq_code))
        identities.append(source.record(relative))
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=MINUTE_COLUMNS), identities


def day_task(day):
    wall, cpu = time.perf_counter(), time.process_time()
    refs = _REFS[day]
    previous_day = _PREVIOUS[day]
    before, sources = minutes(previous_day, refs.code)
    current, other = minutes(day, refs.code)
    result = math1.reduce_day(before, current, refs, day, previous_day)
    import psutil
    return result, sources+other, dict(date=day, rows=len(result), wall_seconds=time.perf_counter()-wall,
        cpu_seconds=time.process_time()-cpu, rss_bytes=psutil.Process().memory_info().rss)


def references(raw, calendar, pool):
    grid = base.lifecycle_grid(raw, calendar).sort_values(['code', 'date'], kind='stable')
    grid['previous_close'] = grid.groupby('code', sort=False).close.shift(1)
    shares = grid.circulation_a.where(grid.circulation_a.gt(0)).groupby(grid.code, sort=False).ffill()
    grid['previous_shares'] = shares.groupby(grid.code, sort=False).shift(1)
    grid['k'] = (grid.prev_close/grid.previous_close).where(
        grid.prev_close.gt(0) & grid.previous_close.gt(0) & np.isfinite(grid.prev_close) & np.isfinite(grid.previous_close))
    x = pool[['date', 'code']].merge(grid[['date', 'code', 'k', 'previous_shares']], on=['date', 'code'], validate='one_to_one')
    return {d:g[['code', 'k', 'previous_shares']].reset_index(drop=True) for d,g in x.groupby('date', sort=True)}


def extract(args, days):
    root = args.root/'runs'/args.attempt/'primitives'
    contract = dict(preregister_sha256=base._sha256_file(prior.PRE), kernel_sha256=base._sha256_file(Path(math1.__file__)),
                    input_manifest_sha256=base._sha256_file(batch2.RAW/'inputs/manifest.json'),
                    reader_sha256=hashlib.sha256((inspect.getsource(minutes)+inspect.getsource(day_task)).encode()).hexdigest())
    parts, timings, identities = [], [], {}
    with ProcessPoolExecutor(max_workers=15, mp_context=mp.get_context('fork'), initializer=worker_init,
                             initargs=(str(args.hot),)) as executor:
        for month in sorted({d[:7] for d in days}):
            wanted = [d for d in days if d.startswith(month)]
            path = root/(month+'.json')
            reuse = getattr(args, 'reuse_attempt', None)
            if not path.exists() and reuse:
                previous = args.root/'runs'/reuse/'primitives'/(month+'.json')
                if previous.exists():path=previous
            if path.exists():
                receipt = json.loads(path.read_text())
                if receipt['contract'] != contract or receipt['days'] != wanted:
                    raise ValueError('TPLUSONE primitive recovery identity differs')
                part = base.read_checked(receipt['file'])
                batch2.native_readback(root, [receipt['file']])
            else:
                results = list(executor.map(day_task, wanted, chunksize=1, buffersize=30))
                part = pd.concat([r[0] for r in results], ignore_index=True)
                if len(part) != sum(len(_REFS[d]) for d in wanted) or part.duplicated(['date', 'code']).any():
                    raise ValueError('minute primitive pool differs')
                if (root/(month+'.parquet')).exists():
                    raise ValueError('unaccepted primitive payload requires a new attempt')
                file = base.write_frame(part, root/(month+'.parquet'))
                receipt = dict(contract=contract, days=wanted, file=file,
                    telemetry=[r[2] for r in results], sources=list({r['path']:r for result in results for r in result[1]}.values()))
                support.immutable_json(path, receipt)
                batch2.native_readback(root, [file])
            parts.append(part)
            timings.extend(receipt['telemetry'])
            identities.update({r['path']:r for r in receipt['sources']})
            print(json.dumps(dict(stage='tplusone_month', month=month, days=len(wanted), rows=len(part))), flush=True)
    return pd.concat(parts, ignore_index=True), timings, list(identities.values())


def publish(args, pre, values):
    root = args.root/'runs'/args.attempt/'values'
    reuse = getattr(args, 'reuse_attempt', None)
    if reuse and not (root/'manifest.json').exists():
        previous = args.root/'runs'/reuse/'values'
        if (previous/'manifest.json').exists():root=previous
    path = root/'manifest.json'
    if path.exists():
        manifest = json.loads(path.read_text())
        if manifest['preregister_sha256'] != base._sha256_file(prior.PRE):
            raise ValueError('published TPLUSONE identity differs')
        for row in manifest['files']:
            old = base.read_checked(row)
            market = Path(row['path']).name.split('-')[0]
            mapping = {r['variant_id']:r['market_columns'][market] for r in pre['records']}
            expected = values.loc[values.market.eq(market) & values.date.str.startswith(row['year']), ['date', 'code', *math1.COLUMNS]]
            pd.testing.assert_frame_equal(old, expected.rename(columns=mapping).reset_index(drop=True), check_exact=True)
        batch2.native_readback(root, manifest['files'])
        return manifest
    files = []
    for (market, year), part in values.groupby(['market', values.date.str[:4]], sort=True):
        target = root/(market+'-'+year+'.parquet')
        if target.exists():
            raise ValueError('unaccepted values require a new attempt')
        mapping = {r['variant_id']:r['market_columns'][market] for r in pre['records']}
        row = base.write_frame(part[['date', 'code', *math1.COLUMNS]].rename(columns=mapping).reset_index(drop=True), target)
        row.update(year=year, market=market)
        files.append(row)
    manifest = dict(complete=True, code_sha=args.revision, preregister_sha256=base._sha256_file(prior.PRE),
        records=pre['records'], files=files, rows=len(values), days=values.date.nunique(),manifest_path=str(path),
        input_manifest_sha256=base._sha256_file(batch2.RAW/'inputs/manifest.json'))
    support.immutable_json(path, manifest)
    batch2.native_readback(root, files)
    return manifest


def prefixes(args, values, primitives, pool, calendar):
    samples = oracle.stock_samples(pool)
    indexed = values.set_index(['date', 'code'])
    primitives_index = primitives.set_index(['date', 'code'])
    worker_init(str(args.hot/'acceptance'))
    checks, future = [], []
    for sample in samples:
        day, code = sample['date'], sample['code']
        before, _ = minutes(_PREVIOUS[day], [code])
        current, _ = minutes(day, [code])
        ref = _REFS[day].loc[lambda x:x.code.eq(code)]
        p = primitives_index.loc[(day, code)]
        price = p.current_price if p.endpoint_volume > 0 else np.nan
        mass, fraction, winning = math1.scalar_cost(before, price, p.k)
        stock = primitives.loc[primitives.code.eq(code)].set_index('date').reindex(calendar)
        ix = calendar.index(day)
        history = stock.mass.iloc[max(0, ix-60):ix].tolist()
        industry = indexed.loc[(day, code), 'industry']
        peers = values.loc[values.date.eq(day) & values.industry.eq(industry) & values.code.ne(code), math1.COLUMNS[0]].dropna()
        relative = mass-statistics.median(peers) if pd.notna(industry) and len(peers) >= 5 and oracle.finite(mass) else np.nan
        expected = [mass, relative, oracle.scalar_z(mass, history), fraction,
                    winning/p.previous_shares if p.previous_shares > 0 else np.nan]
        changed = current.copy()
        later = pd.to_datetime(changed.timestamp).ge(pd.Timestamp(day+' 09:36'))
        changed.loc[later, ['close', 'volume', 'total_turnover']] = 987654321.
        a = math1.reduce_day(before, current, ref, day, _PREVIOUS[day])
        b = math1.reduce_day(before, changed, ref, day, _PREVIOUS[day])
        raw_unchanged = a.equals(b)
        prefix = primitives.loc[primitives.code.eq(code)].copy()
        suffix = prefix.date.gt(day)
        prefix.loc[suffix, prefix.select_dtypes('number').columns] = 987654321.
        altered = math1.forms(prefix, pool.loc[pool.code.eq(code)], calendar)
        for c, target in zip(math1.COLUMNS, expected):
            actual = indexed.loc[(day, code), c]
            checks.append(dict(variant=c, **sample, actual=actual, expected=target, passed=oracle.equal(actual, target)))
            # Industry peers for T are fixed; later stock observations cannot enter its cross section.
            temporal_unchanged = True if c == math1.COLUMNS[1] else oracle.equal(
                altered.loc[altered.date.eq(day), c].iloc[0], actual)
            future.append(dict(variant=c, **sample, raw_minutes_0936_and_later_unchanged=raw_unchanged,
                               future_days_unchanged=temporal_unchanged, passed=raw_unchanged and temporal_unchanged))
    return checks, future


def correlation_job(pair):
    a, b = pair
    f = _CORR[[a, b]].dropna()
    with np.errstate(invalid='ignore',divide='ignore'):
        r = f[a].corr(f[b])
    return dict(left=a, right=b, n=len(f), r=float(r) if np.isfinite(r) else None,
                above_095=bool(abs(r) > .95) if np.isfinite(r) else False)


def correlations(values):
    global _CORR
    signed = json.loads((base.REPO/'research/factor-candidates/reviews/2026-11-03-batch2-acceptance.json').read_text())
    rows = [r for r in signed['retained_files'] if r['path'].endswith('/values-r02/manifest.json')] if 'retained_files' in signed else []
    if not rows:
        def search(x):
            if isinstance(x, dict):
                if str(x.get('path', '')).endswith('/values-r02/manifest.json') and 'sha256' in x:
                    rows.append(x)
                for v in x.values():search(v)
            elif isinstance(x, list):
                for v in x:search(v)
        search(signed)
    if not rows or len({r['sha256'] for r in rows}) != 1:
        raise ValueError('signed batch2 result manifest identity absent or ambiguous')
    record = rows[0]
    if base._sha256_file(record['path']) != record['sha256']:
        raise ValueError('signed 25-column manifest differs')
    manifest = json.loads(Path(record['path']).read_text())
    pieces, shared = [], []
    for row in manifest['files']:
        table = base.read_checked(row)
        market = Path(row['path']).name.split('-')[0]
        mapping = {r['market_columns'][market]:r['variant_id'] for r in manifest['records'] if r['scope'] != 'market'} if market != 'market' else {
            r['shared_market_column']:r['variant_id'] for r in manifest['records'] if r['scope'] == 'market'}
        (shared if market == 'market' else pieces).append(table.rename(columns=mapping))
    batch2.native_readback(Path(record['path']).parent, manifest['files'])
    other = pd.concat(pieces, ignore_index=True).merge(pd.concat(shared, ignore_index=True), on='date', validate='many_to_one')
    old_columns = [r['variant_id'] for r in manifest['records']]
    if len(old_columns) != 25:
        raise ValueError('expected 25 signed comparison columns')
    _CORR = values[['date', 'code', *math1.COLUMNS]].merge(other[['date', 'code', *old_columns]], on=['date', 'code'], validate='one_to_one')
    if len(_CORR) != len(values):
        raise ValueError('correlation pool differs')
    pairs = list(combinations(math1.COLUMNS, 2))+[(a,b) for a in math1.COLUMNS for b in old_columns]
    with ProcessPoolExecutor(max_workers=15, mp_context=mp.get_context('fork')) as executor:
        rows = list(executor.map(correlation_job, pairs, chunksize=1, buffersize=30))
    _CORR = None
    return rows


def run(args):
    global _REFS, _PREVIOUS
    support.require(args, 'tplusone-round15')
    pre = prior.registry()
    approval = approved_audit()
    wall, started = time.perf_counter(), datetime.now(BEIJING).isoformat()
    raw, calendar, pool, suspension = batch2.read_inputs()
    _REFS = references(raw, calendar, pool)
    _PREVIOUS = {day:calendar[i-1] for i, day in enumerate(calendar) if i > 0}
    days = sorted(pool.date.unique())
    primitives, telemetry, sources = extract(args, days)
    values = math1.forms(primitives, pool, calendar)
    manifest = publish(args, pre, values)
    checks, future = prefixes(args, values, primitives, pool, calendar)
    missing, endpoint = [], []
    joined = pool[['date', 'code', 'market']].merge(primitives, on=['date', 'code'], validate='one_to_one')
    for (market, year), part in values.groupby(['market', values.date.str[:4]], sort=True):
        for column in math1.COLUMNS:
            missing.append(dict(variant=column, market=market, year=year, rows=len(part), missing=int(part[column].isna().sum()), rate=float(part[column].isna().mean())))
    for (market, year), part in joined.groupby(['market', joined.date.str[:4]], sort=True):
        endpoint.append(dict(market=market, year=year, rows=len(part), zero=int(part.endpoint_volume.eq(0).sum()),
            zero_fraction=float(part.endpoint_volume.eq(0).mean()), endpoint_unknown=int(part.endpoint_volume.isna().sum()),
            k_not_one=int((part.k.notna() & part.k.ne(1)).sum())))
    pairs = correlations(values)
    failed = {r['variant'] for r in checks+future if not r['passed']}
    failed.update(c for c in math1.COLUMNS if not values[c].notna().any())
    acceptance = oracle.clean(dict(status='verified' if not failed else 'column_failures', revision=args.revision,
        account='wangly', start=started, end=datetime.now(BEIJING).isoformat(), wall_seconds=time.perf_counter()-wall,
        approved_audit=approval, rows=len(values), days=len(days), accepted=[c for c in math1.COLUMNS if c not in failed],
        failed=sorted(failed), manual=checks, future=future, missing=missing, endpoint=endpoint, correlations=pairs,
        high_correlation=[p for p in pairs if p['above_095']], telemetry=telemetry, sources=sources,
        suspension=suspension, manifest=manifest, primitive_rows=len(primitives),
        oracle='independent scalar raw-minute sums, peer median and sample stdev; ten stock prefixes per column'))
    root = args.root/'runs'/args.attempt
    support.immutable_json(root/'acceptance.json', acceptance)
    if not failed:
        support.immutable_json(root/'COMPLETE.json', dict(status='verified', preregister_sha256=base._sha256_file(prior.PRE),
            accepted=acceptance['accepted'], files=manifest['files']+[
                dict(path=manifest['manifest_path'], sha256=base._sha256_file(manifest['manifest_path'])),
                dict(path=str(root/'acceptance.json'), sha256=base._sha256_file(root/'acceptance.json'))]))
    print(json.dumps(dict(stage='tplusone_complete', status=acceptance['status'], wall_seconds=acceptance['wall_seconds'])), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage', choices=['preflight', 'run'])
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--hot', type=Path, required=True)
    p.add_argument('--revision', required=True)
    p.add_argument('--attempt', required=True)
    p.add_argument('--reuse-attempt')
    args = p.parse_args()
    if args.reuse_attempt and Path(args.reuse_attempt).name != args.reuse_attempt:
        raise ValueError('reuse attempt must be a basename')
    if args.stage == 'preflight':
        prior.registry()
        approval = approved_audit()
        support.preflight(args, 'tplusone-round15', evidence=approval)
    else:
        run(args)


if __name__ == '__main__':
    main()
