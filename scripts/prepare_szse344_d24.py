"""Assemble and audit D24 Development inputs, then time one fold per scheme."""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import replace
from datetime import date
from functools import partial
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import perf_counter, process_time
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import report_szse344_d19 as report
import run_szse344_d19 as d19
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_comparison import append_features, deduplicate, pair_evidence, scheme_identity
from algobench.ml.szse344_runtime import NativePath, sha256
from szse344_d24_inventory import metadata, read_development
from verify_szse344_d24_baseline import REPORTS, STEM


w5 = d19.w5
TASK = 'szse344-d24-p0'


def emit(event, **values):
    print(json.dumps(dict(event=event, **values), allow_nan=False, ensure_ascii=False), flush=True)


def load_candidates(audits, directory, candidates, hot, calendar, *, reader=read_development):
    parts, sources, failures = {}, {}, {}
    first, last = min(calendar), max(calendar)
    for audit in audits:
        failures.update(audit['failures'])
        for vid, records in audit['variants'].items():
            sources[vid] = [dict(path=r['path'], sha256=r['sha256']) for r in records]
        for path, record in audit['objects'].items():
            if record['status'] == 'verified':
                parts[path] = record
    by_id = {r['variant_id']: r for r in candidates}
    variants = defaultdict(list)
    for path, record in parts.items():
        columns = {v: c for v, c in record['columns'].items() if v in by_id and v not in failures}
        if not columns:
            continue
        frame_path = hot / (record['sha256'] + '.parquet')
        try:
            if 'projection' in record:
                expected = record['projection']
                frame_path = directory / Path(expected['path']).name
                if frame_path.stat().st_size != expected['bytes'] or sha256(frame_path) != expected['sha256']:
                    raise ContractError(f'跨账户投影身份不同：{path}')
            else:
                w5.ObjectPublication.for_path(path).stage_verified(
                    path, frame_path, expected_sha256=record['sha256'], maximum_bytes=256 << 20)
            scopes = {by_id[v]['scope'] for v in columns}
            scope, = scopes
            keys = {'market': ['date'], 'stock': ['date', 'code'], 'industry': ['date', 'industry']}[scope]
            frame = reader(frame_path, [*keys, *sorted(set(columns.values()))],
                                     first=first, last=last).to_pandas()
            frame['date'] = frame.date.astype(str)
            frame = frame.loc[frame.date.isin(calendar)].copy()
            if scope == 'stock':
                frame['code'] = frame.code.astype(str).str.zfill(6)
            if frame.empty or frame[keys].isna().any().any() or frame.duplicated(keys).any():
                raise ContractError('源对象的 Development 键为空、缺失或重复')
            frame = frame.set_index(keys)
            for vid, name in columns.items():
                variants[vid].append(frame[name])
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            failures.update({v: f'{path}: {error}' for v in columns})
        finally:
            if 'projection' not in record:
                frame_path.unlink(missing_ok=True)

    values = {}
    for row in candidates:
        vid = row['variant_id']
        if vid in failures:
            continue
        if not variants[vid] or len(variants[vid]) != len(sources.get(vid, [])):
            failures[vid] = '未取得全部原生签收对象'
            continue
        shard_dates = [set(s.index.levels[0] if isinstance(s.index, pd.MultiIndex) else s.index)
                       for s in variants[vid]]
        if len(set.union(*shard_dates)) != sum(map(len, shard_dates)):
            failures[vid] = 'Development 分片日期重叠'
            continue
        series = pd.concat(variants[vid]) if len(variants[vid]) > 1 else variants[vid][0]
        if row['type'] == 'categorical':
            unique = set(series.dropna().unique())
            if not unique <= set(row['categorical']['values']):
                failures[vid] = f'类别字典外值：{sorted(map(str, unique - set(row["categorical"]["values"])))}'
                continue
        elif np.isinf(series.to_numpy(dtype=float)).any():
            failures[vid] = '签收数值包含无穷值'
            continue
        values[vid] = series
    return values, sources, failures


def coverage(blocks, columns, folds):
    dates = list(blocks)
    expected = np.array([[1 if r['scope'] == 'market' else blocks[day].size for r in columns]
                         for day in dates])
    count = np.stack([np.isfinite(blocks[d].features[:, 344:]).sum(axis=0) for d in dates])
    market = np.array([r['scope'] == 'market' for r in columns])
    count[:, market] = (count[:, market] > 0).astype(int)
    segments = dict(development=dates, oof=[str(d) for fold in folds for d in fold.validation_dates])
    for fold in folds:
        segments[fold.fold_id+'_train'] = list(map(str, fold.train_dates))
        segments[fold.fold_id+'_validation'] = list(map(str, fold.validation_dates))
    result = {r['variant_id']: {} for r in columns}
    index = {day: i for i, day in enumerate(dates)}
    for name, days in segments.items():
        rows = [index[day] for day in days]
        numerator = count[rows].sum(axis=0)
        denominator = expected[rows].sum(axis=0)
        for i, r in enumerate(columns):
            result[r['variant_id']][name] = dict(days=len(rows), expected=int(denominator[i]),
                valid=int(numerator[i]), missing=int(denominator[i]-numerator[i]))
    return result


def prefix_probe(panel, date, values, columns, industries):
    representative = {}
    for column in columns:
        representative.setdefault((column['scope'], column['type']), column)
    sample = list(representative.values())
    current = append_features(panel, values, sample, industry=industries.get(date))
    past, perturbed = {}, {}
    for column in sample:
        vid = column['variant_id']
        series = values[vid]
        index = series.index if column['scope'] == 'market' else series.index.get_level_values(0)
        past[vid] = series.loc[index <= date]
        perturbed[vid] = series.copy()
        future = index > date
        if column['type'] == 'categorical':
            perturbed[vid].loc[future] = column['categorical']['unknown']
        else:
            perturbed[vid].loc[future] = 1e6
    for values_under_test in (past, perturbed):
        actual = append_features(panel, values_under_test, sample, industry=industries.get(date))
        pd.testing.assert_frame_equal(current, actual, check_exact=True)
    return dict(date=date, columns=[r['variant_id'] for r in sample], rows=len(panel), status='pass')


def daily_slices(values):
    """Locate contiguous daily segments before constructing any stock-day join index."""
    slices = {}
    for name, series in values.items():
        if not isinstance(series.index, pd.MultiIndex):
            continue
        codes = series.index.codes[0]
        boundaries = np.r_[0, np.flatnonzero(codes[1:] != codes[:-1])+1, len(codes)]
        runs = codes[boundaries[:-1]]
        if len(np.unique(runs)) != len(runs):
            series = series.sort_index(level=0, sort_remaining=False)
            values[name] = series
            codes = series.index.codes[0]
            boundaries = np.r_[0, np.flatnonzero(codes[1:] != codes[:-1])+1, len(codes)]
            runs = codes[boundaries[:-1]]
        slices[name] = {series.index.levels[0][code]: slice(start, stop)
                        for code, start, stop in zip(runs, boundaries[:-1], boundaries[1:], strict=True)}
    return slices


def fit_sample(contract, members, horizon, fold, blocks, scheme, indices, hot, scope, *, memory_limit=15 << 30):
    block_map = {str(d): replace(blocks[str(d)], features=blocks[str(d)].features[:, indices])
                 for d in (*fold.train_dates, *fold.validation_dates)}
    identity = dict(input_hash=scheme['input_hash'], categorical_indices=scheme['categorical_indices'])
    job = next(d19.member_jobs(members, {horizon: block_map}, (fold,), None,
                              comparison=identity, horizons=(horizon,)))
    quota_before = int((scope/'memory.current').read_text())
    peak = [quota_before]
    stop = Event()

    def sample():
        while not stop.wait(.05):
            peak[0] = max(peak[0], int((scope/'memory.current').read_text()))

    observer = Thread(target=sample, daemon=True)
    observer.start()
    start, cpu = perf_counter(), process_time()
    try:
        with TemporaryDirectory(prefix='fit-', dir=hot) as directory:
            cache = w5.DatasetCache(Path(directory)/'bins', scheme['input_hash'], bin_threads=4,
                                    temporary_root=hot)
            cache.check_fields = w5.restore_current_weights
            try:
                result, states = d19.fixed_cohort(
                    contract, job['unit'], job['folds'], job['block_for'], manifest_hash=job['manifest_hash'],
                    threads=1, workers=1, path_factory=partial(NativePath, memory_limit=memory_limit), subsets=None,
                    dataset_cache=cache, fixed_rounds=job['fixed_rounds'], seed=job['seed'],
                    checkpoint_evaluator=None)
                prediction = d19.prediction_table(states, result['predictions'])
                for _, _, paths in states:
                    for path in paths:
                        path.close()
                measure = dict(wall_seconds=perf_counter()-start, cpu_seconds=process_time()-cpu,
                               cache=cache.summary(), prediction_rows=prediction.num_rows)
            finally:
                cache.close()
    finally:
        stop.set()
        observer.join()
    return dict(scheme=scheme['scheme'], columns=len(indices), fold=fold.fold_id, rounds=job['fixed_rounds'],
                start_scope_memory=quota_before, observed_scope_memory_peak=peak[0], **measure)


def preferred_evidence(directory, hot):
    """Read only the candidate columns and labels needed for all 12 designated pairs."""
    from concurrent.futures import ThreadPoolExecutor

    inventory = metadata()
    pairs = inventory['preferred']
    requested = set(pairs) | set(pairs.values())
    columns = [r for r in inventory['candidates'] if r['variant_id'] in requested]
    names = [r['variant_id'] for r in columns]
    positions = {name:i for i,name in enumerate(names)}
    scopes = {r['variant_id']:r['scope'] for r in columns}
    audits = [json.loads((directory/f'native-{a}.json').read_text(encoding='utf-8'))
              for a in ('wangly','wenjie')]
    collection = w5.v4.read_json(w5.v4.V3/'collection.json', w5.v4.COLLECTION_SHA)
    calendar = collection['development']
    values, _, errors = load_candidates(audits, directory, columns, hot, set(calendar))
    if set(values) != requested:
        raise ContractError(f'指定配对的签收输入不完整：{errors}')
    by_day = daily_slices(values)
    for series in values.values():
        if not isinstance(series.index, pd.MultiIndex) and not series.index.is_unique:
            raise ContractError('市场层日历键重复')
    lookup = {r['date']:r['artifacts']['morning'] for r in collection['days'] if r['date'] in calendar}
    w5.v4.sources.HOT = hot
    (hot/'reads').mkdir()

    def one(day):
        labels = w5.v4.sources.read_frame(lookup[day], columns=['date','code','selection_eligible'])
        if not labels.date.eq(day).all() or labels.code.duplicated().any():
            raise ContractError('指定配对的股票日键与签收不同')
        daily = {name:series.iloc[by_day[name].get(day,slice(0,0))] if name in by_day else series
                 for name,series in values.items()}
        aligned = append_features(labels[['date','code']], daily, columns)
        matrix = aligned.loc[labels.selection_eligible,names].to_numpy(dtype=np.float64)
        return SimpleNamespace(trade_date=date.fromisoformat(day), features=matrix, size=len(matrix))

    with ThreadPoolExecutor(max_workers=4) as pool:
        blocks = list(pool.map(one, calendar))
    return [dict(candidate=left, representative=right, **pair_evidence(
        blocks,positions[left],positions[right],daily=scopes[left]==scopes[right]=='market'))
        for left,right in pairs.items()]


def prepare(directory, hot, scope, *, timing_contract=None, frozen_contract=None):
    started = perf_counter()
    inventory = metadata()
    audits = [json.loads((directory/f'native-{a}.json').read_text(encoding='utf-8'))
              for a in ('wangly', 'wenjie')]
    baseline = json.loads((REPORTS/(STEM+'baseline-registration.json')).read_text(encoding='utf-8'))
    collection = w5.v4.read_json(w5.v4.V3/'collection.json', baseline['identity']['input_hash'])
    calendar = collection['development']
    contract = d19.load_contract(d19.V2_CONFIG)
    first = contract.folds(calendar)[0]
    columns = inventory['candidates']
    values, identities, failures = load_candidates(audits, directory, columns, hot, set(calendar))
    usable = [r for r in columns if r['variant_id'] in values]
    locked = timing_contract if timing_contract is not None else frozen_contract
    if locked is not None:
        retained = set(locked['retained'])
        if failures or not retained <= {r['variant_id'] for r in usable}:
            raise ContractError(f'冻结输入缺少已验签的列：{failures}')
        usable = [r for r in usable if r['variant_id'] in retained]
    if timing_contract is not None:
        calendar = [str(d) for d in (*first.train_dates, *first.validation_dates)]
    names = [r['variant_id'] for r in usable]
    emit('sources', faults=failures, admitted=len(usable), seconds=perf_counter()-started)
    w5.v4.sources.HOT = hot
    (hot/'reads').mkdir()
    industries = report.industry_for_days(calendar)[0] if any(r['scope']=='industry' for r in usable) else {}
    samples = {}
    by_day = daily_slices(values)
    for series in values.values():
        if not isinstance(series.index, pd.MultiIndex):
            # Pandas builds the shared date lookup lazily.
            if not series.index.is_unique:
                raise ContractError('市场层日历键重复')

    def append(panel):
        date = panel.date.iloc[0]
        if locked is None and date in (calendar[116], calendar[117], calendar[-2]):
            samples[date] = panel
        daily = {name: series.iloc[by_day[name].get(date, slice(0,0))] if name in by_day else series
                 for name, series in values.items()}
        return append_features(panel, daily, usable, industry=industries.get(date))

    data, folds, source = w5.v4.prepare(contract, full_development=True,
        fold_ids=(first.fold_id,) if timing_contract is not None else None,
        horizons=('morning',) if timing_contract is not None else ('morning','close'),
        workers=4, append_day=append, added_columns=names)
    prefix = {day: prefix_probe(samples[day], day, values, usable, industries) for day in sorted(samples)}
    samples.clear()
    adv20 = values.get('VAR-ACTIVITY-CAPACITY-001-01') if frozen_contract is not None else None
    del values
    blocks = data['morning']
    original = source['columns'][:344]
    positions = {n: i for i, n in enumerate(source['columns'])}
    if locked is not None:
        if original != locked['base_columns']:
            raise ContractError('冻结合同的原 344 列不同')
        fields = ('retained','removed','exceptions','numeric_pair_count')
        digest = logical_hash({k: locked[k] for k in fields})
        schemes = locked['schemes']
        if set(schemes) != {*inventory['groups'], 'joint'}:
            raise ContractError('冻结合同的七套方案覆盖不同')
        for name, scheme in schemes.items():
            added = [r for r in usable if name == 'joint' or r['group'] == name]
            if added:
                expected = scheme_identity(name, baseline['identity']['input_hash'], added,
                    {r['variant_id']: identities[r['variant_id']] for r in added}, digest)
                if expected != scheme:
                    raise ContractError(f'{name} 冻结输入合同不同')
        if frozen_contract is not None:
            if len(blocks) != 425 or len(folds) != 15 or len(source['validation_dates']) != 308:
                raise ContractError('冻结输入日历不同')
            if any(not scheme['columns'] for scheme in schemes.values()):
                raise ContractError('正式方案的冻结新增列不能为空')
            return data, folds, source, schemes, adv20
        r = next(x for x in baseline['provenance']['source_documents'] if x['path'].endswith('/members.json'))
        members = w5.v4.read_json(Path(r['path']), r['sha256'])
        if logical_hash(members) != baseline['identity']['members_logical_hash']:
            raise ContractError('试训成员清单不同')
        for scheme in sorted(schemes.values(), key=lambda s: len(s['columns'])):
            if not scheme['columns']:
                continue
            indices = [*range(344), *(positions[r['variant_id']] for r in scheme['columns'])]
            emit('trial', **fit_sample(contract, members, 'morning', folds[0], blocks, scheme, indices, hot, scope))
        emit('complete', mode='timing', seconds=perf_counter()-started, test_payloads_read=0,
             sql_queries=0, result_root_writes=0)
        return

    if len(blocks) != 425 or len(source['validation_dates']) != 308:
        raise ContractError('Development or OOF date coverage differs')
    observations = coverage(blocks, usable, folds)
    emit('coverage', observations=observations, prefix=prefix,
         stock_days=sum(b.size for b in blocks.values()), feature_bytes=source['feature_bytes'],
         seconds=perf_counter()-started)

    dedup = deduplicate(list(blocks.values()), original, usable, inventory['dedup_order'], inventory['preferred'])
    kept = set(dedup['retained'])
    schemes = {}
    for name in (*inventory['groups'], 'joint'):
        added = [r for r in usable if r['variant_id'] in kept and (name == 'joint' or r['group'] == name)]
        if not added:
            schemes[name] = dict(scheme=name, columns=[], status='empty_after_dedup')
            continue
        sources = {r['variant_id']: identities[r['variant_id']] for r in added}
        schemes[name] = scheme_identity(name, baseline['identity']['input_hash'], added, sources, logical_hash(dedup))
    emit('dedup', **dedup, base_columns=original, schemes=schemes, seconds=perf_counter()-started)

    emit('complete', mode='dedup', seconds=perf_counter()-started, test_payloads_read=0,
         sql_queries=0, result_root_writes=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--input-audits', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--timing-contract', type=Path)
    mode.add_argument('--preferred-audit', action='store_true')
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if (os.getuid() != 1007 or revision != args.revision
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all']).strip()):
        raise ContractError('P0 requires the published clean wangly revision')
    scope = w5.queue.scope_path()
    quota, period = map(int, (scope/'cpu.max').read_text().split())
    if quota > 4*period or int((scope/'memory.max').read_text()) > 16 << 30 or int((scope/'memory.swap.max').read_text()):
        raise ContractError('P0 requires the 4-core, 16-GiB, zero-swap envelope')
    if w5.v4.other_computations(task=TASK) or shutil.disk_usage('/tmp').free < 8 << 30:
        raise ContractError('wangly has active jobs or insufficient hot capacity')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    timing_contract = json.loads(args.timing_contract.read_text(encoding='utf-8')) if args.timing_contract else None
    with TemporaryDirectory(prefix='wangly-'+TASK+'-') as temp:
        if args.preferred_audit:
            emit('preferred_pairs', rows=preferred_evidence(args.input_audits, Path(temp)))
        else:
            prepare(args.input_audits, Path(temp), scope, timing_contract=timing_contract)


if __name__ == '__main__':
    main()
