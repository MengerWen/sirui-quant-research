"""既存深市缓存上的多日公开回环与时钟稳健性，有界分层抽样。"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import time

import run_sse_adapter_closure_market as m

a,c,common,np,pd = m.a,m.c,m.common,m.np,m.pd
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-residual-polish-20261024')
RAW = Path('/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013/raw/XSHE')


def choose_sample(counts, size=96):
    ranked=sorted(counts,key=lambda code:(counts[code],code))
    quantiles={ranked[int(i)] for i in np.linspace(0,len(ranked)-1,min(size,len(ranked)),dtype=int)}
    fixed={'000725','000958','002661','301063','301331','300466','300750'} & set(ranked)
    return sorted(quantiles|fixed|set(ranked[-3:]),key=lambda code:(-counts[code],code))


def worker(code):
    result=m.market_worker(code)
    if result['status']=='completed':
        started,cpu=time.perf_counter(),time.process_time()
        try:
            _,events,plan,facts,baseline=a.source.stock_inputs(code)
            native_depth,_,_=common.depth_projection(events,facts,plan)
            values,_,timing=common.evaluate(events,baseline,plan)
            result['vectors']['native']=common.aligned_values({**values,**native_depth})
            result['timings']['native']=timing
        except Exception as error:
            result.update(status='error',error=str(error))
        result['wall_seconds']+=time.perf_counter()-started
        result['cpu_seconds']+=time.process_time()-cpu
        a.reclaim_worker_memory()
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date',required=True,choices=('2024-07-01','2024-10-08'))
    p.add_argument('--sample-size',type=int,default=96)
    p.add_argument('--budget',type=float,default=1500)
    args=p.parse_args()
    if os.environ.get('USER')!='wenjie':p.error('wenjie only')
    start=a.active_monotonic(); a.DAY=args.date
    identity=common.prepare_cached_day(args.date,RAW/args.date)
    common.ENGINE.config=replace(common.ENGINE.config,replay_options=a.source.REPLAY)
    codes=sorted(code for code in common.INDICES['order'] if code.startswith(('00','30')))
    bases=(600000,601000,603000,605000)
    a.FAKE={code:str(bases[i//1000]+i%1000) for i,code in enumerate(codes)}
    parts=[[],[],[]]
    def consume_publication(row):
        for target,frame in zip(parts,row['frames']):target.append(frame)
    _,publication_timing=a.pool_run(a.publication,codes,budget=600,consume=consume_publication)
    frames=dict(zip(('order','trade','cancel'),[pd.concat(x,ignore_index=True) for x in parts]))
    a.Q,clock_timing=a.channel_indices(frames)
    del parts,frames
    counts={code:sum(len(common.INDICES[n].get(code,())) for n in common.INDICES) for code in codes}
    selected=choose_sample(counts,args.sample_size)
    a.SAMPLE=set(selected)
    m.ALLOW=tuple(json.loads((c.ROOT/'whitelist.json').read_text())['allowed'])
    rows,timing=a.pool_run(worker,selected,budget=args.budget)
    complete=[r for r in rows if r['status']=='completed']
    directory=ROOT/('crossday-'+args.date);directory.mkdir(exist_ok=True)
    tables={}
    if complete:
        for left,right in (('px_S','px_H'),('act_S','act_H'),('px_S','px_Q'),('native','px_S'),('native','act_S')):
            frame=m.error_table(np.array([r['vectors'][left] for r in complete]),np.array([r['vectors'][right] for r in complete]),common.COLUMNS)
            name=left+'-vs-'+right
            frame.to_csv(directory/(name+'.csv'),index=False)
            tables[name]=dict(changed_columns=int(frame.changed.gt(0).sum()),missing_changes=int(frame.missing_changes.sum()),
                largest_scaled_p99=frame.sort_values('scaled_p99',ascending=False).head(5).to_dict('records'))
        arrays={key:np.array([r['vectors'][key] for r in complete]) for key in complete[0]['vectors']}
        # 仅保存有界样本的向量，用于统一样本尺度复核，不保存订单分数。
        np.savez_compressed(directory/'vectors.npz',codes=np.array([r['code'] for r in complete]),columns=np.array(common.COLUMNS),**arrays)
    for row in rows:
        row.pop('vectors',None)
    result=dict(date=args.date,revision=a.revision(),identity=identity,selection=dict(population=len(codes),stocks=len(selected),
        rule='96 个事件数等距分位，加最重三股和已知残差股；以实际存在代码为准',codes=selected),
        tables=tables,records=rows,publication_timing=publication_timing,clock_timing=clock_timing,timing=timing,
        end_to_end_seconds=a.active_monotonic()-start,interpretation='冻结 R19 的跨日诊断，不是历史预测或沪市独立定参')
    a.write(directory/'summary.json',result)
    print(json.dumps(dict(date=args.date,completed=len(complete),errors=[r.get('error') for r in rows if r['status']!='completed'],
        comparisons={k:{n:v for n,v in x.items() if n!='largest_scaled_p99'} for k,x in tables.items()},timing=timing)),flush=True)
    return int(len(complete)!=len(selected))


if __name__=='__main__':
    raise SystemExit(main())
