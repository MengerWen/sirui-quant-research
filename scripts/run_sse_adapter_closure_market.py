"""公开输入白名单、全市场引擎与时钟误差验收，仅在 wenjie 运行。"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import time
import traceback

import run_sse_adapter_closure as c
from algobench.audits.public_input_whitelist import CANDIDATES, perturb

a,common,np,pd,ROOT=c.a,c.common,c.np,c.pd,c.ROOT
ALLOW=()
SELECTED_CANDIDATES=CANDIDATES


def tables(value):
    return [(name,getattr(value,name)) for name in ('events','lifecycle','event_prestate')]+[
        ('poststate',value.event_prestate.attrs['szse_post_state_frame'].frame)]


def static_reads():
    rows=[]
    names=[x.removeprefix('attrs.') for x in CANDIDATES]
    aliases={'VENDOR_AGGRESSOR_SIDE_COLUMN':'vendor_aggressor_side_raw'}
    pattern=re.compile(r'\b('+'|'.join(re.escape(x) for x in names+list(aliases))+r')\b')
    for root in (a.REPO/'因子/algobench/src/algobench',a.REPO/'lv2_snapshot_workspace/src/snapshot',
                 a.REPO/'因子/lowlat/src/lowlat'):
        for path in sorted(root.rglob('*.py')):
            if '/audits/' in path.as_posix(): continue
            for n,line in enumerate(path.read_text(encoding='utf-8').splitlines(),1):
                for name in sorted(set(pattern.findall(line))):
                    rows.append(dict(candidate=aliases.get(name,name),path=str(path.relative_to(a.REPO)),line=n,source=line.strip()))
    pd.DataFrame(rows).to_csv(ROOT/'whitelist-static-occurrences.csv',index=False)
    return len(rows)


def whitelist_worker(code):
    start,cpu=a.active_monotonic(),time.process_time()
    try:
        raw=a.szse_raw(code)
        a.Q[int(raw[0].channel_no.iloc[0])]=a.TruthClock(raw,a.publication(code)['frames'])
        s,_,_,events,plan,facts,baseline,*_=a.loop_inputs(code)
        from algobench.depth_match_panel import project_depth_match_events
        depth=project_depth_match_events(events,replay_plan=plan)
        tests=[]
        for variant in ('px','act'):
            value=replace(s,options=replace(s.options,response_variant=variant))
            original,timing=a.engine_values(value,baseline,native_depth=depth,facts=facts)
            for candidate in SELECTED_CANDIDATES:
                try:
                    changed=perturb(value,candidate,seed=int(code)+1701)
                    output,measured=a.engine_values(changed,baseline,native_depth=depth,facts=facts)
                    equal=c.exact(original,output)
                    tests.append(dict(candidate=candidate,variant=variant,passed=bool(equal.all()),
                        execution_revision=a.revision(),
                        columns=len(original),changed_columns=[k for k,ok in zip(common.COLUMNS,equal) if not ok],
                        original_sha256=a.digest(original),perturbed_sha256=a.digest(output),timing=measured))
                except Exception as error:
                    tests.append(dict(candidate=candidate,variant=variant,passed=False,error=str(error)))
        result=dict(code=code,status='completed',tests=tests)
    except Exception as error:
        a.require_cache_integrity(error)
        result=dict(code=code,status='error',error=str(error),traceback=traceback.format_exc())
    a.reclaim_worker_memory()
    result.update(wall_seconds=a.active_monotonic()-start,cpu_seconds=time.process_time()-cpu)
    return result


def whitelist(args):
    global SELECTED_CANDIDATES
    SELECTED_CANDIDATES=tuple(args.candidates or CANDIDATES)
    if set(SELECTED_CANDIDATES)-set(CANDIDATES): raise ValueError('unknown whitelist candidate')
    prior=json.loads((ROOT/'whitelist.json').read_text()) if args.candidates else None
    codes,identity=a.initialize_szse()
    ranked=a.source.population(set(a.SAMPLE)-{'000725'}).sort_values(['N','code'])
    selected=ranked.iloc[np.linspace(0,len(ranked)-1,10,dtype=int)].code.tolist()
    rows,timing=a.pool_run(whitelist_worker,selected,budget=args.budget)
    if prior is not None:
        existing={r['code']:r for r in prior['records']}
        if set(existing)!=set(selected): raise ValueError('whitelist repair sample differs')
        for row in rows:
            if row.get('status')=='completed':
                row['tests']=[dict(t,execution_revision=t.get('execution_revision',prior['revision']))
                    for t in existing[row['code']]['tests'] if t['candidate'] not in SELECTED_CANDIDATES]+row['tests']
    allowed=[name for name in CANDIDATES if len(rows)==10 and
        all(r.get('status')=='completed' and len([t for t in r['tests'] if t['candidate']==name])==2
            and all(t['passed'] for t in r['tests'] if t['candidate']==name) for r in rows)]
    a.write(ROOT/'whitelist.json',dict(revision=a.revision(),identity=identity,
        sample=ranked.loc[ranked.code.isin(selected),['code','N']].to_dict('records'),
        candidates=CANDIDATES,allowed=allowed,records=rows,timing=timing,static_occurrences=static_reads()))
    print(json.dumps(dict(allowed=allowed,failed=sorted(set(CANDIDATES)-set(allowed)))),flush=True)


def comparable(value):
    result={}
    for name,frame in tables(value):
        frame=frame.copy(deep=False)
        frame=frame.drop(columns=[k for k in ALLOW if not k.startswith('attrs.') and k in frame])
        frame.attrs={k:v for k,v in frame.attrs.items() if k!='szse_post_state_frame' and 'attrs.'+k not in ALLOW}
        result[name]=a.input_frame_identity(frame,{})
    return result


def input_comparison(s,h):
    left,right=comparable(s),comparable(h)
    result={}
    samples=[]
    for (name,x),(_,y) in zip(tables(s),tables(h)):
        l,r=left[name],right[name]
        changed=[k for k in x if k not in ALLOW and (k not in y or l['values'].get(k)!=r['values'].get(k))]
        result[name]=dict(equal=l['hash']==r['hash'],hashes=[l['hash'],r['hash']],
            rows=[len(x),len(y)],changed_columns=changed,index_equal=l['index']==r['index'],
            attrs_changed=[k for k in set(l['attrs'])|set(r['attrs']) if a.digest(l['attrs'].get(k))!=a.digest(r['attrs'].get(k))])
        if len(x)==len(y):
            for col in changed[:3]:
                if col not in y: continue
                for i,(xx,yy) in enumerate(zip(x[col],y[col])):
                    if a.digest(xx)!=a.digest(yy):
                        identity={k:str(x.iloc[i][k]) for k in ('seq','event_leg','action_order_id','order_id') if k in x}
                        samples.append(dict(table=name,column=col,row=i,identity=identity,S=str(xx)[:256],H=str(yy)[:256]))
                        break
    return result,samples[:6]


def market_worker(code, *, variant_labels=None):
    start,cpu=a.active_monotonic(),time.process_time()
    try:
        if code=='000725': print(json.dumps(dict(code=code,phase='input',status='started')),flush=True)
        (s,h,q,events,plan,facts,baseline,reconstruction,*_),input_timing=a.measure(a.loop_inputs,code)
        if code=='000725': print(json.dumps(dict(code=code,phase='input',status='completed',timing=input_timing)),flush=True)
        comparison,samples=input_comparison(s,h)
        from algobench.depth_match_panel import project_depth_match_events
        deep=a.depth_projection(reconstruction)
        deep['Q_observable']=True
        deep['origin_observable']=True
        native_depth=project_depth_match_events(events,replay_plan=plan)
        public=a.sse_facts(reconstruction)
        ends=np.array([o.initial_trades[-1][0] if o.initial_trades else o.native_add_seq
            for o in reconstruction.orders.values() if o.observed_qty>0],np.int64)
        public['initial_end_seq']=ends//2
        qfacts=public.copy()
        qfacts['initial_end_seq']=a.Q[reconstruction.channel_no].map_sequence(ends)
        vectors,timings={},{}
        selected=variant_labels if variant_labels is not None else {
            variant:('S','H','Q') if variant=='px' else ('S','H')
            for variant in (('px','act') if code in a.SAMPLE else ('px',))}
        for variant,labels in selected.items():
            for label in labels:
                value={'S':s,'H':h,'Q':q}[label]
                value=replace(value,options=replace(value.options,response_variant=variant))
                if code=='000725': print(json.dumps(dict(code=code,phase='engine',variant=variant,input=label,status='started')),flush=True)
                vector,timing=a.engine_values(value,baseline,native_depth=native_depth if label=='S' else deep,
                    facts=facts if label=='S' else public if label=='H' else qfacts)
                if code=='000725': print(json.dumps(dict(code=code,phase='engine',variant=variant,input=label,status='completed',
                    wall_seconds=timing['wall_seconds'],cpu_seconds=timing['cpu_seconds'])),flush=True)
                key=variant+'_'+label
                vectors[key]=vector
                timings[key]=timing
        removed_zero={int(item.removed_cancel_seq) for oid,item in plan.classifications.items()
            if oid not in facts.index and pd.notna(item.removed_cancel_seq)}
        remaining={name:int((frame.seq.isin(removed_zero) &
            (frame.etype.eq('cancel') if name=='events' else frame.event_leg.eq('cancel'))).sum())
            for name,frame in tables(s) if name!='lifecycle'}
        result=dict(code=code,status='completed',comparison=comparison,samples=samples,
            vectors=vectors,timings=timings,input_timing=input_timing,
            zero_visible_automatic_cancels=len(removed_zero),automatic_cancel_rows_by_table=remaining,
            automatic_cancel_rows_remaining=int((s.events.etype.eq('cancel') &
                s.events.seq.isin(facts.attrs.get('removed_cancel_sequences',()))).sum()))
    except Exception as error:
        a.require_cache_integrity(error)
        result=dict(code=code,status='error',error=str(error),traceback=traceback.format_exc())
    a.reclaim_worker_memory()
    result.update(wall_seconds=a.active_monotonic()-start,cpu_seconds=time.process_time()-cpu)
    return result


def error_table(left,right,columns):
    from scipy.stats import rankdata
    rows=[]
    equal=c.exact(left.ravel(),right.ravel()).reshape(left.shape)
    for j,column in enumerate(columns):
        s,h=left[:,j],right[:,j]
        finite_s=s[np.isfinite(s)]
        scale=float(np.subtract(*np.quantile(finite_s,[.75,.25]))/1.349) if len(finite_s) else np.nan
        rule='IQR/1.349'
        if scale==0:
            scale=float(np.std(finite_s));rule='standard_deviation_ddof0'
        paired=np.isfinite(s)&np.isfinite(h)
        delta=np.abs(h[paired]-s[paired])
        scaled=delta/scale if scale>0 else np.full(len(delta),np.nan)
        relative=delta/np.maximum(np.abs(s[paired]),1e-12)
        rho=None
        if paired.sum()>1 and np.std(s[paired])>0 and np.std(h[paired])>0:
            rho=float(np.corrcoef(rankdata(s[paired]),rankdata(h[paired]))[0,1])
        row=dict(column=column,stocks=len(s),paired_finite=int(paired.sum()),
            changed=int((~equal[:,j]).sum()),affected_fraction=float((~equal[:,j]).mean()),
            missing_changes=int((np.isfinite(s)!=np.isfinite(h)).sum()),scale=scale,scale_rule=rule,
            zero_scale=bool(scale==0),spearman=rho)
        for label,array in (('scaled',scaled),('relative_abs_S',relative)):
            valid=array[np.isfinite(array)]
            for key,q in (('median',.5),('p99',.99),('max',1.)):
                row[label+'_'+key]=float(np.quantile(valid,q)) if len(valid) else None
        rows.append(row)
    return pd.DataFrame(rows)


def market(args):
    global ALLOW
    start=a.active_monotonic()
    ALLOW=tuple(json.loads((ROOT/'whitelist.json').read_text())['allowed'])
    codes,identity=a.initialize_szse()
    parts=[[],[],[]]
    def publication_consume(row):
        for target,frame in zip(parts,row['frames']): target.append(frame)
    _,publication_timing=a.pool_run(a.publication,sorted(a.FAKE),budget=600,consume=publication_consume)
    frames=dict(zip(('order','trade','cancel'),[pd.concat(p,ignore_index=True) for p in parts]))
    a.Q,clock_timing=a.channel_indices(frames)
    del frames,parts
    refs=c.references()['v5']
    if tuple(refs['columns'])!=common.COLUMNS: raise ValueError('v5 column identity differs')
    values={}
    records=[]
    samples=[]
    def consume(row):
        if 'vectors' in row:
            vectors=row.pop('vectors'); values[row['code']]=vectors
            row['hashes']={k:a.digest(v) for k,v in vectors.items()}
            row['engine_comparison']={v:dict(columns=len(common.COLUMNS),changed_columns=[col for col,ok in
                zip(common.COLUMNS,c.exact(vectors[v+'_S'],vectors[v+'_H'])) if not ok])
                for v in ('px','act') if v+'_S' in vectors}
            row['v5_changed_columns']={v:[col for col,ok in zip(common.COLUMNS,c.exact(
                np.asarray([refs['vectors'][(row['code'],v)][col] for col in common.COLUMNS],float),vectors[v+'_S'])) if not ok]
                for v in ('px','act') if v+'_S' in vectors}
        available=max(0,30-len(samples))
        samples.extend(dict(code=row['code'],**sample) for sample in row.pop('samples',[])[:available])
        records.append(row)
    # 最重股先完整结束；不由全市场阶段的截止时间终止它。
    heavy_start=a.scope_sample()
    consume(market_worker('000725'))
    heavy_end=a.scope_sample()
    a.write(ROOT/'heavy-000725.json',{**records[0], 'scope_start':heavy_start,'scope_end':heavy_end})
    ranked=a.source.population(set(codes)).set_index('code').N
    rest=sorted(set(codes)-{'000725'},key=lambda code:(-int(ranked[code]),code))
    before=a.scope_sample()
    try:
        _,timing=a.pool_run(market_worker,rest,budget=max(60,args.budget-(a.active_monotonic()-start)),consume=consume)
    except TimeoutError:
        after=a.scope_sample()
        wall=after['wall']-before['wall']
        cpu=after['cpu_seconds']-before['cpu_seconds']
        timing=dict(status='budget_incomplete',wall_seconds=wall,cpu_seconds=cpu,
            average_effective_cores=cpu/wall,completed_tasks=len(records)-1,
            memory_peak_bytes=after['memory_peak_bytes'])
    complete=sorted(values)
    s,h,q=(np.asarray([values[code]['px_'+label] for code in complete],float) for label in ('S','H','Q'))
    clock=error_table(s,q,common.COLUMNS)
    clock.to_csv(ROOT/'q-equity-errors.csv',index=False)
    old=np.asarray([[refs['vectors'][(code,'px')][col] for col in common.COLUMNS] for code in complete],float)
    changes=error_table(old,s,common.COLUMNS)
    changes.insert(0,'variant','px')
    act_codes=[code for code in complete if 'act_S' in values[code]]
    if act_codes:
        old_act=np.asarray([[refs['vectors'][(code,'act')][col] for col in common.COLUMNS] for code in act_codes],float)
        current_act=np.asarray([values[code]['act_S'] for code in act_codes],float)
        act_changes=error_table(old_act,current_act,common.COLUMNS)
        act_changes.insert(0,'variant','act')
        changes=pd.concat([changes,act_changes],ignore_index=True)
    changes.to_csv(ROOT/'public-v5-changes.csv',index=False)
    a.save_receipt(ROOT/'market.json.gz',dict(revision=a.revision(),identity=identity,allow=ALLOW,
        expected_stocks=len(codes),completed_stocks=len(complete),act_expected=sorted(a.SAMPLE),
        records=records,samples=samples,publication_timing=publication_timing,clock_timing=clock_timing,
        timing=timing,heavy_seconds=heavy_end['wall']-heavy_start['wall'],
        full_vectors_persisted=False))
    print(json.dumps(dict(completed=len(complete),input_unequal=sum(any(not x['equal'] for x in r.get('comparison',{}).values())
        for r in records),engine_unequal=sum(bool(x['changed_columns']) for r in records for x in r.get('engine_comparison',{}).values()))),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=('whitelist','market'),required=True)
    p.add_argument('--budget',type=float,default=5400)
    p.add_argument('--candidates',nargs='+')
    args=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie': p.error('只能在 wenjie 执行')
    ROOT.mkdir(exist_ok=True)
    globals()[args.mode](args)


if __name__=='__main__': main()
