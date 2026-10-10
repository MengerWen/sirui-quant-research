"""Describe integer reconstruction and v2 distances from bounded SSE observations."""
from __future__ import annotations
import argparse
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import time
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(Path(__file__).parent))
from collect_inputs import load,sha,write
from algobench.sse_channel_sequence import CLOCK,build_channel_index,descriptive_kappas
from algobench.sse_clock import load_clock_profiles
from algobench.sse_clock_runtime import bind_clock
from algobench.sse_order_flow import profiled_sequence

def quantiles(x):
    x=np.asarray(x,dtype=float);x=x[np.isfinite(x)]
    return dict(count=len(x),minimum=float(x.min()) if len(x) else None,
        p01=float(np.quantile(x,.01)) if len(x) else None,p10=float(np.quantile(x,.1)) if len(x) else None,
        median=float(np.median(x)) if len(x) else None,p90=float(np.quantile(x,.9)) if len(x) else None,
        p99=float(np.quantile(x,.99)) if len(x) else None,maximum=float(x.max()) if len(x) else None)

def opening_publication_gaps(times,lower,upper):
    points=pd.DatetimeIndex(pd.to_datetime(times)).unique().sort_values()
    points=points[(points>=lower)&(points<upper)]
    starts=[lower]+list(points[:-1])
    return [(a,b) for a,b in zip(starts,points)
            if a<lower+pd.Timedelta(seconds=10) and (b-a).total_seconds()>=.3-1e-12]

def diagnostic(day,raw,out,sealed=None,saved=None,extra_raw=None,coverage_catalog=None):
    out.mkdir(parents=True,exist_ok=True);started=time.perf_counter()
    frames={t:load(raw,t) for t in ('order','trade','cancel')}
    receipt=json.loads((Path(raw)/'receipt.json').read_text());seed=set(receipt['reference_seed_codes'])
    target_channels=set().union(*(set(f.loc[f.code.isin(seed),'channel_no']) for f in frames.values()))
    coverage=None
    if coverage_catalog:
        catalogue={t:load(coverage_catalog,t) for t in frames}
        lower_members=sorted(set().union(*(set(f.loc[f.channel_no.isin(target_channels),'code']) for f in catalogue.values())))
        available=set().union(*(set(f.code) for f in frames.values()))
        if extra_raw:available.update(set().union(*(set(load(extra_raw,t).code) for t in frames)))
        if not set(lower_members).issubset(available):raise ValueError('channel members require supplemental narrow fields')
        coverage=dict(path=str(coverage_catalog),receipt_sha256=sha(Path(coverage_catalog)/'receipt.json'),
            bounds=json.loads((Path(coverage_catalog)/'receipt.json').read_text())['bounds'],
            catalogue_rows={t:len(f) for t,f in catalogue.items()},
            target_channel_lower_members=lower_members)
    supplementary=[]
    if extra_raw:
        for table in frames:
            f=load(extra_raw,table);selected=f.loc[f.channel_no.isin(target_channels)]
            supplementary.append(dict(table=table,rows=len(selected),codes=int(selected.code.nunique())))
            if len(selected):frames[table]=pd.concat([frames[table],selected[list(frames[table].columns)]],ignore_index=True)
    frames={t:f.loc[f.channel_no.isin(target_channels)].drop_duplicates().reset_index(drop=True) for t,f in frames.items()}
    indices=[]
    for ch in sorted(set().union(*(set(f.channel_no) for f in frames.values()))):
        indices.append(build_channel_index(frames['trade'],frames['order'],frames['cancel'],
            day=day,channel_no=int(ch),code_version=sha(Path(__file__))))
    kappas=descriptive_kappas(indices)
    indices=[replace(i,descriptive_kappa=kappas[i.channel_no]) for i in indices]
    v2_path=sealed;v2_note=None
    if v2_path is None and saved is not None:
        try:
            reference_path=saved/'reference.parquet';target_path=saved/'target-points.parquet'
            reference=pd.read_parquet(reference_path);target=pd.read_parquet(target_path)
            v2_path=out/'v2-descriptive-clock.json'
            revision=subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip()
            bind_clock(v2_path,reference,target,day=day,revision=revision,mapping='v2',
                evidence=dict(query_telemetry=[],source_mode='retained-company-server-observations',
                    input_files=[dict(path=str(p),sha256=sha(p)) for p in (reference_path,target_path)]))
        except Exception as e:v2_path=None;v2_note=f'{type(e).__name__}: {e}'
    profiles=load_clock_profiles(v2_path,day=day) if v2_path is not None else {}
    channel_rows=[];segments=[];ratios=[];gap_rows=[];members=[]
    lower=pd.Timestamp(day+' 09:30:00');upper=pd.Timestamp(day+' 09:35:00')
    for idx in indices:
        ch=idx.channel_no;idx.save(out/f'channel-{ch}.npz')
        parts=[f.loc[f.channel_no.eq(ch),['seq','code','data_time']].assign(table=t) for t,f in frames.items()]
        all_events=pd.concat(parts,ignore_index=True).sort_values('seq',kind='stable').reset_index(drop=True)
        if all_events.seq.duplicated().any():raise ValueError('ambiguous channel positions')
        all_events['data_time']=pd.to_datetime(all_events.data_time)
        in_window=all_events.loc[all_events.data_time.ge(lower)&all_events.data_time.lt(upper)]
        before=all_events.loc[all_events.data_time.lt(lower)]
        origin=int(before.seq.max()) if len(before) else int(in_window.seq.min())-1
        end=int(in_window.seq.max()) if len(in_window) else origin
        span=max(0,end-origin)
        inferred=int(idx.map_sequence(np.array([end],np.int64))[0]-idx.map_sequence(np.array([origin],np.int64))[0]) if origin>0 and end>0 else None
        first=in_window.data_time.min() if len(in_window) else None
        gap_end=first if first is not None and first>lower else None
        publishing_gaps=opening_publication_gaps(all_events.data_time,lower,upper)
        row=dict(day=day,channel_no=ch,**idx.completeness,descriptive_kappa=kappas[ch],
            native_window_span=span,reconstructed_window_span=inferred,
            first_window_time=str(first) if first is not None else None,
            timestamp_backward_steps=int((all_events.data_time.diff().dt.total_seconds()<0).sum()),
            table_rows={t:len(f.loc[f.channel_no.eq(ch)]) for t,f in frames.items()})
        channel_rows.append(row)
        seq_to_time=all_events.set_index('seq').data_time
        birth_time=seq_to_time.reindex(idx.births)
        for bucket in range(30):
            lo=lower+pd.Timedelta(seconds=10*bucket);hi=lo+pd.Timedelta(seconds=10)
            native=int((in_window.data_time.ge(lo)&in_window.data_time.lt(hi)).sum())
            births=int((birth_time.ge(lo)&birth_time.lt(hi)).sum())
            segments.append(dict(day=day,channel_no=ch,start=lo.strftime('%H:%M:%S'),native_messages=native,
                births=births,birth_ratio=births/native if native else None))
        births_set=set(idx.births);residuals_set=set(idx.residuals)
        ratio_parts=[]
        for code,g in all_events.groupby('code',sort=False):
            members.append(dict(day=day,channel_no=ch,code=str(code),observed_messages=len(g)))
            g=g.sort_values('seq').copy();native=g.seq.to_numpy(np.int64)
            local_births=np.array([s for s in native if s in births_set],dtype=np.int64)
            v2=profiled_sequence(native,g.data_time,profiles[ch])+np.searchsorted(local_births,native,side='right') if ch in profiles else None
            g['q']=idx.map_sequence(native);g['v2']=v2 if v2 is not None else np.nan
            g=g.loc[~g.seq.isin(residuals_set)]
            entry=g.loc[g.seq.isin(local_births)].copy();entry['q']-=1;entry['v2']-=1;entry['table']='birth'
            g=pd.concat([g,entry],ignore_index=True).sort_values(['q','table'],kind='stable')
            ts=g.data_time.to_numpy('datetime64[ns]');seconds=np.diff(ts)/np.timedelta64(1,'s')
            dq=np.diff(g.q.to_numpy(np.int64));dv=np.diff(g.v2.to_numpy(float))
            in_pairs=(ts[1:]>=np.datetime64(lower))&(ts[1:]<np.datetime64(upper))
            cross=np.zeros(len(seconds),bool)
            for gap_start,gap_finish in publishing_gaps:
                cross|=(ts[:-1]<=np.datetime64(gap_start))&(ts[1:]>=np.datetime64(gap_finish))
            p=pd.DataFrame(dict(seconds=seconds,dq=dq,dv=dv,in_window=in_pairs,cross_opening_gap=cross))
            ratio_parts.append(p.loc[p.in_window])
        pairs=pd.concat(ratio_parts,ignore_index=True) if ratio_parts else pd.DataFrame(columns=['seconds','dq','dv','cross_opening_gap'])
        for label,select in [('opening_gap',pairs.cross_opening_gap)]+[(f'[{a},{b})',pairs.seconds.ge(a)&pairs.seconds.lt(b)&~pairs.cross_opening_gap) for a,b in [(0,1),(1,10),(10,60),(60,300)]]:
            p=pairs.loc[select];strict_q=np.maximum(p.dq.to_numpy()-1,0);strict_v=np.maximum(p.dv.to_numpy()-1,0)
            valid=(strict_v>0)&np.isfinite(strict_v)
            raw_valid=(p.dv>0)&np.isfinite(p.dv)
            ratios.append(dict(day=day,channel_no=ch,wall_time_bin=label,event_pairs=len(p),
                zero_v2_distance=int((strict_v==0).sum()),strict_distance_ratio=quantiles(strict_q[valid]/strict_v[valid]),
                raw_sequence_ratio=quantiles(p.loc[raw_valid,'dq']/p.loc[raw_valid,'dv']),
                q_distance=quantiles(strict_q),v2_distance=quantiles(strict_v)))
        negative=pairs.loc[pairs.seconds.lt(0)]
        gap_details=[]
        for gap_start,gap_finish in publishing_gaps:
            left=all_events.loc[all_events.data_time.le(gap_start)].sort_values('seq').iloc[-1]
            right=all_events.loc[all_events.data_time.eq(gap_finish)].sort_values('seq').iloc[0]
            native=np.array([left.seq,right.seq],dtype=np.int64)
            q=idx.map_sequence(native)
            v=profiled_sequence(native,pd.Series([left.data_time,right.data_time]),profiles[ch]) if ch in profiles else None
            gap_details.append(dict(start=str(gap_start),end=str(gap_finish),seconds=(gap_finish-gap_start).total_seconds(),
                native_jump=int(native[1]-native[0]),q_jump=int(q[1]-q[0]),
                v2_jump=int(v[1]-v[0]) if v is not None else None))
        gap_rows.append(dict(day=day,channel_no=ch,gap_start=str(lower),gap_end=str(gap_end) if gap_end is not None else None,
            gap_seconds=(gap_end-lower).total_seconds() if gap_end is not None else 0.,negative_wall_time_pairs=len(negative),
            publishing_gaps=gap_details,publishing_gap_rule='recorded timestamp gap >=0.30s, left endpoint in first 10s'))
    pd.DataFrame(channel_rows).drop(columns='table_rows').to_csv(out/'channels.csv',index=False)
    pd.DataFrame(segments).to_csv(out/'births-10s.csv',index=False)
    pd.DataFrame(members).to_csv(out/'members.csv',index=False)
    write(out/'diagnostic.json',dict(day=day,clock=CLOCK,kappa_enabled=False,kappa_basis='same-day observed reconstructed messages; descriptive only',
        channels=channel_rows,segments=segments,distance_ratios=ratios,opening_gaps=gap_rows,
        v2_config_path=str(v2_path) if v2_path else None,v2_sha256=sha(v2_path) if v2_path else None,
        v2_query_count=0,v2_skip_reason=v2_note,source_receipt_sha256=sha(Path(raw)/'receipt.json'),
        supplementary_sources=supplementary,target_channels=sorted(map(int,target_channels)),
        coverage_catalog=coverage,
        scientific_sha256=sha(Path(__file__)),wall_seconds=time.perf_counter()-started))
    print(json.dumps(dict(day=day,channels=channel_rows,v2_skip_reason=v2_note,seconds=time.perf_counter()-started)),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--date',required=True);p.add_argument('--raw',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--sealed-v2',type=Path);p.add_argument('--saved-v2-inputs',type=Path)
    p.add_argument('--extra-raw',type=Path)
    p.add_argument('--coverage-catalog',type=Path)
    a=p.parse_args();diagnostic(a.date,a.raw,a.output,a.sealed_v2,a.saved_v2_inputs,a.extra_raw,a.coverage_catalog)
