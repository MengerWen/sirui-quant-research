"""W1-W7 correctness certification on bounded wenjie cached stock-days."""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict, deque
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import time as clock_time
import gzip
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'ARROW_NUM_THREADS'):
    os.environ[name] = '1'
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.audits.server_inputs import sha, write
from algobench.event_prestate import PRE_STATE_FEATURE_COLUMNS, build_event_prestate, build_depth_checkpoints
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_evaluation_specs import FactorWindowSpec
from algobench.sse_reconstruction import reconstruct_sse_orders
from snapshot.events import build_event_stream
from snapshot.sse_orderbook import SSEOrderBook
from snapshot.replay.options import ReplayOptions, NATIVE_SSE_REPLAY
from sirui_trading_window import active_monotonic
from audit_sse_native_certification_inputs import read_verified, CacheIntegrityError, DATES, A_PREFIXES, ROOT as OLD
from fetch_sse_certification_r2_snapshots import ROOT
from sse_certification_r2_independent import ReferenceBook, canonical_raw, stamp, Event
from sse_certification_r2_external import ExternalAudit, aligned_external

REPO = Path(__file__).resolve().parents[1]
HOT = Path('/tmp/wenjie-sse-native-certification-r2-20261022')
TABLES, INDICES, SNAPSHOTS, SUPPLEMENTS, AUCTIONS, CHANNEL_LAST = {}, {}, {}, {}, {}, {}
DAY = None
IDENTITY = None
SPEC = FactorWindowSpec('sse_cert_open5m_v1', 'XSHG', '0930_0935', clock_time(9,30), clock_time(9,35), 'all',
    hashlib.sha256(b'sse-cert-open5m-0930-0935-exclusive-v1').hexdigest())
W2_RULES = ('passive_not_resting','passive_not_best','passive_not_fifo_head','passive_side_mismatch',
    'passive_quantity_exceeded','active_already_has_add','active_episode_discontinuous',
    'residual_before_level_exhaustion','residual_not_contiguous','residual_after_episode_closed',
    'cancel_not_resting','cancel_quantity_exceeded','cancel_side_mismatch','auction_missing_reference',
    'auction_outside_limit','crossed_after_continuous_event','trade_price_not_passive_price',
    'reduction_exceeds_remaining','duplicate_native_add')
W6_NAMES = ('immediate_full_cancel','cancel_only_order','residual_without_exhaustion',
    'unclosed_active','continuous_N_trade','residual_nonadjacent')


def isolation_certificate():
    path = Path(__file__).with_name('sse_certification_r2_independent.py')
    tree = ast.parse(path.read_text(encoding='utf-8'))
    allowed = {'__future__','bisect','collections','dataclasses','datetime','decimal','json'}
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module]
            for name in names:
                if name.split('.')[0] not in allowed:
                    raise ValueError('independent reference imports non-stdlib dependency: '+name)
                imports.append(name)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ('__import__','eval','exec','compile'):
            raise ValueError('independent reference contains dynamic code loading')
    return dict(path=str(path.relative_to(REPO)), sha256=sha(path), imports=sorted(set(imports)),
        standard_library_only=True, dynamic_imports=0, project_dependency_edges=0)


def protected_identity():
    original = REPO / 'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/protected-source-blobs.txt'
    result = []
    for line in original.read_text(encoding='utf-8-sig').splitlines():
        header, name = line.split('\t')
        expected = header.split()[2]
        committed = subprocess.check_output(['git','rev-parse','HEAD:'+name], cwd=REPO, text=True).strip()
        working = subprocess.check_output(['git','hash-object','--',name], cwd=REPO, text=True).strip()
        if working != expected or committed != expected:
            raise RuntimeError('protected replay source differs: '+name)
        result.append(dict(path=name, blob=expected))
    return result


def normalized(value):
    if isinstance(value, (list, tuple, np.ndarray)):
        return tuple(value)
    if value is None or value is pd.NA:
        return None
    if isinstance(value,(int,bool,str)):
        return value
    if isinstance(value,(float,np.floating)):
        return None if value!=value else float(value)
    if isinstance(value,np.generic):
        return value.item()
    return None if pd.isna(value) else value


def event_record(event):
    return dict(seq=event.seq, time_ns=event.ts, type=event.kind, side=event.side,
        order_id=event.oid, bid_id=event.bid, ask_id=event.ask, price=event.price, qty=event.qty)


def compare_fields(expected, actual, count, differences, samples, *, context):
    for field, value in expected.items():
        count[field] += 1
        if normalized(value) != normalized(actual[field]):
            differences[field] += 1
            if len(samples) < 6:
                samples.append(dict(context, field=field, independent=normalized(value), production=normalized(actual[field])))


def certify_stock(code, *, replay_options=None):
    started, cpu = active_monotonic(), time.process_time()
    day = DAY
    sources = tuple(TABLES[t].iloc[INDICES[t].get(code, [])].copy() for t in ('order','trade','cancel'))
    raw = [frame.to_dict('records') for frame in sources]
    cutoff = stamp(day+' 09:35:00')
    independent, duplicates = canonical_raw(raw, cutoff)
    del raw
    for frame in sources:
        for field in ('data_time','received_time'):
            if field in frame:
                frame[field]=pd.to_datetime(frame[field],format='mixed')
    events = build_event_stream(*sources).rename(columns={'evtype':'etype','price_i':'price_tick'})
    events = events.loc[events.ts.lt(day+' 09:35:00')].copy()
    keys = [name for name in events if name != 'received_ts']
    if 'received_ts' in events:
        events = events.sort_values('received_ts', kind='stable')
    events = events.drop_duplicates(keys).sort_values(['channel_no','seq'], kind='stable').reset_index(drop=True)
    events['event_pos'] = np.arange(len(events), dtype=np.int64)
    cached = SNAPSHOTS.get(code, pd.DataFrame())
    supplement = SUPPLEMENTS.get(code, pd.DataFrame())
    auction = AUCTIONS.get(code, pd.DataFrame())
    rows, aligned = aligned_external(cached, supplement, day) if len(cached) else ([], {})
    result = dict(date=day, code=code, board='star' if code.startswith('688') else 'main',
        input_identity=IDENTITY, source_rows=sum(map(len,sources)), canonical_events=len(events),
        independent_events=len(independent), repeated_source_messages=duplicates,
        source_channels=sorted(int(v) for v in events.channel_no.unique()),
        source_trade_count=int(events.etype.eq('trade').sum()), canonical_field_differences=0,
        snapshot_only=not len(events), external_alignment=aligned,
        w1_compared={}, w1_differences={}, w3_compared={}, w3_differences={},
        w5_compared={}, w5_differences={}, w2={name:0 for name in W2_RULES},
        w6={name:0 for name in (*W6_NAMES,'unclosed_active_executed_quantity')}, samples={}, failures=[])
    if len(events) != len(independent):
        result['failures'].append(dict(kind='independent_canonical_count_mismatch'))
    else:
        canonical_differences = 0
        for r, e in zip(events.itertuples(index=False), independent):
            actual = (str(r.etype),int(r.seq),int(r.channel_no),str(r.code),pd.Timestamp(r.ts).value,
                int(r.qty),int(r.price_tick),str(r.side),int(r.order_id),int(r.bid_id),int(r.ask_id),str(r.ord_type))
            expected = (e.kind,e.seq,e.channel,e.code,e.ts,e.qty,e.price,e.side,e.oid,e.bid,e.ask,e.order_type)
            canonical_differences += actual != expected
        result['canonical_field_differences'] = canonical_differences
        if canonical_differences:
            result['failures'].append(dict(kind='independent_canonical_field_mismatch', count=canonical_differences))
    if events.channel_no.nunique() > 1:
        result['failures'].append(dict(kind='multiple_source_channels_require_separate_books'))
        # Quantities remain independently measurable; cross-channel books are never merged.
    if events.seq.duplicated().any():
        result['failures'].append(dict(kind='source_sequence_conflict'))
    if not len(events):
        from sse_certification_r2_external import snapshot_signature
        result['snapshot_only_state'] = dict(rows=len(rows),
            nonzero_cumulative_rows=sum(int(r['numtrades'])!=0 or int(r['totalvolumetrade'])!=0 for r in rows),
            nonempty_ten_level_rows=sum(any(any(part) for part in snapshot_signature(r)) for r in rows))
    external = ExternalAudit(events, rows, auction, day)
    production = SSEOrderBook()
    if hasattr(external, 'bind_book'):
        external.bind_book(production)
    before_event = getattr(external, 'before_event', None)
    zero = (tuple([0]*10),)*4
    external.consume(-1, zero)
    processed = 0
    for pos, row in enumerate(events.itertuples(index=False)):
        try:
            if before_event is not None:
                before_event(pos, row, production)
            production.apply_source_event(row)
        except (ValueError, KeyError) as error:
            result['failures'].append(dict(kind='production_replay_error', position=pos, seq=int(row.seq),
                time=str(row.ts), error=f'{type(error).__name__}: {error}',
                preceding_events=[event_record(e) for e in independent[max(0,pos-3):pos+2]],
                before_bid=production.depth('B',10), before_ask=production.depth('S',10)))
            break
        processed += 1
        if external.needs_signature(pos):
            depth = []
            for side in ('B','S'):
                prices, qty = production.depth(side,10)
                depth.extend((tuple((prices+[0]*10)[:10]),tuple((qty+[0]*10)[:10])))
            external.consume(pos, tuple(depth))
    cutoff_proofs = {}
    if processed == len(events) and len(events) and replay_options is not None:
        cutoff_proofs = production.finalize_source_stream(last_seq=int(events.seq.iloc[-1]),
            contract=replay_options.sse_cutoff_closure)
    result['production_replayed_events'] = processed
    result['w4'] = external.result(processed=processed)
    prefix = events.iloc[:processed].copy()
    if len(prefix):
        windows = split_event_windows(canonicalize_event_block(prefix, window_spec=SPEC))
        pre = build_event_prestate(windows, top_n=10, trade_lookback_ms=1000, accelerated=True,
            replay_options=replay_options or ReplayOptions(NATIVE_SSE_REPLAY, True))
        if pre.attrs.get('szse_replay_accelerated'):
            raise RuntimeError('SSE must use the Python pre-state path')
        selected = pre[['seq','event_leg','action_order_id',*PRE_STATE_FEATURE_COLUMNS]]
        pre_iter = iter(selected.itertuples(index=False, name=None))
        expected_row = next(pre_iter, None)
    else:
        pre = pd.DataFrame()
        expected_row = None
    reference = ReferenceBook(evidence_start=stamp(day+' 09:30:00'))
    forensic_fallback = None
    if processed < len(events) and getattr(external, 'forensic', None) is not None:
        from sse_certification_r3_forensics import ForensicAudit, ReferenceView
        forensic_fallback = ForensicAudit(events, auction, day)
        reference_view = ReferenceView(reference)
        forensic_fallback.consume(-1, zero)
    n3, d3, s3 = Counter(), Counter(), []
    grid_ns = pd.date_range(day+' 09:30:00', day+' 09:34:59',freq='1s').asi8
    grid_positions = np.searchsorted(pd.to_datetime(prefix.ts).to_numpy('datetime64[ns]').astype(np.int64), grid_ns, side='right')-1
    grid_expected = {}
    for pos, event in enumerate(independent):
        if forensic_fallback is not None:
            forensic_fallback.before(pos, SimpleNamespace(etype=event.kind,seq=event.seq,
                order_id=event.oid,bid_id=event.bid,ask_id=event.ask,side=event.side,
                ts=pd.Timestamp(event.ts),price_tick=event.price,qty=event.qty), reference_view)
        if event.ts >= reference.start and pos < processed:
            for leg, oid, values in reference.prestate(event):
                if expected_row is None or expected_row[:3] != (event.seq,leg,oid):
                    raise RuntimeError('pre-state action alignment differs from independent identity')
                compare_fields(values, dict(zip(PRE_STATE_FEATURE_COLUMNS,expected_row[3:])),n3,d3,s3,
                    context=dict(seq=event.seq,event_leg=leg,order_id=oid))
                expected_row = next(pre_iter,None)
        reference.apply(event)
        if forensic_fallback is not None and forensic_fallback.needs_signature(pos):
            forensic_fallback.consume(pos, reference.signature())
        if pos in grid_positions:
            bp,bq = reference.depth('B',2)
            ap,aq = reference.depth('S',2)
            grid_expected[pos] = tuple((v[i] if i<len(v) else None) for v,i in ((bp,0),(bq,0),(bp,1),(bq,1),(ap,0),(aq,0),(ap,1),(aq,1)))
    if expected_row is not None:
        raise RuntimeError('production emitted extra pre-state action')
    if len(events):
        channel=int(events.channel_no.iloc[0])
        for fact in reference.facts.values():
            if fact.last_initial_seq is not None and CHANNEL_LAST.get(channel,0)>fact.last_initial_seq:
                fact.successor=True
    reference.finalize()
    if forensic_fallback is not None:
        result['w4']['forensic'] = forensic_fallback.result(len(independent))
        result['w4']['forensic_reference_fallback'] = True
    if processed == len(events) and independent and replay_options is not None and replay_options.sse_cutoff_closure:
        terminal = independent[-1].active_id
        fact = reference.facts.get(terminal)
        if fact is not None and fact.episode_end is None and fact.last_initial_seq == independent[-1].seq:
            if (replay_options.sse_cutoff_closure == 'sse-cutoff-same-timestamp-matching-v1'
                    or fact.exhausted is False):
                fact.episode_end = fact.last_initial_seq
                fact.successor = True
    result['w3_compared'], result['w3_differences'] = dict(n3), {f:d3[f] for f in PRE_STATE_FEATURE_COLUMNS}
    result['w3_formula_branches'] = dict(reference.branches)
    result['samples']['w3'] = s3
    result['w2'].update(reference.rules)
    result['samples']['w2'] = reference.rule_samples
    result['w6'].update(reference.patterns)
    result['samples']['w6'] = reference.samples
    result['independent_orders'] = len(reference.facts)
    result['independent_negative_remaining'] = sum(f.remaining < 0 for f in reference.facts.values())
    result['independent_quantity_conservation_failures'] = sum(f.remaining != (reference.resting[f.oid][2] if f.oid in reference.resting else 0) for f in reference.facts.values())
    result['independent_totals'] = dict(visible=sum(f.visible for f in reference.facts.values()),
        traded=sum(f.traded for f in reference.facts.values()), cancelled=sum(f.cancelled for f in reference.facts.values()),
        remaining=sum(f.remaining for f in reference.facts.values()))
    n1,d1,s1,n5,d5,s5 = Counter(),Counter(),[],Counter(),Counter(),[]
    if processed == len(events) and not result['canonical_field_differences']:
        logical = (reconstruct_sse_orders(events, window_spec=SPEC, replay_options=replay_options)
            if replay_options is not None else reconstruct_sse_orders(events, window_spec=SPEC,
                replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True))) if len(events) else None
        result['production_observed_orders'] = len(production.observed_orders)
        result['order_identity_set_differences'] = len(set(reference.facts)^set(production.observed_orders))
        for oid, fact in reference.facts.items():
            observed = production.observed_orders.get(oid)
            if observed is None:
                continue
            state = production.orders.get(oid)
            expected1 = dict(side=fact.side,origin=fact.origin,observed_qty=fact.visible,traded_qty=fact.traded,cancelled_qty=fact.cancelled,
                remaining=fact.remaining,first_seq=fact.first_seq,first_ts=fact.first_ts,
                native_add_seq=fact.add_seq,native_add_ts=fact.add_ts,resting_price=fact.price,initial_episode_end_seq=fact.episode_end,
                last_execution_exhausted_level=fact.exhausted)
            actual1 = dict(side=observed.side,origin=observed.origin,observed_qty=observed.observed_qty,traded_qty=observed.traded_qty,
                cancelled_qty=observed.cancelled_qty,remaining=state.remaining if state else 0,
                first_seq=observed.first_seq,first_ts=pd.Timestamp(observed.first_ts).value,
                native_add_seq=observed.native_add_seq,native_add_ts=pd.Timestamp(observed.native_add_ts).value if observed.native_add_ts is not None else None,resting_price=observed.resting_price,
                initial_episode_end_seq=observed.initial_episode_end_seq,
                last_execution_exhausted_level=observed.last_execution_exhausted_level)
            compare_fields(expected1,actual1,n1,d1,s1,context=dict(order_id=oid))
            target = logical.orders[oid]
            initial = target.initial_trades
            px = (max(t[3] for t in initial) if fact.side == 'B' else min(t[3] for t in initial)) if initial else None
            expected5 = dict(quantity=fact.visible,has_add=fact.add_seq is not None,
                initial_quantity=fact.initial_qty,display_price=fact.price,execution_price=fact.deepest,
                first_time=fact.first_ts,last_initial_seq=fact.last_initial_seq,
                initial_end_seq=fact.episode_end,complete=fact.complete,live_qty=fact.remaining)
            actual5 = dict(quantity=target.observed_qty,has_add=target.native_add_seq is not None,
                initial_quantity=sum(t[2] for t in initial),display_price=target.resting_price,
                execution_price=px,first_time=pd.Timestamp(target.first_ts).value,
                last_initial_seq=initial[-1][0] if initial else None,initial_end_seq=target.episode_closed_seq,
                complete=target.episode_closed_seq is not None,live_qty=target.live_qty)
            compare_fields(expected5,actual5,n5,d5,s5,context=dict(order_id=oid))
        if len(prefix):
            checkpoints = build_depth_checkpoints(windows,top_n=2)
            names = ('best_bid_tick','best_bid_qty','second_bid_tick','second_bid_qty','best_ask_tick','best_ask_qty','second_ask_tick','second_ask_qty')
            result['grid'] = dict(points=0,source_after_grid=0,differences=0)
            for grid, pos in zip(grid_ns,grid_positions):
                result['grid']['points'] += 1
                if pos >= 0:
                    row = checkpoints.iloc[int(pos)]
                    result['grid']['source_after_grid'] += pd.Timestamp(row.ts).value > int(grid)
                    actual = tuple(normalized(row[name]) for name in names)
                    result['grid']['differences'] += actual != grid_expected[int(pos)]
    else:
        result['w1_full_comparison_unavailable_orders'] = len(reference.facts)
        result['w5_full_comparison_unavailable_orders'] = len(reference.facts)
    result.update(w1_compared=dict(n1), w1_differences=dict(d1),w5_compared=dict(n5),w5_differences=dict(d5))
    result['samples'].update(w1=s1,w5=s5)
    if replay_options is not None:
        result['cutoff_closure'] = dict(contract=replay_options.sse_cutoff_closure,
            closed_orders=len(cutoff_proofs), complete_changes=len(cutoff_proofs),
            E_flag_changes=sum(bool(logical.orders[oid].initial_trades) for oid in cutoff_proofs),
            incomplete_episodes_changes=-sum(oid in {o.order_id for o in logical.evidence_orders()} for oid in cutoff_proofs),
            closure_sequence='last observed initial trade native sequence; no successor synthesized')
    internal_bad=bool(result['failures'] or any(reference.rules.values()) or any(d1.values()) or any(d3.values()) or any(d5.values()) or result['independent_negative_remaining'] or result['independent_quantity_conservation_failures'])
    w4=result['w4']['counts']
    external_bad=bool(w4.get('existence_compared',0)>w4.get('existence_equal',0) and processed==len(events))
    result['internal_passed']=bool(len(events) and not internal_bad)
    result['main_holdout_certified']=bool(result['w4']['fixed_fit']['status']=='fitted' and w4.get('heldout_compared',0)>0 and w4.get('heldout_compared',0)==w4.get('heldout_equal',0))
    result['status']='snapshot_only' if not len(events) else 'unusable' if internal_bad or external_bad else 'passed' if result['main_holdout_certified'] else 'unverified_external'
    result.update(wall_seconds=active_monotonic()-started,cpu_seconds=time.process_time()-cpu)
    return result


def stage_day(day, audit, hot,*,verify_workers=1):
    if type(verify_workers) is not int or not 1<=verify_workers<=16:
        raise ValueError('hot-page verification workers must be within one to sixteen')
    directory = hot / day
    directory.mkdir(exist_ok=True)
    selected = [item for item in audit['pages'] if item['date']==day]
    if sum(i['bytes'] for i in selected) > 4*1024**3:
        raise ValueError('daily hot input budget exceeds 4 GiB')
    paths = defaultdict(list)
    verified=set()
    if verify_workers>1:
        def verify(item):
            index,entry=item
            target=directory/f"{entry['table']}-{index:04}.parquet"
            if not target.exists():
                return None
            if target.stat().st_size!=entry['bytes'] or sha(target)!=entry['sha256']:
                raise CacheIntegrityError('hot source differs: '+str(target))
            return index
        with ThreadPoolExecutor(max_workers=verify_workers) as pool:
            verified={index for index in pool.map(verify,enumerate(selected)) if index is not None}
    for index, item in enumerate(selected):
        target = directory / f"{item['table']}-{index:04}.parquet"
        if index in verified:
            paths[item['table']].append(target)
            continue
        if target.exists():
            if target.stat().st_size != item['bytes'] or sha(target)!=item['sha256']:
                raise CacheIntegrityError('hot source differs: '+str(target))
            paths[item['table']].append(target)
            continue
        source, method = read_verified(item, hot)
        shutil.copyfile(source,target)
        if sha(target) != item['sha256']:
            raise CacheIntegrityError('hot copy differs: '+str(target))
        paths[item['table']].append(target)
        if method == 'verified_object_restore':
            from audit_sse_native_certification_inputs import remove_restored
            remove_restored(source,item,hot)
    return paths


def load_day(day, paths, root):
    global TABLES,INDICES,SNAPSHOTS,SUPPLEMENTS,AUCTIONS,DAY,CHANNEL_LAST
    DAY = day
    TABLES,INDICES,CHANNEL_LAST = {},{},{}
    pa.set_cpu_count(1)
    for table in ('order','trade','cancel'):
        frame = pd.concat([pd.read_parquet(p) for p in paths[table]],ignore_index=True)
        frame['code'] = frame.code.map(lambda x:(x.decode() if isinstance(x,bytes) else str(x)).split('.')[0])
        TABLES[table] = frame
        INDICES[table] = frame.groupby('code',sort=False).indices
        for channel,last in frame.groupby('channel_no',sort=False).seq.max().items():
            CHANNEL_LAST[int(channel)]=max(CHANNEL_LAST.get(int(channel),0),int(last))
    snapshot = pd.concat([pd.read_parquet(p) for p in paths['snapshot']],ignore_index=True)
    snapshot['code'] = snapshot.nescsecurityid.str.split('.').str[0]
    SNAPSHOTS = {c:f for c,f in snapshot.groupby('code',sort=False)}
    catalog = json.loads((root / 'supplement/catalog.json').read_text())
    SUPPLEMENTS,AUCTIONS = {},{}
    for label,target in (('continuous',SUPPLEMENTS),('auction',AUCTIONS)):
        frames=[]
        for item in catalog['pages']:
            if item['date'] != day or item['label'] != label:
                continue
            if sha(item['path']) != item['sha256']:
                raise ValueError('supplement input hash differs: '+item['path'])
            frames.append(pd.read_parquet(item['path']))
        if frames:
            frame=pd.concat(frames,ignore_index=True)
            target.update({c:f for c,f in frame.groupby('code',sort=False)})


def historical_costs(root):
    evidence = json.loads((REPO/'reports/2026-10/2026-10-14-sse-original-order-v2-snapshot-evidence/snapshots.json').read_text())
    costs,missing = {},{}
    for day in evidence['days']:
        item=day['private_details']
        if sha(item['path']) != item['sha256']:
            raise ValueError('historical stock-day receipt hash differs')
        with gzip.open(item['path'],'rt') as stream:
            for line in stream:
                row=json.loads(line)
                costs[(row['date'],row['code'])]=row['seconds']
                if row.get('native_failure',{} ) and row['native_failure'].get('kind')=='native_context_unavailable':
                    missing[(row['date'],row['code'])]=True
    return costs,missing


def remove_day(directory, registered, root, *, write_receipt=None):
    from audit_sse_native_certification_inputs import hot_references
    write_receipt = write if write_receipt is None else write_receipt
    hot_references(directory)
    files=list(directory.iterdir())
    if any(p.is_symlink() or not p.is_file() or p.stat().st_uid!=os.getuid() for p in files):
        raise ValueError('daily hot cleanup identity differs')
    planned={str(p):dict(bytes=p.stat().st_size,sha256=sha(p),inode=p.stat().st_ino) for p in files}
    write_receipt(root/'cleanup'/f'{directory.name}-plan.json',dict(root=str(directory),files=planned))
    for path,item in planned.items():
        p=Path(path)
        if p.stat().st_ino!=item['inode'] or sha(p)!=item['sha256']:
            raise ValueError('daily cleanup changed')
        p.unlink()
    directory.rmdir()
    write_receipt(root/'cleanup'/f'{directory.name}.json',dict(root=str(directory),root_absent=not directory.exists(),
        removed_files=len(planned),logical_bytes=sum(r['bytes'] for r in planned.values())))


def save_day(path,records):
    data=gzip.compress(('\n'.join(json.dumps(r,ensure_ascii=False,default=lambda x:x.item() if isinstance(x,np.generic) else str(x)) for r in sorted(records,key=lambda r:r['code']))+'\n').encode(),mtime=0)
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(data)
    if hashlib.sha256(path.read_bytes()).digest()!=hashlib.sha256(data).digest():
        raise ValueError('receipt publication readback differs')


def summarize(records):
    result=dict(stock_days=len(records),by_status=dict(Counter(r['status'] for r in records)),
        canonical_events=sum(r['canonical_events'] for r in records),
        internal_passed_stock_days=sum(r['internal_passed'] for r in records),
        main_holdout_certified_stock_days=sum(r['main_holdout_certified'] for r in records),
        independent_orders=sum(r['independent_orders'] for r in records),
        negative_remaining_orders=sum(r['independent_negative_remaining'] for r in records),
        quantity_conservation_failures=sum(r['independent_quantity_conservation_failures'] for r in records),
        samples={}, strata=[])
    for key in ('w1_compared','w1_differences','w2','w3_compared','w3_differences','w3_formula_branches','w5_compared','w5_differences','w6','external_alignment','grid'):
        c=Counter()
        for row in records:
            c.update(row.get(key,{}))
        result[key]=dict(c)
    result['w4_counts']=dict(sum((Counter(r['w4']['counts']) for r in records),Counter()))
    result['w4_fits']=dict(Counter(r['w4']['fixed_fit']['status'] for r in records))
    result['w4_window_fits']=dict(Counter(r['w4']['second_window_fit']['status'] for r in records))
    result['w4_distinct_states']=dict(sum((Counter(r['w4']['window_distinct_states']) for r in records),Counter()))
    result['w4_offsets_ms']=dict(Counter(str(r['w4']['fixed_fit']['offset_ms']) for r in records if r['w4']['fixed_fit']['status']=='fitted'))
    result['unavailable_w1_orders']=sum(r.get('w1_full_comparison_unavailable_orders',0) for r in records)
    result['unavailable_w5_orders']=sum(r.get('w5_full_comparison_unavailable_orders',0) for r in records)
    result['snapshot_only_identities']=[dict(date=r['date'],code=r['code'],historical_identity=r['historical_snapshot_only_identity'],**r['snapshot_only_state']) for r in records if r['snapshot_only']]
    known={('2024-10-08','688615'),('2026-06-01','600696'),('2026-06-01','600421'),('2026-06-01','600599')}
    result['known_cases']=[r for r in records if (r['date'],r['code']) in known]
    for key in ('w1','w2','w3','w5'):
        result['samples'][key]=[dict(date=r['date'],code=r['code'],**s) for r in records for s in r['samples'][key]][:20]
    result['samples']['w6']={name:[dict(date=r['date'],code=r['code'],**s) for r in records for s in r['samples']['w6'].get(name,[])][:20] for name in W6_NAMES}
    result['failures']=[dict(date=r['date'],code=r['code'],failures=r['failures'],w2={k:v for k,v in r['w2'].items() if v},w3_differences={k:v for k,v in r['w3_differences'].items() if v},w5_differences={k:v for k,v in r['w5_differences'].items() if v}) for r in records if r['status']=='unusable']
    for dimension in ('date','board','trade_count'):
        groups=defaultdict(list)
        for r in records:
            value=r[dimension] if dimension!='trade_count' else str(next((bound for bound in (100,1000,10000,100000) if r['source_trade_count']<bound),1000000))
            groups[value].append(r)
        for value,rows in sorted(groups.items()):
            result['strata'].append(dict(dimension=dimension,value=value,stock_days=len(rows),
                statuses=dict(Counter(r['status'] for r in rows)),
                fits=dict(Counter(r['w4']['fixed_fit']['status'] for r in rows)),
                w6=dict(sum((Counter(r['w6']) for r in rows),Counter())),
                w4=dict(sum((Counter(r['w4']['counts']) for r in rows),Counter()))))
    return result


class CpuSamples:
    def __init__(self):
        path=next(r.split(':',2)[2].strip() for r in Path('/proc/self/cgroup').read_text().splitlines() if r.startswith('0:'))
        self.path=Path('/sys/fs/cgroup')/path.lstrip('/')/'cpu.stat'
        self.rows=deque(maxlen=70)
        self.done=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True)
    def sample(self):
        usage=dict(line.split() for line in self.path.read_text().splitlines())
        self.rows.append((active_monotonic(),int(usage['usage_usec'])/1e6))
    def run(self):
        self.sample()
        while not self.done.wait(5):
            self.sample()
    def finish(self):
        self.done.set();self.thread.join();self.sample()
        end=self.rows[-1]
        start=next((r for r in self.rows if r[0]>=end[0]-300),self.rows[0])
        wall=end[0]-start[0]
        return dict(window_seconds=wall,cpu_seconds=end[1]-start[1],average_cores=(end[1]-start[1])/wall if wall else 0,
            utilization_of_16=(end[1]-start[1])/wall/16 if wall else 0)


def run(args):
    global IDENTITY
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        raise RuntimeError('certification must run only on wenjie')
    HOT.mkdir(exist_ok=True)
    audit_path=REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    if sha(audit_path)!='1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a':
        raise CacheIntegrityError('prior admission receipt hash differs')
    audit=json.loads(audit_path.read_text())
    protected=protected_identity()
    isolation=isolation_certificate()
    identity=dict(prior_admission=sha(audit_path),independent=isolation['sha256'],driver=sha(__file__),
        external=sha(Path(__file__).with_name('sse_certification_r2_external.py')),protected=protected,
        supplement=sha(args.root/'supplement/catalog.json'))
    IDENTITY=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    write(args.root/'identity.json',dict(identity,identity_sha256=IDENTITY,isolation=isolation))
    costs,historical_missing=historical_costs(args.root)
    all_records=[]
    start=active_monotonic()
    for day in args.dates:
        receipt=args.root/'receipts'/f'{day}.jsonl.gz'
        if receipt.exists() and not args.pilot:
            with gzip.open(receipt,'rt') as stream:
                records=[json.loads(line) for line in stream]
            if any(r['input_identity']!=IDENTITY for r in records):
                raise ValueError('existing day receipt identity differs')
            all_records.extend(records)
            continue
        day_start=active_monotonic()
        paths=stage_day(day,audit,HOT)
        load_day(day,paths,args.root)
        codes=set(SNAPSHOTS)|set().union(*(set(x) for x in INDICES.values()))
        codes=[c for c in codes if c[:3] in A_PREFIXES]
        codes.sort(key=lambda c:(-costs.get((day,c),0),c))
        if args.pilot:
            known=[c for c in ('688615','600696','600421','600599') if c in codes]
            codes=list(dict.fromkeys(codes[:args.pilot]+known))
        checkpoint=args.root/'checkpoints'/f'{day}{"-pilot-"+str(args.workers) if args.pilot else ""}.jsonl.gz'
        records=[]
        if checkpoint.exists():
            with gzip.open(checkpoint,'rt') as stream:
                previous=[json.loads(line) for line in stream]
            if all(r['input_identity']==IDENTITY for r in previous):
                records=previous
        completed={r['code'] for r in records}
        remaining=[c for c in codes if c not in completed]
        with ProcessPoolExecutor(max_workers=args.workers,mp_context=multiprocessing.get_context('fork')) as pool:
            futures={pool.submit(certify_stock,c):c for c in remaining}
            sampling=CpuSamples();sampling.thread.start()
            for future in as_completed(futures):
                r=future.result()
                r['historical_snapshot_only_identity']=(day,r['code']) in historical_missing
                records.append(r)
                if args.pilot or len(records)%100==0 or len(records)==len(codes):
                    print(json.dumps(dict(event='certified',date=day,stocks=len(records),total=len(codes),
                        unusable=sum(r['status']=='unusable' for r in records))),flush=True)
                    save_day(checkpoint,records)
            final_cpu=sampling.finish()
        result=summarize(records)
        result.update(date=day,workers=args.workers,wall_seconds=active_monotonic()-day_start,
            stock_cpu_seconds=sum(r['cpu_seconds'] for r in records),last_5m_cpu=final_cpu)
        tag=f'-pilot-{args.workers}' if args.pilot else ''
        save_day(args.root/'receipts'/f'{day}{tag}.jsonl.gz',records)
        write(args.root/'days'/f'{day}{tag}.json',result)
        all_records.extend(records)
        remove_day(HOT/day,paths,args.root)
        print(json.dumps(dict(event='day_complete',date=day,wall_seconds=result['wall_seconds'],statuses=result['by_status'])),flush=True)
        if sum(p.stat().st_size for folder in ('receipts','days') for p in (args.root/folder).glob('*'))>256*1024**2:
            raise ValueError('certification evidence exceeds 256 MiB')
    summary=summarize(all_records)
    summary.update(identity=identity,identity_sha256=IDENTITY,wall_seconds=active_monotonic()-start,
        workers=args.workers,protected_end=protected_identity(),isolation=isolation,
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip())
    write(args.root/(f'pilot-{args.workers}.json' if args.pilot else 'summary.json'),summary)
    if not any(HOT.iterdir()):
        from audit_sse_native_certification_inputs import hot_references
        refs=hot_references(HOT)
        HOT.rmdir()
        write(args.root/'cleanup/hot-root.json',dict(path=str(HOT),root_absent=not HOT.exists(),references=refs))
    print(json.dumps(dict(event='certification_complete',stocks=summary['stock_days'],statuses=summary['by_status'])),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--dates',nargs='+',choices=DATES,default=DATES)
    parser.add_argument('--workers',type=int,choices=(1,4,8,16),default=16)
    parser.add_argument('--pilot',type=int,default=0)
    run(parser.parse_args())
