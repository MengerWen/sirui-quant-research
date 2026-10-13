"""Independent exchange fits, time-held-out scores and v2 research payloads."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import time
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from scipy.stats import ks_2samp
from sse_stage1_common import write,sha,ROOT as REPOSITORY
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,FIT_DATES,HOLDOUT_DATES,save_payload,DATES
from sse_original_v2_replay import WORK as REPLAY_WORK,strata
from algobench.sse_order_research import FEATURES
from algobench.sse_original_order_rules import rule_identity
from algobench.sse_censored_tick_model import fit_tick_hazard
from algobench.sse_hidden_remainder_model import fit_hidden_remainder,groups
from algobench.sse_original_v2 import OriginalV2,SEED
from algobench.sse_order_validation import score_estimates

WORK=Path('/tmp/wenjie-sse-original-v2-20261013/models')
FIT_COLUMNS=sorted(set(FEATURES)|{'market','date','code','channel_no','order_id','board','seconds','active','side',
    'episode_complete','executed','residual_qty','exhausted','proof_qty','opposite_quantities','types','stock_complete',
    'lower_k','upper_k','support_lower','support_upper','proof_type','source_status'})


def records(root=REPLAY_WORK):
    return json.loads((Path(root)/'summary.json').read_text())['days']


def source_order_page(record,item,local_root=REPLAY_WORK):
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


def fit_models(markets=('XSHE','XSHG'),*,root=ROOT,replay=REPLAY_WORK,work=WORK):
    root,work=Path(root),Path(work);work.mkdir(parents=True,exist_ok=True)
    all_records=records(replay);models={}
    for market in markets:
        selected=[r for r in all_records if r['market']==market and r['date'] in FIT_DATES]
        if {r['date'] for r in selected}!=set(FIT_DATES):raise ValueError('eight fitting dates required')
        if any(r['rule_errors'] or r['counterexamples'] for r in all_records if r['market']==market):raise ValueError('repair rule counterexamples before model fitting')
        started=active_monotonic()
        training=read_training(selected)
        hidden=fit_hidden_remainder(training,market=market,fitting_dates=FIT_DATES,max_iterations=400)
        probability=hidden.probability(training)
        eligible=training.active & training.lower_k.ge(0) & training.upper_k.ge(training.lower_k) & training.types.map(lambda x:bool(int(x)&1))
        mixture_weight=1-np.nan_to_num(probability,nan=0.)
        eligible &= mixture_weight>1e-8
        f=training.loc[eligible]
        model=fit_tick_hazard(f[list(FEATURES)].to_numpy(float),f.lower_k.to_numpy(),f.upper_k.to_numpy(),
                             feature_names=FEATURES,market=market,fitting_dates=FIT_DATES,
                             weight=mixture_weight[eligible.to_numpy()],max_iterations=400,
                             support_lower=f.support_lower.to_numpy(),support_upper=f.support_upper.to_numpy())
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


def estimate_outputs(markets=('XSHE','XSHG'),dates=DATES,*,root=ROOT,replay=REPLAY_WORK,work=WORK):
    root,work=Path(root),Path(work);all_records=records(replay)
    models={m:load_model(m,root) for m in markets}
    if 'XSHG' in markets and 'XSHE' not in models:models['XSHE']=load_model('XSHE',root)
    summary=dict(schema='original-order-v2-estimates',days=[])
    for record in all_records:
        market,day=record['market'],record['date']
        if market not in markets or day not in dates:continue
        model=models[market]
        alternatives=('sse_only','szse_tail_reference') if market=='XSHG' and day in HOLDOUT_DATES else ('own_exchange',)
        for alternative in alternatives:
            started=active_monotonic();reference=models['XSHE'] if alternative=='szse_tail_reference' else None
            out=work/market/day/alternative;out.mkdir(parents=True,exist_ok=True)
            pages=[];estimates=[];paired=[]
            for page,item in enumerate(record['payloads']):
                frame=pd.read_parquet(source_order_page(record,item));estimated=model.estimate(frame,reference=reference)
                local=out/f'orders-{page:04}.parquet';estimated[output_columns(estimated)].to_parquet(local,index=False,compression='zstd')
                pages.append(save_payload(local,root/'v2'/market/day/alternative/local.name,root))
                if alternative=='szse_tail_reference':
                    own_path=work/market/day/'sse_only'/local.name
                    columns=['market','date','code','channel_no','order_id','sample_limit_conditional_L',
                             'limit_point_conditional_L','limit_q10_conditional_L','limit_q90_conditional_L']
                    own_info=next(r for r in summary['days'] if r['market']==market and r['date']==day and r['alternative']=='sse_only')
                    if sha(own_path)!=own_info['payloads'][page]['sha256']:raise ValueError('paired own tail checksum differs')
                    paired.extend(paired_tail_delta(estimated,pd.read_parquet(own_path,columns=columns)))
                if market=='XSHE' and day in HOLDOUT_DATES:
                    # Raw sample arrays are unnecessary for score aggregation.
                    columns=[c for c in estimated if not c.startswith('sample_') and c not in ('opposite_prices','opposite_quantities')]
                    estimates.append(estimated[columns])
                print(json.dumps(dict(market=market,date=day,alternative=alternative,page=page,rows=len(estimated))),flush=True)
            info=dict(market=market,date=day,alternative=alternative,identity=model.identity(reference=reference),
                      payloads=pages,seconds=active_monotonic()-started,source_stock_days=record['stock_days'],
                      complete_stock_days=record['complete_stock_days'],source_order_payloads=record['payloads'],
                      stored_view='proofs, feasible sets, estimates, scenarios and identities; fitting features and validation truth stay in the source order payloads',paired_tail_delta_pages=paired)
            info['endpoint_streams']=write_flow_views(out,root/'v2'/market/day/alternative,root,pages,info['identity'])
            if estimates:
                frame=pd.concat(estimates,ignore_index=True)
                info['scores']=[dict(stratum=s,metrics=score_estimates(f,model)) for s,f in score_strata(frame)] if market=='XSHE' else []
                info['quantity_hypothesis']=quantity_hypothesis(frame,model) if market=='XSHE' else None
            info['seconds']=active_monotonic()-started
            info['clock']='guard active clock; includes inference, persistence and held-out scoring'
            write(out/'summary.json',info);summary['days'].append(info);write(work/'estimates.json',summary)
            del estimates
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
                values=[]
                for k in grid:
                    total=0.
                    for start in range(0,len(x),65536):
                        chunk=x[start:start+65536];lower=np.zeros(len(chunk),np.int64);upper=np.full(len(chunk),cut-1,np.int64)
                        mass=np.exp(model.limit.interval_log_probability(lower,np.full(len(chunk),k,np.int64),chunk)-model.limit.interval_log_probability(lower,upper,chunk))
                        total+=mass.sum()
                    values.append(total/len(x))
                cdf[market]=values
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
    a=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('business models require wenjie')
    if a.stage=='fit':fit_models(a.markets,root=a.root,replay=a.replay,work=a.work)
    elif a.stage=='estimate':estimate_outputs(a.markets,a.dates,root=a.root,replay=a.replay,work=a.work)
    else:overlap_comparison(a.root,a.replay,a.work)
