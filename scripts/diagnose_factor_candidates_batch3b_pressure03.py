"""Attribute signed PRESSURE-03 missingness without producing factor values."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / 'scripts'), str(REPO / '因子/algobench/src'),
               str(REPO / 'lv2_snapshot_workspace/src')]

import numpy as np
import pandas as pd

from algobench.durable_control import durable_json
from algobench.factor_candidates_batch1a import lifecycle_grid, positive
from algobench.formal_model328_manifest import content_hash
from algobench.read_cache import sha256_file
from factor_candidates_batch3b import lagged_weights
from check_factor_candidates_batch3b import ETF_CODES
from factor_candidates_batch3b_trades import ETFS


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def check_pool_identity(source, metadata):
    formal = [d for d in metadata['days'] if d >= '2024-01-02']
    expected = {d:metadata['pool_keys_sha256'][d] for d in formal}
    if (source['pool_keys_sha256'] != expected or source['days'] != len(formal)
            or source['calendar'] != formal):
        raise ValueError('accepted PIT identity differs')


def checked_files(root):
    manifest = read_json(root / 'requested-transfer.json')
    if len({r['local'] for r in manifest['files']}) != len(manifest['files']):
        raise ValueError('duplicate transfer destination')
    for row in manifest['files']:
        path = root / row['local']
        if (not path.resolve().is_relative_to(root.resolve()) or path.is_symlink()
                or path.stat().st_size != row['bytes'] or sha256_file(path) != row['sha256']):
            raise ValueError('transferred input identity differs: ' + str(path))
    return manifest


def membership(weights, day, codes, etfs):
    current = lagged_weights(weights, day, etfs)
    if current is None:
        raise ValueError('unknown index coverage cannot mean nonmembership: ' + day)
    members = current.loc[current.weight.gt(0), 'code'].unique()
    return pd.Series(pd.Index(codes).isin(members), index=pd.Index(codes, name='code'))


def warmup_validity(raw, days, codes, weights, quality):
    """Recover only validity bits; neither flows nor PRESSURE amounts are calculated."""
    amount = raw.pivot(index='date', columns='code', values='total_turnover').reindex(index=days, columns=codes)
    volume = raw.pivot(index='date', columns='code', values='volume').reindex_like(amount)
    sufficient_adv = positive(amount).where(volume.gt(0)).notna().shift(1, fill_value=False).rolling(
        20, min_periods=0).sum().ge(15)
    grid = lifecycle_grid(raw, days)
    active = grid.pivot(index='date', columns='code', values='pool').reindex(
        index=days, columns=codes, fill_value=False).fillna(False).astype(bool)
    result = pd.DataFrame(False, index=days, columns=codes)
    for day in days:
        current = lagged_weights(weights, day, ETFS)
        if current is None:
            continue
        member = membership(weights, day, codes, ETFS)
        record = quality[day]
        bad = set(record['empty_etfs']) | set(record['direction_below_95_etfs'])
        unknown = pd.Index(codes).isin(current.loc[current.etf.isin(bad) & current.weight.gt(0), 'code'])
        result.loc[day] = active.loc[day] & (~member | (sufficient_adv.loc[day] & ~unknown))
    return result


def classify(current, standardized, prior_count, independent_constant=None):
    """Use the frozen branch order; the three reasons form a disjoint partition."""
    if np.isinf(current.to_numpy(float)).any() or np.isinf(standardized.to_numpy(float)).any():
        raise ValueError('nonfinite signed values outside the NaN contract')
    missing = standardized.isna()
    main_missing = current.isna()
    short = current.notna() & prior_count.lt(40)
    if ((main_missing | short) & ~missing).any():
        raise ValueError('signed standardized availability violates the frozen history contract')
    zero = missing & ~main_missing & ~short
    if independent_constant is not None:
        known = independent_constant.notna() & current.notna() & prior_count.ge(40)
        if (zero.loc[known] != independent_constant.loc[known].astype(bool)).any():
            raise ValueError('signed zero-standard-deviation branch disagrees with retained main history')
    return pd.DataFrame(dict(main_missing=main_missing, insufficient_history=short,
                             zero_standard_deviation=zero, valid=~missing))


def count_groups(frame):
    result = []
    for year, group in frame.groupby(frame.date.str[:4], sort=True):
        zero = group.zero_standard_deviation
        item = dict(market=group.market.iloc[0], year=int(year), stock_days=len(group))
        for name in ('main_missing', 'insufficient_history', 'zero_standard_deviation', 'valid'):
            item[name] = int(group[name].sum())
        item['missing'] = item['stock_days'] - item['valid']
        item['zero_outside_pressure_indices'] = int((zero & group.outside_pressure).sum())
        item['zero_and_lead_structural_missing'] = int((zero & group.lead_structural).sum())
        item['lead_structural_missing'] = int(group.lead_structural.sum())
        item['zero_and_lead_actual_missing'] = int((zero & group.lead_missing).sum())
        item['zero_inferred_with_warmup_history'] = int((zero & group.uses_warmup).sum())
        for target, numerator, denominator in (
            ('outside_pressure_given_zero', item['zero_outside_pressure_indices'], item['zero_standard_deviation']),
            ('lead_structural_given_zero', item['zero_and_lead_structural_missing'], item['zero_standard_deviation']),
            ('zero_given_lead_structural', item['zero_and_lead_structural_missing'], item['lead_structural_missing']),
            ('lead_actual_missing_given_zero', item['zero_and_lead_actual_missing'], item['zero_standard_deviation']),
        ):
            item[target] = dict(numerator=numerator, denominator=denominator,
                                ratio=numerator / denominator if denominator else None)
        if sum(item[k] for k in ('main_missing','insufficient_history','zero_standard_deviation')) != item['missing']:
            raise ValueError('missing reason partition does not close')
        result.append(item)
    return result


def market_diagnosis(arguments):
    root, manifest, market = arguments
    wall, cpu = time.perf_counter(), time.process_time()
    import pyarrow as pa
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    rows = manifest['files']
    metadata = read_json(root / 'metadata.json')
    days = metadata['days']
    warmup = [d for d in days if d < '2024-01-02']
    formal = [d for d in days if d >= '2024-01-02']
    if len(days) != 764 or len(formal) != 683 or len(warmup) != 81:
        raise ValueError('frozen calendar coverage differs')
    controls = {kind: read_json(root / name) for kind, name in
                [('pressure','manifest.json'), ('lead','lead_manifest.json')]}
    frames = {}
    for kind in ('pressure','lead'):
        records = [r for r in rows if r['kind'] == kind and Path(r['path']).name.startswith(market+'-')]
        value = pd.concat([pd.read_parquet(root / r['local']) for r in records], ignore_index=True)
        mapping = {r['market_columns'][market]: r['variant_id'] for r in controls[kind]['records']
                   if r['scope'] == 'stock'}
        value = value.rename(columns=mapping)
        if value.duplicated(['date','code']).any():
            raise ValueError('duplicate accepted stock-day')
        frames[kind] = value
    frame = frames['pressure'].merge(frames['lead'][['date','code','VAR-ETF-LEAD-001-01']],
                                    on=['date','code'], validate='one_to_one', how='outer', indicator=True)
    if not frame['_merge'].eq('both').all():
        raise ValueError('PRESSURE and LEAD accepted pools differ')
    codes = sorted(frame.code.unique())
    raw = pd.concat([pd.read_parquet(root / r['local'], columns=
                    ['date','code','total_turnover','volume','listed_date','de_listed_date'])
                     for r in rows if r['kind'] == 'warmup_daily'], ignore_index=True)
    raw = raw.loc[raw.code.isin(codes)]
    weights = pd.concat([pd.read_parquet(root / r['local']) for r in rows if r['kind'] == 'weights'], ignore_index=True)
    quality_rows = read_json(root / 'acceptance.json')['pressure_source_quality']['daily_counts']
    quality = {r['date']:r for r in quality_rows}
    if len(quality) != len(days) or set(quality) != set(days):
        raise ValueError('accepted ETF validity coverage differs')
    wide = frame.pivot(index='date', columns='code', values='VAR-ETF-PRESSURE-001-01').reindex(index=days, columns=codes)
    valid_history = wide.notna()
    valid_history.loc[warmup] = warmup_validity(raw, warmup, codes, weights, quality)
    count = valid_history.shift(1, fill_value=False).rolling(60, min_periods=0).sum()
    lookup = pd.MultiIndex.from_frame(frame[['date','code']])
    prior_count = pd.Series(count.stack(future_stack=True).reindex(lookup).to_numpy(), index=frame.index)
    # Once all 60 preceding dates are retained, equal finite extrema independently
    # establish zero sample variance without evaluating any standardized factor.
    rolling = wide.shift(1).rolling(60, min_periods=40)
    constant = rolling.max().eq(rolling.min()).astype(object)
    constant.loc[days[:len(warmup)+60]] = np.nan
    independent = pd.Series(constant.stack(future_stack=True).reindex(lookup).to_numpy(), index=frame.index)
    reasons = classify(frame['VAR-ETF-PRESSURE-001-01'], frame['VAR-ETF-PRESSURE-001-03'],
                       prior_count, independent)
    frame = pd.concat([frame[['date','code']], reasons], axis=1)
    frame['market'] = market
    frame['outside_pressure'] = False
    frame['lead_structural'] = False
    for day, positions in frame.groupby('date', sort=False).groups.items():
        current_codes = frame.loc[positions,'code'].tolist()
        frame.loc[positions,'outside_pressure'] = ~membership(weights, day, current_codes, ETFS).to_numpy()
        frame.loc[positions,'lead_structural'] = ~membership(weights, day, current_codes, ETF_CODES).to_numpy()
    frame['lead_missing'] = frames['lead'].set_index(['date','code'])['VAR-ETF-LEAD-001-01'].reindex(lookup).isna().to_numpy()
    if (frame.lead_structural & ~frame.lead_missing).any():
        raise ValueError('nonmember has a signed LEAD value')
    signed_current = frames['pressure'].set_index(['date','code'])['VAR-ETF-PRESSURE-001-01'].reindex(lookup).to_numpy()
    if not np.equal(signed_current[frame.outside_pressure],0).all():
        raise ValueError('confirmed PRESSURE nonmember differs from signed zero')
    frame['uses_warmup'] = frame.date.lt(formal[60])
    return dict(groups=count_groups(frame), rows=len(frame),
                daily_pool_hashes={d:content_hash(sorted(g.code)) for d,g in frame.groupby('date')},
                phases=dict(wall_seconds=time.perf_counter()-wall,cpu_seconds=time.process_time()-cpu),
                checked_retained_history_rows=int(independent.notna().sum()),
                inferred_warmup_rows=int(frame.uses_warmup.sum()))


def run(args):
    if os.getuid() != 1005 or Path.home() != Path('/home/wenjie'):
        raise ValueError('round17 diagnostics must execute on wenjie')
    actual = subprocess.check_output(['git','rev-parse','HEAD'], cwd=REPO, text=True).strip()
    if actual != args.revision:
        raise ValueError('executing revision differs')
    from sirui_trading_window import BEIJING, seconds_until_allowed
    if seconds_until_allowed(datetime.now(BEIJING)):
        raise ValueError('protected trading window')
    group = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    cg = Path('/sys/fs/cgroup') / group.lstrip('/')
    quota, period = (cg/'cpu.max').read_text().split()
    if 'guard-' not in group or quota == 'max' or int(quota)/int(period) > 2:
        raise ValueError('at-most-two-core guard required')
    if (cg/'memory.max').read_text().strip() == 'max' or int((cg/'memory.max').read_text()) > 8 << 30:
        raise ValueError('at-most-8GiB memory guard required')
    from factor_candidates_round10_support import scopes
    peers = scopes()
    if sum(r['cpu'] for r in peers) > 16:
        raise ValueError('account CPU admission failed: '+str(peers))
    if args.output.exists():
        raise ValueError('retain the existing diagnostic attempt')
    started = datetime.now(BEIJING).isoformat()
    wall = time.perf_counter()
    manifest = checked_files(args.root)
    with ProcessPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(market_diagnosis, [(args.root,manifest,m) for m in ('sse','szse')]))
    metadata = read_json(args.root/'metadata.json')
    if sum(r['rows'] for r in results) != 3517578:
        raise ValueError('accepted full-period stock-day coverage differs')
    # Source values have formal-only coverage; metadata also records warmup dates.
    source = read_json(args.root/'manifest.json')
    check_pool_identity(source,metadata)
    result = dict(schema='round17-batch3b-pressure03-missing-v1',status='diagnosed_waiting_for_review',
                  account='wenjie',code_sha=args.revision,started_at=started,
                  completed_at=datetime.now(BEIJING).isoformat(),wall_seconds=time.perf_counter()-wall,
                  groups=[g for r in results for g in r['groups']],markets=results,
                  input_manifest_sha256=sha256_file(args.root/'requested-transfer.json'),
                  admitted_scopes=peers,
                  factor_columns_recomputed=0,new_doris_queries=0,new_rqdata_calls=0,
                  attribution='main missing; else fewer than 40 valid preceding calendar observations in 60 dates; else signed NaN identifies the frozen zero-standard-deviation branch',
                  warmup='validity only reconstructed from signed daily/PIT/index/ETF-quality inputs; no pressure amount or z-score generated',
                  independent_variance_check='all 60 prior dates retained: finite historical maximum equals minimum; first 60 formal dates use signed branch inference',
                  pressure_etfs=list(ETFS),lead_etfs=list(ETF_CODES))
    durable_json(args.output,result)
    if read_json(args.output) != result:
        raise ValueError('persistent diagnostic readback differs')
    print(json.dumps({k:v for k,v in result.items() if k not in ('groups','markets')},ensure_ascii=False))


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--revision',required=True)
    run(parser.parse_args())
