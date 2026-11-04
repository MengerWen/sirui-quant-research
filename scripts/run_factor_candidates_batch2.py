"""Compute preregistered batch 2 columns using existing signed wangly inputs."""
from __future__ import annotations

import argparse
from functools import partial
import hashlib
import inspect
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import patch

import run_factor_candidates_batch1a as base
import factor_candidates_round10_support as guard
from check_factor_candidates_round12 import SignedMinutes
from check_factor_candidates_round11 import batch2_metadata
from run_factor_candidates_round8 import source_manifest, native_readback
from run_factor_candidates_round8_reopen import load_states
import prepare_szse344_model_inputs as signed_sources
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.durable_control import durable_json
from algobench.formal.preregister import load_preregister_document
from sirui_trading_window import BEIJING
import factor_candidates_batch2 as math2
import numpy as np
import pandas as pd
import pyarrow as pa

PRE = base.REPO / 'PLAN/factor_preregister_candidates_batch2_v1.yaml'
RAW = guard.RAW
REFERENCE = Path('/home/wangly/hdd-store/outputs/sirui/imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01')
SUSPENSIONS = Path('/home/wangly/hdd-store/outputs/sirui/imported/wenjie/factor-candidates-reference/fc-round8-suspensions-20261102-r01')
_SOURCES = None
_COVERAGE = None
_DOMINANT = None
_GROUPS = None
_DAYS = None
_SELECTED = None
_RAW_GROUPS = None
_ALL_DAYS = None
_CROSS_STOCK = None
_CROSS_MARKET = None


def preregister():
    pre = load_preregister_document(PRE)
    for r in pre['records']:
        family = base.REPO / r['source_family']['path']
        if _sha256_file(family) != r['source_family']['sha256']:
            raise ValueError('frozen family identity differs: ' + r['family_id'])
    return pre


def reuse_complete(root, preregister_sha256):
    path = root/'COMPLETE.json'
    if not path.exists():
        return False
    proof = json.loads(path.read_text())
    if proof['preregister_sha256'] != preregister_sha256 or proof['status'] != 'verified':
        raise ValueError('completed batch identity differs')
    native_readback(root,proof['files']+[dict(path=str(path),sha256=_sha256_file(path))])
    return True


def source_admission(hot):
    evidence = []
    for name, relative in (('full', 'stocks/XSHE/000/2024-03-15.parquet'),
                           ('full', 'stocks/XSHG/001/2024-03-15.parquet'),
                           ('prior', 'stocks/2026-06-29.parquet')):
        source = SignedMinutes(name, hot)
        frame = source.frame(relative, columns=[])
        evidence.append(dict(source.record(relative), columns=frame.attrs['source_columns']))
    return dict(accepted_columns=25, blocked_columns=5, schema_evidence=evidence,
        blocked_family='FAM-TPLUSONE-GAINMASS-001',
        reason='signed minute timestamp is the end label; original last-trade event time is not signed; the 60-second freshness condition cannot be verified')


def capacity_admission(hot, *, listing_page_size=16):
    if isinstance(listing_page_size, bool) or not isinstance(listing_page_size, int) or listing_page_size < 1:
        raise ValueError('listing_page_size must be a positive integer')
    from measure_szse344_search_design import CAPACITY_SNAPSHOT, CAPACITY_SHA
    previous_control = signed_sources.CONTROL
    origin = previous_control/CAPACITY_SNAPSHOT
    payload = origin.read_bytes()
    if len(payload) > 1 << 20 or hashlib.sha256(payload).hexdigest() != CAPACITY_SHA:
        raise ValueError('signed capacity snapshot differs')
    try:
        # The original capacity snapshot is a local control file, not an S3 object.
        signed_sources.CONTROL = hot/'capacity'
        signed_sources.CONTROL.mkdir(parents=True, exist_ok=True)
        snapshot = signed_sources.CONTROL/CAPACITY_SNAPSHOT
        if snapshot.exists() and snapshot.read_bytes() != payload:
            raise ValueError('task capacity snapshot differs')
        if not snapshot.exists():
            snapshot.write_bytes(payload)
        original_listing = signed_sources.listing
        with patch.object(signed_sources, 'listing', partial(original_listing, page_size=listing_page_size)):
            storage = signed_sources.capacity(own_snapshot=(snapshot, CAPACITY_SHA))
        storage['source_snapshot'] = dict(path=str(origin), sha256=CAPACITY_SHA,
            basis='published model capacity inventory; original 10 GiB model envelope retained in full')
        return storage
    finally:
        signed_sources.CONTROL = previous_control


def preflight(args):
    guard.identity(args.revision)
    peers = guard.scopes()
    if any('szse344' in r['unit'] for r in peers) or sum(r['cpu'] for r in peers)+16 > 16:
        raise ValueError('exclusive measurement or account CPU budget unavailable')
    completed = (args.root/'COMPLETE.json').exists()
    pre = load_preregister_document(PRE) if completed else preregister()
    metadata = batch2_metadata()
    if any(r['status'] != 'signed_metadata_verified' for r in metadata):
        raise ValueError('signed input roots did not pass identity checks')
    storage = capacity_admission(args.hot)
    extra_peak = (64 << 20) if completed else (2 << 30)+(64 << 20)
    if storage['projected_bytes']+extra_peak > int(storage['account']['details']['quota']['quota']):
        raise ValueError('batch 2 S3 peak exceeds account quota')
    output = subprocess.check_output(['quota', '-w'], text=True, stderr=subprocess.DEVNULL)
    row = next(line.split() for line in output.splitlines() if '/dev/' in line)
    from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
    if (int(row[3])-int(row[1]))*1024 < SYSTEM_FREE_RESERVE_BYTES+(64 << 20):
        raise ValueError('batch 2 system disk headroom insufficient')
    environment_path = Path(os.sys.prefix).parent / 'COMPLETE.json'
    environment = json.loads(environment_path.read_text())
    if not environment['complete'] or environment['lock_sha256'] != _sha256_file(base.REPO/'requirements/server-py314.lock'):
        raise ValueError('server environment identity differs')
    counts = json.loads((base.REPO/'research/factor-candidates/reviews/2026-11-02-batch1c-acceptance.json').read_text())['counts']
    if pre['research_scope']['expected_rows'] != counts['formal_rows'] or pre['research_scope']['expected_days'] != counts['formal_days']:
        raise ValueError('formal pool/date contract differs from signed 1c acceptance')
    columns = source_admission(args.hot/'source-admission') if not completed else dict(reuse_complete=True)
    proof = dict(status='passed', at=datetime.now(BEIJING).isoformat(), revision=args.revision, cpu=16,
        peers=peers, preregister_sha256=_sha256_file(PRE), metadata=metadata, capacity=storage,
        task_extra_peak_bytes=extra_peak, projected_peak_bytes=storage['projected_bytes']+extra_peak,
        environment_receipt=str(environment_path), environment_lock_sha256=environment['lock_sha256'],
        python=os.sys.executable, scale=dict(days=counts['formal_days'], rows=counts['formal_rows']),
        scientific='frozen definitions; focused numerical tests; source-dependent columns gated separately',
        column_admission=columns,
        stability='existing signed bounded IO; first month precedes full history; unexecuted stages unverified',
        recovery='monthly primitives and immutable SHA; accepted corruption refused; no accepted overwrite',
        duration='remaining formal computation expected within 30 minutes; measured pilot checks this bound',
        memory=dict(account_bytes=128 << 30, guard_bytes=100 << 30, workers=15,
                    native_threads=1, live_compressed_bytes_per_worker=64 << 20, expected_scope_bytes=16 << 30))
    args.root.mkdir(parents=True, exist_ok=True)
    admission_path = args.root/'runs'/args.attempt/'preflight.json'
    if admission_path.exists():
        raise ValueError('preflight already exists for this attempt')
    durable_json(admission_path, proof)


def worker_init(hot):
    global _SOURCES, _COVERAGE, _DOMINANT
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    _SOURCES = {name:SignedMinutes(name, Path(hot)/str(os.getpid())) for name in ('full', 'prior')}
    full = _SOURCES['full']
    index = full.json('coverage_index.json')
    _COVERAGE = {Path(r['path']).stem:r for r in index['files']}
    _DOMINANT = full.json('dominant_contracts.json')


def minute_day(day):
    cpu, wall = time.process_time(), time.perf_counter()
    full, prior = _SOURCES['full'], _SOURCES['prior']
    meta = _COVERAGE[day]
    if meta['sha256'] != full.record(meta['path'])['sha256']:
        raise ValueError('coverage index and transfer record disagree')
    coverage = full.frame(meta['path'])
    pieces, identities = [], [full.record(meta['path'])]
    eligible = coverage.loc[coverage.status.isin(['prior', 'returned'])]
    if eligible.rq_code.duplicated().any():
        raise ValueError('overlapping signed stock-day coverage')
    columns = ['rq_code', 'timestamp', 'open', 'close', 'volume', 'total_turnover']
    for (run_id, relative), group in eligible.groupby(['run_id', 'path'], sort=True):
        source = prior if run_id == prior.root.name else full
        if run_id != source.root.name:
            raise ValueError('unrecognized prior minute run')
        bars = source.frame(relative, columns=columns, codes=group.rq_code)
        pieces.append(math2.minute_summary(bars, day))
        identities.append(dict(source.record(relative),columns=bars.attrs['source_columns']))
    summary = pd.concat(pieces, ignore_index=True)
    if summary.code.duplicated().any():
        raise ValueError('duplicate stock-day primitives')
    futures = full.frame('futures/'+day+'.parquet', columns=['rq_code', 'timestamp', 'close'])
    indices = full.frame('indices/'+day+'.parquet', columns=['rq_code', 'timestamp', 'close'])
    pairs = {}
    for symbol, index in (('IC', '000905.XSHG'), ('IM', '000852.XSHG')):
        pairs[symbol] = math2.paired_returns(futures.loc[futures.rq_code.eq(_DOMINANT[symbol][day])],
                                           indices.loc[indices.rq_code.eq(index)], day)
    identities.extend([full.record('futures/'+day+'.parquet'), full.record('indices/'+day+'.parquet')])
    import psutil
    return summary, pairs, identities, dict(date=day, cpu_seconds=time.process_time()-cpu,
        wall_seconds=time.perf_counter()-wall, rows=len(summary), worker_pid=os.getpid(),
        current_rss_bytes=psutil.Process().memory_info().rss)


def read_inputs():
    path = RAW/'inputs/manifest.json'
    if _sha256_file(path) != 'ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a':
        raise ValueError('signed 1a input manifest differs')
    raw, all_days = base.load_inputs(SimpleNamespace(root=RAW))
    grid = base.lifecycle_grid(raw, all_days)
    pool = grid.loc[grid.pool].copy()
    counts = json.loads((base.REPO/'research/factor-candidates/reviews/2026-11-02-batch1c-acceptance.json').read_text())['counts']
    formal = pool.loc[pool.date.ge('2024-01-02')]
    if len(formal) != counts['formal_rows'] or formal.date.nunique() != counts['formal_days']:
        raise ValueError('formal universe count differs from signed acceptance')
    missing_market = int(formal.market.isna().sum())
    formal = attach_market(formal)
    base.emit('pool_market_labels', source_missing=missing_market, rows=len(formal),
              contract='same code-range market membership as signed 1a/1c writers')
    _, states, suspension_proof = load_states(SUSPENSIONS)
    formal = formal.merge(states, on=['date', 'code'], how='left', validate='one_to_one')
    if formal.is_suspended.isna().any():
        raise ValueError('historical suspension annotation missing')
    formal = base.attach_industry(formal, REFERENCE)
    return raw, all_days, formal, suspension_proof


def attach_market(frame):
    result = frame.copy()
    labels = pd.Series(pd.NA, index=result.index, dtype='string')
    for name, (_, _, pattern) in base.MARKETS.items():
        labels.loc[result.code.str.fullmatch(pattern)] = name
    if labels.isna().any() or (result.market.notna() & result.market.ne(labels).fillna(False)).any():
        raise ValueError('pool code and declared market differ')
    result['market'] = labels
    return result


def temporal_chunk(codes):
    parts, cpu = [], time.process_time()
    for code in codes:
        f = _GROUPS[code]
        values = math2.stock_temporal(f, _DAYS, _SELECTED)
        if _RAW_GROUPS is not None:
            h = math2.historical_groups(_RAW_GROUPS[code],_ALL_DAYS).reindex(_DAYS)
            values['cap'],values['momentum'] = h.cap,h.momentum
        values['date'], values['code'] = _DAYS, code
        parts.append(values.loc[values.date.isin(f.date)])
    return pd.concat(parts, ignore_index=True), time.process_time()-cpu


def cross_day(day):
    cpu = time.process_time()
    stock = math2.stock_cross(_CROSS_STOCK[day],_SELECTED)
    market = math2.market_day(_CROSS_MARKET[day]) if _CROSS_MARKET is not None else dict(date=day)
    return stock,market,time.process_time()-cpu


def compute_features(primitives, pairs, raw, all_days, pool, workers=15, selected=None):
    global _GROUPS, _DAYS, _SELECTED, _RAW_GROUPS, _ALL_DAYS, _CROSS_STOCK, _CROSS_MARKET
    days = sorted(pool.date.unique())
    f = pool.merge(primitives, on=['date', 'code'], how='left', validate='one_to_one', suffixes=('', '_minute'))
    # Keep historical summaries separate from any same-day reference outcome.
    _GROUPS = {code:g.copy() for code,g in f.groupby('code', sort=False)}
    _DAYS = days
    _SELECTED = selected
    needs_early = selected is None or any('BREADTH' in c or 'STYLE-ROTATION' in c for c in selected)
    _RAW_GROUPS = {code:g for code,g in raw.groupby('code',sort=False)} if needs_early else None
    _ALL_DAYS = all_days
    codes = sorted(_GROUPS)
    chunks = [list(x) for x in np.array_split(codes, workers*4) if len(x)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context('fork')) as executor:
        results = list(executor.map(temporal_chunk, chunks))
    stock = pd.concat([x[0] for x in results], ignore_index=True)
    stock = stock.merge(pool[['date', 'code', 'industry', 'market']], on=['date', 'code'], validate='one_to_one')
    if needs_early:
        history = stock[['date','code','cap','momentum']]
        market_input = f.merge(history, on=['date', 'code'], how='left', validate='one_to_one')
    else:
        market_input = None
    _CROSS_STOCK = {day:g for day,g in stock.groupby('date',sort=False)}
    _CROSS_MARKET = {day:g for day,g in market_input.groupby('date',sort=False)} if needs_early else None
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as executor:
        cross_results = list(executor.map(cross_day,days,chunksize=1,buffersize=30))
    stock = pd.concat([r[0] for r in cross_results],ignore_index=True)
    market = pd.DataFrame([r[1] for r in cross_results])
    if needs_early:
        market = math2.market_history(market)
    _CROSS_STOCK = _CROSS_MARKET = None
    market = market.merge(math2.futures_history(pairs, days), on='date', validate='one_to_one')
    _GROUPS = None
    _RAW_GROUPS = None
    return stock, market, market_input, sum(x[1] for x in results)+sum(x[2] for x in cross_results)


def write_values(root, pre, stock, market, args, label):
    if stock.market.isna().any() or not stock.market.isin(base.MARKETS).all():
        raise ValueError('stock market partition is incomplete')
    blocked = {r['variant_id']:'分钟线只有结束标签，没有最后成交原事件时刻，无法逐股票日核实原60秒新鲜度；不放宽定义'
               for r in pre['records'] if 'TPLUSONE-GAINMASS' in r['variant_id']}
    active = [r for r in pre['records'] if r['variant_id'] not in blocked]
    stock_records = [r for r in active if r['scope'] != 'market']
    market_records = [r for r in active if r['scope'] == 'market']
    existing_path = root/'manifest.json'
    existing = json.loads(existing_path.read_text()) if existing_path.exists() else None
    if existing and (existing['preregister_sha256'] != _sha256_file(PRE)
                     or [r['variant_id'] for r in existing['records']] != [r['variant_id'] for r in active]):
        raise ValueError('existing result contract differs')
    existing_files = {r['path']:r for r in existing['files']} if existing else {}
    def persist(output,path):
        if str(path) in existing_files:
            record = existing_files[str(path)]
            pd.testing.assert_frame_equal(output,base.read_checked(record))
            return record
        if path.exists():
            raise ValueError('unaccepted output requires an explicit new attempt: '+str(path))
        return base.write_frame(output,path)
    files = []
    for name, g in stock.groupby('market', sort=True):
        for year, part in g.groupby(g.date.str[:4], sort=True):
            columns = [r['variant_id'] for r in stock_records]
            output = part[['date', 'code', *columns]].sort_values(['date', 'code']).reset_index(drop=True)
            output = output.rename(columns={r['variant_id']:r['market_columns'][name] for r in stock_records})
            files.append(persist(output, root/(name+'-'+year+'.parquet')))
    for year, part in market.groupby(market.date.str[:4], sort=True):
        output = part[['date', *[r['variant_id'] for r in market_records]]].reset_index(drop=True)
        output = output.rename(columns={r['variant_id']:r['shared_market_column'] for r in market_records})
        files.append(persist(output, root/('market-'+year+'.parquet')))
    if existing:
        native_readback(root,files+[dict(path=str(existing_path),sha256=_sha256_file(existing_path))])
        return existing
    manifest = dict(complete=True, code_sha=args.revision, preregister_sha256=_sha256_file(PRE), records=active,
        blocked=blocked, calendar=sorted(stock.date.unique()), rows=len(stock), files=files, stage=label,
        pool_keys={name:{day:base.content_hash(sorted(g.code)) for day,g in p.groupby('date')}
                   for name,p in stock.groupby('market')}, source_input_manifest_sha256=_sha256_file(RAW/'inputs/manifest.json'))
    durable_json(root/'manifest.json', manifest)
    native_readback(root, files+[dict(path=str(root/'manifest.json'), sha256=_sha256_file(root/'manifest.json'))])
    return manifest


def extract_days(args, days):
    contract = hashlib.sha256(inspect.getsource(math2.minute_summary).encode('utf-8')).hexdigest()
    primitive_root = args.root/'primitives'/contract[:16]
    primitive_root.mkdir(parents=True,exist_ok=True)
    summaries, pairs, source_files, telemetry = [], {}, {}, []
    pending = []
    for year in sorted({d[:7] for d in days}):
        manifest_path = primitive_root/(year+'.json')
        if manifest_path.exists():
            m = json.loads(manifest_path.read_text())
            if (m['preregister_sha256'] != _sha256_file(PRE) or m['primitive_code_sha256'] != contract
                    or m['days'] != [d for d in days if d.startswith(year)]):
                raise ValueError('primitive recovery identity differs')
            summaries.append(base.read_checked(m['file']))
            pairs.update({d:{s:None if a is None else np.asarray(a) for s,a in v.items()} for d,v in m['pairs'].items()})
            source_files.update({r['path']:r for r in m['sources']})
            telemetry.extend(m['telemetry'])
        else:
            pending.extend(d for d in days if d.startswith(year))
    with ProcessPoolExecutor(max_workers=15, mp_context=mp.get_context('fork'),
                             initializer=worker_init, initargs=(str(args.hot),)) as executor:
        for year in sorted({d[:7] for d in pending}):
            year_days = [d for d in pending if d.startswith(year)]
            parts, year_pairs, identities, timing = [], {}, {}, []
            for part, paired, sources, t in executor.map(minute_day, year_days, chunksize=1,buffersize=30):
                parts.append(part)
                year_pairs[t['date']] = paired
                identities.update({r['path']:r for r in sources})
                timing.append(t)
                print(json.dumps(dict(stage='minute_day', **t)), flush=True)
            frame = pd.concat(parts, ignore_index=True)
            file = base.write_frame(frame, primitive_root/(year+'.parquet'))
            m = dict(preregister_sha256=_sha256_file(PRE),primitive_code_sha256=contract,days=year_days,file=file,
                     pairs={d:{s:None if a is None else a.tolist() for s,a in v.items()} for d,v in year_pairs.items()},
                     sources=list(identities.values()), telemetry=timing)
            durable_json(primitive_root/(year+'.json'), m)
            native_readback(primitive_root, [file, dict(path=str(primitive_root/(year+'.json')), sha256=_sha256_file(primitive_root/(year+'.json')))])
            summaries.append(frame)
            pairs.update(year_pairs)
            source_files.update(identities)
            telemetry.extend(timing)
    primitives = pd.concat(summaries, ignore_index=True)
    return primitives, pairs, source_files, telemetry


def run(args):
    guard.require_admission(args.root/'runs'/args.attempt, args.revision, 16)
    if reuse_complete(args.root,_sha256_file(PRE)):
        base.emit('already_complete',root=str(args.root))
        return
    pre = preregister()
    selected = {r['variant_id'] for r in pre['records'] if 'TPLUSONE-GAINMASS' not in r['variant_id']}
    started, wall = datetime.now(BEIJING).isoformat(), time.perf_counter()
    raw, all_days, pool, suspension_proof = read_inputs()
    days = sorted(pool.date.unique())
    args.hot.mkdir(parents=True, exist_ok=True)
    pilot_pool = pool.loc[pool.date.le('2024-03-31')]
    pilot_days = sorted(pilot_pool.date.unique())
    primitives, pairs, _, _ = extract_days(args, pilot_days)
    stock, market, _, _ = compute_features(primitives, pairs, raw.loc[raw.date.le(pilot_days[-1])],
        [d for d in all_days if d <= pilot_days[-1]], pilot_pool, selected=selected)
    stock = stock.loc[stock.date.str.startswith('2024-03')]
    market = market.loc[market.date.str.startswith('2024-03')]
    suffix = '' if args.attempt == 'r01' else '-'+args.attempt
    pilot = write_values(args.root/('pilot'+suffix), pre, stock, market, args, '2024-03')
    if len(stock) != int(pool.date.str.startswith('2024-03').sum()):
        raise ValueError('pilot universe differs')
    missing = []
    for r in pilot['records']:
        values = (market if r['scope'] == 'market' else stock)[r['variant_id']]
        missing.append(dict(variant=r['variant_id'], rows=len(values), missing=int(values.isna().sum())))
        if not values.notna().any():
            raise ValueError('entire pilot column unexpectedly missing: '+r['variant_id'])
    durable_json(args.root/('pilot-checks'+suffix+'.json'), dict(passed=True, rows=len(stock), columns=len(pilot['records']), missing=missing))
    elapsed = time.perf_counter()-wall
    projected = elapsed*len(days)/len(pilot_days)
    durable_json(args.root/('duration-check'+suffix+'.json'), dict(pilot_seconds=elapsed, estimated_full_seconds=projected,
        bound_seconds=1800, includes='input read, minute extraction, temporal/cross computation, publication and readback; acceptance additional',
        full_stability='not yet verified'))
    if projected > 1800:
        raise ValueError('pilot extrapolation exceeds thirty-minute admission; full-history gate required')
    primitives, pairs, source_files, telemetry = extract_days(args, days)
    stock, market, market_input, stock_cpu = compute_features(primitives, pairs, raw, all_days, pool, selected=selected)
    overlap = []
    for r in pilot['records']:
        c = r['variant_id']
        if r['scope'] == 'market':
            old = market.loc[market.date.str.startswith('2024-03'), c].to_numpy()
            path = next(x for x in pilot['files'] if Path(x['path']).name == 'market-2024.parquet')
            expected = base.read_checked(path)[r['shared_market_column']].to_numpy()
        else:
            selected = stock.loc[stock.date.str.startswith('2024-03')].sort_values(['market','date','code'])
            old = selected[c].to_numpy()
            expected = np.concatenate([base.read_checked(x)[r['market_columns'][Path(x['path']).name.split('-')[0]]].to_numpy()
                for x in sorted(pilot['files'], key=lambda x:Path(x['path']).name) if not Path(x['path']).name.startswith('market-')])
        np.testing.assert_allclose(old, expected, rtol=1e-6, atol=1e-8, equal_nan=True)
        valid = np.isfinite(old)&np.isfinite(expected)
        overlap.append(dict(variant=c,rows=len(old),finite_pairs=int(valid.sum()),passed=True,
            exact_values=bool(np.array_equal(old,expected,equal_nan=True)),
            max_abs_error=float(np.max(np.abs(old[valid]-expected[valid]))) if valid.any() else None))
    manifest = write_values(args.root/('values'+suffix), pre, stock, market, args, 'full')
    from verify_factor_candidates_batch2 import verify
    acceptance = verify(args, manifest, stock, market, primitives, pairs, raw, all_days, pool, market_input)
    acceptance.update(account='wangly', revision=args.revision, start=started, end=datetime.now(BEIJING).isoformat(),
        wall_seconds=time.perf_counter()-wall, stock_cpu_seconds=stock_cpu, minute_telemetry=telemetry,
        input_sources=list(source_files.values()), suspension_proof=suspension_proof,
        pilot_overlap=overlap,pilot_missing=missing,
        pilot_manifest=dict(path=str(args.root/('pilot'+suffix)/'manifest.json'),
                            sha256=_sha256_file(args.root/('pilot'+suffix)/'manifest.json')))
    path = args.root/('acceptance'+suffix+'.json')
    if path.exists():
        raise ValueError('accepted attempt receipt cannot be overwritten')
    durable_json(path, acceptance)
    native_readback(args.root, [dict(path=str(path), sha256=_sha256_file(path))])
    if acceptance['status'] == 'verified':
        manifest_path = args.root/('values'+suffix)/'manifest.json'
        complete = dict(status='verified',preregister_sha256=_sha256_file(PRE),attempt=args.attempt,
            accepted=acceptance['accepted'],blocked=acceptance['blocked'],
            files=manifest['files']+[dict(path=str(manifest_path),sha256=_sha256_file(manifest_path)),
                                     dict(path=str(path),sha256=_sha256_file(path))])
        durable_json(args.root/'COMPLETE.json',complete)
        native_readback(args.root,[dict(path=str(args.root/'COMPLETE.json'),sha256=_sha256_file(args.root/'COMPLETE.json'))])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage', choices=['preflight', 'run'])
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--hot', type=Path, required=True)
    p.add_argument('--revision', required=True)
    p.add_argument('--attempt', default='r01')
    args = p.parse_args()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    if args.stage == 'preflight':
        preflight(args)
    else:
        run(args)


if __name__ == '__main__':
    main()
