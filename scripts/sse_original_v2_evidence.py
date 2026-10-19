"""Verify research output contracts and export aggregates without order identifiers."""
from __future__ import annotations
import argparse
import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import inspect
import json
import os
from pathlib import Path
import time
import numpy as np
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import sha, write
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,DATES,HOLDOUT_DATES,SNAPSHOT_DATES,save_payload
from algobench.sse_original_v2 import VERSION,SEED,M
from algobench.sse_order_research import TYPES
from sse_original_v2_scope import research_stock

BASE=Path('/tmp/wenjie-sse-original-v2-20261013')
CONTRACT_COLUMNS=('market','date','version','seed','model_parameter_sha256','rule_text_sha256','fitting_dates',
    'types','proof_price','proof_type','proof_qty','executed','residual_qty','hidden_remainder_probability','limit_lower','limit_upper',
    'quantity_lower_by_type','quantity_upper_by_type','limit_point_conditional_L','quantity_point',
    'limit_estimate_unavailable','quantity_estimate_unavailable','sample_limit_conditional_L',
    'sample_quantity','sample_type_feasible','sample_hidden_remainder')


def validate_contract_frame(f,identity):
    if not len(f):return dict(rows=0,limit_unknown=0,quantity_unknown=0)
    for key,expected in [('version',VERSION),('seed',SEED),('market',identity['market']),
                         ('model_parameter_sha256',identity['model_parameter_sha256'])]:
        if not f[key].eq(expected).all():raise ValueError('output identity differs: '+key)
    if not f.rule_text_sha256.eq(identity['rules']['official_sse_text_sha256']).all():raise ValueError('rule text identity differs')
    if not f.fitting_dates.eq('|'.join(identity['fitting_dates'])).all():raise ValueError('fitting date identity differs')
    arrays={name:np.asarray(f[name].tolist(),np.int64) for name in (
        'sample_limit_conditional_L','sample_quantity','sample_type_feasible','sample_hidden_remainder')}
    if any(a.shape!=(len(f),M) for a in arrays.values()):raise ValueError('twenty scenarios required')
    price,qty,kinds,hidden=(arrays[n] for n in arrays)
    if np.any((kinds<=0)|(kinds&~f.types.to_numpy(np.int64)[:,None])):raise ValueError('sample type is outside feasible set')
    for values,point,proof in [(price,f.limit_point_conditional_L,f.proof_price),(qty,f.quantity_point,f.proof_qty)]:
        known=proof.ge(0).to_numpy()
        if np.any(values[known]!=proof.to_numpy()[known,None]) or np.any(point.to_numpy()[known]!=proof.to_numpy()[known]):
            raise ValueError('proved attribute changed')
    for kind in TYPES:
        known=f.proof_type.eq(kind).to_numpy()
        if np.any(kinds[known]!=(1<<TYPES.index(kind))):raise ValueError('proved type changed')
    known=f.proof_qty.ge(0).to_numpy()
    expected_hidden=(f.proof_qty>f.executed+f.residual_qty).to_numpy()
    if np.any(f.hidden_remainder_probability.to_numpy()[known]!=expected_hidden[known]):
        raise ValueError('proved quantity contradicts hidden remainder probability')
    if np.any(hidden[known]!=expected_hidden[known,None]):raise ValueError('proved hidden remainder changed')
    available=price>=0;lo=f.limit_lower.to_numpy()[:,None];hi=f.limit_upper.to_numpy()[:,None]
    if np.any(available&((price<lo)|(price>hi))):raise ValueError('sample price is outside feasible interval')
    if np.any(qty[f.quantity_estimate_unavailable.to_numpy()]!=-1) or np.any(hidden[f.quantity_estimate_unavailable.to_numpy()]!=-1):
        raise ValueError('unknown quantity converted into an endpoint scenario')
    lower=np.asarray(f.quantity_lower_by_type.tolist(),np.int64);upper=np.asarray(f.quantity_upper_by_type.tolist(),np.int64)
    fits=np.zeros_like(qty,bool)
    for index in range(len(TYPES)):
        fits|=((kinds&(1<<index))!=0)&(qty>=lower[:,index,None])&(qty<=upper[:,index,None])
    if np.any((qty>=0)&~fits):raise ValueError('sample quantity is outside all feasible types')
    return dict(rows=len(f),limit_unknown=int(f.limit_estimate_unavailable.sum()),quantity_unknown=int(f.quantity_estimate_unavailable.sum()))


def histogram_quantiles(histogram,absolute=False):
    merged=Counter()
    for value,count in histogram.items():merged[abs(int(value)) if absolute else int(value)]+=int(count)
    if not merged:return {}
    values=np.array(sorted(merged),np.int64);counts=np.array([merged[v] for v in values],np.int64)
    cumulative=counts.cumsum();total=int(cumulative[-1])
    return {str(q):int(values[np.searchsorted(cumulative,max(1,int(np.ceil(q*total))),side='left')])
            for q in (0,.1,.25,.5,.75,.9,.95,.99,1)}


def compact_metrics(metrics):
    result={k:v for k,v in metrics.items() if not k.endswith(('histogram','_hist'))}
    for key,value in metrics.items():
        if key.endswith(('histogram','_hist')):
            result[key+'_quantiles']=histogram_quantiles(value)
            result[key+'_absolute_quantiles']=histogram_quantiles(value,True)
    return result


def zero_market_strata(order,trade_keys,cancel,previous_close):
    """Separate M/U window nontrading from a verified immediate full cancel."""
    keys=['code','channel_no','order_id'];f=order.copy()
    f['data_time']=pd.to_datetime(f.data_time)
    f=f.drop_duplicates(keys).loc[f.data_time.dt.time.ge(__import__('datetime').time(9,30))&f.data_time.dt.time.lt(__import__('datetime').time(9,35))]
    outside_scope=int((~f.code.map(lambda c:research_stock('XSHE',c))).sum())
    f=f.loc[f.code.map(lambda c:research_stock('XSHE',c))].copy()
    canceled=cancel.copy();canceled['data_time']=pd.to_datetime(canceled.data_time)
    canceled=canceled.sort_values('seq',kind='stable').drop_duplicates(keys)
    f=f.merge(canceled[keys+['qty','data_time']],on=keys,how='left',suffixes=('','_cancel'))
    not_traded=np.array([tuple(r) not in trade_keys for r in f[keys].itertuples(index=False,name=None)],dtype=bool)
    exact_cancel=f.qty.eq(f.qty_cancel)&f.data_time.eq(f.data_time_cancel)
    f['vendor_type']=f.ord_type.map(lambda v:(v.decode() if isinstance(v,bytes) else str(v))[:1]) if 'ord_type' in f else 'M'
    window_zero=f.loc[not_traded].copy()
    verified=f.loc[not_traded&exact_cancel].copy()
    def strata(part):
        if not len(part):return []
        part=part.copy();part['board']=np.where(part.code.str.startswith('3'),'chinext','main')
        prices=part.code.map(previous_close)
        part['price_bin']=pd.cut(prices,[-np.inf,5,10,20,50,np.inf],labels=['<5','5-10','10-20','20-50','>=50'],right=False).astype(str)
        part.loc[prices.isna()|prices.le(0),'price_bin']='unknown'
        seconds=(part.data_time-part.data_time.dt.normalize()-pd.Timedelta(hours=9,minutes=30)).dt.total_seconds()
        part['time_bin']=np.searchsorted([30,60,120],seconds.to_numpy(),side='right')
        result=[]
        for columns in [('vendor_type',),('board',),('price_bin',),('time_bin',),('vendor_type','board','price_bin','time_bin')]:
            for key,group in part.groupby(list(columns),observed=True,sort=True):
                if not isinstance(key,tuple):key=(key,)
                result.append(dict(stratum=dict(zip(columns,key)),orders=len(group),quantity_sum=int(group.qty.sum())))
        return result
    return dict(source_out_of_scope_window_orders=outside_scope,verified_zero_market=len(verified),verified_zero_market_by_vendor_type={str(k):int(v) for k,v in verified.vendor_type.value_counts().items()},
                no_trade_without_immediate_full_cancel=int((not_traded&~exact_cancel).sum()),strata=strata(verified),
                zero_trade_observation_window=dict(orders=len(window_zero),by_vendor_type={str(k):int(v) for k,v in window_zero.vendor_type.value_counts().items()},strata=strata(window_zero)),
                semantics='M/U with no trade before 09:35 is a window count; only same-time full cancellation verifies zero-fill disappearance')


def zero_market_evidence(replay,base):
    from algobench.formal_reference import load_formal_dates,_read_l1_dataset
    from algobench.audits.server_inputs import cfg
    calendar=load_formal_dates(cfg(),start_date=DATES[0],end_date=DATES[-1])
    prior={d:(calendar[calendar.index(d)-1] if calendar.index(d)>0 else None) for d in DATES}
    daily=_read_l1_dataset(cfg(),'daily_price',required_columns=('date','code','close'),start_date=DATES[0],end_date=DATES[-1])
    output=[]
    def normalized(series):return series.map(lambda c:(c.decode() if isinstance(c,bytes) else str(c)).split('.')[0])
    for record in replay:
        if record['market']!='XSHE':continue
        day=record['date'];started=active_monotonic();local=base/'replay/XSHE'/day/'input'
        manifests={t:json.loads((Path(record['input']['root'])/(t+'-complete.json')).read_text()) for t in ('order','trade','cancel')}
        def pages(table,columns):
            for index,item in enumerate(manifests[table]['files']):
                p=local/f'{table}-{index:04}.parquet'
                if sha(p)!=item['sha256']:raise ValueError('zero-fill source checksum differs')
                yield pd.read_parquet(p,columns=columns)
        pieces=[];native_types=Counter()
        for f in pages('order',['code','channel_no','order_id','qty','data_time','ord_type']):
            kind=f.ord_type.map(lambda v:v.decode() if isinstance(v,bytes) else str(v)).str[:1]
            ts=pd.to_datetime(f.data_time);window=ts.ge(day+' 09:30:00')&ts.lt(day+' 09:35:00')
            native_types.update(kind.loc[window].value_counts().to_dict())
            pieces.append(f.loc[kind.isin(('M','U'))].copy())
        order=pd.concat(pieces,ignore_index=True);order['code']=normalized(order.code)
        ids=order.order_id.unique();trade_keys=set();parts=[]
        for f in pages('trade',['code','channel_no','bid_id','ask_id']):
            for side in ('bid_id','ask_id'):
                p=f.loc[f[side].isin(ids),['code','channel_no',side]].copy();p['code']=normalized(p.code)
                trade_keys.update(p.itertuples(index=False,name=None))
        for f in pages('cancel',['seq','code','channel_no','order_id','qty','data_time']):
            p=f.loc[f.order_id.isin(ids)].copy();p['code']=normalized(p.code);parts.append(p)
        cancel=pd.concat(parts,ignore_index=True)
        close=daily.loc[daily.date.eq(prior[day])].set_index('code').close.to_dict() if prior[day] else {}
        result=zero_market_strata(order,trade_keys,cancel,close)
        output.append(dict(date=day,seconds=active_monotonic()-started,native_truth_orders_by_type=dict(native_types),
            price_bin_basis='previous trading day close from existing reference cache; unknown when unavailable',**result))
    return output


def query_phases(root):
    result={}
    fields=('query_count','read_rows','retained_rows','discarded_rows','bytes_read','call_seconds',
            'first_row_seconds','drain_seconds','sql_lock_wait_seconds','trading_window_wait_seconds',
            'sql_first_byte_seconds','transfer_after_first_byte_seconds','parse_seconds','grouping_seconds')
    with (Path(root)/'queries.jsonl').open() as source:
        for line in source:
            row=json.loads(line);key=tuple(row[k] for k in ('market','stage','date','table'))+(row.get('status','unrecorded'),)
            counters=result.setdefault(key,Counter());counters.update({k:row.get(k,0) for k in fields})
            counters['max_completed_query_rows']=max(counters['max_completed_query_rows'],row.get('max_completed_query_rows',0))
            counters['max_completed_query_bytes']=max(counters['max_completed_query_bytes'],row.get('max_completed_query_bytes',0))
    return [dict(zip(('market','stage','date','table','status'),key))|dict(counters) for key,counters in sorted(result.items())]


def contract_checkpoint_key(record):
    validator=ast.dump(ast.parse(inspect.getsource(validate_contract_frame)),include_attributes=False)
    identity=dict(schema='sse-v2-contract-checkpoint-v1',version=VERSION,seed=SEED,m=M,types=TYPES,
        validator=validator,columns=CONTRACT_COLUMNS,
        record={k:record[k] for k in ('market','date','alternative','identity','payloads','endpoint_streams')})
    return hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()


def validate_contract_record(record,directory):
    key=contract_checkpoint_key(record);checkpoint=Path(directory)/(key+'.json')
    if checkpoint.exists():
        cached=json.loads(checkpoint.read_text())
        if cached['schema']!='sse-v2-contract-checkpoint-v1' or cached['identity']!=key:
            raise ValueError('contract checkpoint identity differs')
        def checked(item):
            if sha(item['path'])!=item['sha256']:raise ValueError('final v2 payload checksum differs')
        # 哈希读取释放 GIL；有界并行回读核对文件内容，无需再次展开抽样数组。
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(checked,[*record['payloads'],*record['endpoint_streams']]))
        return cached['result']
    totals=Counter()
    for item in record['payloads']:
        if sha(item['path'])!=item['sha256']:raise ValueError('final v2 payload checksum differs')
        frame=pd.read_parquet(item['path'],columns=CONTRACT_COLUMNS)
        totals.update(validate_contract_frame(frame,record['identity']))
    if {v['direction'] for v in record['endpoint_streams']}!={'lower','upper'}:
        raise ValueError('both endpoint streams required')
    for view in record['endpoint_streams']:
        if sha(view['path'])!=view['sha256']:raise ValueError('endpoint stream catalog checksum differs')
        catalog=json.loads(Path(view['path']).read_text())
        if catalog['pages']!=record['payloads'] or catalog['identity']!=record['identity']:
            raise ValueError('endpoint stream sources differ')
        if view['direction']+'_flow_quantity' not in catalog['columns']:
            raise ValueError('endpoint quantity column absent')
    result=dict(market=record['market'],date=record['date'],alternative=record['alternative'],**totals)
    write(checkpoint,dict(schema='sse-v2-contract-checkpoint-v1',identity=key,result=result))
    return result


def projection_costs(replay,base):
    results=[]
    for record in replay:
        day=Path(base)/'replay'/record['market']/record['date'];values=[]
        for p in day.glob('*.json'):
            if len(p.stem)!=6 or not p.stem.isdigit():continue
            if not research_stock(record['market'],p.stem):continue
            r=json.loads(p.read_text());values.append(r['seconds'])
        results.append(dict(market=record['market'],date=record['date'],stock_days=len(values),
            stock_projection_seconds_sum=float(sum(values)),stock_projection_seconds_quantiles={str(q):float(np.quantile(values,q)) for q in (0,.5,.9,.95,.99,1)},
            interpretation='sum of concurrent individual stock wall times, excluding Parquet writes; not additive with total phase wall time'))
    return results


def measured_stage_costs(records):
    """按独立执行记录描述完整成本；接续墙钟仅用于描述本次工作。"""
    measurements=[]
    for record in records:
        count=record.get('stock_days',record.get('source_stock_days',record.get('stocks',0)))
        if not count:continue
        timings=record.get('page_timings',[])
        reused_stocks=int(record.get('reused_stocks',0))
        reused_pages=sum(bool(t.get('reused',False)) for t in timings)
        computed=record.get('computed_stocks')
        complete=not reused_stocks and not reused_pages and (computed is None or computed==count)
        seconds=float(record['seconds'])
        cost=seconds/count if complete else None
        measurements.append({k:record[k] for k in ('market','date','alternative') if k in record}|dict(
            stock_days=count,seconds=seconds,complete_execution=complete,
            reused_stocks=reused_stocks,computed_stocks=computed,reused_pages=reused_pages,
            workers=record.get('compute_workers',record.get('workers')),
            page_workers=sorted({t['workers'] for t in timings if 'workers' in t}),
            stock_day_seconds=cost,
            extrapolated_601_day_seconds_per_stock=cost*601 if cost is not None else None,
            extrapolated_601_phase_seconds=seconds*601 if complete else None))
    return dict(schema='sse-complete-execution-costs-v1',measurements=measurements,
        interpretation='each complete execution is extrapolated independently at its observed configuration; '
                      'resume receipts report only the work performed; no 601-day run or memory forecast')


def compact_snapshot(record):
    stocks=record['by_stock'];classes=Counter();levels=Counter();times=Counter()
    for r in stocks:
        classes.update(r['classifications']);levels.update(r['mismatch_side_levels']);times.update(r['mismatch_time_bins'])
    return {k:v for k,v in record.items() if k!='by_stock'}|dict(
        unique_frames=sum(r['unique_frames'] for r in stocks),matched_unique=sum(r['matched_unique'] for r in stocks),
        classifications=dict(classes),mismatch_side_levels=dict(levels),mismatch_time_bins=dict(times),
        sustained_runs=sum(r['sustained_runs'] for r in stocks),sustained_max_seconds=max((r['sustained_max_seconds'] for r in stocks),default=0),
        by_board=[dict(board=b,stocks=len(part),snapshots=sum(r['snapshots'] for r in part),matched=sum(r['matched'] for r in part))
                  for b in sorted({r['board'] for r in stocks}) if (part:=[r for r in stocks if r['board']==b])])


def guard_receipts(base):
    result=[];seen=set()
    for pointer in sorted(list(base.glob('*-guard.pointer'))+[base/'inputs-guard.json']):
        if not pointer.exists():continue
        target=Path(pointer.read_text().strip())
        if str(target) in seen:continue
        seen.add(str(target));v=json.loads(target.read_text())
        if v.get('exit_code') is None:continue
        result.append(dict(pointer=str(pointer),manifest=str(target),sha256=sha(target),
            **{k:v.get(k) for k in ('scope_unit','git_revision','exit_code','resource_usage','resource_evidence',
                                  'scope_memory_peak_bytes','business_command_timing','trading_window')}))
    return result


def archive_receipt(source,root,name):
    local=source.with_name(source.name+'.evidence.gz')
    with open(source,'rb') as incoming,open(local,'wb') as target:
        with gzip.GzipFile(filename='',mode='wb',fileobj=target,mtime=0) as outgoing:
            __import__('shutil').copyfileobj(incoming,outgoing)
    return save_payload(local,root/'evidence'/(sha(source)+'-'+name),root)


def run_evidence(root=ROOT,base=BASE):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('evidence computation requires wenjie')
    root,base=Path(root),Path(base);started=active_monotonic();out=base/'evidence';out.mkdir(parents=True,exist_ok=True)
    sources={name:base/path for name,path in [('replay','replay/summary.json'),('estimates','models/estimates.json'),
        ('overlap','models/overlap.json'),('forward','forward/summary.json'),('snapshots','snapshot-publication-audit/summary.json'),
        ('cancel_ids','cancel-ids/summary.json')]}
    loaded={k:json.loads(p.read_text()) for k,p in sources.items()}
    replay=loaded['replay']['days'];estimates=loaded['estimates']['days']
    if {(r['market'],r['date']) for r in replay}!={(m,d) for m in ('XSHG','XSHE') for d in DATES}:raise ValueError('22 full replay dates required')
    if any(r['rule_errors'] or r['counterexamples'] for r in replay):raise ValueError('rule counterexamples remain')
    expected={(m,d,'sse_only' if m=='XSHG' and d in HOLDOUT_DATES else 'own_exchange') for m in ('XSHG','XSHE') for d in DATES}|{('XSHG',d,'szse_tail_reference') for d in HOLDOUT_DATES}
    if {(r['market'],r['date'],r['alternative']) for r in estimates}!=expected:raise ValueError('all v2 payload alternatives required')
    for name,dates in [('forward',HOLDOUT_DATES),('snapshots',SNAPSHOT_DATES),('cancel_ids',('2024-01-02','2026-06-30'))]:
        if {r['date'] for r in loaded[name]['days']}!=set(dates):raise ValueError('incomplete evidence: '+name)
    contracts=[]
    for record in estimates:
        contracts.append(validate_contract_record(record,out/'contract-validation'))
        print(json.dumps(contracts[-1]),flush=True)
    archives=[dict(name=name,**archive_receipt(p,root,name+'.json.gz')) for name,p in sources.items()]
    for market in ('XSHE','XSHG'):
        p=base/'models'/f'{market}-fit.json';archives.append(dict(name=market+'_fit',**archive_receipt(p,root,market+'-fit.json.gz')))
    result=dict(schema='original-order-v2-public-aggregate-evidence-v1',
        execution=dict(account='wenjie',wangly_accessed=False,factors_executed=False,seed=SEED,m=M),
        archived_receipts=archives,contracts=contracts,
        order_ids=loaded['cancel_ids'],snapshot_coverage=json.loads((root/'snapshot-coverage.json').read_text()),
        replay=[{k:v for k,v in r.items() if k in ('market','date','stock_days','complete_stock_days','rule_errors','counterexamples','mask','seconds','order_rows','peak_source_bytes','peak_ipc_admitted_bytes','workers','phase_seconds','clock','scope','selection_identity_sha256','scope_processing_seconds','replay_seconds')}|
                dict(failure_classes=dict(Counter(x['status'] for x in r['failures'])),
                     strata=[dict(stratum=s['stratum'],feasible=s['feasible'],v1=compact_metrics(s['v1'])) for s in r['strata']]) for r in replay],
        estimates=[{k:v for k,v in r.items() if k not in ('scores','payloads','source_order_payloads')}|
                   dict(scores=[dict(stratum=s['stratum'],metrics=compact_metrics(s['metrics'])) for s in r.get('scores',[])]) for r in estimates],
        fit={m:json.loads((base/'models'/f'{m}-fit.json').read_text()) for m in ('XSHE','XSHG')},
        overlap=loaded['overlap'],forward=loaded['forward'],snapshots=[compact_snapshot(r) for r in loaded['snapshots']['days']],
        guards=guard_receipts(base),query_budget=json.loads((root/'budget.json').read_text()),
        local_page_read_benchmark=json.loads((base/'local-page-benchmark.json').read_text()),
        query_phases=query_phases(root),projection_costs=projection_costs(replay,base),
        quantity_training_hypothesis=json.loads((base/'models/XSHE-quantity-training-hypothesis.json').read_text()))
    result['zero_market']=zero_market_evidence(replay,base)
    for name,records in [('replay',replay),('estimates',estimates),('snapshot_audit',loaded['snapshots']['days']),('forward',loaded['forward']['days'])]:
        result.setdefault('measured_costs',{})[name]=measured_stage_costs(records)
    result['validation_seconds']=active_monotonic()-started
    registry=json.loads((root/'storage.json').read_text());result['registered_payload_bytes']=sum(e['bytes'] for e in registry['files'])
    result['registered_payload_count']=len(registry['files'])
    known={Path(e['path']) for e in registry['files']}
    metadata={root/n for n in ('budget.json','queries.jsonl','storage.json','inputs.json','snapshot-coverage.json')}
    for e in json.loads((root/'inputs.json').read_text())['days']:
        source=Path(e['root'])
        if source.is_relative_to(root):metadata.update(source/(t+'-complete.json') for t in ('order','trade','cancel'))
    metadata.update(Path(g['manifest']) for g in result['guards'])
    result['known_metadata_bytes']=sum(p.stat().st_size for p in metadata-known if p.exists())
    write(out/'aggregate.json',result);save_payload(out/'aggregate.json',root/'evidence'/('aggregate-'+sha(out/'aggregate.json')+'.json'),root)
    print(json.dumps(dict(evidence=str(out/'aggregate.json'),seconds=result['validation_seconds'],payload_bytes=result['registered_payload_bytes'])),flush=True)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=ROOT);p.add_argument('--base',type=Path,default=BASE)
    a=p.parse_args();run_evidence(a.root,a.base)
