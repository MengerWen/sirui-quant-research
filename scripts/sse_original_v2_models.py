"""Independent exchange fits, time-held-out scores and v2 research payloads."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import time
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.stats import ks_2samp
from pathlib import Path as _Path
import runpy as _runpy
_runpy.run_path(str(_Path(__file__).resolve().with_name("_bootstrap.py")))
from algobench.audits.server_inputs import write, sha, ROOT as REPOSITORY
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,FIT_DATES,HOLDOUT_DATES,save_payload,DATES
from sse_original_v2_replay import WORK as REPLAY_WORK,strata
from algobench.sse_order_research import FEATURES
from algobench.sse_original_order_rules import rule_identity
from algobench.sse_censored_tick_model import fit_tick_hazard
from algobench.sse_hidden_remainder_model import fit_hidden_remainder,groups
from algobench.sse_original_v2 import OriginalV2,SEED,write_order_page
from algobench.sse_order_validation import score_estimates,scoring_frame,SCORING_COLUMNS,EstimateScoreAccumulator
from algobench.runtime_resources import resource_snapshot,StageAdmission,GIB

WORK=Path('/tmp/wenjie-sse-original-v2-20261013/models')
FIT_COLUMNS=sorted(set(FEATURES)|{'market','date','code','channel_no','order_id','board','seconds','active','side',
    'episode_complete','executed','residual_qty','exhausted','proof_qty','opposite_quantities','types','stock_complete',
    'lower_k','upper_k','support_lower','support_upper','proof_type','source_status'})


def records(root=REPLAY_WORK):
    return json.loads((Path(root)/'summary.json').read_text())['days']


def source_order_page(record,item,local_root=REPLAY_WORK):
    from algobench.formal_artifact_retirement import require_historical_artifact
    require_historical_artifact(item['path'])
    if 'market' in record and 'date' in record:
        local=Path(local_root)/record['market']/record['date']/Path(item['path']).name
        if local.exists() and sha(local)==item['sha256']:return local
    source=Path(item['path'])
    if sha(source)!=item['sha256']:raise ValueError('order source checksum differs')
    return source


def read_payloads(record,columns=None):
    pieces=[]
    for item in record['payloads']:
        pieces.append(pd.read_parquet(source_order_page(record,item),columns=columns))
    if not pieces:return pd.DataFrame(columns=columns)
    return pd.concat(pieces,ignore_index=True)


def read_training(selected):
    pieces=[]
    for record in selected:
        for item in record['payloads']:
            page=pd.read_parquet(source_order_page(record,item),columns=FIT_COLUMNS)
            pieces.append(page.loc[page.active&page.stock_complete&page.episode_complete].copy())
    return pd.concat(pieces,ignore_index=True)


def admitted_workers(requested,*,per_worker_bytes=64*1024**2,fixed_bytes=0):
    if not 1<=requested<=16:raise ValueError('CPU budget must be between one and sixteen')
    if os.name!='posix':return requested,[]
    admission=StageAdmission(lambda:resource_snapshot(task_cpu_limit=16),task_limit_bytes=80*GIB,
                             reserve_bytes=8*GIB,per_worker_bytes=per_worker_bytes,fixed_bytes=fixed_bytes)
    return admission(requested),admission.events


def compatible_fitted_rules(previous,current):
    if previous==current:return True
    prior={k:v for k,v in previous.items() if k!='implementation_sha256'}
    now={k:v for k,v in current.items() if k!='implementation_sha256'}
    if prior!=now:return False
    path=REPOSITORY/'docs/sse-original-order-v2/rule-implementation-compatibility.json'
    receipt=json.loads(path.read_text(encoding='utf-8'))
    if receipt['schema']!='sse-rule-implementation-compatibility-v1':return False
    return any(entry['from_sha256']==previous.get('implementation_sha256') and
               entry['to_sha256']==current.get('implementation_sha256') and entry['rule_contract']==now
               for entry in receipt['equivalences'])


def fit_models(markets=('XSHE','XSHG'),*,root=ROOT,replay=REPLAY_WORK,work=WORK,workers=16):
    root,work=Path(root),Path(work);work.mkdir(parents=True,exist_ok=True)
    all_records=records(replay);models={}
    for market in markets:
        selected=[r for r in all_records if r['market']==market and r['date'] in FIT_DATES]
        if {r['date'] for r in selected}!=set(FIT_DATES):raise ValueError('eight fitting dates required')
        if any(r['rule_errors'] or r['counterexamples'] for r in all_records if r['market']==market):raise ValueError('repair rule counterexamples before model fitting')
        cached=work/f'{market}.json';receipt=work/f'{market}-fit.json'
        if cached.exists() and receipt.exists():
            prior=json.loads(receipt.read_text());bundle=OriginalV2.from_dict(json.loads(cached.read_text()))
            source=bundle.source_identity['training_inputs']
            expected=[dict(date=r['date'],input_sha256=r['input_sha256'],selection_identity_sha256=r.get('selection_identity_sha256'),
                           payload_sha256=[p['sha256'] for p in r['payloads']]) for r in selected]
            if source!=expected or not compatible_fitted_rules(bundle.rules,rule_identity(REPOSITORY/'docs/sse-original-order-v2/rules-2023.json')):
                raise ValueError('fitted model input or rule identity differs; preserve existing model')
            if sha(cached)!=prior['payload']['sha256'] or bundle.identity()!=prior['identity']:
                raise ValueError('fitted model receipt differs')
            models[market]=bundle;print(json.dumps(dict(market=market,reused_fitted_model=True)),flush=True);continue
        started=active_monotonic()
        training=read_training(selected)
        hidden=fit_hidden_remainder(training,market=market,fitting_dates=FIT_DATES,max_iterations=400)
        probability=hidden.probability(training)
        eligible=training.active & training.lower_k.ge(0) & training.upper_k.ge(training.lower_k) & training.types.map(lambda x:bool(int(x)&1))
        mixture_weight=1-np.nan_to_num(probability,nan=0.)
        eligible &= mixture_weight>1e-8
        f=training.loc[eligible]
        parallel,resource_events=admitted_workers(workers)
        model=fit_tick_hazard(f[list(FEATURES)].to_numpy(float),f.lower_k.to_numpy(),f.upper_k.to_numpy(),
                             feature_names=FEATURES,market=market,fitting_dates=FIT_DATES,
                             weight=mixture_weight[eligible.to_numpy()],max_iterations=400,
                             support_lower=f.support_lower.to_numpy(),support_upper=f.support_upper.to_numpy(),workers=parallel)
        if not model.optimizer['success'] or not hidden.optimizer['success']:
            write(work/f'{market}-optimizer-failure.json',dict(limit=model.optimizer,hidden=hidden.optimizer))
            raise RuntimeError('original-order likelihood optimizer needs repair before estimates')
        exact=f.loc[f.lower_k.eq(f.upper_k)&f.proof_type.eq('L')]
        cut=int(exact.lower_k.max())+1 if len(exact) else 0
        exact=exact.copy();exact['tail_group']=groups(exact,np.ones(len(exact),int))
        cuts={key:int(part.lower_k.max())+1 for key,part in exact.groupby('tail_group',sort=True)}
        identity=dict(fitting_runner_sha256=sha(Path(__file__)),training_inputs=[dict(date=r['date'],input_sha256=r['input_sha256'],selection_identity_sha256=r.get('selection_identity_sha256'),
                                            payload_sha256=[p['sha256'] for p in r['payloads']]) for r in selected],
                      scientific_modules={n:sha(REPOSITORY/'因子/algobench/src/algobench'/f'{n}.py') for n in (
                          'sse_censored_tick_model','sse_hidden_remainder_model','sse_original_v2')},
                      fitting_rows=len(training),limit_likelihood_rows=len(f),limit_weight_sum=float(mixture_weight[eligible.to_numpy()].sum()),
                      unavailable_stock_days=sum(r['stock_days']-r['complete_stock_days'] for r in selected),
                      semantics='conditional L likelihood weighted by exchange-specific hidden IOC posterior; unidentifiable market subdivisions retained as sets')
        bundle=OriginalV2(model,hidden,rule_identity(REPOSITORY/'docs/sse-original-order-v2/rules-2023.json'),identity,cut,cuts)
        local=work/f'{market}.json';write(local,bundle.to_dict())
        payload=save_payload(local,root/'models'/market/'bundle.json',root)
        report=dict(market=market,seconds=active_monotonic()-started,identity=bundle.identity(),payload=payload,
                    limit_optimizer=model.optimizer,hidden_optimizer=hidden.optimizer,tail_cut=cut,tail_cuts=cuts,
                    by_date={d:dict(rows=int(training.date.eq(d).sum()),limit_rows=int(f.date.eq(d).sum())) for d in FIT_DATES})
        report['resource_admission']=resource_events;report['workers']=parallel
        write(work/f'{market}-fit.json',report);models[market]=bundle
        if market=='XSHE':
            test_columns=['true_type','true_qty','active','residual_qty','executed','side','board','log_price_tick','seconds','levels','stock_complete','episode_complete','v1_computable']
            pieces=[]
            for r in selected:
                for item in r['payloads']:
                    q=pd.read_parquet(source_order_page(r,item),columns=test_columns)
                    pieces.append(q.loc[q.true_type.ne('')&q.active&q.residual_qty.eq(0)&q.true_qty.gt(q.executed)&q.side.eq('B')])
            hypothesis=pd.concat(pieces,ignore_index=True)
            write(work/'XSHE-quantity-training-hypothesis.json',quantity_hypothesis(hypothesis,bundle))
        report['parameter_fitting_seconds']=report['seconds']
        report['seconds']=active_monotonic()-started
        report['clock']='guard active clock; excludes confirmed trading freezes'
        write(work/f'{market}-fit.json',report)
        print(json.dumps(dict(market=market,fit_seconds=report['seconds'],rows=len(training),limit_rows=len(f),
                              limit_success=model.optimizer['success'],hidden_success=hidden.optimizer['success'],tail_cut=cut)),flush=True)
        del training,f,exact,probability,mixture_weight
        __import__('gc').collect()
    return models


def load_model(market,root=ROOT):
    return OriginalV2.from_dict(json.loads((Path(root)/'models'/market/'bundle.json').read_text()))


def quantity_hypothesis(frame,model):
    eligible=frame.true_type.ne('')&frame.active&frame.residual_qty.eq(0)&frame.true_qty.gt(frame.executed)&frame.side.eq('B')
    if 'stock_complete' in frame:eligible&=frame.stock_complete&frame.episode_complete&frame.v1_computable
    selected=frame.loc[eligible].copy()
    if selected.empty:return dict(hidden_truth_orders=0,strata=[])
    selected['group']=groups(selected,selected.levels.to_numpy());result=[]
    for key,part in selected.groupby('group',sort=True):
        actual=(part.true_qty-part.executed).to_numpy()
        distribution=model.hidden.excess.get(key) or model.hidden.excess.get(part.board.iloc[0]+'|all')
        if not distribution:result.append(dict(group=key,orders=len(part),status='visible_excess_distribution_unavailable'));continue
        u=np.linspace(0,1,1001,endpoint=False)+.5/1001
        modeled=np.array(distribution['values'])[np.searchsorted(distribution['cdf'],u).clip(0,len(distribution['values'])-1)]
        result.append(dict(group=key,orders=len(part),actual_mean=float(actual.mean()),actual_median=float(np.median(actual)),
                           model_mean=float(modeled.mean()),model_median=float(np.median(modeled)),
                           ks_distance=float(ks_2samp(actual,modeled).statistic)))
    return dict(hidden_truth_orders=len(selected),strata=result,
                interpretation='tests transport of visible hang/continue excess to hidden IOC excess; no SZSE parameters are used by SSE')


def output_columns(frame):
    excluded=(set(FEATURES)-{'levels'})|{'v1_price','v1_qty','opposite_prices','opposite_quantities','rule_violation'}
    return [c for c in frame if c not in excluded and not c.startswith('true_')]


def write_flow_views(out,target,root,pages,identity):
    """Two independent stream views share immutable per-order contract pages."""
    views=[]
    for direction in ('lower','upper'):
        columns=['market','date','code','channel_no','order_id','birth_ns','side','types','source_status',
                 'quantity_lower_by_type','quantity_upper_by_type','proof_price','proof_type','proof_qty',
                 'version','rule_text_sha256','model_parameter_sha256','seed',
                 direction+'_flow_limit_price',direction+'_flow_quantity']
        local=Path(out)/(direction+'-flow.json')
        write(local,dict(schema='original-order-v2-flow-view-v1',direction=direction,identity=identity,
                         columns=columns,pages=pages))
        views.append(dict(direction=direction,**save_payload(local,Path(target)/local.name,root)))
    return views


def flow_pages(catalog):
    """Yield one endpoint stream page after checking its v2 source identity."""
    view=json.loads(Path(catalog).read_text())
    if view['schema']!='original-order-v2-flow-view-v1' or view['identity']['cache_namespace']!='original-order-v2-research':
        raise ValueError('v2 endpoint stream identity differs')
    for page in view['pages']:
        if sha(page['path'])!=page['sha256']:raise ValueError('v2 endpoint stream source checksum differs')
        yield pd.read_parquet(page['path'],columns=view['columns'])


def score_strata(frame):
    yield from strata(frame)
    for label,mask in [('active',frame.active),('resting',~frame.active),
                       ('pure_t',frame.active&frame.residual_qty.eq(0)),
                       ('active_residual',frame.active&frame.residual_qty.gt(0))]:
        if mask.any():yield {'scope':label},frame.loc[mask]
    for side in ('B','S'):
        part=frame.loc[frame.side.eq(side)]
        if len(part):yield {'side':side},part


class EstimateScorecard:
    def __init__(self,model):
        self.model=model;self.groups={};self.hypothesis=[];self.seconds=0.

    def add(self,estimated):
        started=active_monotonic();frame=scoring_frame(estimated)
        for stratum,part in score_strata(frame):
            self.groups.setdefault(tuple(stratum.items()),EstimateScoreAccumulator()).add(part,self.model)
        selected=frame.true_type.ne('')&frame.active&frame.residual_qty.eq(0)&frame.true_qty.gt(frame.executed)&frame.side.eq('B')
        if 'stock_complete' in frame:selected&=frame.stock_complete&frame.episode_complete&frame.v1_computable
        if selected.any():self.hypothesis.append(frame.loc[selected].copy())
        self.seconds+=active_monotonic()-started

    def finish(self):
        started=active_monotonic()
        families=[('date',),('board',),('price_bin',),('time_bin',),('date','board','price_bin','time_bin')]
        scopes=['active','resting','pure_t','active_residual']
        def order(key):
            value=dict(key);columns=tuple(value)
            if columns==('scope',):rank=0 if value['scope']=='all' else 6+scopes.index(value['scope'])
            elif columns==('side',):rank=10
            else:rank=1+families.index(columns)
            return (rank,*[str(v) for v in value.values()])
        scores=[dict(stratum=dict(key),metrics=self.groups[key].finish()) for key in sorted(self.groups,key=order)]
        hypothesis=quantity_hypothesis(pd.concat(self.hypothesis,ignore_index=True),self.model) if self.hypothesis else dict(hidden_truth_orders=0,strata=[])
        self.seconds+=active_monotonic()-started
        return scores,hypothesis


def paired_tail_delta(estimated,own):
    keys=['market','date','code','channel_no','order_id']
    if not estimated[keys].equals(own[keys]):raise ValueError('paired tail identities differ')
    f=estimated.copy()
    f['time_bin']=np.searchsorted([30,60,120],f.seconds.to_numpy(),side='right')
    first=np.array(estimated.sample_limit_conditional_L.tolist(),np.int64)
    second=np.array(own.sample_limit_conditional_L.tolist(),np.int64)
    valid=(first>0)&(second>0);delta=np.where(valid,first-second,0)
    point=(estimated.limit_point_conditional_L-own.limit_point_conditional_L).to_numpy()
    eligible=(estimated.limit_point_conditional_L.gt(0)&own.limit_point_conditional_L.gt(0)).to_numpy()
    width=((estimated.limit_q90_conditional_L-estimated.limit_q10_conditional_L)-
           (own.limit_q90_conditional_L-own.limit_q10_conditional_L)).to_numpy()
    result=[]
    for board,time_bin,pure in sorted(set(zip(f.board,f.time_bin,f.active&f.residual_qty.eq(0)))):
        mask=f.board.eq(board).to_numpy()&f.time_bin.eq(time_bin).to_numpy()&(f.active&f.residual_qty.eq(0)).eq(pure).to_numpy()
        m=mask&eligible
        result.append(dict(board=board,time_bin=int(time_bin),pure_t=bool(pure),orders=int(mask.sum()),
            price_orders=int(m.sum()),point_changed=int((point[m]!=0).sum()),point_absolute_delta_sum=int(np.abs(point[m]).sum()),
            interval_width_delta_sum=int(width[m].sum()),sample_price_values=int(valid[mask].sum()),
            sample_changed=int(((delta[mask]!=0)&valid[mask]).sum()),sample_absolute_delta_sum=int(np.abs(delta[mask]).sum())))
    return result


ORDER_KEYS=['market','date','code','channel_no','order_id']


def estimate_page_path(local,target,registered):
    local,target=Path(local),Path(target)
    if local.exists():return local
    if target.exists():return target
    if registered is not None:
        raise FileNotFoundError('registered estimate page is unavailable; preserve progress')
    return None


def verify_estimate_page(path,source,identity,registered,*,input_sha256=None,extra_columns=()):
    receipt=Path(path).with_suffix('.receipt.json')
    value=json.loads(receipt.read_text()) if receipt.exists() else None
    if registered is None and value is not None:registered=dict(sha256=value['payload_sha256'])
    if registered is None or sha(path)!=registered['sha256']:
        raise ValueError('existing order page has no matching registered checksum; preserve page')
    markers=dict(version=identity['version'],model_parameter_sha256=identity['model_parameter_sha256'],
                 rule_text_sha256=identity['rules']['official_sse_text_sha256'],seed=identity['seed'])
    if 'catalog_sha256' in identity['rules']:markers['rule_catalog_sha256']=identity['rules']['catalog_sha256']
    if value is not None:
        if value['input_sha256']!=input_sha256 or value['identity']!=identity or value['payload_sha256']!=registered['sha256']:
            raise ValueError('existing order page source receipt differs')
    columns=[c for c in pq.ParquetFile(path).schema_arrow.names if c in set(SCORING_COLUMNS)|set(ORDER_KEYS)|set(markers)|set(extra_columns)]
    cached=pd.read_parquet(path,columns=columns)
    pd.testing.assert_frame_equal(source[ORDER_KEYS].reset_index(drop=True),cached[ORDER_KEYS].reset_index(drop=True),check_exact=True)
    shared=[c for c in source if c in cached and c not in markers]
    pd.testing.assert_frame_equal(source[shared].reset_index(drop=True),cached[shared].reset_index(drop=True),check_exact=True)
    for name,value in markers.items():
        if name not in cached or not cached[name].eq(value).all():raise ValueError('existing order page model identity differs')
    result=source.copy()
    for name in cached:
        if name not in ORDER_KEYS:result[name]=cached[name].to_numpy()
    return result


def verified_complete_estimate(prior,record,identity,out):
    if prior.get('identity')!=identity or prior.get('source_order_payloads')!=record['payloads']:
        raise ValueError('completed day identity differs; preserve result')
    for item in prior['payloads']:
        local=Path(out)/Path(item['path']).name
        path=local if local.exists() else Path(item['path'])
        if sha(path)!=item['sha256']:raise ValueError('completed day checksum differs')
    return prior


def publish_estimate_page(estimated,local,target,root,input_sha256,identity):
    started=active_monotonic()
    temporary=Path(local).with_suffix(Path(local).suffix+'.partial')
    write_order_page(estimated[output_columns(estimated)],temporary)
    write(Path(local).with_suffix('.receipt.json'),dict(input_sha256=input_sha256,identity=identity,payload_sha256=sha(temporary)))
    temporary.replace(local)
    payload=save_payload(local,target,root)
    return payload,active_monotonic()-started


def estimate_outputs(markets=('XSHE','XSHG'),dates=DATES,*,root=ROOT,replay=REPLAY_WORK,work=WORK,workers=16,batch_rows=32768):
    root,work=Path(root),Path(work);all_records=records(replay)
    models={m:load_model(m,root) for m in markets}
    if 'XSHG' in markets and 'XSHE' not in models:models['XSHE']=load_model('XSHE',root)
    summary_path=work/'estimates.json'
    old=json.loads(summary_path.read_text()) if summary_path.exists() else dict(days=[])
    completed={(r['market'],r['date'],r['alternative']):r for r in old['days']}
    if summary_path.exists():
        backup=work/('estimates-'+sha(summary_path)[:16]+'.json')
        if not backup.exists():backup.write_bytes(summary_path.read_bytes())
    registry=Path(root)/'storage.json'
    registered={p['path']:p for p in json.loads(registry.read_text()).get('files',[])} if registry.exists() else {}
    summary=dict(schema='original-order-v2-estimates',days=list(old['days']),resume=dict(reused_days=0,reused_pages=0,computed_pages=0))
    pa.set_cpu_count(1)
    for record in all_records:
        market,day=record['market'],record['date']
        if market not in markets or day not in dates:continue
        model=models[market]
        alternatives=('sse_only','szse_tail_reference') if market=='XSHG' and day in HOLDOUT_DATES else ('own_exchange',)
        for alternative in alternatives:
            started=active_monotonic();reference=models['XSHE'] if alternative=='szse_tail_reference' else None
            out=work/market/day/alternative;out.mkdir(parents=True,exist_ok=True)
            identity=model.identity(reference=reference);key=(market,day,alternative)
            if key in completed:
                prior=verified_complete_estimate(completed[key],record,identity,out)
                summary['resume']['reused_days']+=1
                summary['resume']['reused_pages']+=len(prior['payloads']);write(summary_path,summary)
                print(json.dumps(dict(market=market,date=day,alternative=alternative,reused_complete_day=True)),flush=True);continue
            pages=[];paired=[];timings=[];pending=None
            scorecard=EstimateScorecard(model) if market=='XSHE' and day in HOLDOUT_DATES else None
            with ThreadPoolExecutor(max_workers=1) as publisher:
                def finish_publication():
                    nonlocal pending
                    if pending is not None:
                        payload,elapsed=pending.result();pages.append(payload);registered[payload['path']]=payload
                        timings[-1]['publication_seconds']=elapsed;pending=None
                for page,item in enumerate(record['payloads']):
                    page_started=active_monotonic();source=source_order_page(record,item);local=out/f'orders-{page:04}.parquet'
                    target=root/'v2'/market/day/alternative/local.name
                    saved=estimate_page_path(local,target,registered.get(str(target)))
                    if saved is not None:
                        names=pq.ParquetFile(source).schema_arrow.names
                        columns=[c for c in names if c in set(SCORING_COLUMNS)|set(ORDER_KEYS)|{'stock_complete','episode_complete'}]
                        frame=pd.read_parquet(source,columns=columns)
                        extra=['sample_limit_conditional_L'] if alternative=='szse_tail_reference' else []
                        estimated=verify_estimate_page(saved,frame,identity,registered.get(str(target)),input_sha256=item['sha256'],extra_columns=extra)
                        finish_publication()
                        if str(target) not in registered or not target.exists():registered[str(target)]=save_payload(saved,target,root)
                        pages.append(registered[str(target)])
                        timings.append(dict(page=page,reused=True,verification_seconds=active_monotonic()-page_started))
                        summary['resume']['reused_pages']+=1
                    else:
                        frame=pd.read_parquet(source);read_seconds=active_monotonic()-page_started
                        input_bytes=int(frame.memory_usage(index=True,deep=True).sum())
                        count=min(workers-1,16) if workers>1 else 1
                        count,events=admitted_workers(count,per_worker_bytes=max(64*1024**2,4*input_bytes*batch_rows//max(1,len(frame))),
                                                     fixed_bytes=2*input_bytes+len(frame)*2048)
                        inference_started=active_monotonic();estimated=model.estimate(frame,reference=reference,workers=count,batch_rows=batch_rows,columnar=True)
                        inference_seconds=active_monotonic()-inference_started;wait_started=active_monotonic()
                        finish_publication();timings.append(dict(page=page,reused=False,read_seconds=read_seconds,
                            inference_seconds=inference_seconds,publication_wait_seconds=active_monotonic()-wait_started,workers=count,resource_admission=events))
                        pending=publisher.submit(publish_estimate_page,estimated,local,target,root,item['sha256'],identity)
                        summary['resume']['computed_pages']+=1
                    if alternative=='szse_tail_reference':
                        own_path=work/market/day/'sse_only'/local.name
                        columns=['market','date','code','channel_no','order_id','sample_limit_conditional_L',
                                 'limit_point_conditional_L','limit_q10_conditional_L','limit_q90_conditional_L']
                        own_info=next(r for r in summary['days'] if r['market']==market and r['date']==day and r['alternative']=='sse_only')
                        own_item=own_info['payloads'][page]
                        own_path=estimate_page_path(own_path,own_item['path'],own_item)
                        if sha(own_path)!=own_item['sha256']:raise ValueError('paired own tail checksum differs')
                        paired.extend(paired_tail_delta(estimated,pd.read_parquet(own_path,columns=columns)))
                    if scorecard is not None:scorecard.add(estimated)
                    print(json.dumps(dict(market=market,date=day,alternative=alternative,page=page,rows=len(estimated))),flush=True)
                    del frame,estimated
                finish_publication()
            info=dict(market=market,date=day,alternative=alternative,identity=model.identity(reference=reference),
                      payloads=pages,seconds=active_monotonic()-started,source_stock_days=record['stock_days'],
                      complete_stock_days=record['complete_stock_days'],source_order_payloads=record['payloads'],
                      stored_view='proofs, feasible sets, estimates, scenarios and identities; fitting features and validation truth stay in the source order payloads',paired_tail_delta_pages=paired)
            info['page_timings']=timings;score_started=active_monotonic()
            info['endpoint_streams']=write_flow_views(out,root/'v2'/market/day/alternative,root,pages,info['identity'])
            page_scoring_seconds=scorecard.seconds if scorecard is not None else 0.
            if scorecard is not None:
                info['scores'],info['quantity_hypothesis']=scorecard.finish()
            info['scoring_seconds']=active_monotonic()-score_started+page_scoring_seconds
            info['seconds']=active_monotonic()-started
            info['clock']='guard active clock; includes inference, persistence and held-out scoring'
            write(out/'summary.json',info);summary['days'].append(info);write(summary_path,summary)
            del scorecard
            __import__('gc').collect()
    return summary


def overlap_comparison(root=ROOT,replay=REPLAY_WORK,work=WORK):
    models={m:load_model(m,root) for m in ('XSHG','XSHE')};result=[]
    for record in records(replay):
        if record['market']!='XSHG' or record['date'] not in HOLDOUT_DATES:continue
        columns=list(set(FEATURES)|{'board','date','code','side','active','seconds','opposite_best','v1_price','stock_complete'})
        f=read_payloads(record,columns)
        f=f.loc[f.active&f.stock_complete]
        f=f.copy();f['tail_group']=groups(f,np.ones(len(f),int))
        for key,part in f.groupby('tail_group',sort=True):
            if not len(part):continue
            # The grid resolves the low-tick region and extends to the largest
            # exact SSE stop. Truth scores and scenario draws use every tick.
            x=part[list(FEATURES)].to_numpy(float)
            cut=models['XSHG'].tail_cuts.get(key,0)
            if cut==0:
                result.append(dict(date=record['date'],group=key,orders=len(part),status='no_exact_sse_stop_in_training'));continue
            grid=np.unique(np.r_[np.arange(min(cut-1,100)+1),np.linspace(0,cut-1,101).astype(int)])
            cdf={}
            for market,model in models.items():
                totals=np.zeros(len(grid))
                for start in range(0,len(x),65536):
                    chunk=x[start:start+65536];lower=np.zeros(len(chunk),np.int64);upper=np.full(len(chunk),cut-1,np.int64)
                    prepared=model.limit.prepare(lower,upper,chunk)
                    normalization=prepared.interval_log_probability(lower,upper)
                    for index,k in enumerate(grid):
                        mass=np.exp(prepared.interval_log_probability(lower,np.full(len(chunk),k,np.int64))-normalization)
                        totals[index]+=mass.sum()
                cdf[market]=(totals/len(x)).tolist()
            result.append(dict(date=record['date'],group=key,orders=len(part),cut=cut,ticks=grid.tolist(),
                               sse_cdf=cdf['XSHG'],szse_cdf_on_same_covariates=cdf['XSHE'],
                               cdf_grid_max_difference=float(np.max(np.abs(np.array(cdf['XSHG'])-cdf['XSHE'])))))
    write(Path(work)/'overlap.json',dict(schema='same-covariate-overlap-v1',comparisons=result));return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['fit','estimate','overlap'])
    p.add_argument('--markets',nargs='+',choices=['XSHE','XSHG'],default=['XSHE','XSHG'])
    p.add_argument('--dates',nargs='+',choices=DATES,default=list(DATES))
    p.add_argument('--root',type=Path,default=ROOT);p.add_argument('--replay',type=Path,default=REPLAY_WORK)
    p.add_argument('--work',type=Path,default=WORK)
    p.add_argument('--workers',type=int,default=16);p.add_argument('--batch-rows',type=int,default=32768)
    a=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('business models require wenjie')
    if a.stage=='fit':fit_models(a.markets,root=a.root,replay=a.replay,work=a.work,workers=a.workers)
    elif a.stage=='estimate':estimate_outputs(a.markets,a.dates,root=a.root,replay=a.replay,work=a.work,workers=a.workers,batch_rows=a.batch_rows)
    else:overlap_comparison(a.root,a.replay,a.work)
