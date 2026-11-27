"""Prepare the signed C3 inputs and freeze portfolio decisions from matured OOF days."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, timedelta
from hashlib import file_digest, sha256
import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys
import time

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE, ExitSlice, Position
from algobench.ml.szse344_comparison_metrics import holm, paired_hac, return_profile
from run_baseline_base_position import verified_payload
from run_sse_candidate_diagnostics import merged_returns


ROOT = Path(__file__).resolve().parents[1]
START, OOF_END, SEEN_END, END = 20240701, 20250930, 20260630, 20261030
C1 = '86fed5177'
C2 = 'b74a583c4'
C1_EVIDENCE = 'reports/2026-11/2026-11-27-sse-44fam-role-decoupling-evidence'
C2_EVIDENCE = 'reports/2026-11/2026-11-27-v2-stage1-eclock-prescreen.json'
WANG_PREP = 'wangly-csi2000-base-position-20261116-01a1e30d/prepare/manifest.json'
WANG_PREP_SHA = '382d21ee31e94cedc61b0f12be12733ce9f0150accff359d9c88c12bf17e21bc'
KEYS = ['date', 'horizon', 'code']
FILL_COLUMNS = [*KEYS, 'score', 'long_entry_fraction', 'long_entry_price',
                'long_exit_fraction', 'long_exit_price']
SEGMENTS = {'oof': (START, OOF_END), 'seen': (20251009, SEEN_END), 'late82': (20260701, END)}
STOCK_ROLES = {'main': 'A', 'cross': 'B', 'exit': 'C'}
C2_ROLES = {'price_prior_range': 'AB', 'price_prior_volume_surprise': 'AB', 'crowd_residual': 'AB',
            'crowd_market': 'G', 'crowd_industry': 'G'}
SZ_ROLES = {'load_cancel_order_slope': 'AB', 'load_cancel_submit_acceleration': 'AB'}


def git_file(rev, file):
    return subprocess.check_output(['git', 'show', f'{rev}:{file}'], cwd=ROOT)


def read_doc(path):
    return json.loads(path.read_bytes())


def file_sha(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def load_module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return module


def upstream(scratch):
    """Materialize the pinned dependencies outside the checkout."""
    scratch.mkdir(parents=True, exist_ok=True)
    entries = {
        'stage1_eclock_sources.py': (C2, 'scripts/stage1_eclock_sources.py'),
        'stage1_eclock_pack.py': (C2, 'scripts/stage1_eclock_pack.py'),
        'stage1_eclock.cpp': (C2, 'scripts/native/stage1_eclock.cpp'),
        'v2_stage1_factors.hpp': (C2, 'scripts/native/v2_stage1_factors.hpp'),
        'v2_stage1_metrics.hpp': (C2, 'scripts/native/v2_stage1_metrics.hpp'),
        'c1-role-screen.json': (C1, f'{C1_EVIDENCE}/role-screen.json'),
        'catalog.csv': (C1, 'configs/p3a_sse_candidate_roles_v1.csv'),
        'c2-evidence.json': (C2, C2_EVIDENCE),
    }
    for name, (rev, path) in entries.items():
        (scratch / name).write_bytes(git_file(rev, path))
    native = (scratch / 'stage1_eclock.cpp').read_bytes()
    boundary = b'\nstruct Outcomes {'
    if native.count(boundary) != 1:
        raise ValueError('Stage 1 native feature boundary changed')
    (scratch / 'stage1_eclock_features.inc').write_bytes(native.split(boundary)[0] + b'\n} // namespace\n')
    sources = load_module(scratch / 'stage1_eclock_sources.py')
    sources.ROOT = ROOT
    return sources, load_module(scratch / 'stage1_eclock_pack.py')


def day_number(value):
    if isinstance(value, (int, np.integer)):
        raw = str(value)
        value = f'{raw[:4]}-{raw[4:6]}-{raw[6:]}'
    else:
        value = str(value)
    iso = date.fromisoformat(value).isoformat()
    number = int(iso.replace('-', ''))
    if value != iso or not START <= number <= END:
        raise ValueError(f'date outside C3 scope: {value}')
    return number


def calendar(dates):
    values = [day_number(d) for d in dates]
    if (len(values) != 566 or sorted(set(values)) != values or values[0] != START
            or values[307] != OOF_END or values[483] != SEEN_END or values[-1] != END):
        raise ValueError('expected signed 308/176/82 calendar')
    return values


def date_values(frame):
    frame = frame.copy()
    frame['date'] = frame.date.astype(str)
    for d in frame.date.unique():
        day_number(d)
    if 'code' in frame:
        frame['code'] = frame.code.astype(str).str.split('.').str[0].str.zfill(6)
        if not frame.code.str.fullmatch('[0-9]{6}').all():
            raise ValueError('invalid security key')
    return frame


def read_frame(path, columns=None):
    return date_values(pq.ParquetFile(path).read(columns=columns, use_threads=False).to_pandas())


def stock_keys(c1):
    signed = read_frame(c1 / 'signals.parquet', ['date', 'code'])
    return {d: sorted(set(rows.code)) for d, rows in signed.groupby('date') if day_number(d) <= OOF_END}


def wangly_fills(sources, scratch, dates):
    command = 'nice -n 19 mc cat sirui-wangly/wangly/outputs/sirui/' + WANG_PREP
    raw = subprocess.check_output(sources.remote('wangly', command))
    receipt = verified_payload(sources.bound(raw, WANG_PREP_SHA))
    if receipt['identity']['dates'] != dates:
        raise ValueError('Wangly signed fill calendar differs')
    (scratch / 'sz-fills-manifest.json').write_bytes(raw)
    jobs = []
    expected_months = {d[:7] for d in dates}
    for record in receipt['artifacts']:
        stem = Path(record['path']).stem
        if stem == 'carry-wangly':
            jobs.append(dict(kind='fill', name=f'sz-{stem}', record=record, min_date='2024-07-01'))
        elif stem.startswith('signals-wangly-'):
            expected_months.remove(stem[-7:])
            jobs.append(dict(kind='fill', name=f'sz-{stem}', record=record,
                             min_date='2024-07-01', columns=FILL_COLUMNS))
    if expected_months or len(jobs) != len({d[:7] for d in dates}) + 1:
        raise ValueError('incomplete signed fill input')
    return jobs


def project(account, scratch, c1):
    sources, _ = upstream(scratch)
    target = scratch / 'projection'
    target.mkdir(exist_ok=True)
    docs = sources.metadata(account, target)
    dates = [d for d in docs['factors']['dates'] if sources.START <= d <= sources.END]
    calendar(dates)
    jobs = sources.jobs(account, docs)
    omitted = {'auction', 'morning', 'close', 'windows', 'predictions'}
    jobs = [job for job in jobs if job['kind'] not in omitted and
            (job.get('date') is None or job['date'] in dates)]
    for job in jobs:
        if 'min_date' in job:
            job['min_date'] = dates[0]
    if account == 'wangly':
        jobs = wangly_fills(sources, target, dates) + jobs
    else:
        limits = stock_keys(c1)
        if set(limits) != set(dates[:308]):
            raise ValueError('C1 OOF projection keys differ')
        for job in jobs:
            if job['kind'] == 'factors' and job['date'] in limits:
                job.update(core=job['columns'], columns=docs['factors']['columns'],
                           oof_keys=limits[job['date']], name='sh-full-' + job['date'])
        # Reuse the signed reader; only the workstation's requested stock projection changes.
        worker = Path(sources.__file__).read_text(encoding='utf-8')
        marker = "        if job.get('ordinal_only'):"
        projection = """        if 'oof_keys' in job:
            keep = pc.is_in(selected['code'], value_set=pa.array(job['oof_keys'], type=selected['code'].type))
            core = set(job['core']) | {'date', 'code'}
            selected = pa.table({k: selected[k] if k in core else
                                 pc.if_else(keep, selected[k], None) for k in selected.column_names})
"""
        if worker.count(marker) != 1:
            raise ValueError('Stage 1 reader changed')
        projection_worker = scratch / 'c3_projection_worker.py'
        projection_worker.write_text(worker.replace(marker, projection + marker).replace(
            "compression='zstd', compression_level=1", "compression='zstd', compression_level=3"), encoding='utf-8')
        sources.__file__ = str(projection_worker)
    job_identity = hashlib_jobs(jobs)
    (scratch / f'{account}-projection-jobs.sha256').write_text(job_identity + '\n', encoding='ascii')
    sources.run_jobs(account, target, jobs)


def hashlib_jobs(jobs):
    return sha256(json.dumps(jobs, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def signed_fills(raw, carries):
    """Reuse F1–F9 planned-return and notional contracts, with date maturity recorded."""
    raw, carries = date_values(raw), date_values(carries)
    raw = raw.loc[raw.horizon.isin(('morning', 'close')), FILL_COLUMNS]
    carries = carries.loc[carries.horizon.isin(('morning', 'close')) & carries.side.eq('long')]
    clip = pd.Timestamp('2026-10-31', tz='Asia/Shanghai').value
    stamps = np.maximum(carries.terminal_stamp, carries.exit_stamp.map(lambda x: max(x, default=0)))
    late = stamps >= clip
    censored = pd.MultiIndex.from_frame(carries.loc[late, KEYS])
    safe = carries.loc[~late]
    labelled = merged_returns(raw, safe).set_index(KEYS, verify_integrity=True)
    values = raw.set_index(KEYS, verify_integrity=True)
    entry = values.long_entry_fraction
    exit_fraction = values.long_exit_fraction
    executed = entry.gt(0) & exit_fraction.gt(0)
    sold = (entry * exit_fraction * values.long_exit_price / values.long_entry_price).where(executed, 0.)
    mature = values.index.get_level_values('date').str.replace('-', '').astype(int).to_series(index=values.index)
    for row in safe.itertuples(index=False):
        key = row.date, row.horizon, row.code
        if key not in values.index:
            continue
        sales = [ExitSlice(int(t), float(q), float(p))
                 for t, q, p in zip(row.exit_stamp, row.exit_fraction, row.exit_price, strict=True)]
        lot = Position('long', row.entry_fraction, row.entry_price, 1-row.realized_fraction,
                       sales, row.terminal, row.terminal_stamp, row.terminal_price)
        _, sold.loc[key] = lot.turnover()
        stamp = max(int(row.terminal_stamp), *(s.stamp for s in sales), 0)
        if stamp:
            session = pd.Timestamp(stamp, tz='UTC').tz_convert('Asia/Shanghai').date().isoformat()
            mature.loc[key] = max(mature.loc[key], day_number(session))
    if (entry.gt(0) & exit_fraction.lt(1) & ~values.index.isin(
            pd.MultiIndex.from_frame(carries[KEYS]))).any():
        raise ValueError('entered position requires signed carry')
    labelled['net'] = labelled.label - BUY_FEE*entry - SELL_FEE*sold
    labelled['turn'] = entry + sold
    labelled['fail'] = (entry.gt(0) & exit_fraction.lt(1)).astype(float)
    labelled['mature'] = mature
    mask = labelled.index.isin(censored)
    labelled.loc[mask, ['net', 'turn', 'fail']] = np.nan
    labelled = labelled.reset_index()
    return labelled, int(mask.sum())


def c1_columns(c1, scratch):
    signed = read_doc(scratch / 'c1-role-screen.json')
    grades = {r['variant_id']: r for r in signed['grades'] if
              r['scope'] == 'stock' and r['provisional_oof_roles']}
    if len(grades) != 58:
        raise ValueError('C1 58-column discovery set differs')
    frames = []
    columns = {}
    for filename in ('wangly-stock.parquet', 'wenjie-stock.parquet', 'categorical.parquet'):
        path = c1 / filename
        if file_sha(path) != signed['input_hashes'][filename]:
            raise ValueError(f'C1 projection checksum differs: {filename}')
        selected = [c for c in pq.ParquetFile(path).schema_arrow.names if c in grades]
        if not selected:
            continue
        data = read_frame(path, ['date', 'code', *selected]).set_index(['date', 'code'], verify_integrity=True)
        expanded = {}
        for variant in selected:
            values = data[variant]
            if grades[variant]['type'] == 'categorical':
                observed = values.loc[values.index.get_level_values(0) <= '2025-09-30']
                values = values.astype('string')
                for level in sorted(observed.dropna().astype(str).unique()):
                    column = f'{variant}={level}'
                    expanded[column] = values.eq(level).to_numpy(dtype=float, na_value=np.nan)
                    columns[column] = variant
            else:
                expanded[variant] = values
                columns[variant] = variant
        frames.append(pd.DataFrame(expanded, index=data.index))
    if set(columns.values()) != grades.keys():
        raise ValueError('C1 shortlisted columns missing')
    return pd.concat(frames, axis=1, verify_integrity=True), columns, grades


def groups(frame, *, horizon=False):
    by = ['date', 'horizon'] if horizon else 'date'
    return {d: rows.drop(columns=['date', 'horizon'], errors='ignore').set_index('code', verify_integrity=True)
            for d, rows in frame.groupby(by, sort=False, observed=True)}


def panel_header(stream, days, fields, legacy):
    if len(fields) != len(set(fields)):
        raise ValueError('duplicate panel column')
    stream.write(b'S1EC0001')
    stream.write(struct.pack('<III', days, len(fields), legacy))
    for field in fields:
        encoded = field.encode('ascii')
        stream.write(struct.pack('<I', len(encoded)))
        stream.write(encoded)


def panel_day(stream, day, frame, fields):
    values = frame.reindex(columns=fields).to_numpy(dtype='<f8')
    if not 0 < len(values) <= 4500:
        raise ValueError('invalid number of panel stock keys')
    stream.write(struct.pack('<II', day_number(day), len(values)))
    stream.write(np.ascontiguousarray(values).tobytes())


def pack_dedup(scratch, c1, pack, dates, discovery):
    candidates, column_map, _ = discovery
    projected = scratch / 'projection'
    inputs = read_doc(c1 / 'inputs.json')
    legacy = inputs['source']['columns'][:340]
    bank = read_doc(projected / 'wenjie-factors.json')
    if len(legacy) != 340 or list(bank['columns']) != legacy or inputs['source']['validation_dates'] != dates[:308]:
        raise ValueError('C1 and Stage 1 frozen old axis or date identity differs')
    banks = Counter(Path(record['root']).parent.name for record in bank['banks']
                    for d in record['dates'] if d in set(dates[:308]))
    if banks != {'A': 293, 'B': 15}:
        raise ValueError(f'expected signed A/B OOF identities, got {banks}')
    fields = [*pack.BASE_FIELDS, *('cand:' + k for k in column_map), *('old:' + k for k in legacy)]
    keys = stock_keys(c1)
    with (scratch / 'sh-dedup.bin').open('wb') as stream:
        panel_header(stream, 308, fields, len(pack.BASE_FIELDS))
        for d in dates[:308]:
            old = read_frame(projected / f'sh-full-{d}.parquet')
            if not old.date.eq(d).all() or old.drop(columns=['date', 'code']).columns.tolist() != legacy:
                raise ValueError(f'old daily partition differs: {d}')
            old = old.drop(columns='date').set_index('code', verify_integrity=True).reindex(keys[d])
            current = candidates.loc[d].reindex(keys[d]).add_prefix('cand:')
            frame = current.join(old.add_prefix('old:')).assign(code=np.asarray(keys[d], dtype=int))
            panel_day(stream, d, frame, fields)
    return dict(banks=dict(banks), variants=len(set(column_map.values())), expanded=len(column_map),
                columns=len(legacy), checked_dates=len(dates[:308]))


def write_spec(scratch, market, discovery):
    _, names, grades = discovery
    spec = []
    if market == 'sh':
        catalog = pd.read_csv(scratch / 'catalog.csv').set_index('variant_id', verify_integrity=True)
        for column, variant in names.items():
            if catalog.loc[variant, 'sse_ext_status'] == 'retained':
                roles = ''.join(STOCK_ROLES[r] for r in grades[variant]['provisional_oof_roles'] if r in STOCK_ROLES)
                spec.append((column, roles, f'cand:{column}'))
        spec.append(('basket_attention_gainmass_range', 'B',
                     'cand:VAR-ACTIVITY-ATTENTION-001-02 cand:VAR-TPLUSONE-GAINMASS-001-05 price_prior_range'))
    else:
        spec.extend((name, roles, name) for name, roles in SZ_ROLES.items())
        spec.append(('basket_acceleration_range', 'B', 'load_cancel_submit_acceleration -price_prior_range'))
    spec.extend((name, roles, name) for name, roles in C2_ROLES.items())
    path = scratch / f'{market}-spec.txt'
    path.write_text(''.join(f'{name} {roles} {formula}\n' for name, roles, formula in spec), encoding='ascii')


def pack_market(scratch, c1, market, pack, dates, discovery):
    projection = scratch / 'projection'
    if market == 'sh':
        hashes = read_doc(scratch / 'c1-role-screen.json')['input_hashes']
        for name in ('signals.parquet', 'carry.parquet'):
            if file_sha(c1 / name) != hashes[name]:
                raise ValueError(f'C1 original checksum differs: {name}')
        signals, carry = (read_frame(c1 / f'{name}.parquet') for name in ('signals', 'carry'))
        c1_frame = discovery[0]
    else:
        targets = [projection / f'sz-signals-wangly-{month}.parquet' for month in sorted({d[:7] for d in dates})]
        signals = pd.concat(map(read_frame, targets), ignore_index=True)
        carry = read_frame(projection / 'sz-carry-wangly.parquet')
        c1_frame = None
    fills, censored = signed_fills(signals, carry)
    if sorted(fills.date.unique()) != dates:
        raise ValueError(f'F1–F9 eligible sessions differ: {market}')
    fills = groups(fills, horizon=True)
    side = 'sse' if market == 'sh' else 'szse'
    prices = {}
    for month in sorted({d[:7] for d in dates}):
        quotes = read_frame(projection / f'sz-l1-{month}.parquet')
        prices.update(groups(quotes.loc[quotes.market.eq(side), :].drop(columns='market')))
    industries = {p.stem.rsplit('industry-', 1)[-1]: pack.stock_industry(p)
                  for p in projection.glob(f'{market}-industry-*.parquet')}
    matched = Counter()
    extras = [f'{f}_{h}' for h in ('morning', 'close') for f in ('net', 'turn', 'fail', 'mature')]
    history_fields = list(pack.LOAD_FIELDS) if market == 'sz' else []
    fields = [*pack.BASE_FIELDS, *history_fields, *extras]
    if c1_frame is not None:
        fields += c1_frame.add_prefix('cand:').columns.tolist()
    written = time.monotonic()
    with (scratch / f'{market}-grid.bin').open('wb') as stream:
        panel_header(stream, len(dates), fields, len(pack.BASE_FIELDS) + len(history_fields))
        for n, d in enumerate(dates):
            tag = 'sh-full' if market == 'sh' and n < 308 else f'{market}-factors'
            factor = read_frame(projection / f'{tag}-{d}.parquet')
            if not factor.date.eq(d).all():
                raise ValueError(f'wrong partition date {d}')
            factor = factor.set_index('code', verify_integrity=True)
            index = factor.index.union(prices[d].index).sort_values()
            # Common components are defined on the exact formal Stage 1 factor pool.
            frame = pd.DataFrame(index=index).assign(code=index.astype(int))
            stamp = max(s for s in industries if s < (date.fromisoformat(d)-timedelta(days=1)).isoformat())
            frame['industry'] = industries[stamp].reindex(index)
            for family in ('f54',):
                buy, = [k for k in factor if k.removeprefix('old__').startswith(family + '_')
                        and '_eventmatch_' not in k and '__side_buy__' in k]
                frame[family] = factor[buy] - factor[buy.replace('__side_buy__', '__side_sell__')]
            frame = frame.join(prices[d][['open', 'high', 'low', 'close', 'prev_close', 'volume']])
            if market == 'sz':
                load = read_frame(projection / f'sz-load-{d}.parquet')
                if not load.date.eq(d).all():
                    raise ValueError(f'load date differs: {d}')
                frame = frame.join(load.set_index('code', verify_integrity=True)[history_fields])
            for h in ('morning', 'close'):
                current = fills[d, h]
                if not current.index.isin(frame.index).all() or not np.isfinite(current.score).all():
                    raise ValueError(f'B0 stock or score identity differs: {market}/{d}/{h}')
                frame = frame.join(current[['net', 'turn', 'fail', 'mature']].add_suffix('_' + h))
                frame[f'b0_{h}'] = current.score
                matched[h] += len(current)
            if c1_frame is not None and d in c1_frame.index.get_level_values(0):
                frame = frame.join(c1_frame.loc[d].add_prefix('cand:'))
            panel_day(stream, d, frame, fields)
    write_spec(scratch, market, discovery)
    return dict(fill_rows=dict(matched), cutoff_censored_long_labels=censored,
                pack_seconds=time.monotonic()-written)


def pack_all(scratch, c1, stage):
    _, pack = upstream(scratch)
    scratch_info = scratch / 'projection'
    calendars = {market: [d for d in read_doc(scratch_info / f'{account}-factors.json')['dates']
                          if '2024-07-01' <= d <= '2026-10-30'] for market, account in
                 [('sh', 'wenjie'), ('sz', 'wangly')] if (scratch_info / f'{account}-factors.json').exists()}
    for days in calendars.values():
        calendar(days)
    if 'sh' in calendars and 'sz' in calendars and calendars['sh'] != calendars['sz']:
        raise ValueError('market calendar differs')
    discovery = c1_columns(c1, scratch)
    if stage == 'dedup':
        receipt = pack_dedup(scratch, c1, pack, calendars['sh'], discovery)
    else:
        receipt = pack_market(scratch, c1, stage, pack, calendars[stage], discovery)
    (scratch / f'{stage}-pack.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')


def calibration_wire(path, dates, trials, minimum=30):
    """The native calibration input contains only the development calendar."""
    oof = pd.Index([d for d in dates if d <= OOF_END])
    with path.open('wb') as stream:
        stream.write(b'C3WF0001')
        stream.write(struct.pack('<III', len(oof), len(trials), minimum))
        stream.write(oof.to_numpy(dtype='<i4').tobytes())
        for part in trials:
            net = aligned(part, oof, 'net')
            base = aligned(part, oof, 'base')
            if 0 not in net:
                net[0] = 0.
                base[0] = 0.
            settings = sorted(net.columns)
            ready = part.groupby('date').mature.max().reindex(oof).fillna(0).to_numpy(dtype='<i4')
            delta = (net[settings] - base[settings]).to_numpy(dtype='<f8')
            stream.write(struct.pack('<I', len(settings)))
            stream.write(np.asarray(settings, dtype='<i4').tobytes())
            for d, values in zip(ready, delta, strict=True):
                stream.write(struct.pack('<i', d))
                stream.write(values.tobytes())


def apply_calibration(plan, dates):
    frozen, = plan.loc[plan.month.eq(0)].itertuples(index=False)
    month_rows = plan.loc[plan.month.ne(0)].set_index('month', verify_integrity=True)
    if set(month_rows.index) != {d//100 for d in dates if d <= OOF_END}:
        raise ValueError('incomplete native fold plan')
    setting_by_day = pd.Series(int(frozen.setting), index=dates)
    choices = {}
    for row in month_rows.reset_index().itertuples(index=False):
        mask = dates//100 == row.month
        if min(dates[mask]) != row.cutoff or row.cutoff > OOF_END:
            raise ValueError('native calibration start differs')
        choices[str(row.month)] = dict(evaluation_starts=int(row.cutoff),
                                      matured_training_days=int(row.samples), setting=int(row.setting))
        setting_by_day.loc[mask] = int(row.setting)
    return setting_by_day, dict(folds=choices, frozen_setting=int(frozen.setting),
                                frozen_training_days=int(frozen.samples))


def profile(values):
    full = return_profile(values)
    return {k: full.get(k) for k in ('days', 'expected_days', 'sharpe', 'max_drawdown',
                                     'winning_days', 'worst_5pct_mean')}


def comparison(left, right):
    common = np.isfinite(left) & np.isfinite(right)
    left = np.where(common, left, np.nan)
    right = np.where(common, right, np.nan)
    hac = paired_hac(left, right, lags=(5,))
    stats = hac['lags'].get('5', {})
    active = common.any()
    return dict(days=hac['n'], delta_bp=hac['mean']*10000 if hac['mean'] is not None else None,
                base_bp=float(np.nanmean(left))*10000 if active else None,
                net_bp=float(np.nanmean(right))*10000 if active else None,
                paired_win=float((right[common] > left[common]).mean()) if active else None,
                hac5_t=stats.get('t'), p=stats.get('p_normal'), base_risk=profile(left), risk=profile(right))


def aligned(part, dates, field):
    return part.pivot(index='date', columns='setting', values=field).reindex(dates)


def chosen_rows(part, settings):
    daily = part.set_index(['date', 'setting'], verify_integrity=True)
    keys = pd.MultiIndex.from_arrays([settings.index, settings], names=['date', 'setting'])
    return daily.reindex(keys).reset_index('setting')


def stagger(cohorts, span, duration):
    """Allocate 1/k each entry day and record marks on the days they accrue."""
    horizon = len(cohorts)
    pnl = np.zeros(horizon)
    opened = cohorts.setting.ne(0).to_numpy() & cohorts.mature.notna().to_numpy()
    for offset in range(duration + 1):
        if offset >= horizon:
            break
        values = cohorts[f'leg{offset}'].to_numpy()
        legs = np.where(opened, values, 0.) / duration
        if offset:
            same_segment = span[offset:] == span[:-offset]
            pnl[offset:] += np.where(same_segment, legs[:-offset], 0.)
        else:
            pnl += legs
    return pnl


def summarize_grid(file, market, dates, native):
    table = pd.read_csv(file)
    for column in ('date', 'mature'):
        for value in table[column].unique():
            day_number(value)
    if sorted(table.date.unique()) != list(dates) or (table.mature < table.date).any():
        raise ValueError('grid day or maturity identity differs')
    trial_keys = ['candidate', 'role', 'horizon', 'budget_bps']
    trials = list(table.groupby(trial_keys, sort=True))
    wire = file.with_name(f'{market}-calibration.bin')
    calibration = file.with_name(f'{market}-calibration.csv')
    calibration_wire(wire, dates, [p.loc[p.date.le(OOF_END)] for _, p in trials])
    native(wire, calibration)
    selected = pd.read_csv(calibration)
    if selected.trial.nunique() != len(trials):
        raise ValueError('native calibration trial count differs')
    close = table.loc[(table.role.eq('A') & table.horizon.eq('close')
                       & table.budget_bps.eq(500) & table.setting.eq(0)), ['date', 'base', 'mature']]
    reference = close.drop_duplicates().set_index('date', verify_integrity=True).reindex(dates)
    spans = np.select([dates <= OOF_END, dates <= SEEN_END], [0, 1], default=2)
    # A comparison enters OOF selection only when its realized/marked position is valued in OOF.
    ref = reference.base.where((dates > OOF_END) | (reference.mature <= OOF_END)).to_numpy()
    for order, ((name, role, horizon, budget), part) in enumerate(trials):
        setting, audit = apply_calibration(selected.loc[selected.trial.eq(order)], dates)
        daily = chosen_rows(part, setting)
        oof_valid = (dates > OOF_END) | daily.mature.le(OOF_END).to_numpy()
        if role == 'B':
            duration = int(horizon[1:])
            sleeve = stagger(daily, spans, duration)
            old = ref.copy()
            new = .8*old + .2*sleeve
            new[setting.eq(0).to_numpy()] = np.nan
        else:
            old = daily.base.where(oof_valid).to_numpy()
            new = daily.net.where(oof_valid).to_numpy()
        record = dict(market=market, candidate=name, role=role, horizon=horizon,
                      budget_bps=int(budget), calibration=audit, segments={})
        baseline = part.loc[part.setting.eq(0)].set_index('date').reindex(dates)
        trained = (setting.ne(0) & daily.observed.gt(0)).to_numpy()
        for segment, (start, stop) in SEGMENTS.items():
            mask = (dates >= start) & (dates <= stop)
            summary = comparison(old[mask], new[mask])
            comparable = mask & np.isfinite(old) & np.isfinite(new)
            summary['decision_days'] = int(trained[comparable].sum())
            if role == 'B':
                live = comparable & np.isfinite(sleeve)
                a, b = ref[live], sleeve[live]
                corr = pd.Series(a).corr(pd.Series(b), method='spearman') if len(a) >= 3 else np.nan
                summary.update(sleeve_bp=float(b.mean())*10000 if len(b) else None,
                               sleeve_risk=profile(sleeve[comparable]),
                               cohort_bp=optional_mean(daily.net.where(mask & oof_valid), scale=10000),
                               mean_max_constituent_spearman=optional_mean(
                                   daily.constituent_rank_corr.where(mask & oof_valid)),
                               rho_b0=float(corr) if np.isfinite(corr) else None,
                               joint_loss=float(((a < 0) & (b < 0)).mean()) if len(a) else None)
            else:
                summary.update(turn_change=optional_mean((daily.turn-daily.base_turn)[comparable]),
                               head_change=optional_mean(daily.changed[comparable]),
                               exit_failure_change=optional_mean((daily.fail-daily.base_fail)[comparable]),
                               versus_full_b0_bp=optional_mean((daily.net-baseline.base)[comparable], scale=10000))
                if role == 'C':
                    summary['random_draw_risk'] = profile(daily.random_net.where(comparable).loc[mask].to_numpy())
            record['segments'][segment] = summary
        yield record


def optional_mean(values, *, scale=1.):
    result = values.mean()
    return float(result) * scale if np.isfinite(result) else None


def dedup_summary(file):
    data = pd.read_csv(file)
    if data.old.nunique() != 340 or not data.groupby('candidate').old.nunique().eq(340).all():
        raise ValueError('dedup is missing one or more old columns')
    if data.duplicated(['candidate', 'old']).any() or (data.pairs < 0).any():
        raise ValueError('bad dedup pair identities')
    out = {}
    for variant, raw in data.groupby(data.candidate.str.split('=').str[0]):
        maxima = {}
        for method in ('pearson', 'spearman'):
            valid = raw[method].notna() & raw.pairs.ge(30)
            if not valid.any():
                maxima[method] = None
                continue
            peer = raw.loc[raw.loc[valid, method].abs().idxmax()]
            maxima[method] = dict(value=float(peer[method]), peer=peer.old, pairs=int(peer.pairs),
                                  expanded_column=peer.candidate, finite_comparisons=int(valid.sum()))
        values = [abs(x['value']) for x in maxima.values() if x is not None]
        maximum = max(values, default=None)
        out[variant] = dict(maxima=maxima, max_abs=maximum,
                            state='unknown' if len(values) != 2 else
                            'duplicate' if maximum >= .95 else 'independent' if maximum < .70 else 'review')
    return out


def prior_stage1_correlations(evidence):
    results = {}
    for market, tag in [('sh', 'sse'), ('sz', 'szse')]:
        legacy = set(evidence['legacy_names'][tag])
        if len(legacy) != (340 if market == 'sh' else 344):
            raise ValueError('Stage 1 legacy axis differs')
        for candidate in (C2_ROLES | SZ_ROLES):
            row = evidence['groups'][tag]['oof']['candidates'].get(candidate)
            if not row:
                continue
            pairs = [(abs(value), name, int(n), value) for name, (n, value) in row['overlap'].items()
                     if name in legacy and value is not None]
            if pairs:
                maximum, peer, days, signed = max(pairs)
                results[market, candidate] = dict(day_mean_spearman=signed, max_abs=maximum,
                    signed_peer=peer, matched_days=days, finite_comparisons=len(pairs), legacy_axis=len(legacy))
    return results


def portfolio_decisions(universe, correlation):
    by_candidate = {}
    for row in universe:
        key = (row['market'], row['candidate'])
        by_candidate.setdefault(key, []).append(row)
    decisions = []
    for key, rows in sorted(by_candidate.items()):
        def effect(row):
            value = row['segments']['oof']['delta_bp']
            return value if value is not None else -np.inf

        eligible = [r for r in rows if r['advances_to_ledger']]
        primary = max(eligible or rows, key=effect)
        legacy = primary['old340'] or primary['stage1_overlap']
        corr = legacy['max_abs'] if legacy is not None else None
        if eligible:
            reason = 'passes_oof_and_legacy_gates'
        elif corr is None:
            reason = 'missing_legacy_identity_for_combination'
        elif corr >= .95:
            reason = 'duplicate_legacy'
        elif corr >= .70:
            reason = 'independence_not_established'
        elif any(r['passes_oof_and_legacy_dedup'] for r in rows):
            reason = 'gate_risk_or_full_b0_net_not_improved'
        else:
            reason = 'no_confirmed_oof_net_increment'
        decisions.append(dict(market=key[0], candidate=key[1], advances=bool(eligible), reason=reason,
                              max_legacy_corr=corr, best_oof_delta_bp=primary['segments']['oof']['delta_bp'],
                              role=primary['role'], horizon=primary['horizon'], budget_bps=primary['budget_bps'],
                              holm_p=primary['oof_holm_p'], settled_setting=primary['calibration']['frozen_setting'],
                              r_clock_audit=True))
    evaluated = {r['candidate'].split('=')[0] for r in decisions if r['market'] == 'sh'}
    for variant in sorted(correlation.keys() - evaluated):
        decisions.append(dict(market='sh', candidate=variant, advances=False, reason='prior_extension_duplicate',
                              max_legacy_corr=correlation[variant]['max_abs'], r_clock_audit=True))
    return decisions


def native_calibrator(engine, distro):
    def run(source, target):
        if distro:
            prefix = ['wsl', '-d', distro, '--']

            def convert(path):
                return subprocess.check_output([*prefix, 'wslpath', '-a', Path(path).resolve().as_posix()],
                                               text=True).strip()

            subprocess.run([*prefix, '/usr/bin/env', '-i', 'PATH=/nonexistent',
                            convert(engine), 'calibrate', convert(source), convert(target), '1'], check=True)
        else:
            subprocess.run([str(engine), 'calibrate', str(source), str(target), '1'], check=True)
    return run


def summarize(scratch, output, native):
    projected = scratch / 'projection'
    all_days = read_doc(projected / 'wenjie-factors.json')['dates']
    dates = np.asarray(calendar([d for d in all_days if '2024-07-01' <= d <= '2026-10-30']))
    correlation = dedup_summary(scratch / 'sh-correlations.csv')
    previous = prior_stage1_correlations(read_doc(scratch / 'c2-evidence.json'))
    universe = []
    for market in ('sh', 'sz'):
        universe.extend(summarize_grid(scratch / f'{market}-trials.csv', market, dates, native))
    keys = [(r['market'], r['role'], r['candidate'], r['horizon'], r['budget_bps']) for r in universe]
    if len(keys) != len(set(keys)):
        raise ValueError('duplicate hypotheses')
    correction = holm({key: row['segments']['oof']['p'] for key, row in zip(keys, universe, strict=True)})
    for key, result in zip(keys, universe, strict=True):
        metric = result['segments']['oof']
        result['oof_holm_p'] = correction[key]
        candidate = result['candidate'].split('=')[0]
        maximum = correlation.get(candidate)
        result['old340'] = maximum
        result['stage1_overlap'] = previous.get((result['market'], candidate))
        stage1 = result['stage1_overlap']
        eligible = (maximum is not None and maximum['state'] == 'independent'
                    or stage1 is not None and stage1['max_abs'] < .70)
        significant = (correction[key] is not None and correction[key] < .05
                       and metric['delta_bp'] > 0 and metric['decision_days'] >= 100
                       and result['calibration']['frozen_setting'] != 0)
        result['passes_oof_statistics'] = bool(significant)
        result['passes_oof_and_legacy_dedup'] = bool(eligible and significant)
        risk, base_risk = metric['risk'], metric['base_risk']
        gate = (result['role'] != 'C' or
                (significant and metric['versus_full_b0_bp'] > 0
                 and risk['worst_5pct_mean'] > base_risk['worst_5pct_mean']))
        result['advances_to_ledger'] = bool(eligible and significant and gate)
    decisions = portfolio_decisions(universe, correlation)
    freeze = [dict(key=key, calibration=row['calibration'], oof=row['segments']['oof'],
                   holm_p=row['oof_holm_p'], advances=row['advances_to_ledger'])
              for key, row in zip(keys, universe, strict=True)]
    output.mkdir(parents=True, exist_ok=True)
    evidence = dict(schema='oof308-portfolio-increment-v1', source_refs={'C1': C1, 'C2': C2},
                    segment_bounds=SEGMENTS, date_counts=[308, 176, 82],
                    fee_rates={'buy': BUY_FEE, 'sell': SELL_FEE}, hypotheses=len(keys),
                    oof_freeze_sha256=hashlib_jobs(freeze),
                    pack={k: read_doc(scratch / f'{k}-pack.json') for k in ('dedup', 'sh', 'sz')},
                    dedup=correlation, decisions=decisions, results=universe)
    (output / 'results.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False) + '\n',
                                         encoding='utf-8')
    common = ('market', 'candidate', 'role', 'horizon', 'budget_bps', 'oof_holm_p',
              'passes_oof_statistics', 'passes_oof_and_legacy_dedup', 'advances_to_ledger')
    pd.DataFrame([dict(**{k: row[k] for k in common}, segment=segment,
                       frozen_setting=row['calibration']['frozen_setting'],
                       **{k: v for k, v in summary.items() if not isinstance(v, dict)})
                  for row in universe for segment, summary in row['segments'].items()]).to_csv(
                      output / 'portfolio-metrics.csv', index=False, lineterminator='\n')
    # Retain every pair and its denominator for independent inspection.
    (output / 'old340-pairs.csv').write_bytes((scratch / 'sh-correlations.csv').read_bytes())
    pd.DataFrame(decisions).to_csv(output / 'candidate-decisions.csv', index=False, lineterminator='\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('upstream', 'wenjie', 'wangly', 'dedup', 'sh', 'sz', 'summarize'))
    parser.add_argument('scratch', type=Path)
    parser.add_argument('--c1', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--engine', type=Path)
    parser.add_argument('--wsl')
    args = parser.parse_args()
    if args.command == 'upstream':
        upstream(args.scratch)
    elif args.command in ('wenjie', 'wangly'):
        project(args.command, args.scratch, args.c1)
    elif args.command == 'summarize':
        summarize(args.scratch, args.output, native_calibrator(args.engine, args.wsl))
    else:
        pack_all(args.scratch, args.c1, args.command)


if __name__ == '__main__':
    main()
