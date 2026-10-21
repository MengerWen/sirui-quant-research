"""wenjie certified-cache acceptance: independent stock/engine tasks, fixed v6."""
from __future__ import annotations

import argparse
import ast
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import ExitStack
from dataclasses import replace
import json
import gc
import ctypes
import multiprocessing
import os
from pathlib import Path
import pickle
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

import run_sse_visible_substitution_acceptance as previous
from algobench.audits.server_inputs import write, sha
from algobench.audits.visible_factors import save_receipt
from algobench.formal_definition_versions import column_definition
from summarize_sse_substitution_acceptance_r2 import exact_equal, metrics

source, common = previous.source, previous.common
OLD = Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-substitution-acceptance-r2-20261021')
SMOKE = frozenset(('000725','300577','000001'))
HOT = None
START = 0.
REVISION = PRIOR_REVISION = ''


def stage_verified(path, expected, target):
    target.parent.mkdir(parents=True,exist_ok=True)
    if not target.exists():
        shutil.copyfile(path,target)
    if sha(target)!=expected:
        raise ValueError('STOP_CERTIFIED_CACHE_HASH_MISMATCH: '+str(path))
    return target


def cached_raw_loader(original):
    """Reuse the certified parser against identical local shard bytes."""
    def read(root,table,columns=None,codes=None):
        manifest = json.loads((Path(root)/(table+'-complete.json')).read_text())
        cached = HOT/'certified-inputs'
        def stage(item):
            result = dict(item)
            result['path'] = str(stage_verified(Path(item['path']),item['sha256'],cached/Path(item['path']).name))
            return result
        with ThreadPoolExecutor(max_workers=16) as pool:
            files = list(pool.map(stage,manifest['files']))
        write(cached/(table+'-complete.json'),dict(manifest,files=files))
        return original(cached,table,columns=columns,codes=codes)
    return read


def local_reference():
    header = previous.read_receipt(OLD/'full.json.gz')
    cached = HOT/'r2-reference'
    def stage(item):
        return stage_verified(OLD/item['path'],item['sha256'],cached/item['path'])
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(stage,header['record_shards']))
    stage_verified(OLD/'full.json.gz','8174191bef582f9894c1192992a3ac54b2ff13f232ed8fcd825498158e1f777b',cached/'full.json.gz')
    records = []
    for item in header['record_shards']:
        for row in previous.read_receipt(cached/item['path'])['records']:
            if row['status']=='completed':
                records.append(dict(code=row['code'],status=row['status'],
                    values={key:row['values'][key] for key in ('native','native_residual')},
                    timing={key:row['timing'][key] for key in ('native','px','act')}))
    return dict(header,records=records)


def dump(path, payload):
    temporary = path.with_suffix(path.suffix+'.tmp')
    with temporary.open('wb') as handle:
        pickle.dump(payload, handle, protocol=5)
    temporary.replace(path)


def load(path):
    with path.open('rb') as handle:
        return pickle.load(handle)


def prepare_stock(code):
    start, cpu = time.perf_counter(), time.process_time()
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.event_windows import canonicalize_event_block, split_event_windows
    from algobench.sse_visible_input import substitute_public_input
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.depth_match_factors import aggregate_depth_match
    saved = HOT/(code+'.prepared.json.gz')
    if saved.exists():
        result = previous.read_receipt(saved)
        if result.get('input_schema')!=2:
            data = load(HOT/(code+'.input.pkl'))
            result.update(compact_data(code,data))
            save_receipt(saved,result)
            (HOT/(code+'.input.pkl')).unlink()
        return result
    raw, events, plan, facts, baselines = source.stock_inputs(code)
    try:
        previous.validate_stock_day(raw, events, plan, source.REPLAY, common.DAY)
    except previous.UnavailableStockDay as error:
        return dict(code=code,status='unavailable',reason=str(error),evidence=error.evidence)
    windows = split_event_windows(canonicalize_event_block(events,window_spec=common.WINDOW))
    replay = build_formal_event_replay(windows, mode='fused',replay_options=source.REPLAY,replay_plan=plan)
    # MappingProxyType is process-local; all scientific frames remain unchanged.
    replay = SimpleNamespace(**{name:getattr(replay,name) for name in
        ('event_prestate','lifecycle','factor_window_id','factor_window_token','factor_window_spec_hash')},
        phase_seconds=dict(replay.phase_seconds))
    holder = replay.event_prestate.attrs.get('szse_post_state_frame')
    if holder is not None:
        holder.frame
    projection = project_depth_match_events(events,replay_plan=plan,replay_options=source.REPLAY)
    native_depth, native_diag = aggregate_depth_match(projection)
    public_depth, public_diag = common.public_depth_projection(projection,events,facts)
    public = {v:substitute_public_input(events,replay,facts,variant=v) for v in ('px','act')}
    portable_plan = replace(plan,
        orders={oid:SimpleNamespace(**row._asdict()) for oid,row in plan.orders.items()},
        classifications={oid:SimpleNamespace(**row._asdict()) for oid,row in plan.classifications.items()})
    payload = dict(events=events,plan=portable_plan,facts=facts,baselines=baselines,replay=replay,public=public,
        native_depth=native_depth,public_depth=public_depth,raw=raw if code in SMOKE else None)
    compact = compact_data(code,payload)
    result = dict(code=code,status='prepared',wall_seconds=time.perf_counter()-start,
        cpu_seconds=time.process_time()-cpu,native_orders=native_diag['N'],public_orders=public_diag['N'],**compact)
    save_receipt(saved,result)
    return result


def share(values, pure, mask=None):
    values = np.nan_to_num(np.asarray(values,float),nan=0.)
    mask = np.ones(len(values),bool) if mask is None else mask
    return dict(total_score=float(values[mask].sum()),pure_score=float(values[mask & pure].sum()),
        orders=int(mask.sum()),pure_orders=int((mask & pure).sum()))


def hidden_inputs(data, variant):
    from algobench.sse_visible_input import substitute_public_input
    from algobench.formal_impacts import build_market_impacts
    mutants = []
    baseline = build_market_impacts(data['public'][variant].event_prestate,public_order_behavior=True)
    for encoding in ((0.,'M'),(-987654321.,'UNPUBLISHED')):
        events,replay = previous.hidden_mutation(data['raw'],data['events'],data['replay'],data['facts'],encoding)
        changed = substitute_public_input(events,replay,data['facts'],variant=variant)
        previous.compare_public_tables(data['public'][variant],changed)
        recomputed = build_market_impacts(changed.event_prestate,public_order_behavior=True)
        pd.testing.assert_frame_equal(baseline,recomputed,check_exact=True)
        selected = changed.event_prestate.event_leg.isin(('order','cancel'))
        frame = changed.event_prestate.loc[selected,['action_order_id','seq','event_leg','qty_ahead_pre']].copy()
        frame.attrs = {}
        mutants.append(SimpleNamespace(event_prestate=frame))
    return mutants,[dict(kind='A_all_market_impact_columns',rows=len(baseline),passed=True) for _ in mutants]


def compact_data(code,data):
    """Each engine reads its own view; hidden checks retain only f16 numeric inputs."""
    native = {key:value for key,value in data.items() if key not in ('public','raw')}
    native['public'] = None
    paths = {}
    for variant in ('native','px','act'):
        if variant=='native':
            payload = native
        else:
            mutants,integrity = hidden_inputs(data,variant) if code in SMOKE else ([],[])
            payload = dict(public=data['public'][variant],facts=data['facts'],baselines=data['baselines'],
                public_depth=data['public_depth'],mutants=mutants,integrity=integrity,
                replay=SimpleNamespace(lifecycle=data['replay'].lifecycle[['order_id','submit_price_tick']].copy()))
        target = HOT/(code+'.'+variant+'.input.pkl')
        dump(target,payload)
        paths[variant] = dict(path=target.name,bytes=target.stat().st_size,sha256=sha(target))
    return dict(input_schema=2,input_files=paths,input_bytes=sum(row['bytes'] for row in paths.values()))


def release_task(function,*args):
    result = function(*args)
    gc.collect()
    ctypes.CDLL(None).malloc_trim(0)
    return result


def evaluate_stock(code, variant):
    begin, cpu = time.perf_counter(), time.process_time()
    saved = HOT/(code+'.'+variant+'.json.gz')
    if saved.exists():
        result = previous.read_receipt(saved)
        result.setdefault('execution_revision',PRIOR_REVISION)
        return result
    import algobench.formal_engine as engine
    import algobench.formal_structural_calibration as calibration
    import algobench.algorithm_purpose_factors as purposes
    from algobench.formal_impacts import build_market_impacts, _queue_dilution_arrays, queue_evidence
    data = load(HOT/(code+'.'+variant+'.input.pkl'))
    facts = data['facts']
    public = data['public']
    mutants = data.get('mutants',[])
    integrity = list(data.get('integrity',[]))
    branches, purpose_rows, f16_rows, f16_edges = [], [], [], []
    original_primitives, original_purposes = calibration.build_f16_priority_primitives, purposes._reduce_purposes_v2

    def f16_primitives(edges,cancel,orders):
        result = original_primitives(edges,cancel,orders)
        f16_edges.append(dict(cancel=edges.cancel_order_id.to_numpy(np.int64),
            replacement=edges.replacement_order_id.to_numpy(np.int64),
            directed=result.directed_price_ticks.copy(),old_ahead=result.old_ahead.copy(),
            new_ahead=result.new_ahead.copy(),base=edges.edge_score.to_numpy(float)))
        if public is not None:
            old_life = data['replay'].lifecycle.set_index('order_id')
            native_price = old_life.submit_price_tick.reindex(edges.replacement_order_id).to_numpy(float)
            replacement = edges.replacement_order_id.to_numpy()
            pure = np.isin(replacement, facts.index[~facts.has_add])
            px = facts.execution_price.reindex(replacement).to_numpy(float)
            f16_rows.append(dict(edges=len(edges),pure_edges=int(pure.sum()),
                same_pX=int((pure & (result.directed_price_ticks==0)).sum()),
                pure_pX_differs_native_price=int((pure & (px!=native_price)).sum())))
        for changed in mutants:
            frame = changed.event_prestate
            other = original_primitives(edges,frame.loc[frame.event_leg.eq('cancel')],
                frame.loc[frame.event_leg.eq('order')])
            for name in ('old_ahead','new_ahead','directed_price_ticks','queue_improvement_ratio'):
                if not exact_equal(getattr(result,name),getattr(other,name)).all():
                    raise AssertionError('f16 hidden-field primitive mismatch: '+name)
            integrity.append(dict(kind='f16_real_candidate_primitives',candidates=len(edges),passed=True))
        return result

    def purpose_reduce(aggregation,mechanisms,contributions,passive,aggressive,passive_valid,
            aggressive_valid,refill_valid,withdrawal_valid,states,telemetry,**kwargs):
        pure = np.isin(aggregation.order_id,facts.index[(facts.initial_quantity>0)&~facts.has_add])
        selected = dict(f99='p02_maker_refresh',f100='p03_maker_depletion_refill',f104='p07_stale_quote_refresh')
        for name,key in selected.items():
            purpose_rows.append(dict(member=name,branch=key,**share(contributions[key],pure,aggregation.count_base_mask)))
        joint = aggregation.count_base_mask & refill_valid & withdrawal_valid
        purpose_rows.append(dict(member='f132',branch='refill_component_joint_domain',
            **share(contributions['p03_maker_depletion_refill'],pure,joint)))
        return original_purposes(aggregation,mechanisms,contributions,passive,aggressive,passive_valid,
            aggressive_valid,refill_valid,withdrawal_valid,states,telemetry,**kwargs)

    with ExitStack() as stack:
        stack.enter_context(patch.object(calibration,'build_f16_priority_primitives',f16_primitives))
        if variant=='native':
            stack.enter_context(patch.object(engine,'build_formal_event_replay',lambda *a,**k:data['replay']))
            stack.enter_context(patch.object(purposes,'_reduce_purposes_v2',purpose_reduce))
            previous.branch_reductions(stack,facts,branches)
        values,capture,timing = common.evaluate(data['events'] if public is None else public.events,
            data['baselines'],data['plan'] if public is None else None,factor_input=public)
    if variant=='native':
        pure = np.isin(capture['ids'],facts.index[(facts.initial_quantity>0)&~facts.has_add])
        for member in ('f13_refresh_c','f33_bbofollow_c','f40_iceberg_c','f42_bq_own_targetrepair_c','f42_bq_opp_targetrepair_c'):
            if member in capture['scores']:
                purpose_rows.append(dict(member=member,branch='final_selected_order_score',**share(capture['scores'][member],pure)))
    depth = data['native_depth'] if variant=='native' else data['public_depth']
    vector = common.aligned_values({**values,**depth}).tolist()
    comparison = {name:capture[name] for name in ('ids','union','families')}
    comparison['f16_scores'] = {name:capture['scores'][name] for name in ('f16_queueimp_same_c','f16_frontkeep_c')}
    comparison['f16_edges'] = max(f16_edges,key=lambda row:len(row['cancel'])) if f16_edges else None
    dump(HOT/(code+'.'+variant+'.union.pkl'),comparison)
    p03 = None
    if code in SMOKE and variant=='native':
        frame = data['replay'].event_prestate
        evidence = queue_evidence(frame,data['plan'])
        immediate = evidence.event_leg.eq('order').to_numpy() & np.isin(evidence.action_order_id,
            facts.index[(facts.initial_quantity>0)&~facts.has_add])
        strength = _queue_dilution_arrays(evidence)[1]
        if np.any(strength[immediate]>0):
            raise AssertionError('immediate fills entered queue shock candidates')
        liquid = build_market_impacts(frame,liquidity_only=True,replay_plan=data['plan'])
        consumer = __import__('algobench.formal_real_data_calibration',fromlist=['StructuralCalibrationConsumer']).StructuralCalibrationConsumer(
            common.CONFIG,common.WINDOW,{})
        parameters = consumer.stock_day_parameters(common.DAY,code)
        depletions = calibration.p03_depletions(frame,market_impacts=liquid,
            theta_wall=parameters.theta_wall_seconds,theta_events=parameters.theta_events)
        p03 = dict(positive_samples=len(depletions),median=float(np.median(depletions)) if len(depletions) else None,
            immediate_orders=int(immediate.sum()),immediate_queue_candidates=int((strength[immediate]>0).sum()),
            theta_wall=parameters.theta_wall_seconds,theta_events=parameters.theta_events,
            path='StructuralCalibrationConsumer parameters -> build_market_impacts(liquidity_only=True) -> p03_depletions -> build_recovery_primitives')
    result = dict(code=code,variant=variant,status='completed',values=vector,timing=timing,
        execution_revision=REVISION,
        integrity=integrity,f16=f16_rows,branches=branches,purpose=purpose_rows,p03=p03,
        wall_seconds=time.perf_counter()-begin,cpu_seconds=time.process_time()-cpu,
        engine_started=begin-START,engine_finished=time.perf_counter()-START)
    save_receipt(HOT/(code+'.'+variant+'.json.gz'),result)
    return result


def union_comparison(code):
    a = load(HOT/(code+'.native.union.pkl'))
    result = {}
    for variant in ('px','act'):
        b = load(HOT/(code+'.'+variant+'.union.pkl'))
        index = pd.Index(a['ids']).get_indexer(b['ids'])
        if (index<0).any():
            raise ValueError('public union order identity lacks native reference')
        x,y = a['union'][index],b['union']
        fa,fb = a['families'][index],b['families']
        wa = np.where(fa.max(axis=1)>0,fa.argmax(axis=1),-1)
        wb = np.where(fb.max(axis=1)>0,fb.argmax(axis=1),-1)
        attribution = []
        def edges_by_cancel(payload):
            if payload is None:
                return {}
            return {int(oid):{key:value[i] for key,value in payload.items()} for i,oid in enumerate(payload['cancel'])}
        ea,eb = edges_by_cancel(a['f16_edges']),edges_by_cancel(b['f16_edges'])
        for member in a['f16_scores']:
            left,right = a['f16_scores'][member][index],b['f16_scores'][member]
            changed = ~exact_equal(left,right)
            totals = {}
            for pos in np.flatnonzero(changed):
                oid = int(b['ids'][pos])
                old,new = ea.get(oid),eb.get(oid)
                if old is None or new is None:
                    reason = 'candidate_domain_change'
                elif old['replacement']!=new['replacement']:
                    reason = 'candidate_replacement_change'
                elif (old['directed']==0)!=(new['directed']==0):
                    reason = 'deepest_execution_vs_native_limit_same_price'
                elif old['old_ahead']!=new['old_ahead'] or old['new_ahead']!=new['new_ahead']:
                    reason = 'queue_ahead_evidence_change'
                elif old['base']!=new['base']:
                    reason = 'candidate_kernel_or_quantity_change'
                else:
                    reason = 'downstream_matching_or_observability'
                value = totals.setdefault(reason,dict(changed_orders=0,absolute_score_difference=0.))
                value['changed_orders'] += 1
                if np.isfinite(left[pos]) and np.isfinite(right[pos]):
                    value['absolute_score_difference'] += abs(float(left[pos]-right[pos]))
            attribution.extend(dict(member=member,reason=reason,**value) for reason,value in totals.items())
        result[variant] = dict(n=len(x),x=float(x.sum()),y=float(y.sum()),xx=float(x@x),
            yy=float(y@y),xy=float(x@y),family_changed=int((wa!=wb).sum()),f16_attribution=attribution)
    return result


def cpu_sample():
    cgroup = next(line.split(':',2)[2].strip() for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0:'))
    root = Path('/sys/fs/cgroup')/cgroup.lstrip('/')
    fields = dict(line.split() for line in (root/'cpu.stat').read_text().splitlines())
    return dict(wall=time.perf_counter()-START,cpu_seconds=int(fields['usage_usec'])/1e6)


def main():
    global HOT,START,REVISION,PRIOR_REVISION
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--hot',type=Path,required=True)
    args = parser.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        parser.error('wenjie only')
    START = time.perf_counter()
    HOT = args.hot.resolve()
    if not str(HOT).startswith('/tmp/wenjie-open5m-queue-') or HOT.is_symlink():
        raise ValueError('requires a task-owned tmpfs path')
    HOT.mkdir(exist_ok=True)
    args.output.mkdir(parents=True,exist_ok=True)
    old = local_reference()
    if sha(OLD/'full.json.gz')!='8174191bef582f9894c1192992a3ac54b2ff13f232ed8fcd825498158e1f777b':
        raise ValueError('r2 reference receipt hash mismatch')
    with patch.object(common,'load_raw',cached_raw_loader(common.load_raw)):
        identity = common.prepare()
    common.ENGINE.config = replace(common.ENGINE.config,replay_options=source.REPLAY)
    identity.update(replay=source.REPLAY.metadata(),scientific_source_sha256=previous.scientific_source_identity())
    REVISION = identity['code_revision']
    if list(common.COLUMNS)!=list(old['identity']['columns']):
        raise ValueError('reference column identity mismatch')
    reference = {r['code']:r for r in old['records'] if r['status']=='completed' and r['code']!='302132'}
    costs = {c:{v:r['timing'][v]['cpu_seconds'] for v in ('native','px','act')} for c,r in reference.items()}
    codes = sorted(reference,key=lambda c:(-max(costs[c].values()),c))
    saved_identity = args.output/'identity.json.gz'
    if saved_identity.exists():
        prior = previous.read_receipt(saved_identity)['identity']
        PRIOR_REVISION = prior['code_revision']
        for key in ('sources','parameter_sha256','replay','scientific_source_sha256','columns'):
            if json.dumps(prior[key],sort_keys=True)!=json.dumps(identity[key],sort_keys=True):
                if key=='scientific_source_sha256' and registration_only_equivalent(PRIOR_REVISION,REVISION):
                    write(args.output/'resume-equivalence.json',dict(old=PRIOR_REVISION,new=REVISION,
                        reason='Only registration_rows changed in scientific source; executable numeric AST is identical',
                        old_scientific_source_sha256=prior[key],new_scientific_source_sha256=identity[key]))
                    continue
                raise ValueError('resume scientific identity mismatch: '+key)
    save_receipt(saved_identity,dict(identity=identity,prior_sha256=sha(OLD/'full.json.gz'),
        ordered_codes=codes,task_unit='stock_one_engine',workers=16,raw_queries=0,excluded=['302132']))
    samples,stop = [cpu_sample()],threading.Event()
    def sample():
        while not stop.wait(5):
            samples.append(cpu_sample())
    sampler = threading.Thread(target=sample,daemon=True)
    sampler.start()
    records = [previous.read_receipt(path) for path in HOT.glob('*.completed.json.gz')]
    for row in records:
        row.setdefault('execution_revisions',{variant:PRIOR_REVISION for variant in ('native','px','act')})
    done = {r['code'] for r in records}
    prepared,unavailable = [],[]
    variants = {}
    pending_codes = iter(c for c in codes if c not in done)
    compute_start = time.perf_counter()
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
        pending = {}
        def submit_prepare():
            code = next(pending_codes,None)
            if code is not None:
                pending[pool.submit(release_task,prepare_stock,code)] = ('prepare',code)
        for _ in range(16):
            submit_prepare()
        while pending:
            completed,_ = wait(pending,return_when=FIRST_COMPLETED)
            for future in completed:
                kind,code = pending.pop(future)
                result = future.result()
                if kind=='prepare':
                    if result['status']=='unavailable':
                        unavailable.append(result)
                        submit_prepare()
                        continue
                    prepared.append(result)
                    variants[code] = []
                    for variant in sorted(costs[code],key=lambda v:-costs[code][v]):
                        pending[pool.submit(release_task,evaluate_stock,code,variant)] = (variant,code)
                else:
                    variants[code].append(result)
                    if len(variants[code])==3:
                        rows = {r['variant']:r for r in variants.pop(code)}
                        union = union_comparison(code)
                        record = dict(code=code,status='completed',values={v:r['values'] for v,r in rows.items()},
                            execution_revisions={v:r.get('execution_revision',PRIOR_REVISION) for v,r in rows.items()},
                            timing={v:{k:r[k] for k in ('timing','wall_seconds','cpu_seconds','engine_started','engine_finished')} for v,r in rows.items()},
                            union=union,integrity={v:r['integrity'] for v,r in rows.items()},
                            f16={v:r['f16'] for v,r in rows.items()},branches=rows['native']['branches'],
                            purpose=rows['native']['purpose'],p03=rows['native']['p03'])
                        records.append(record)
                        save_receipt(HOT/(code+'.completed.json.gz'),record)
                        print(json.dumps(dict(code=code,completed=len(records),total=len(codes)),ensure_ascii=False),flush=True)
                        # These hot copies have completed their only consumers.
                        for path in HOT.glob(code+'.*'):
                            if not path.name.endswith('.completed.json.gz'):
                                path.unlink()
                        submit_prepare()
    stop.set()
    sampler.join()
    samples.append(cpu_sample())
    receipt = dict(identity=identity,records=sorted(records,key=lambda r:r['code']),prepared=prepared,
        unavailable=unavailable,wall_seconds=time.perf_counter()-START,compute_seconds=time.perf_counter()-compute_start,
        cpu_samples=samples,engine_runs=3*len(records),prior_receipt=str(OLD/'full.json.gz'))
    previous.save_acceptance_receipt(args.output/'full.json.gz',receipt)
    summarize(receipt,reference,args.output)
    write(args.output/'resources.json',dict(wall_seconds=receipt['wall_seconds'],compute_seconds=receipt['compute_seconds'],
        cpu_samples=samples,task_unit='stock_one_engine',engine_runs=receipt['engine_runs'],prepared=prepared,
        hot_remaining=[str(p) for p in HOT.iterdir()]))
    return 0


def registration_only_equivalent(before,after):
    scopes = ['因子/algobench/src','因子/algobench/configs','lv2_snapshot_workspace/src',
        'scripts/run_sse_visible_substitution_acceptance.py','scripts/run_sse_visible_v3_acceptance.py',
        'scripts/run_sse_visible_substitution.py','scripts/sse_visible_acceptance_diagnostics.py']
    allowed = '因子/algobench/src/algobench/sse_visible_v3.py'
    # Git may quote non-ASCII paths unless explicitly disabled.
    changed = subprocess.check_output(['git','-c','core.quotepath=false','diff','--name-only',before,after,'--',*scopes],text=True).splitlines()
    if changed!=[allowed]:
        return False
    def numeric(revision):
        source_text = subprocess.check_output(['git','show',revision+':'+allowed],text=True)
        tree = ast.parse(source_text)
        tree.body = [node for node in tree.body if not isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) or node.name!='registration_rows']
        return ast.dump(tree,include_attributes=False)
    return numeric(before)==numeric(after)


def summarize(receipt,reference,output):
    columns = common.COLUMNS
    records = receipt['records']
    dm = json.loads((OLD/'delivery/dm-domain.json').read_text())
    dm = {r['code']:r['matched_native'] for r in dm['records']}
    diffs,comparisons,registered = [],[],[]
    class12 = set(common.INVENTORY.loc[common.INVENTORY.recommended_class.isin((1,2)),'column'])
    codes = [r['code'] for r in records]
    for pos,column in enumerate(columns):
        affected = column_definition(column)
        x = np.array([r['values']['native'][pos] for r in records],float)
        target = []
        for r in records:
            old = reference[r['code']]
            expected = old['values']['native_residual' if affected=='resting-residual-queue-v2' else 'native'][pos]
            if affected=='v6-economic-order-domain-v2' and r['code'] in dm:
                expected = dm[r['code']][column]
            target.append(expected)
        equal = exact_equal(x,target)
        for index in np.flatnonzero(~equal):
            diffs.append(dict(code=codes[index],column=column,actual=x[index],expected=target[index],check='native_reference'))
        for variant in ('px','act'):
            y = np.array([r['values'][variant][pos] for r in records],float)
            comparisons.append(dict(column=column,variant=variant,affected_definition=affected,**metrics(x,y,codes)))
            if column in class12:
                for index in np.flatnonzero(~exact_equal(x,y)):
                    diffs.append(dict(code=codes[index],column=column,actual=y[index],expected=x[index],check='class12_'+variant))
        if affected:
            registered.append(dict(column=column,old_identity=column+'@'+('submission-queue-v1' if affected.startswith('resting') else 'all-submissions-domain-v1'),
                new_identity=column+'@'+affected,reference_passed=bool(equal.all())))
    pd.DataFrame(comparisons).to_csv(output/'source-comparisons.csv',index=False)
    pd.DataFrame(registered).to_csv(output/'szse-definition-identities.csv',index=False)
    pd.DataFrame(diffs,columns=['code','column','actual','expected','check']).to_csv(output/'mismatches.csv',index=False)
    union = {}
    for variant in ('px','act'):
        sums = {k:sum(r['union'][variant][k] for r in records) for k in ('n','x','y','xx','yy','xy','family_changed')}
        n,x,y,xx,yy,xy = (sums[k] for k in ('n','x','y','xx','yy','xy'))
        d = (n*xx-x*x)*(n*yy-y*y)
        union[variant] = dict(orders=n,correlation=(n*xy-x*y)/np.sqrt(d) if d>0 else None,
            family_winner_changed=sums['family_changed'],family_winner_changed_share=sums['family_changed']/n)
    contributions = {}
    f16_attribution = {}
    for r in records:
        for variant in ('px','act'):
            for row in r['union'][variant]['f16_attribution']:
                key = (variant,row['member'],row['reason'])
                target = f16_attribution.setdefault(key,dict(changed_orders=0,absolute_score_difference=0.))
                for field in target:
                    target[field] += row[field]
        for row in r['purpose']+r['branches']:
            key = (row['member'],row['branch'])
            item = contributions.setdefault(key,dict(total_score=0.,pure_score=0.,orders=0,pure_orders=0))
            for field in item:
                item[field] += row.get(field, row.get('rows' if field=='orders' else 'pure_rows',0))
    pd.DataFrame([dict(member=k[0],branch=k[1],pure_score_share=v['pure_score']/v['total_score'] if v['total_score'] else None,**v)
        for k,v in contributions.items()]).to_csv(output/'native-immediate-contributions.csv',index=False)
    pd.DataFrame([dict(variant=k[0],member=k[1],reason=k[2],**v) for k,v in f16_attribution.items()]).to_csv(output/'f16-attribution.csv',index=False)
    write(output/'p03.json',dict(records=[dict(code=r['code'],**r['p03']) for r in records if r['p03']]))
    write(output/'summary.json',dict(available=len(records),unavailable=receipt['unavailable'],reference_mismatches=len(diffs),
        class12_columns=len(class12),union=union,wall_seconds=receipt['wall_seconds'],engine_runs=receipt['engine_runs'],
        definition_counts=pd.Series([r['new_identity'].split('@')[-1] for r in registered]).value_counts().to_dict(),
        three_stock_integrity={r['code']:r['integrity'] for r in records if r['code'] in SMOKE}))
    if diffs:
        raise AssertionError('reference mismatches: '+str(len(diffs)))


def summarize_saved(output,hot):
    """Reconcile saved vectors without constructing any engine or replay."""
    global HOT
    HOT = Path(hot)
    receipt = previous.read_acceptance_receipt(Path(output)/'full.json.gz')
    common.COLUMNS = tuple(receipt['identity']['columns'])
    common.INVENTORY = pd.read_csv(common.ROOT/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    reference = {row['code']:row for row in local_reference()['records']}
    summarize(receipt,reference,Path(output))


if __name__=='__main__':
    raise SystemExit(main())
