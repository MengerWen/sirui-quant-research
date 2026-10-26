"""冻结 cohort 上复用正式节点、评分和归约，执行 v2 方法验收。"""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import time
import traceback

import numpy as np
import pandas as pd

from algobench.formal_aggregation import factor_observability
from algobench.formal_chains import regroup_aggressive_clusters,aggressive_observation_spec
from algobench.formal_engine import SharedArtifacts
from algobench.formal_scorers import score_aggressive_burst,score_child_execution_sequence,_cluster_horizon_anchors
from algobench.formal_scoring_workspace import ScoringWorkspace,cluster_cache_key
from sse_cluster_diagnostics import analyze_input,cluster_arguments

R=None
REFERENCE={}
NODE_INPUTS={}
SCORERS={'f26':score_aggressive_burst,'f27':score_child_execution_sequence}


def specification(factor='f26'):
    return factor + ('_adjacent_v2' if R is not None and getattr(R,'STAGE',None) == 'cluster-adjacent' else '_default_v2')


def arguments(params):
    from algobench.formal_chains import aggressive_cluster_schema
    return {**cluster_arguments(params),'schema_version':aggressive_cluster_schema(specification())}


def edges(artifact):
    return {(int(a),int(b)) for members in artifact.clusters.order_ids for a,b in zip(members,members[1:])}


def frame_hash(frame):
    return hashlib.sha256(pd.util.hash_pandas_object(frame,index=True).to_numpy(np.uint64).tobytes()).hexdigest()


def score_nodes(nodes,params,window,*,only_f26=False):
    artifact=regroup_aggressive_clusters(nodes,**arguments(params))
    if nodes.empty:
        return artifact,{factor:(np.empty(0),np.empty(0,dtype=bool)) for factor in SCORERS if not only_f26 or factor=='f26'}
    life=nodes[['order_id','submit_ts']].copy()
    shared=SharedArtifacts(code=str(nodes.code.iloc[0]),date=str(nodes.date.iloc[0]),lifecycle=life,
        event_prestate=pd.DataFrame(),order_prestate=pd.DataFrame(),pair_candidates=None)
    horizon=aggressive_observation_spec(specification(),params)
    output={}
    with ScoringWorkspace().activate() as workspace:
        workspace.store('cluster',cluster_cache_key(params, specification_id=specification()),artifact)
        for name,scorer in SCORERS.items():
            if only_f26 and name!='f26':
                continue
            value=scorer(shared,params,specification_id=specification(name))
            values=value.scores.reindex(life.order_id).to_numpy(float)
            observed=factor_observability(value.horizon_anchors.reindex(life.order_id),horizon,window_spec=window).to_numpy(bool)
            output[name]=(values,observed)
    return artifact,output


def rho(left,right):
    left,right=np.asarray(left,float),np.asarray(right,float)
    valid=np.isfinite(left)&np.isfinite(right)
    x,y=pd.Series(left[valid]).rank().to_numpy(),pd.Series(right[valid]).rank().to_numpy()
    return float(np.corrcoef(x,y)[0,1]) if len(x)>1 and x.std()>0 and y.std()>0 else None


def summarize_value(value,source,complete,window,kernels,constants,expected):
    old=analyze_input(value,kernels=kernels,constants=constants,window_spec=window,initial_complete=complete,
        source=source,include_sensitivity=False,retain_context=True)
    baseline=old['report']['variants']['baseline']
    for key in ('nodes','clusters','native_qualification','extended_qualification'):
        if baseline[key]!=expected['variants']['baseline'][key]:
            raise ValueError('G1 v1 count differs: '+key)
    for factor in SCORERS:
        if R.pilot.cleaned(baseline['factors'][factor]['native'])!=expected['variants']['baseline']['factors'][factor]['native']:
            raise ValueError('G1 v1 aggregate differs: '+factor)
    shared,context,coverage,old_artifact,params=old.pop('scoring_context')
    params=replace(params,matching='match_na' if getattr(R,'STAGE',None)=='cluster-adjacent' else 'match_mutual_best')
    current=regroup_aggressive_clusters(old_artifact.nodes,**arguments(params))
    reversed_artifact=regroup_aggressive_clusters(old_artifact.nodes.iloc[::-1],**arguments(params))
    pd.testing.assert_frame_equal(current.nodes,reversed_artifact.nodes,check_exact=True)
    pd.testing.assert_frame_equal(current.clusters,reversed_artifact.clusters,check_exact=True)
    pairs=edges(current)
    if len({a for a,b in pairs})!=len(pairs) or len({b for a,b in pairs})!=len(pairs):
        raise ValueError('G2 duplicate incoming or outgoing cluster edge')
    first=current.nodes.set_index('order_id').aggressive_first_seq
    if any((int(first[b]),b)<=(int(first[a]),a) for a,b in pairs):
        raise ValueError('G2 path is not strictly ordered')
    horizon=aggressive_observation_spec(specification(),params)
    anchors=_cluster_horizon_anchors(shared,current).reindex(context.order_id)
    observed=factor_observability(anchors,horizon,window_spec=window).to_numpy(bool)
    base=context.lifecycle_quality_mask&context.count_base_mask
    node_positions=pd.Index(context.order_id).get_indexer(current.nodes.order_id)
    if (node_positions<0).any():
        raise ValueError('cluster node outside formal order population')
    vectors={};aggregates={};g3={}
    with ScoringWorkspace().activate() as workspace:
        workspace.store('cluster',cluster_cache_key(params, specification_id=specification()),current)
        for factor,scorer in SCORERS.items():
            output=scorer(shared,params,specification_id=specification(factor))
            score=output.scores.reindex(context.order_id).to_numpy(float)
            aggregates[factor]=context.reduce_aligned(score,horizon_observable_mask=observed,coverage_thresholds=coverage).as_dict()
            vectors[factor]=score[node_positions]
            if factor=='f26':
                positive=base&np.isfinite(score)&(score>0)
                g3=dict(nodes=len(current.nodes),censored_nodes=int((~observed[node_positions]).sum()),
                    positive_count_numerator=float(score[positive].sum()),
                    censored_positive_count_numerator=float(score[positive&~observed].sum()))
    span=(pd.to_datetime(current.clusters.cluster_end_ts)-pd.to_datetime(current.clusters.cluster_start_ts)).to_numpy(dtype='timedelta64[ns]').view(np.int64)
    q=current.nodes.set_index('order_id').submit_qty
    logstd=np.asarray([np.std(np.log(q.reindex(members).to_numpy(float)),ddof=0) if len(members) else np.nan
        for members in current.clusters.order_ids],float)
    real={}
    for side in ('B','S'):
        selected=current.nodes.side.eq(side).to_numpy()
        counts=current.clusters.loc[current.clusters.side.eq(side),'node_count'].to_numpy(int)
        real[side]=dict(nodes=int(selected.sum()),multinode_fraction=float(counts[counts>=2].sum()/selected.sum()) if selected.any() else 0.,
            positive_count_numerator=float(vectors['f26'][selected&base[node_positions]&observed[node_positions]&np.isfinite(vectors['f26'])].sum()))
    node_input=dict(nodes=old_artifact.nodes,params=params,window=window,eligible=base[node_positions],
        node_ids=current.nodes.order_id.to_numpy(np.int64),real=real,
        expected_nodes_hash=frame_hash(current.nodes),expected_clusters_hash=frame_hash(current.clusters),
        expected_f26=vectors['f26'],expected_f27=vectors['f27'],expected_edges=pairs)
    v1_score=old['vectors']['baseline__f26__score']
    v1_positive=base & np.isfinite(v1_score) & (v1_score>0)
    report=dict(v1_positive_count_numerator=float(v1_score[v1_positive].sum()),v1={k:baseline[k] for k in ('nodes','clusters','native_qualification','extended_qualification')},
        v1_aggregates={k:baseline['factors'][k]['native'] for k in SCORERS},v2_aggregates=aggregates,g3=g3,
        v2_clusters=len(current.clusters),v2_edges=len(pairs),reverse_order_exact=True,
        base_identity=dict(nodes_sha256=frame_hash(current.nodes),clusters_sha256=frame_hash(current.clusters)),real=real)
    if getattr(R,'STAGE',None)=='cluster-adjacent':
        from pre_factor_adjacent_checks import adjacent_diagnostics
        report['adjacent_diagnostics']=adjacent_diagnostics(current)
    distributions=dict(length=current.clusters.node_count.to_numpy(np.int32),span_ns=span,log_qty_std=logstd)
    return report,node_input,distributions


def worker(code):
    start,cpu=time.perf_counter(),time.process_time()
    try:
        if R.MARKET=='XSHG':
            value,diagnostic=R.public_input(code,projection=False)
            complete=pd.Series(True,index=pd.Index(value.lifecycle.order_id,name='order_id'))
            values={'Q':value};window=R.pilot.SPEC;channel=int(value.lifecycle.channel_no.iloc[0])
        else:
            s,_,q,_,_,facts,_,_,_,diagnostic=R.a.loop_inputs(code)
            values={'S':s,'Q':q};complete=facts.complete;window=R.a.common.WINDOW;channel=int(s.lifecycle.channel_no.iloc[0])
        reports={};inputs={};arrays={}
        kernels=R.CONFIG['sse_reference' if R.MARKET=='XSHG' else 'szse_reference']['parameters']
        for axis,value in values.items():
            source=R.observation_source(value,axis=axis,channel=channel,diagnostic=diagnostic)
            report,inputs[axis],distributions=summarize_value(value,source,complete,window,kernels,
                R.CONFIG['definition_constants'],REFERENCE[code]['reports'][axis])
            reports[axis]=report
            arrays.update({axis+'__'+name:array for name,array in distributions.items()})
        result=dict(code=code,status='passed',market=R.MARKET,date=R.DAY,reports=reports,
            node_inputs=inputs,distribution_arrays=arrays)
    except Exception as error:
        result=dict(code=code,status='error',error=str(error),traceback=traceback.format_exc(limit=12))
    result.update(worker_seconds=time.perf_counter()-start,cpu_seconds=time.process_time()-cpu)
    return result


def node_job(task):
    key,kind,side,number=task
    item=NODE_INPUTS[key]
    start,cpu=time.perf_counter(),time.process_time()
    try:
        params=item['params'];nodes=item['nodes']
        if kind=='permutation':
            nodes=nodes.loc[nodes.side.eq(side)].copy()
            seed=int.from_bytes(hashlib.sha256(f'{key[1]}|{key[2]}|{side}|{number}'.encode()).digest()[:8],'big')
            rng=np.random.default_rng(seed)
            nodes['submit_qty']=rng.permutation(nodes.submit_qty.to_numpy())
            artifact,values=score_nodes(nodes,params,item['window'],only_f26=True)
            ids=pd.Index(item['node_ids']).get_indexer(nodes.order_id)
            score,observed=values['f26'];eligible=item['eligible'][ids]
            counts=artifact.clusters.node_count.to_numpy(int)
            result=dict(multinode_fraction=float(counts[counts>=2].sum()/len(nodes)) if len(nodes) else 0.,
                positive_count_numerator=float(score[eligible&observed&np.isfinite(score)].sum()),seed=seed)
        else:
            if kind=='sensitivity':
                params=replace(params,**{side:getattr(params,side)*number})
            artifact,values=score_nodes(nodes,params,item['window'])
            new_edges=edges(artifact);old_edges=item['expected_edges']
            result=dict(edge_symmetric_difference=len(new_edges^old_edges),matched_edges=len(new_edges),
                ranks={factor:rho(item['expected_'+factor],value[0]) for factor,value in values.items()})
            if kind=='consistency':
                if (frame_hash(artifact.nodes)!=item['expected_nodes_hash'] or frame_hash(artifact.clusters)!=item['expected_clusters_hash']
                        or any(not np.array_equal(values[f][0],item['expected_'+f],equal_nan=True) for f in SCORERS)):
                    raise ValueError('G2 one-worker and sixteen-worker results differ')
                result['exact']=True
        result.update(code='|'.join(key),status='passed',task=list(task),wall_seconds=time.perf_counter()-start,
            cpu_seconds=time.process_time()-cpu)
        return result
    except Exception as error:
        return dict(code='|'.join(key),status='error',error=str(error),task=list(task),traceback=traceback.format_exc(limit=8))


def gate_rates(records):
    totals={}
    for record in records:
        for axis,report in record['reports'].items():
            key=record['market']+'_'+axis
            bucket=totals.setdefault(key,dict(nodes=0,censored_nodes=0,positive_count_numerator=0.,censored_positive_count_numerator=0.))
            for name,value in report['g3'].items():
                bucket[name]+=value
    for bucket in totals.values():
        bucket['censored_node_fraction']=bucket['censored_nodes']/bucket['nodes'] if bucket['nodes'] else 0.
        bucket['censored_positive_numerator_fraction']=(bucket['censored_positive_count_numerator']/bucket['positive_count_numerator']
            if bucket['positive_count_numerator'] else 0.)
        bucket['passed']=bucket['censored_node_fraction']<=.10 and bucket['censored_positive_numerator_fraction']<=.10
    return totals


def run_cluster_v2(research):
    global R,REFERENCE,NODE_INPUTS
    R=research;NODE_INPUTS={}
    cohort,cohort_sha=R.frozen_cohort()
    publication=R.pilot.ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    original=Path(R.CONFIG['cohort_reference']).parent
    baseline,baseline_sha=publication.read_json(original/'cluster-summary.json',with_sha256=True)
    if baseline_sha!=R.CONFIG['cluster_reference_sha256']:
        raise ValueError('G1 baseline summary identity differs')
    baseline_days={(row['market'],row['date']):row for row in baseline['days']}
    records=[];timings=[];distribution_arrays={};sources=[]
    for row in cohort['cohorts']:
        R.MARKET=row['market']
        previous=baseline_days[(R.MARKET,row['date'])]
        REFERENCE={record['code']:record for record in previous['records']}
        if R.MARKET=='XSHG':
            _,source,paths,shared=R.read_sse_day(row['date'],clocks=True)
            prep=None
        else:
            tables,_,source=R.read_szse_day(row['date'])
            prep=R.prepare_szse_cluster_day(row['date'],tables,source)
        if source!=row['source']:
            raise ValueError('cluster-v2 source differs from frozen cohort')
        R.SOURCE_IDENTITY=source;sources.append(dict(market=R.MARKET,date=R.DAY,source=source))
        R.pilot.PHASE='cluster-v2-'+R.MARKET+'-'+R.DAY
        rows,timing=R.pilot.checked_pool(worker,row['codes'],workers=16)
        for record in rows:
            key=(record['market'],record['date'],record['code'])
            for axis,item in record.pop('node_inputs').items():
                NODE_INPUTS[(*key,axis)]=item
            for name,value in record.pop('distribution_arrays').items():
                distribution_arrays['__'.join(key)+'__'+name]=value
        records.extend(rows);timings.append(dict(market=R.MARKET,date=R.DAY,preparation=prep,**timing))
        R.pilot.save(R.ROOT/f'cluster-v2-{R.MARKET}-{R.DAY}.json',dict(records=rows,timing=timing,config_sha256=R.CONFIG_SHA))
        if R.MARKET=='XSHG':
            R.release_sse_day(paths,shared)
        else:
            R.a.common.TABLES={};R.a.common.INDICES={};R.a.common.CLOSURES=None;R.a.Q={};del tables
            R.a.reclaim_worker_memory()
    gates=gate_rates(records)
    totals={key:sum(report['v1'][key] for record in records for axis,report in record['reports'].items()
                    if record['market']=='XSHG' or axis=='Q') for key in ('nodes','clusters','native_qualification','extended_qualification')}
    R.pilot.save(R.ROOT/'cluster-v2-gates.json',dict(g1=True,g2_reverse_order=True,g3=gates,totals=totals,
        records=records,timings=timings,cohort_sha256=cohort_sha,config_sha256=R.CONFIG_SHA,revision=R.a.revision(),doris_queries=0))
    if not all(gate['passed'] for gate in gates.values()):
        raise ValueError('G3 locality gate failed; method and thresholds must not be adjusted')
    # 纯节点阶段释放原始输入后统一调度，每个置换/扰动是独立任务，不嵌套开进程。
    tasks=[]
    for key,item in sorted(NODE_INPUTS.items(),key=lambda pair:-len(pair[1]['nodes'])):
        tasks.extend((key,'sensitivity',scale,multiplier) for scale in ('theta_wall_seconds','theta_events','theta_qty') for multiplier in (.95,1.05))
        tasks.extend((key,'permutation',side,k) for side in ('B','S') if item['nodes'].side.eq(side).any() for k in range(20))
    R.pilot.PHASE='cluster-v2-node-diagnostics'
    # pool_run 的股票代码字段只用于调度；真实任务标识放入 task 元组。
    output,node_timing=R.a.pool_run(node_job,tasks,budget=3600,max_workers=16)
    if node_timing['budget_incomplete'] or any(row['status']!='passed' for row in output):
        R.pilot.save(R.ROOT/'cluster-v2-node-failures.json',dict(records=output,timing=node_timing))
        raise ValueError('node diagnostics did not complete')
    heaviest={}
    for key,item in NODE_INPUTS.items():
        group=(key[0],key[1],key[3])
        if group not in heaviest or len(item['nodes'])>len(NODE_INPUTS[heaviest[group]]['nodes']):
            heaviest[group]=key
    serial=[node_job((key,'consistency','',0)) for key in heaviest.values()]
    if any(row['status']!='passed' for row in serial):
        raise ValueError('G2 serial representative differs')
    local=R.HOT/'cluster-v2-distributions.npz'
    np.savez_compressed(local,**distribution_arrays)
    if local.stat().st_size>R.CONFIG['diagnostics_max_bytes']:
        raise ValueError('cluster distributions exceed diagnostic budget')
    target=R.ROOT/local.name
    sha=R.pilot.publish_file(local,target,object_publication=publication,prepare_parent=False)
    if publication.readback_sha256(target)!=sha:
        raise ValueError('cluster distribution persistent readback differs')
    restored=R.HOT/'restored-cluster-v2-distributions.npz'
    publication.stage_verified(target,restored,expected_sha256=sha,maximum_bytes=local.stat().st_size)
    with np.load(restored,allow_pickle=False) as stored:
        if set(stored.files)!=set(distribution_arrays) or any(not np.array_equal(stored[k],v,equal_nan=True) for k,v in distribution_arrays.items()):
            raise ValueError('cluster distribution semantic restore differs')
    restored.unlink()
    # 数值分布仅包含链长、跨度和数量离散程度；不保存节点或生命周期正文。
    distributions=[]
    for market,axis in ((m,a) for m in ('XSHG','XSHE') for a in ('Q','S')):
        for board in ('main','growth'):
            selected=[record for record in records if record['market']==market and
                (record['code'].startswith(('688','30')))==(board=='growth') and axis in record['reports']]
            if not selected:
                continue
            item=dict(market=market,axis=axis,board=board)
            for metric in ('length','span_ns','log_qty_std'):
                values=np.concatenate([distribution_arrays['__'.join((r['market'],r['date'],r['code']))+'__'+axis+'__'+metric] for r in selected])
                item[metric]=dict(n=len(values),quantiles=np.quantile(values,[0,.25,.5,.75,.9,.99,1]).tolist() if len(values) else [])
            distributions.append(item)
    correlations={}
    for key in gates:
        market,axis=key.split('_')
        selected=[r['reports'][axis] for r in records if r['market']==market]
        correlations[key]={factor:{metric:rho([r['v1_aggregates'][factor][metric] for r in selected],
            [r['v2_aggregates'][factor][metric] for r in selected]) for metric in selected[0]['v1_aggregates'][factor]
            if isinstance(selected[0]['v1_aggregates'][factor][metric],(float,int))} for factor in SCORERS}
    null_comparisons=[]
    for key,item in NODE_INPUTS.items():
        for side,real in item['real'].items():
            samples=[row for row in output if tuple(row['task'][0])==key and row['task'][1:3]==['permutation',side]]
            if not samples:
                continue
            comparison=dict(market=key[0],date=key[1],code=key[2],axis=key[3],side=side,permutations=len(samples),real=real)
            for metric in ('multinode_fraction','positive_count_numerator'):
                comparison[metric]=dict(null_mean=float(np.mean([row[metric] for row in samples])),
                    real_minus_null_mean=float(real[metric]-np.mean([row[metric] for row in samples])))
            null_comparisons.append(comparison)
    result=dict(schema_version='pre-factor-cluster-v2-checks-v1',revision=R.a.revision(),config_sha256=R.CONFIG_SHA,
        cohort_sha256=cohort_sha,g1=True,g2=dict(reverse_order=True,serial_heavy_representatives=serial),g3=gates,
        records=records,diagnostics=output,null_comparisons=null_comparisons,distributions=distributions,v1_v2_stock_day_rank_correlation=correlations,
        timings=timings,node_diagnostic_timing=node_timing,sources=sources,
        distribution_artifact=dict(path=str(target),sha256=sha,bytes=local.stat().st_size),
        null_seed='sha256(date|code|side|k)[:8], unsigned big-endian',doris_queries=0)
    R.pilot.save(R.ROOT/'cluster-v2-summary.json',result)
    local.unlink();NODE_INPUTS={}
    return dict(stock_days=len(records),g1=True,g2=True,g3=True,doris_queries=0)
