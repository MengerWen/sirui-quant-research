"""Frozen-cohort checks and independent-size diagnostics for adjacent clusters."""
from bisect import bisect_left, bisect_right
from collections import Counter
from pathlib import Path
import time

import numpy as np
import pandas as pd

import pre_factor_cluster_checks as checks
from algobench.formal_chains import AGGRESSIVE_LINK_NANOSECONDS, aggressive_quantity_gate, _positive_integer_quantity


def adjacent_diagnostics(artifact):
    positions = actual = 0
    expected = 0.
    permitted = set()
    for _, side in artifact.nodes.groupby('side', sort=True):
        side = side.sort_values(['aggressive_first_seq','order_id'],kind='stable')
        ids = side.order_id.to_numpy()
        stamps = pd.to_datetime(side.aggressive_first_ts).to_numpy(dtype='datetime64[ns]').view(np.int64)
        q = [_positive_integer_quantity(v) for v in side.submit_qty]
        valid = sorted(v for v in q if v > 0)
        probabilities = {}
        for value in set(q):
            if value <= 0 or len(q) < 2:
                probabilities[value] = 0.
                continue
            # Integer inversion of 10*abs(q-value)<=min(q,value).
            low, high = (10*value+10)//11, min(value+value//10,int(np.iinfo(np.int64).max))
            assert aggressive_quantity_gate(value,low) and aggressive_quantity_gate(value,high)
            assert not aggressive_quantity_gate(value,low-1) and not aggressive_quantity_gate(value,high+1)
            probabilities[value] = (bisect_right(valid,high)-bisect_left(valid,low)-1)/(len(q)-1)
        for i in range(len(side)-1):
            permitted.add((int(ids[i]),int(ids[i+1])))
            dt = int(stamps[i+1])-int(stamps[i])
            if 0 <= dt <= AGGRESSIVE_LINK_NANOSECONDS:
                positions += 1
                expected += probabilities[q[i]]
                actual += int(aggressive_quantity_gate(q[i],q[i+1]))
    edges = checks.edges(artifact)
    if not edges.issubset(permitted) or len(edges) != actual:
        raise ValueError('G2 adjacent links differ from same-side immediate positions')
    counts = artifact.clusters.node_count.to_numpy(int)
    return dict(nodes=len(artifact.nodes),multinode_nodes=int(counts[counts>=2].sum()),
        time_eligible_positions=positions,actual_edges=actual,expected_edges=expected)


def quartiles(records):
    result = []
    for market, axis in (('XSHG','Q'),('XSHE','Q'),('XSHE','S')):
        rows = [r['reports'][axis]['adjacent_diagnostics'] for r in records if r['market']==market]
        cuts = np.quantile([r['nodes'] for r in rows],[.25,.5,.75])
        for group in range(4):
            selected = [r for r in rows if int(np.searchsorted(cuts,r['nodes'],side='left'))==group]
            totals = {key:sum(r[key] for r in selected) for key in
                ('nodes','multinode_nodes','time_eligible_positions','actual_edges','expected_edges')}
            n, d = totals['nodes'], totals['time_eligible_positions']
            result.append(dict(market=market,axis=axis,quartile=group+1,stock_days=len(selected),
                node_count_cuts=cuts.tolist(),**totals,multinode_fraction=totals['multinode_nodes']/n if n else None,
                actual_connection_rate=totals['actual_edges']/d if d else None,
                independent_size_connection_rate=totals['expected_edges']/d if d else None))
    return result


def distributions(records, arrays):
    result = []
    for market, axis in (('XSHG','Q'),('XSHE','Q'),('XSHE','S')):
        for board in ('all','main','growth'):
            selected = [r for r in records if r['market']==market and
                (board=='all' or r['code'].startswith(('688','30'))==(board=='growth'))]
            row = dict(market=market,axis=axis,board=board)
            for metric in ('length','span_ns','log_qty_std'):
                values = np.concatenate([arrays['__'.join((r['market'],r['date'],r['code']))+'__'+axis+'__'+metric]
                    for r in selected])
                values = values[np.isfinite(values)]
                if metric=='span_ns':
                    values = values/1e9
                row[metric] = dict(n=len(values),p50_p90_p99_max=np.quantile(values,[.5,.9,.99,1]).tolist() if len(values) else [])
            result.append(row)
    return result


def run(research):
    R = research
    started = time.perf_counter()
    checks.R = R
    checks.NODE_INPUTS = {}
    cohort, cohort_sha = R.frozen_cohort()
    if Counter(r['market'] for r in cohort['cohorts']) != {'XSHG':3,'XSHE':2}:
        raise ValueError('cohort market inventory differs')
    for market, limit in (('XSHG',72),('XSHE',16)):
        if sum(len(r['codes']) for r in cohort['cohorts'] if r['market']==market)>limit:
            raise ValueError('cluster cohort exceeds authorized stock-day bounds')
    pub = R.pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    baseline, sha = pub.read_json(Path(R.CONFIG['cohort_reference']).parent/'cluster-summary.json',with_sha256=True)
    if sha != R.CONFIG['cluster_reference_sha256']:
        raise ValueError('v1 reference SHA differs')
    rejected, sha = pub.read_json(R.CONFIG['rejected_cluster_reference'],with_sha256=True)
    if sha != R.CONFIG['rejected_cluster_sha256']:
        raise ValueError('historical mutual-best reference SHA differs')
    days = {(r['market'],r['date']):r for r in baseline['days']}
    records, timings, arrays, sources = [], [], {}, []
    for row in cohort['cohorts']:
        R.MARKET = row['market']
        checks.REFERENCE = {r['code']:r for r in days[(R.MARKET,row['date'])]['records']}
        read_at = time.perf_counter()
        if R.MARKET=='XSHG':
            _, source, paths, shared = R.read_sse_day(row['date'],clocks=True)
            prep = None
        else:
            tables, _, source = R.read_szse_day(row['date'])
            prep = R.prepare_szse_cluster_day(row['date'],tables,source)
        if source != row['source']:
            raise ValueError('input source differs from certified cohort')
        input_seconds = time.perf_counter()-read_at
        R.SOURCE_IDENTITY = source
        sources.append(dict(market=R.MARKET,date=R.DAY,source=source))
        R.pilot.PHASE = 'cluster-adjacent-'+R.MARKET+'-'+R.DAY
        rows, timing = R.pilot.checked_pool(checks.worker,row['codes'],workers=16)
        for record in rows:
            key = record['market'],record['date'],record['code']
            for axis, item in record.pop('node_inputs').items():
                checks.NODE_INPUTS[(*key,axis)] = item
            for name, value in record.pop('distribution_arrays').items():
                arrays['__'.join(key)+'__'+name] = value
        records.extend(rows)
        timings.append(dict(market=R.MARKET,date=R.DAY,input_seconds=input_seconds,preparation=prep,**timing))
        R.pilot.save(R.ROOT/f'cluster-adjacent-{R.MARKET}-{R.DAY}.json',dict(records=rows,timing=timings[-1],config_sha256=R.CONFIG_SHA))
        if R.MARKET=='XSHG':
            R.release_sse_day(paths,shared)
        else:
            R.a.common.TABLES={}; R.a.common.INDICES={}; R.a.common.CLOSURES=None; R.a.Q={}
            del tables
            R.a.reclaim_worker_memory()
    # Complete all invariants before interpreting the locality diagnostic.
    tasks = [(key,'consistency','',0) for key in reversed(list(checks.NODE_INPUTS))]
    R.pilot.PHASE = 'cluster-adjacent-reversed-stock-order'
    parallel, parallel_timing = R.a.pool_run(checks.node_job,tasks,budget=1200,max_workers=16)
    if parallel_timing['budget_incomplete'] or any(r['status']!='passed' for r in parallel):
        raise ValueError('G2 reverse-stock-order 16-worker check failed: '+str(parallel))
    heaviest = {}
    for key, item in checks.NODE_INPUTS.items():
        group = key[0],key[1],key[3]
        if group not in heaviest or len(item['nodes'])>len(checks.NODE_INPUTS[heaviest[group]]['nodes']):
            heaviest[group] = key
    serial = [checks.node_job((key,'consistency','',0)) for key in heaviest.values()]
    if any(r['status']!='passed' for r in serial):
        raise ValueError('G2 one-worker heavy-stock check failed: '+str(serial))
    historical = {(r['market'],r['date'],r['code']):r for r in rejected['records']}
    comparisons = {}
    for market, axis in (('XSHG','Q'),('XSHE','Q'),('XSHE','S')):
        selected = [r for r in records if r['market']==market]
        current = [r['reports'][axis] for r in selected]
        old = [historical[(r['market'],r['date'],r['code'])]['reports'][axis] for r in selected]
        correlations = {}
        for factor in checks.SCORERS:
            values = {'v1':[r['v1_aggregates'][factor]['share_count'] for r in current],
                'adjacent':[r['v2_aggregates'][factor]['share_count'] for r in current],
                'mutual_best':[r['v2_aggregates'][factor]['share_count'] for r in old]}
            correlations[factor] = {a+'__'+b:checks.rho(values[a],values[b])
                for a,b in (('v1','adjacent'),('v1','mutual_best'),('adjacent','mutual_best'))}
        comparisons[market+'_'+axis] = dict(rank_correlations=correlations,
            positive_f26_count_numerator=dict(v1=sum(r['v1_positive_count_numerator'] for r in current),
                adjacent=sum(r['g3']['positive_count_numerator'] for r in current),
                mutual_best=sum(r['g3']['positive_count_numerator'] for r in old)))
    g3 = checks.gate_rates(records)
    result = dict(revision=R.a.revision(),cohort_sha256=cohort_sha,config_sha256=R.CONFIG_SHA,
        g1=True,g2=dict(passed=True,reverse_stock_order=parallel,parallel_timing=parallel_timing,serial=serial),g3=g3,
        requires_window_truncation=not all(r['passed'] for r in g3.values()),
        records=records,distributions=distributions(records,arrays),quartiles=quartiles(records),comparisons=comparisons,
        timings=timings,sources=sources,compute_and_read_seconds=time.perf_counter()-started,doris_queries=0)
    R.pilot.save(R.ROOT/'cluster-adjacent-summary.json',result)
    checks.NODE_INPUTS={}
    return dict(stock_days=len(records),g1=True,g2=True,g3=all(r['passed'] for r in g3.values()),
        requires_window_truncation=result['requires_window_truncation'],doris_queries=0)
