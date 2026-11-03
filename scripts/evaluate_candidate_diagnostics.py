"""Diagnose accepted candidate variants by role on an explicitly bounded date set."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
import gzip
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import time

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import yaml

import evaluate_szse_model328_factors as core
from evaluate_szse683_atlas import COLLECTION_SHA, period_list
from build_factor_result_collection import load_collection
from szse683_atlas_prices import CONTRACT, HORIZONS, accepted_day
from run_factor_candidates_batch1a import read_checked
from algobench.depth_match_run import json_safe as scalar_json_safe
from candidate_diagnostic_statistics import (correlations, conditioner_day, control_day,
    signal_signs, market_summary, stats, independent_check, direction_comparison)

ROOT = Path(__file__).resolve().parents[1]
LABEL_SHA = '36b6c082cc96eb2e8d45b4d516ba8d08e4fde5173d5805775f8445f5b282ec31'
STATE = {}
SOURCES = [
    ('2026-11-02-batch1a-acceptance', ('run_evidence', 'manifest'), 'factor_preregister_candidates_batch1_v1.yaml'),
    ('2026-11-02-batch1a-gap-acceptance', ('outputs',), 'factor_preregister_candidates_batch1_v1.yaml'),
    ('2026-11-02-batch1c-acceptance', ('acceptance', 'manifest'), 'factor_preregister_candidates_batch1c_v1.yaml'),
    ('2026-11-02-batch1c-ruleset06-acceptance', ('acceptance', 'manifest'), 'factor_preregister_candidates_batch1c_v1.yaml'),
    ('2026-11-03-batch1c-reopen-w120-acceptance', ('acceptance', 'manifest'), 'factor_preregister_candidates_batch1c_round10_v1.yaml'),
    ('2026-11-03-batch1c-2-acceptance', ('acceptance', 'manifest'), 'factor_preregister_candidates_batch1c_v1.yaml'),
]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def json_safe(value):
    if isinstance(value, np.ndarray):
        return json_safe(value.tolist())
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_safe(v) for v in value]
    return scalar_json_safe(value)


def check_resources(started):
    if time.monotonic()-started > 3600:
        raise TimeoutError('diagnostics exceeded one hour')
    if sys.platform == 'linux':
        relative = next(line.split(':', 2)[2] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
        path = Path('/sys/fs/cgroup') / relative.lstrip('/') / 'memory.current'
        if int(path.read_text()) > 32 * 1024**3:
            raise MemoryError('diagnostics scope exceeded 32 GiB')


def preregistration_bytes(path, repo):
    raw = path.read_bytes()
    if os.name == 'nt':
        committed = subprocess.check_output(['git', 'show', 'HEAD:' + path.relative_to(repo).as_posix()], cwd=repo)
        if raw.replace(b'\r\n', b'\n') != committed:
            raise ValueError('working preregistration differs from committed bytes: ' + str(path))
        return committed
    return raw


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(json_safe(value), ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    path.write_bytes(raw)
    if path.read_bytes() != raw:
        raise ValueError('output readback differs: ' + str(path))


def expected_variants():
    families = {
        'ACTIVITY-ATTENTION': [1, 2, 3, 4], 'ACTIVITY-CAPACITY': [1, 2, 3, 4, 7],
        'ACTIVITY-GRAIN': list(range(1, 7)), 'GAP-STATE': [1, 2, 3], 'MARKET-GAP': [1, 2, 4],
        'PREV-LIMIT': [1, 2], 'PREV-PATH': list(range(1, 7)), 'VOL-STATE': [1, 2, 3, 5],
        'FLOAT-SUPPLY': [1, 4, 8], 'TICK-DISCRETENESS': [1, 3], 'REGIME-RULESET': [2, 3, 6],
        'REGIME-LISTINGAGE': [1, 2, 4], 'REGIME-REOPEN': [1, 2, 3, 4], 'FUT-EXPIRYCLOCK': [1],
        'FUT-OIMIGRATION': [9, 10, 11, 13, 14, 15], 'FUT-CURVESTATE': list(range(7, 13)),
    }
    return {f'VAR-{family}-001-{i:02}' for family, ids in families.items() for i in ids}


def inventory(*, repo=ROOT, families=None, variants=None):
    """Bind signed manifests to frozen preregistrations and current family metadata."""
    selected, sources = {}, []
    for name, parts, preregister in SOURCES:
        receipt_path = repo / 'research/factor-candidates/reviews' / (name + '.json')
        receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        manifest = receipt
        for part in parts:
            manifest = manifest[part]
        if not manifest['complete']:
            raise ValueError('unsigned/incomplete source: ' + name)
        if parts[0] == 'acceptance' and receipt['acceptance']['status'] not in ('verified', 'partial_acceptance'):
            raise ValueError('acceptance state differs: ' + name)
        if name.endswith('gap-acceptance') and receipt['acceptance']['status'] != 'accepted':
            raise ValueError('gap acceptance state differs')
        prereg_path = repo / 'PLAN' / preregister
        pre = yaml.safe_load(prereg_path.read_text(encoding='utf-8'))
        frozen = {r['variant_id']: r for r in pre['records']}
        if manifest.get('revision_document'):
            binding = manifest['revision_document_sha256']
        else:
            binding = manifest['preregister_sha256']
        if sha(preregistration_bytes(prereg_path, repo)) != binding:
            raise ValueError('preregistration SHA differs: ' + preregister)
        accepted = manifest.get('acceptance', {}).get('accepted_variants')
        if accepted is None:
            accepted = [r['variant_id'] for r in manifest['records']]
        raw = (json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()
        root = Path(manifest['files'][0]['path']).parent
        source = dict(name=name, manifest=manifest, root=str(root), sha256=sha(raw),
                      receipt_sha256=sha(receipt_path.read_bytes()), preregister=preregister)
        sources.append(source)
        for record in manifest['records']:
            identity = record['variant_id']
            if identity not in accepted:
                continue
            if identity not in frozen or record != frozen[identity]:
                raise ValueError('signed record/preregistration differ: ' + identity)
            family_path = repo / 'research/factor-candidates/families' / (record['family_id'] + '.yaml')
            family = yaml.safe_load(family_path.read_text(encoding='utf-8'))
            if family['status'] != 'computed' or identity not in {r['variant_id'] for r in family['variants']}:
                raise ValueError('current family/variant state differs: ' + identity)
            if family['scope'] != record['scope']:
                raise ValueError('current family scope differs: ' + identity)
            selected[identity] = dict(record, role=family['role'], direction=family['direction'],
                source_index=len(sources)-1, categorical=bool(record.get('categorical')),
                excluded_from_model=identity in ('VAR-ACTIVITY-GRAIN-001-06', 'VAR-REGIME-LISTINGAGE-001-02'),
                family_sha256=sha(family_path.read_bytes()))
    if set(selected) != expected_variants():
        raise ValueError('PLAN inventory differs: ' + str(dict(missing=sorted(expected_variants()-selected.keys()),
                                                             extra=sorted(selected.keys()-expected_variants()))))
    if sum(r['scope'] == 'market' for r in selected.values()) != 16:
        raise ValueError('market inventory differs')
    output = [selected[k] for k in sorted(selected)]
    if families:
        output = [r for r in output if r['family_id'] in families]
    if variants:
        output = [r for r in output if r['variant_id'] in variants]
    if not output:
        raise ValueError('empty selected inventory')
    return output, sources


def bounded_dates(dates, start, end, authorization_end='2025-09-30'):
    if start < '2024-01-02' or end > authorization_end or start > end:
        raise ValueError('date range exceeds authorization')
    selected = sorted(d for d in dates if start <= d <= end)
    if not selected:
        raise ValueError('no authorized dates')
    return selected


def load_candidates(records, sources, dates, market):
    stocks, markets, evidence = [], [], []
    for source_index, source in enumerate(sources):
        wanted = [r for r in records if r['source_index'] == source_index]
        if not wanted:
            continue
        manifest_path = Path(source['root']) / 'manifest.json'
        raw = manifest_path.read_bytes()
        if sha(raw) != source['sha256']:
            raise ValueError('signed manifest SHA differs: ' + str(manifest_path))
        for scope in ('stock', 'market'):
            subset = [r for r in wanted if r['scope'] == scope]
            if not subset:
                continue
            frames, files = [], []
            for row in source['manifest']['files']:
                basename = Path(row['path']).name
                needed = (basename.startswith(market + '-') and basename[5:9] in {d[:4] for d in dates}) if scope == 'stock' else basename == 'market.parquet'
                if not needed:
                    continue
                frame = read_checked(row)
                frame['date'] = frame['date'].astype(str)
                frame = frame.loc[frame.date.isin(dates)].copy()
                if 'market' in frame:
                    frame = frame.loc[frame.market.eq(market)]
                mapping = {}
                for record in subset:
                    preferred = record['market_columns'][market]
                    column = preferred if preferred in frame else record['shared_market_column']
                    if not column or column not in frame:
                        raise ValueError('signed candidate column missing: ' + record['variant_id'])
                    mapping[column] = record['variant_id']
                keys = ['date', 'code'] if scope == 'stock' else ['date']
                frame = frame[keys + list(mapping)].rename(columns=mapping)
                if scope == 'stock':
                    frame['code'] = frame['code'].astype(str).str.zfill(6)
                frames.append(frame)
                files.append(dict(path=row['path'], sha256=row['sha256'], bytes=row['bytes']))
            if not frames:
                raise ValueError('no selected candidate payloads: ' + source['name'])
            frame = pd.concat(frames, ignore_index=True)
            keys = ['date', 'code'] if scope == 'stock' else ['date']
            if frame.duplicated(keys).any():
                raise ValueError('candidate duplicate keys: ' + source['name'])
            (stocks if scope == 'stock' else markets).append(frame)
            evidence.append(dict(source=source['name'], manifest_sha256=source['sha256'], files=files,
                                 scope=scope, selected_rows=len(frame)))
    def merge(parts, keys):
        if not parts:
            return pd.DataFrame(columns=keys)
        result = parts[0]
        for frame in parts[1:]:
            joined = result.merge(frame, on=keys, how='outer', validate='one_to_one', indicator=True)
            if not joined['_merge'].eq('both').all():
                raise ValueError('candidate source keys differ: ' + str(joined.loc[joined['_merge'].ne('both'), keys].head(10).to_dict('records')))
            result = joined.drop(columns='_merge')
        return result.sort_values(keys).reset_index(drop=True)
    stock, market_frame = merge(stocks, ['date', 'code']), merge(markets, ['date'])
    if not market_frame.empty and set(market_frame.date) != set(dates):
        raise ValueError('market candidate dates differ')
    return stock, market_frame, evidence


def signal_columns(collection):
    result = []
    for prefix in ('f54_algo_union_strength', 'f133_directional_taker_net'):
        for side in ('buy', 'sell'):
            matches = [c for c in collection.columns if c.removeprefix('old__') == f'{prefix}__side_{side}__den_all_orders__win_0930_0935']
            if len(matches) != 1:
                raise ValueError('signal column differs: ' + prefix + '/' + side)
            result.append(matches[0])
    return result


def candidate_coverage(records, stock, market_frame):
    result = {}
    for record in records:
        identity = record['variant_id']
        values = (market_frame if record['scope'] == 'market' else stock)[identity]
        if record['categorical']:
            missing = values.isna() | values.eq('缺失')
            unknown = values.eq('未知').fillna(False)
            unique = int(values.loc[~missing].nunique())
        else:
            missing = ~np.isfinite(values.to_numpy(float))
            unknown = np.zeros(len(values), bool)
            unique = int(values.loc[~missing].nunique())
        result[identity] = dict(rows=len(values), known=int((~missing & ~unknown).sum()),
                                missing=int(missing.sum()), unknown=int(unknown.sum()), distinct_nonmissing_values=unique)
    return result


def label_rows(root, dates, receipt_root):
    manifest_path = root / 'labels.json'
    if sha(manifest_path.read_bytes()) != LABEL_SHA:
        raise ValueError('label manifest SHA differs')
    manifest = json.loads(manifest_path.read_text())
    # The signed global manifest stays byte-identical when only selected days are staged.
    def find(value):
        if isinstance(value, dict):
            if 'date' in value and 'sha256' in value:
                yield value
            for child in value.values():
                yield from find(child)
        elif isinstance(value, list):
            for child in value:
                yield from find(child)
    by_day = {r['date']: r for r in find(manifest)}
    result = {}
    for day in dates:
        row = accepted_day(root, day)
        if row is None:
            if day not in by_day:
                raise ValueError('accepted label absent from signed manifest: ' + day)
            # The imported package contains labels and the signed global manifest.
            # Only the physical path changes; the original content/contract hashes remain binding.
            row = dict(by_day[day], path=str(root/'labels'/f'{day}.parquet'))
            write_json(receipt_root/'receipts'/f'{day}.json', row)
            row = accepted_day(receipt_root, day)
        if day not in by_day or row['sha256'] != by_day[day]['sha256']:
            raise ValueError('label receipt not in signed manifest: ' + day)
        result[day] = row
    return result


def align_keys(keys, frame, columns, *, exact=True):
    joined = keys.merge(frame[['date', 'code', *columns]], on=['date', 'code'],
                        how='outer' if exact else 'left', validate='one_to_one', indicator=True)
    if exact and not joined['_merge'].eq('both').all():
        raise ValueError('stock-day keys differ: ' + str(joined.loc[joined['_merge'].ne('both'), ['date', 'code', '_merge']].head(10).to_dict('records')))
    return joined.drop(columns='_merge').sort_values(['date', 'code']).reset_index(drop=True)


def day_inputs(day):
    panel = STATE['collection'].read_day(day)
    keys = panel[['date', 'code']]
    cols = [r['variant_id'] for r in STATE['stock_records']]
    candidates = align_keys(keys, STATE['stock'].loc[day].reset_index(), cols) if cols else keys.copy()
    signals = panel[STATE['signal_columns']].to_numpy(float)
    signals = np.column_stack([signals, signals[:, 0]-signals[:, 1], signals[:, 2]-signals[:, 3]])
    row = STATE['labels'][day]
    if sha(Path(row['path']).read_bytes()) != row['sha256']:
        raise ValueError('accepted label changed: ' + day)
    labels = pd.read_parquet(row['path'])
    labels['date'] = labels['date'].astype(str)
    labels['code'] = labels['code'].astype(str).str.zfill(6)
    labels = align_keys(keys, labels, [f'ret_{h}' for h in HORIZONS], exact=False)
    return candidates, signals, labels


def day_worker(day):
    wall, cpu = time.monotonic(), time.process_time()
    candidates, signals, labels = day_inputs(day)
    returns = labels[[f'ret_{h}' for h in HORIZONS]].to_numpy(float)
    result = dict(date=day, rows=len(labels), signal_ic=correlations(signals, returns)[:, :, 1],
                  mean_returns=[float(x[np.isfinite(x)].mean()) if np.isfinite(x).any() else np.nan for x in returns.T],
                  valid_labels=np.isfinite(returns).sum(axis=0), variants={}, predictors={})
    predictors = [r for r in STATE['stock_records'] if r['role'] == 'predictor']
    for h_index, h in enumerate(HORIZONS):
        if predictors:
            metadata = [dict(factor_id=r['variant_id'], domain=STATE['domains'][r['variant_id']]) for r in predictors]
            arrays, _, _, checks = core.daily_arrays(candidates.copy(),
                labels[['date', 'code', f'ret_{h}']].rename(columns={f'ret_{h}': core.LABEL}), metadata)
            result['predictors'][h] = arrays
    numeric = [r for r in STATE['stock_records'] if not r['categorical']]
    own = correlations(candidates[[r['variant_id'] for r in numeric]].to_numpy(float), returns) if numeric else np.empty((0, 3, 2))
    for j, record in enumerate(numeric):
        result['variants'][record['variant_id']] = dict(own_ic=own[j])
    for record in STATE['stock_records']:
        identity = record['variant_id']
        values = candidates[identity].to_numpy()
        item = result['variants'].setdefault(identity, {})
        if record['role'] == 'conditioner':
            item.update(conditioner_day(values, signals, returns))
        elif record['role'] == 'control':
            item.update(control_day(values, signals, returns, categorical=record['categorical']))
    result.update(wall_seconds=time.monotonic()-wall, cpu_seconds=time.process_time()-cpu)
    return result


def summarize(daily, records, market_frame, periods):
    dates = [r['date'] for r in daily]
    masks = [np.array([p['start'] <= day <= p['end'] for day in dates]) for p in periods]
    baseline = np.array([r['signal_ic'] for r in daily])
    signs = signal_signs(baseline)
    strength = baseline * signs
    mean_returns = np.array([r['mean_returns'] for r in daily])
    output, rows = [], []
    for record in records:
        identity = record['variant_id']
        meta = {k: record[k] for k in ('variant_id', 'family_id', 'role', 'scope', 'categorical', 'direction', 'excluded_from_model')}
        item = dict(metadata=meta, periods=[])
        if record['scope'] == 'market':
            values = market_frame.set_index('date').loc[dates, identity].to_numpy(float)
            item['daily_values'] = values
            full = market_summary(values, strength, mean_returns)
            item['periods'] = [full]
            for mask in masks[1:]:
                item['periods'].append(market_summary(values[mask], strength[mask], mean_returns[mask],
                                                     fixed_groups=np.asarray(full['daily_groups'])[mask]))
            longest, current, previous = 0, 0, None
            for value in values:
                current = current+1 if np.isfinite(value) and value == previous else int(np.isfinite(value))
                longest = max(longest, current)
                previous = value
            item['longest_constant_run_days'] = longest
            for j in range(6):
                for h in range(3):
                    full = item['periods'][0]
                    d = full['differences'][j][h]
                    rows.append(dict(**meta, signal=j, horizon=list(HORIZONS)[h], metric='tercile3_minus_1',
                        mean=d['difference'], t=d['welch_t'], n=d['n_low']+d['n_high'],
                        correlation=full['correlations'][j][h]['spearman'],
                        direction_observed=direction_comparison(d['difference'], record['direction'])))
        else:
            series = [r['variants'][identity] for r in daily]
            if not record['categorical']:
                own = np.array([r['own_ic'] for r in series])
                item['own_return_ic'] = dict(daily=own, periods=[[[stats(own[mask, h, k]) for k in range(2)] for h in range(3)] for mask in masks])
            else:
                item['own_return_ic'] = dict(defined=False, reason='Nominal categories have no ordinal Pearson/Rank IC.')
            if record['role'] == 'predictor':
                predictors = [r for r in STATE['stock_records'] if r['role'] == 'predictor']
                index = [r['variant_id'] for r in predictors].index(identity)
                item['predictor'] = {}
                for h_index, h in enumerate(HORIZONS):
                    arrays = {k: np.array([r['predictors'][h][k] for r in daily]) for k in daily[0]['predictors'][h]}
                    core.STATE = dict(daily=arrays, masks=masks, metadata=[dict(factor_id=r['variant_id'], domain=STATE['domains'][r['variant_id']]) for r in predictors],
                        scratch=STATE['scratch'], label_path=STATE['scratch']/f'predictor-labels-{h}.npy')
                    item['predictor'][h] = core.factor_worker(index)
                    item['predictor'][h]['daily_groups'] = arrays['groups'][:, index]
                    item['predictor'][h]['daily_unique_values'] = arrays['health'][:, index, 4]
                    s = stats(own[:, h_index, 1])
                    for j in range(6):
                        rows.append(dict(**meta, signal=j, horizon=h, metric='rank_ic', mean=s['mean'], t=s['nw_t'], n=s['n'],
                            direction_observed=direction_comparison(s['mean'], record['direction'])))
            elif record['role'] == 'conditioner':
                groups = np.array([r['groups'] for r in series]) * signs[None, None, :, :]
                difference = groups[:, 4] - groups[:, 0]
                item.update(daily_groups=groups, daily_difference=difference, daily_counts=[r['counts'] for r in series])
                for mask in masks:
                    item['periods'].append(dict(groups=[[[stats(groups[mask, g, j, h]) for h in range(3)] for j in range(6)] for g in range(5)],
                        difference=[[stats(difference[mask, j, h]) for h in range(3)] for j in range(6)]))
                for j in range(6):
                    for h in range(3):
                        s = item['periods'][0]['difference'][j][h]
                        rows.append(dict(**meta, signal=j, horizon=list(HORIZONS)[h], metric='group5_minus_1', mean=s['mean'], t=s['nw_t'], n=s['n'],
                            direction_observed=direction_comparison(s['mean'], record['direction'])))
            else:
                raw, residual = [np.array([r[key] for r in series]) for key in ('raw', 'residual')]
                difference = residual - raw
                item.update(daily_raw=raw, daily_residual=residual, daily_difference=difference, daily_group_counts=[r['counts'] for r in series])
                if record['categorical']:
                    categories = sorted({c for r in series for c in r['categories']})
                    item['daily_category_means'] = {c: [r['categories'].get(c, [np.nan]*6) for r in series] for c in categories}
                    item['daily_category_counts'] = [r['category_counts'] for r in series]
                else:
                    exposure = np.array([r['exposure'] for r in series])
                    item['daily_exposure'] = exposure
                for mask in masks:
                    entry = dict(raw=[[stats(raw[mask, j, h]) for h in range(3)] for j in range(6)],
                        residual=[[stats(residual[mask, j, h]) for h in range(3)] for j in range(6)],
                        difference=[[stats(difference[mask, j, h]) for h in range(3)] for j in range(6)])
                    entry['residual_ratio'] = [[entry['residual'][j][h]['mean']/entry['raw'][j][h]['mean']
                        if np.isfinite(entry['raw'][j][h]['mean']) and entry['raw'][j][h]['mean'] != 0 else np.nan
                        for h in range(3)] for j in range(6)]
                    if record['categorical']:
                        entry['category_means'] = {c: [stats(np.asarray(item['daily_category_means'][c])[mask, j]) for j in range(6)] for c in categories}
                    else:
                        entry['exposure'] = [stats(exposure[mask, j]) for j in range(6)]
                    item['periods'].append(entry)
                for j in range(6):
                    for h in range(3):
                        full = item['periods'][0]
                        a, b, d = [full[k][j][h] for k in ('raw', 'residual', 'difference')]
                        ratio = b['mean']/a['mean'] if np.isfinite(a['mean']) and a['mean'] != 0 else np.nan
                        rows.append(dict(**meta, signal=j, horizon=list(HORIZONS)[h], metric='residual_minus_raw', mean=d['mean'], t=d['nw_t'], n=d['n'],
                            raw_ic=a['mean'], residual_ic=b['mean'], residual_ratio=ratio, direction_observed='not_applicable'))
        output.append(item)
    return dict(dates=dates, periods=periods, statistic_fields=list(stats([])), signals=['f54_buy', 'f54_sell', 'f133_buy', 'f133_sell', 'f54_net', 'f133_net'],
                horizons=list(HORIZONS), signal_signs=signs, daily_signal_ic=baseline, daily_signal_strength=strength,
                daily_mean_returns=mean_returns, variants=output), rows


def run(args):
    started, cpu = time.monotonic(), time.process_time()
    records, sources = inventory(families=args.family, variants=args.variant)
    if args.inventory_only:
        print(json.dumps(dict(count=len(records), variants=[r['variant_id'] for r in records],
            roles={role:sum(r['role']==role and r['scope']=='stock' for r in records) for role in ('predictor','conditioner','control')},
            market=sum(r['scope']=='market' for r in records)), ensure_ascii=False))
        return
    if sys.platform != 'linux' or not 1 <= args.workers <= 16:
        raise ValueError('formal execution requires Linux and 1..16 workers')
    for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        if os.environ.get(name) != '1':
            raise ValueError('native threads must be one: ' + name)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    if args.market != 'szse':
        raise ValueError('SSE awaits separate authorization and signed collection')
    args.output.mkdir(parents=True, exist_ok=False)
    args.scratch.mkdir(parents=True, exist_ok=False)
    if sha(args.collection.read_bytes()) != COLLECTION_SHA:
        raise ValueError('signed collection SHA differs')
    collection = load_collection(args.collection, hot_root=args.scratch/'collection-hot')
    dates = bounded_dates(collection.dates, args.start, args.end, args.authorization_end)
    stock, market_frame, evidence = load_candidates(records, sources, dates, args.market)
    coverage = candidate_coverage(records, stock, market_frame)
    check_resources(started)
    stock_records = [r for r in records if r['scope'] == 'stock']
    predictors = [r for r in stock_records if r['role'] == 'predictor']
    domains = {}
    for r in predictors:
        x = stock[r['variant_id']].to_numpy(float)
        x = x[np.isfinite(x)]
        bounds = np.quantile(x, [.005, .995]) if len(x) else np.array([-1., 1.])
        if bounds[0] == bounds[1]:
            bounds = bounds + np.array([-1., 1.])*max(abs(bounds[0])*1e-8, 1e-8)
        domains[r['variant_id']] = bounds.tolist()
    # Domains use candidate values only and are frozen before any return labels are read.
    labels = label_rows(args.prices, dates, args.scratch/'label-receipts')
    check_resources(started)
    STATE.update(collection=collection, stock=stock.set_index('date'), stock_records=stock_records,
        labels=labels, signal_columns=signal_columns(collection), domains=domains, scratch=args.scratch)
    for source in sources:
        keys = source['manifest'].get('stock_keys_sha256_by_market', {}).get('szse')
        if keys:
            for day in dates:
                expected = collection.store_for(day).identity['stock_keys_sha256'][day]
                if keys.get(day) != expected:
                    raise ValueError('candidate/collection stock key SHA differs: ' + source['name'] + '/' + day)
    checks = []
    day = dates[0]
    sample, signals, label_frame = day_inputs(day)
    returns = label_frame[[f'ret_{h}' for h in HORIZONS]].to_numpy(float)
    for record in predictors[:2]:
        _, _, _, passed = core.daily_arrays(sample[['date','code',record['variant_id']]].copy(),
            label_frame[['date','code','ret_10m']].rename(columns={'ret_10m':core.LABEL}),
            [dict(factor_id=record['variant_id'],domain=domains[record['variant_id']])])
        checks.append(dict(date=day,variant=record['variant_id'],role='predictor',independent_ic_checks=passed))
    for role in ('conditioner', 'control'):
        candidates = [r for r in stock_records if r['role'] == role]
        if role == 'control':
            candidates.sort(key=lambda r: not r['categorical'])
            chosen = candidates[:1]+[r for r in candidates if not r['categorical']][:1]
        else:
            chosen = candidates[:2]
        for record in chosen:
            checks.append(dict(date=day, variant=record['variant_id'], role=role,
                result=independent_check(sample[record['variant_id']].to_numpy(), signals, returns,
                                         role=role, categorical=record['categorical'])))
    compute_wall = time.monotonic()
    daily = []
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=mp.get_context('fork')) as pool:
        futures = {pool.submit(day_worker, day): day for day in dates}
        try:
            for future in as_completed(futures):
                daily.append(future.result())
                print(json.dumps(dict(stage='day', date=futures[future], completed=len(daily), total=len(dates))), flush=True)
                check_resources(started)
        except BaseException as error:
            partial = json.dumps(json_safe(daily), ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
            (args.output/'partial-daily.json.gz').write_bytes(gzip.compress(partial, mtime=0))
            write_json(args.output/'failure.json', dict(stage='daily', error=repr(error), completed=len(daily), dates=dates))
            pool.terminate_workers()
            raise
    daily.sort(key=lambda r: r['date'])
    compute_seconds = time.monotonic()-compute_wall
    if predictors:
        # Only six predictor columns are materialized for the shared pooled diagnostic consumer.
        ordered = stock.sort_values(['date','code'])
        np.save(args.scratch/'matrix.npy', ordered[[r['variant_id'] for r in predictors]].to_numpy(float))
        ys = {h: [] for h in HORIZONS}
        for day in dates:
            keys = stock.loc[stock.date.eq(day), ['date','code']]
            frame = pd.read_parquet(labels[day]['path'])
            frame['date'] = frame['date'].astype(str)
            frame['code'] = frame['code'].astype(str).str.zfill(6)
            frame = align_keys(keys, frame, [f'ret_{h}' for h in HORIZONS], exact=False)
            for h in HORIZONS:
                ys[h].append(frame[f'ret_{h}'].to_numpy(float))
        for h in HORIZONS:
            np.save(args.scratch/f'predictor-labels-{h}.npy', np.concatenate(ys[h]))
    summary, rows = summarize(daily, records, market_frame, period_list(dates))
    check_resources(started)
    # Independent market checks use the full authorized day vector, two variables, one signal/horizon.
    for record in [r for r in records if r['scope']=='market'][:2]:
        values = market_frame.set_index('date').loc[dates, record['variant_id']].to_numpy(float)
        strength = np.asarray(summary['daily_signal_strength'])[:, :1, :1]
        actual = market_summary(values, strength, np.asarray(summary['daily_mean_returns'])[:, :1])
        finite = np.isfinite(values)
        ranks = pd.Series(values[finite]).rank(method='average', pct=True).to_numpy()
        ids = np.full(len(values), -1); ids[finite] = np.minimum(2, np.ceil(3*ranks).astype(int)-1)
        for g in range(3):
            x = strength[ids == g, 0, 0]; x = x[np.isfinite(x)]
            expected = x.mean() if len(x) else np.nan
            np.testing.assert_allclose(actual['groups'][g][0][0]['mean'], expected, atol=1e-10, rtol=0, equal_nan=True)
        checks.append(dict(role='market', variant=record['variant_id'], passed=True, days=len(values)))
    summary_raw = json.dumps(json_safe(summary), ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    path = args.output/'summary.json.gz'
    path.write_bytes(gzip.compress(summary_raw, mtime=0))
    if gzip.decompress(path.read_bytes()) != summary_raw:
        raise ValueError('compressed summary readback differs')
    flat = pd.DataFrame(rows)
    flat['direction'] = flat.direction.map(lambda x: json.dumps(x, ensure_ascii=False, separators=(',', ':')))
    flat.to_csv(args.output/'variants.csv', index=False)
    run_record = dict(schema='candidate-diagnostics-v1', passed=True, generated_at=datetime.now(timezone.utc).isoformat(),
        code_sha=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(), argv=sys.argv,
        interpreter=sys.executable, versions=dict(numpy=np.__version__, pandas=pd.__version__, arrow=pa.__version__),
        dates=dates, variant_count=len(records), stock_days=sum(r['rows'] for r in daily),
        coverage=coverage,
        signal_columns=STATE['signal_columns'],
        collection_sha256=COLLECTION_SHA, labels_sha256=LABEL_SHA, label_contract=CONTRACT,
        inputs=evidence, label_files=[dict(date=d, sha256=labels[d]['sha256']) for d in dates],
        domains_before_labels=domains, checks=checks, workers=args.workers, native_threads=1,
        cpu_seconds=time.process_time()-cpu+sum(r['cpu_seconds'] for r in daily), wall_seconds=time.monotonic()-started,
        compute_wall_seconds=compute_seconds, day_cpu_seconds=sum(r['cpu_seconds'] for r in daily),
        average_compute_cores=sum(r['cpu_seconds'] for r in daily)/compute_seconds,
        stock_days_per_second=sum(r['rows'] for r in daily)/compute_seconds,
        capacity=json.loads(args.capacity.read_text()),
        resources='Authoritative cgroup memory/CPU/IO/freeze statistics are in the guard manifest.',
        checks_reduced='No concurrency sweeps, speed gate or recovery matrix for authorized short computation.',
        output_sha256=dict(summary=sha(path.read_bytes()), variants=sha((args.output/'variants.csv').read_bytes())))
    write_json(args.output/'run.json', run_record)
    if sum(p.stat().st_size for p in args.output.iterdir()) > 30_000_000:
        raise ValueError('repository evidence exceeds 30 MB')
    print(json.dumps(dict(stage='complete', output=str(args.output), elapsed=run_record['wall_seconds'])), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--market', default='szse', choices=['szse','sse'])
    parser.add_argument('--start', default='2024-01-02')
    parser.add_argument('--end', default='2025-09-30')
    parser.add_argument('--authorization-end', default='2025-09-30')
    parser.add_argument('--family', action='append')
    parser.add_argument('--variant', action='append')
    parser.add_argument('--inventory-only', action='store_true')
    parser.add_argument('--collection', type=Path)
    parser.add_argument('--prices', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--scratch', type=Path)
    parser.add_argument('--capacity', type=Path)
    parser.add_argument('--workers', type=int, default=16)
    args = parser.parse_args()
    if not args.inventory_only and any(getattr(args, n) is None for n in ('collection','prices','output','scratch','capacity')):
        parser.error('formal execution requires collection, prices, output, scratch and capacity')
    run(args)


if __name__ == '__main__':
    main()
