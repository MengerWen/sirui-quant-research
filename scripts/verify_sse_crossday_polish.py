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
    from szse_factor_reuse import matching_reuse
    with matching_reuse() as reuse:
        result=m.market_worker(code)
    result['matching_reuse']=dict(reuse)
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


def phase_worker(task):
    from szse_factor_reuse import matching_reuse
    code,phase=task
    started,cpu=time.perf_counter(),time.process_time()
    print(json.dumps(dict(code=code,phase=phase,status='started')),flush=True)
    try:
        if phase=='native':
            _,events,plan,facts,baseline=a.source.stock_inputs(code)
            depth,_,_=common.depth_projection(events,facts,plan)
            values,_,timing=common.evaluate(events,baseline,plan)
            result=dict(code=code,status='completed',vectors=dict(native=common.aligned_values({**values,**depth})),
                timings=dict(native=timing))
        else:
            labels={'px':('S','H'),'act':('S','H')} if phase=='public' else {'px':('Q',)}
            with matching_reuse() as reuse:
                result=m.market_worker(code,variant_labels=labels)
            result['matching_reuse']=dict(reuse)
    except Exception as error:
        result=dict(code=code,status='error',error=str(error))
    result.update(phase=phase,wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu)
    print(json.dumps({k:result[k] for k in ('code','phase','status','wall_seconds')}),flush=True)
    a.reclaim_worker_memory()
    return result


def merge_phases(code,phases):
    selected=[p for p in phases if p['code']==code]
    if {p['phase'] for p in selected}!={'public','clock','native'} or any(p['status']!='completed' for p in selected):
        return dict(code=code,status='error',error='incomplete phase evaluation',
            phases=[{k:v for k,v in p.items() if k!='vectors'} for p in selected])
    public=next(p for p in selected if p['phase']=='public')
    result={k:v for k,v in public.items() if k not in ('vectors','timings','phase')}
    result.update(vectors={},timings={},phase_costs=[])
    for row in selected:
        if result['vectors'].keys() & row['vectors'].keys():raise ValueError('duplicate phase vectors')
        if 'comparison' in row and row['comparison']!=public['comparison']:raise ValueError('phase input identity changed')
        result['vectors'].update(row['vectors']);result['timings'].update(row['timings'])
        result['phase_costs'].append({k:row[k] for k in ('phase','wall_seconds','cpu_seconds')})
    if set(result['vectors'])!={'native','px_S','px_H','px_Q','act_S','act_H'}:raise ValueError('phase columns incomplete')
    result['wall_seconds']=max(r['wall_seconds'] for r in selected)
    result['cpu_seconds']=sum(r['cpu_seconds'] for r in selected)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date',required=True,choices=('2024-07-01','2024-10-08'))
    p.add_argument('--sample-size',type=int,default=96)
    p.add_argument('--budget',type=float,default=1500)
    p.add_argument('--resume-from',type=Path)
    p.add_argument('--recheck',nargs='+',default=[])
    p.add_argument('--output-name')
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
    resume=None
    if args.resume_from:
        prior=json.loads((args.resume_from/'summary.json').read_text())
        if prior['date']!=args.date or prior['selection']['codes']!=selected or prior['identity']['parameter_sha256']!=identity['parameter_sha256']:
            raise ValueError('resume date, sample or parameter identity differs')
        if prior['identity']['sources']!=identity['sources']:raise ValueError('resume input source identity differs')
        recheck=set(args.recheck)
        if recheck-set(selected):raise ValueError('recheck stock outside sample')
        rows=[r for r in prior['records'] if r['status']=='completed' and r['code'] not in recheck]
        for row in rows:row.setdefault('execution_revision',prior['revision'])
        with np.load(args.resume_from/'vectors.npz',allow_pickle=False) as archive:
            if archive['columns'].tolist()!=list(common.COLUMNS):raise ValueError('resume columns differ')
            positions={code:i for i,code in enumerate(archive['codes'].tolist())}
            if set(positions)!={r['code'] for r in prior['records'] if r['status']=='completed'}:raise ValueError('resume stock vector identity differs')
            for row in rows:
                row['vectors']={key:archive[key][positions[row['code']]] for key in archive.files if key not in ('codes','columns')}
        pending=sorted(set(selected)-{r['code'] for r in rows})
        phases,timing=a.pool_run(phase_worker,[(code,phase) for code in pending for phase in ('public','clock','native')],budget=args.budget)
        for code in pending:
            row=merge_phases(code,phases)
            if row['status']=='completed' and code in recheck:
                with np.load(args.resume_from/'vectors.npz',allow_pickle=False) as archive:
                    original={key:archive[key][positions[code]] for key in row['vectors']}
                row['recheck_bitwise_equal']=all(m.c.exact(row['vectors'][key],original[key]).all() for key in original)
                if not row['recheck_bitwise_equal']:raise ValueError('recheck factor vector differs: '+code)
            rows.append(row)
        resume=dict(source=str(args.resume_from),summary_sha256=a.sha(args.resume_from/'summary.json'),
            source_revision=prior['revision'],vectors_sha256=a.sha(args.resume_from/'vectors.npz'),
            reused_stocks=len(selected)-len(pending),recomputed_stocks=pending,rechecked_stocks=sorted(recheck))
    else:
        if args.recheck:p.error('--recheck requires --resume-from')
        rows,timing=a.pool_run(worker,selected,budget=args.budget)
    complete=[r for r in rows if r['status']=='completed']
    name=args.output_name or 'crossday-'+args.date
    if Path(name).name!=name:raise ValueError('output name must stay inside the task root')
    directory=ROOT/name;directory.mkdir(exist_ok=True)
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
        row.setdefault('execution_revision',a.revision())
    result=dict(date=args.date,revision=a.revision(),identity=identity,selection=dict(population=len(codes),stocks=len(selected),
        rule='96 个事件数等距分位，加最重三股和已知残差股；以实际存在代码为准',codes=selected),
        tables=tables,records=rows,publication_timing=publication_timing,clock_timing=clock_timing,timing=timing,
        end_to_end_seconds=a.active_monotonic()-start,resume=resume,interpretation='冻结 R19 的跨日诊断，不是历史预测或沪市独立定参')
    a.write(directory/'summary.json',result)
    print(json.dumps(dict(date=args.date,completed=len(complete),errors=[r.get('error') for r in rows if r['status']!='completed'],
        comparisons={k:{n:v for n,v in x.items() if n!='largest_scaled_p99'} for k,x in tables.items()},timing=timing)),flush=True)
    return int(len(complete)!=len(selected))


if __name__=='__main__':
    raise SystemExit(main())
