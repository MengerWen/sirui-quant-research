"""复用正式节点、评分和归约的 f26/f27 有界诊断。"""
from dataclasses import asdict,replace
import math

import numpy as np
import pandas as pd

from algobench.formal_aggregation import AggregationContext,CoverageThresholds,HorizonSpec,factor_observability
from algobench.formal_chains import build_aggressive_clusters,regroup_aggressive_clusters
from algobench.formal_cluster_observation import cluster_observation_certificates
from algobench.formal_engine import ScoreParameters,SharedArtifacts
from algobench.formal_scorers import score_aggressive_burst,score_child_execution_sequence,_cluster_horizon_anchors
from algobench.formal_scoring_workspace import ScoringWorkspace,cluster_cache_key


VARIANTS={'baseline':(1.,1.),'wall_minus':(.95,1.),'wall_plus':(1.05,1.),
          'event_minus':(1.,.95),'event_plus':(1.,1.05)}
SCORERS={'f26':score_aggressive_burst,'f27':score_child_execution_sequence}


def cluster_arguments(params):
    return dict(schema_version='aggressive_cluster_v1',**{key:getattr(params,key) for key in (
        'theta_wall_seconds','theta_events','theta_qty','p','c_depth_consumption','c_state_response_ratio')})


def explicit_parameters(kernels,constants):
    return ScoreParameters(theta_wall_seconds=kernels['theta_wall_seconds'],theta_events=kernels['theta_events'],
        theta_qty=kernels['theta_qty'],theta_price=kernels['theta_price_ticks'],theta_bbo_ticks=kernels['theta_bbo_ticks'],
        theta_marketability_ticks=kernels['theta_marketability_ticks'],p=constants['p'],
        theta_chain_length=constants['theta_chain_length'],c_depth_consumption=constants['c_depth_consumption'],
        c_state_response_ratio=constants['c_state_response_ratio'],contract_version=2,
        sequence='seq_both',matching='match_na',calibration='calib_na')


def edge_margins(artifact,params):
    multiplier=(-math.log(.01))**(1/params.p)
    rows=[]
    for _,group in artifact.nodes.groupby('side',sort=True):
        nodes=list(group.sort_values(['aggressive_first_seq','order_id'],kind='stable').itertuples(index=False))
        for old,new in zip(nodes,nodes[1:]):
            wall=max((new.aggressive_first_ts-old.aggressive_first_ts).total_seconds(),0.)
            event=max(int(new.aggressive_first_seq)-int(old.aggressive_first_seq)-1,0)
            rows.append(dict(old_order_id=int(old.order_id),new_order_id=int(new.order_id),
                wall_margin=params.theta_wall_seconds*multiplier-wall,
                event_margin=params.theta_events*multiplier-event,connected=old.cluster_id==new.cluster_id))
    return pd.DataFrame(rows,columns=('old_order_id','new_order_id','wall_margin','event_margin','connected'))


def distribution(values):
    values=np.asarray(values,float);finite=values[np.isfinite(values)]
    return dict(n=len(values),finite=len(finite),zero=int((finite==0).sum()),positive=int((finite>0).sum()),
        maximum=float(finite.max()) if len(finite) else None,
        p99=float(np.quantile(finite,.99)) if len(finite) else None)


def compare_vectors(left,right,left_mask,right_mask,ids):
    """使用订单身份及平均秩；top decile 并列按整数订单 ID。"""
    left=np.asarray(left,float);right=np.asarray(right,float)
    lm=np.asarray(left_mask,bool)&np.isfinite(left)
    rm=np.asarray(right_mask,bool)&np.isfinite(right)
    common=lm&rm
    x,y=left[common],right[common]
    rho=None;overlap=None
    if len(x)>1:
        rx=pd.Series(x).rank(method='average').to_numpy()
        ry=pd.Series(y).rank(method='average').to_numpy()
        if rx.std()>0 and ry.std()>0: rho=float(np.corrcoef(rx,ry)[0,1])
        count=max(1,math.ceil(len(x)*.1));axis=np.asarray(ids)[common]
        topx=set(np.lexsort((axis,-x))[:count]);topy=set(np.lexsort((axis,-y))[:count])
        overlap=len(topx&topy)/count
    state_left=np.where(~lm,2,np.where(left>0,1,0))
    state_right=np.where(~rm,2,np.where(right>0,1,0))
    transitions=np.bincount(state_left*3+state_right,minlength=9).reshape(3,3)
    return dict(left_orders=int(lm.sum()),right_orders=int(rm.sum()),common_orders=int(common.sum()),
        entered=int((rm&~lm).sum()),exited=int((lm&~rm).sum()),
        left_native=distribution(left[lm]),right_native=distribution(right[rm]),
        left_common=distribution(x),right_common=distribution(y),
        common_rank_correlation=rho,common_top_decile_overlap=overlap,
        transition_labels=['zero','positive','NaN'],transitions=transitions.tolist())


def analyze_input(value,*,kernels,constants,window_spec,initial_complete,source,evaluation_counter=None,
        include_sensitivity=True,retain_context=False):
    """完整输入仅提取一次节点，扰动复用节点和正式分组/评分原语。"""
    lifecycle=value.lifecycle
    if lifecycle.empty:
        raise ValueError('a frozen cluster cohort stock has no public window orders')
    if not isinstance(lifecycle.trade_events.iloc[0],list):
        raise ValueError('cluster research requires fully materialized lifecycle children')
    day=str(lifecycle.date.iloc[0]);code=str(lifecycle.code.iloc[0])
    cutoff=pd.Timestamp(day+' '+str(window_spec.evidence_end_exclusive))
    parameters=explicit_parameters(kernels,constants)
    order=value.event_prestate.loc[value.event_prestate.event_leg.eq('order')].set_index('action_order_id',drop=False)
    order.index.name='order_id'
    artifacts=SharedArtifacts(code=code,date=day,lifecycle=lifecycle,event_prestate=value.event_prestate,
        order_prestate=order,pair_candidates=None,canonical_events=value.events,input_options=value.options,
        factor_window_spec=window_spec,factor_window_id=window_spec.window_id,
        factor_window_token=window_spec.output_token,factor_window_spec_hash=window_spec.spec_hash)
    context=AggregationContext.from_lifecycle(lifecycle)
    coverage=CoverageThresholds(**constants['coverage_thresholds'])
    baseline=build_aggressive_clusters(lifecycle,value.event_prestate,**cluster_arguments(parameters))
    variants={};scores={};vectors={};certificates={};edges={};groups={};evaluations=0

    def process(name,params,cluster,*,evaluate=True):
        nonlocal evaluations
        horizon=HorizonSpec('aggressive_burst','cluster_end_ts',params.theta_wall_seconds,
                           p=params.p,kernel_floor=constants['kernel_floor'])
        cert=cluster_observation_certificates(cluster,lifecycle,initial_complete=initial_complete,
            source=source,cutoff=cutoff,wall_horizon_seconds=horizon.horizon_seconds,
            event_horizon=params.theta_events*(-math.log(constants['kernel_floor']))**(1/params.p))
        extension=cert.state.isin(('zero','closed')).to_numpy()
        anchors=_cluster_horizon_anchors(artifacts,cluster).reindex(context.order_id)
        native=factor_observability(anchors,horizon,window_spec=window_spec).to_numpy(bool)
        jointmask=native|extension
        basequality=context.lifecycle_quality_mask&context.count_base_mask
        reports={};factor_scores={}
        if evaluate:
            with ScoringWorkspace().activate() as workspace:
                workspace.store('cluster',cluster_cache_key(params, specification_id='f26_default_v1'),cluster)
                for factor,scorer in SCORERS.items():
                    evaluations+=1
                    if evaluation_counter is not None:
                        evaluation_counter['evaluations']=evaluation_counter.get('evaluations',0)+1
                    output=scorer(artifacts,params)
                    score=output.scores.reindex(context.order_id).to_numpy(float)
                    if not np.array_equal(output.horizon_anchors.reindex(context.order_id).to_numpy(),anchors.to_numpy()):
                        raise ValueError('research horizon anchors differ from formal scorer')
                    recovered=jointmask&~native&basequality&np.isfinite(score)
                    if np.any(recovered & ~extension): raise ValueError('restored order lacks a certificate')
                    zero=cert.state.eq('zero').to_numpy()
                    if np.any(zero & (score!=0)): raise ValueError('determinate-zero certificate conflicts with formal score')
                    aggregate=context.reduce_aligned(score,horizon_observable_mask=native,coverage_thresholds=coverage)
                    expanded=context.reduce_aligned(score,horizon_observable_mask=jointmask,coverage_thresholds=coverage)
                    lost=(~native)&basequality&np.isfinite(score)&(score>0)
                    left=native&basequality&np.isfinite(score)
                    right=jointmask&basequality&np.isfinite(score)
                    factor_scores[factor]=score
                    vectors[name+'__'+factor+'__score']=score
                    vectors[name+'__'+factor+'__native']=left
                    vectors[name+'__'+factor+'__extended']=right
                    reports[factor]=dict(native=aggregate.as_dict(),extended=expanded.as_dict(),
                        raw_distribution=distribution(score),lost_positive_orders=int(lost.sum()),
                        lost_active_quantity=float(lifecycle.visible_initial_quantity.to_numpy(float)[lost].sum()),
                        lost_raw_contribution=float(score[lost].sum()),
                        lost_qty_contribution=float(np.sum(score[lost]*context.submit_qty[lost])),
                        lost_amount_contribution=float(np.sum(score[lost]*context.amount_weight[lost])),
                        restored_orders=int(recovered.sum()),restored_positive_orders=int((recovered&(score>0)).sum()),
                        restored_raw_contribution=float(score[recovered].sum()))
        variants[name]=dict(parameters=asdict(params),nodes=len(cluster.nodes),clusters=len(cluster.clusters),
            native_qualification=int((native&basequality).sum()),extended_qualification=int((jointmask&basequality).sum()),
            certificates=[dict(state=key[0],reason=key[1],orders=int(count))
                for key,count in cert.groupby(['state','reason'],sort=True).size().items()],factors=reports,
            scored=evaluate)
        scores[name]=factor_scores
        certificates[name]=cert
        edges[name]=edge_margins(cluster,params)
        group=cluster.clusters.copy()
        group['cutoff_margin_seconds']=(cutoff-pd.to_datetime(group.cluster_end_ts)).dt.total_seconds()
        group['raw_f26_contribution']=np.nan
        if evaluate:
            lookup=pd.Series(factor_scores['f26'],index=context.order_id)
            group['raw_f26_contribution']=[float(lookup.reindex(members).sum(min_count=1)) for members in group.order_ids]
        groups[name]=group

    for name,(wall,event) in (VARIANTS if include_sensitivity else {'baseline':(1.,1.)}).items():
        params=replace(parameters,theta_wall_seconds=parameters.theta_wall_seconds*wall,
                       theta_events=parameters.theta_events*event)
        cluster=baseline if name=='baseline' else regroup_aggressive_clusters(baseline.nodes,**cluster_arguments(params))
        process(name,params,cluster)
    corners={}
    base_edges=edges['baseline'].connected.to_numpy(bool)
    for name,factor,wall_name,event_name in (
            ('joint_minus',.95,'wall_minus','event_minus'),('joint_plus',1.05,'wall_plus','event_plus')):
        if not include_sensitivity:
            continue
        params=replace(parameters,theta_wall_seconds=parameters.theta_wall_seconds*factor,
                       theta_events=parameters.theta_events*factor)
        cluster=regroup_aggressive_clusters(baseline.nodes,**cluster_arguments(params))
        connected=edge_margins(cluster,params).connected.to_numpy(bool)
        single_changed=(edges[wall_name].connected.to_numpy(bool)!=base_edges)|(edges[event_name].connected.to_numpy(bool)!=base_edges)
        extra=(connected!=base_edges)&~single_changed
        corners[name]=dict(changed_edges=int((connected!=base_edges).sum()),new_joint_only_edges=int(extra.sum()))
        process(name,params,cluster,evaluate=bool(extra.any()))
    comparisons={}
    for name in scores:
        if name=='baseline' or not scores[name]: continue
        comparisons[name]={}
        for factor in SCORERS:
            comparisons[name][factor]={mode:compare_vectors(scores['baseline'][factor],scores[name][factor],
                vectors['baseline__'+factor+'__'+mode],vectors[name+'__'+factor+'__'+mode],context.order_id)
                for mode in ('native','extended')}
    tail={}
    for seconds in (5,10,20,30):
        group=groups['baseline'];selected=group.cutoff_margin_seconds.le(seconds)
        tail[str(seconds)]=dict(groups=int(selected.sum()),orders=int(group.loc[selected,'node_count'].sum()),
            aggressive_quantity=float(group.loc[selected,'aggressive_traded_qty'].sum()),
            undefined_score_groups=int(group.loc[selected,'raw_f26_contribution'].isna().sum()),
            raw_f26_contribution=float(group.loc[selected,'raw_f26_contribution'].sum()))
    vectors['order_id']=context.order_id
    # 仅保留分数、资格与不可逆诊断；不导出生命周期价量或原始子事件。
    baseline_cert=certificates['baseline']
    restored_any=np.zeros(len(lifecycle),bool)
    for factor in SCORERS:
        restored_any|=vectors['baseline__'+factor+'__extended']&~vectors['baseline__'+factor+'__native']
    retained_cert=baseline_cert.loc[restored_any].copy()
    semantic=baseline.nodes.sort_values('order_id').drop(columns=['cluster_id','submit_seq','aggressive_first_seq','aggressive_last_seq'])
    import hashlib
    semantic_sha=hashlib.sha256(pd.util.hash_pandas_object(semantic,index=False).to_numpy(np.uint64).tobytes()).hexdigest()
    result=dict(report=dict(date=day,code=code,orders=len(lifecycle),parameter_source=dict(kernels=kernels,constants=constants),
        variants=variants,comparisons=comparisons,tail=tail,joint_corners=corners,
        node_semantic_sha256=semantic_sha,
        research_factor_evaluations=evaluations,lifecycle_quality_errors=int((~context.lifecycle_quality_mask).sum()),
        nodes_extracted_once=True),vectors=vectors,certificates=retained_cert,
        edges=edges['baseline'],groups=groups['baseline'].drop(columns=['order_ids','interval_seconds']))
    if retain_context:
        result['scoring_context']=(artifacts,context,coverage,baseline,parameters)
    return result


def aggregate_observed_prefix(value,*,cached_vectors,cached_report,initial_complete,constants,source_proven):
    """有界前缀原型：复用原始分数，先精确复核旧归约，再应用新资格。"""
    if not source_proven:
        raise ValueError('observed prefix requires certified ordering and initial-execution mechanism')
    ids=np.asarray(cached_vectors['order_id'])
    if not np.issubdtype(ids.dtype,np.integer) or len(np.unique(ids))!=len(ids):
        raise ValueError('prefix cached identities must be unique exact integers')
    life=value.lifecycle.set_index('order_id',drop=False).reindex(ids).reset_index(drop=True)
    if len(life)!=len(value.lifecycle) or life.order_id.isna().any():
        raise ValueError('prefix lifecycle differs from the certified cached order population')
    complete=initial_complete.reindex(ids)
    if complete.isna().any() or not complete.to_numpy(bool).all():
        raise ValueError('prefix prototype scope requires complete initial execution for every order')
    context=AggregationContext.from_lifecycle(life)
    if not context.count_base_mask.all():
        raise ValueError('prefix prototype scope requires certified public count eligibility')
    coverage=CoverageThresholds(**constants['coverage_thresholds'])
    cutoff=pd.Timestamp(str(life.date.iloc[0])+' 09:35:00')
    if not pd.to_datetime(life.submit_ts).lt(cutoff).all():
        raise ValueError('prefix input contains a public arrival at or beyond the cutoff')
    output={};masks={};evaluations=0
    for variant,record in cached_report['variants'].items():
        if not record['scored']: continue
        output[variant]={}
        for factor in SCORERS:
            prefix=variant+'__'+factor+'__'
            score=cached_vectors[prefix+'score']
            native=cached_vectors[prefix+'native']
            extended=cached_vectors[prefix+'extended']
            for mode,mask in (('native',native),('extended',extended)):
                restored=context.reduce_aligned(score,horizon_observable_mask=mask,coverage_thresholds=coverage).as_dict()
                expected=record['factors'][factor][mode]
                for key,actual in restored.items():
                    reference=expected[key]
                    reference=math.nan if reference is None else float(reference)
                    if actual!=reference and not (math.isnan(actual) and math.isnan(reference)):
                        raise ValueError('prefix context differs from certified '+mode+' aggregate: '+key)
            aggregate=context.reduce_aligned(score,horizon_observable_mask=np.ones(len(ids),bool),
                                              coverage_thresholds=coverage).as_dict()
            mask=context.lifecycle_quality_mask&context.count_base_mask&np.isfinite(score)
            early=(pd.to_datetime(life.submit_ts).lt(cutoff-pd.Timedelta(seconds=30)).to_numpy()
                   &mask&~extended&(score>0))
            output[variant][factor]=dict(aggregate=aggregate,old_aggregations_exact=True,
                observation_comparison=compare_vectors(score,score,native,mask,ids),
                extension_comparison=compare_vectors(score,score,extended,mask,ids),
                restored_early_positive_orders=int(early.sum()),
                restored_early_raw_contribution=float(np.asarray(score)[early].sum()))
            masks[prefix+'prefix']=mask
            evaluations+=1
    return dict(methods=['f26_observed_prefix_0935_v1','f27_observed_prefix_0935_v1'],
        variants=output,masks=masks,research_factor_evaluations=0,research_definition_aggregations=evaluations,
        original_scorer_values_reused=True,all_initial_episodes_complete=True,
        estimand='behavior_observed_before_0935_not_the_final_future_cluster')
