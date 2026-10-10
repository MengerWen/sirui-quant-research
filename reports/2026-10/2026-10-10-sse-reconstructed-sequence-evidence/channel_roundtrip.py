"""Rewrite all observed securities of each SZSE channel as SSE publication."""
from __future__ import annotations
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(Path(__file__).parent))
from collect_inputs import load,sha,write
from algobench.paths import ensure_reuse_paths
ensure_reuse_paths()
from algobench.sse_channel_sequence import CLOCK,build_channel_index,ChannelSequenceIndex

def legacy_converter():
    p=ROOT/'reports/2026-10/2026-10-08-sse-adapter-roundtrip-evidence/szse_sse_roundtrip.py'
    spec=importlib.util.spec_from_file_location('publication_rules',p)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m

def distribution(a):
    a=np.asarray(a,dtype=np.int64)
    return dict(rows=len(a),minimum=int(a.min()) if len(a) else None,
        p01=float(np.quantile(a,.01)) if len(a) else None,median=float(np.median(a)) if len(a) else None,
        p99=float(np.quantile(a,.99)) if len(a) else None,maximum=int(a.max()) if len(a) else None,
        equal_zero=int((a==0).sum()),unique_values=int(len(np.unique(a))))

_converter=None
def publication_task(frames):
    global _converter
    if _converter is None:_converter=legacy_converter()
    try:
        if frames[0].empty:raise ValueError('no orders')
        return _converter.szse_to_sse_publication(*frames),None
    except Exception as e:return None,f'{type(e).__name__}: {e}'

def prepare(raw,out,day):
    out.mkdir(parents=True,exist_ok=True);start=time.perf_counter()
    tables={t:load(raw,t) for t in ('order','trade','cancel')}
    retransmissions=[]
    for name,f in tables.items():
        duplicate=f.duplicated(['channel_no','seq'],keep=False)
        if duplicate.any():
            scientific=[c for c in f if c!='received_time']
            normalized=f.loc[duplicate,scientific].drop_duplicates()
            if normalized.duplicated(['channel_no','seq']).any():raise ValueError('conflicting publication payloads at one native position')
            retransmissions.append(dict(table=name,duplicate_positions=int(f.loc[duplicate].groupby(['channel_no','seq']).ngroups),
                removed_rows=int(f.duplicated(['channel_no','seq']).sum())))
            tables[name]=f.drop_duplicates(['channel_no','seq']).reset_index(drop=True)
    all_codes=sorted(set().union(*(set(f.code.astype(str)) for f in tables.values())))
    fake={c:f'{600000+i:06}' for i,c in enumerate(all_codes)}
    assert len(set(fake.values()))==len(fake)
    parts={t:[] for t in tables};removed={};stats=[];failures=[]
    bycode={t:{str(c):f for c,f in frame.groupby('code',sort=False)} for t,frame in tables.items()}
    def stock_input(code):
        return tuple(bycode[n].get(code,pd.DataFrame(columns=tables[n].columns)).sort_values('seq').reset_index(drop=True) for n in tables)
    executor=ProcessPoolExecutor(max_workers=12) if len(all_codes)>80 else None
    inputs=(stock_input(c) for c in all_codes)
    converted=executor.map(publication_task,inputs,chunksize=1,buffersize=24) if executor else map(publication_task,inputs)
    for number,(code,(conversion,error)) in enumerate(zip(all_codes,converted,strict=True)):
        o,t,c=stock_input(code)
        channels=set().union(*(set(f.channel_no) for f in (o,t,c)))
        if len(channels)!=1:
            failures.append(dict(code=code,error='multiple channels',channels=sorted(channels)));continue
        ch=int(next(iter(channels)));drop=removed.setdefault(ch,dict(hidden_remainders=[],zero_fill_market=[],other=[]))
        if error:
            failures.append(dict(code=code,channel_no=ch,error=error))
            # Preserve observations of this security in the channel population.
            po,pt,pc=o.copy(),t.copy(),c.copy();s=dict(unconverted=True)
            pt['side']='N'
            for f in (po,pt,pc):f['_anchor']=f.seq;f['_orig_seq']=f.seq;f['_slot']=0
        else:
            po,pt,pc,s,v=conversion
            residual=po.seq.to_numpy(np.int64)%2==1
            oid_seq=o.set_index('order_id').seq
            po['_orig_seq']=po.order_id.map(oid_seq).astype('int64')
            active=np.where(pt.side.eq('B'),pt.bid_id,pt.ask_id)
            last=pd.Series(t.seq.to_numpy(np.int64),index=active).groupby(level=0).max()
            po['_anchor']=po['_orig_seq'];po.loc[residual,'_anchor']=po.loc[residual,'order_id'].map(last).astype('int64')
            po['_slot']=residual.astype(int)
            pt['_orig_seq']=t.seq.to_numpy(np.int64);pt['_anchor']=pt['_orig_seq'];pt['_slot']=0
            keys=['order_id','data_time','qty','side']
            cc=c.assign(_orig_seq=c.seq);pp=pc.copy()
            cc['_occ']=cc.groupby(keys,dropna=False).cumcount();pp['_occ']=pp.groupby(keys,dropna=False).cumcount()
            pc=pp.merge(cc[keys+['_occ','_orig_seq']],on=keys+['_occ'],how='left',validate='one_to_one').drop(columns='_occ')
            if pc['_orig_seq'].isna().any():raise ValueError(f'cancel provenance missing {code}')
            pc['_orig_seq']=pc['_orig_seq'].astype('int64');pc['_anchor']=pc['_orig_seq'];pc['_slot']=0
            visible=set(po.loc[~residual,'order_id']);born=set(po.loc[residual,'order_id'])
            directed=pt.side.isin(['B','S']);born.update(active[directed])
            removed_orders=o.loc[~o.order_id.isin(visible|born)]
            zero=removed_orders.loc[removed_orders.ord_type.astype(str).str.startswith('M')]
            other=removed_orders.loc[~removed_orders.index.isin(zero.index)]
            drop['zero_fill_market']+=zero.seq.astype(int).tolist();drop['other']+=other.seq.astype(int).tolist()
            removed_cancel=c.loc[~c.seq.isin(pc['_orig_seq'])]
            for row in removed_cancel.itertuples(index=False):
                category='zero_fill_market' if row.order_id in set(zero.order_id) else ('other' if row.order_id in set(other.order_id) else 'hidden_remainders')
                drop[category].append(int(row.seq))
        for name,f in zip(tables,(po,pt,pc)):
            f=f.assign(code=fake[code],_source_code=code);parts[name].append(f)
        stats.append(dict(code=code,channel_no=ch,**s))
        if number%100==0:print(json.dumps(dict(stage='convert',completed=number+1,total=len(all_codes))),flush=True)
    if executor:executor.shutdown()
    pub={t:pd.concat(parts[t],ignore_index=True) for t in tables}
    identities={};decomposition=[]
    for ch in sorted(set().union(*(set(f.channel_no) for f in pub.values()))):
        every=pd.concat([f.loc[f.channel_no.eq(ch),['_anchor','_slot']].assign(_table=name,_row=f.index[f.channel_no.eq(ch)]) for name,f in pub.items()],ignore_index=True)
        every=every.sort_values(['_anchor','_slot','_table','_row'],kind='stable')
        every['_native']=np.arange(1,len(every)+1,dtype=np.int64)
        for name,f in pub.items():
            p=every.loc[every._table.eq(name)];f.loc[p._row,'seq']=p._native.to_numpy()
        for f in pub.values():f['seq']=f.seq.astype('int64')
        idx=build_channel_index(pub['trade'],pub['order'],pub['cancel'],day=day,channel_no=int(ch),code_version=sha(Path(__file__)))
        idx.save(out/f'channel-{ch}.npz');identities[str(ch)]=idx.identity
        original=np.unique(np.concatenate([f.loc[f.channel_no.eq(ch),'seq'].to_numpy(np.int64) for f in tables.values()]))
        compare=pd.concat([f.loc[f.channel_no.eq(ch)&f._slot.eq(0),['seq','_orig_seq','_source_code']].assign(table=name) for name,f in pub.items()],ignore_index=True)
        compare['q']=idx.map_sequence(compare.seq.to_numpy(np.int64))
        # Entry positions are compared separately against their original submit messages.
        active=pub['trade'].loc[pub['trade'].channel_no.eq(ch)&pub['trade'].seq.isin(idx.births)].copy()
        active['order_id']=np.where(active.side.eq('B'),active.bid_id,active.ask_id)
        origin=(tables['order'].loc[tables['order'].channel_no.eq(ch),['code','order_id','seq']]
            .groupby(['code','order_id'],as_index=False,sort=False).seq.min()
            .rename(columns={'code':'_source_code','seq':'_entry_seq'}))
        matched=active[['_source_code','order_id']].merge(origin,on=['_source_code','order_id'],how='left',validate='many_to_one')
        orig=matched['_entry_seq'].fillna(0).to_numpy(np.int64)
        entries=pd.DataFrame(dict(seq=active.seq.to_numpy(np.int64),_orig_seq=orig,_source_code=active._source_code.to_numpy(),table='birth',q=idx.map_sequence(active.seq.to_numpy(np.int64))-1))
        compare=pd.concat([compare,entries],ignore_index=True)
        compare['delta']=compare._orig_seq-compare.q
        compare['coverage_gap']=compare._orig_seq-np.searchsorted(original,compare._orig_seq,side='right')
        for category in ('hidden_remainders','zero_fill_market','other'):
            arr=np.unique(removed.get(int(ch),{}).get(category,[]));compare[category]=np.searchsorted(arr,compare._orig_seq,side='right')
        compare['unexplained']=compare.delta-compare[['coverage_gap','hidden_remainders','zero_fill_market','other']].sum(axis=1)
        compare.to_parquet(out/f'difference-channel-{ch}.parquet',index=False)
        decomposition.append(dict(channel_no=int(ch),observed_positions=len(original),sequence_span=int(original[-1]-original[0]+1),
            completeness=float(len(original)/(original[-1]-original[0]+1)),securities=len(set(compare._source_code)),
            difference=distribution(compare.delta),unexplained=distribution(compare.unexplained),
            components={k:distribution(compare[k]) for k in ('coverage_gap','hidden_remainders','zero_fill_market','other')},
            deleted_messages={k:len(np.unique(v)) for k,v in removed.get(int(ch),{}).items()}))
    for name,f in pub.items():f.to_parquet(out/f'{name}.parquet',index=False)
    write(out/'summary.json',dict(day=day,clock=CLOCK,kappa_enabled=False,codes=all_codes,fake_codes=fake,
        stock_stats=stats,failures=failures,retransmissions=retransmissions,channels=decomposition,index_identities=identities,
        source_receipt_sha256=sha(Path(raw)/'receipt.json'),scientific_sha256=sha(Path(__file__)),wall_seconds=time.perf_counter()-start))
    print(json.dumps(dict(channels=decomposition,failures=failures,stocks=len(all_codes))),flush=True)

_indices={}
def roundtrip_from_environment(order,trade,cancel,*,date,code,window_spec,fallback):
    from algobench.sse_order_flow import sse_to_szse_tables
    root=Path(os.environ['SIRUI_R10_PUBLICATION']);mode=os.environ['SIRUI_R10_MODE']
    frames={}
    for name,like in (('order',order),('trade',trade),('cancel',cancel)):
        f=pd.read_parquet(root/'stocks'/f'{code}-{name}.parquet')
        frames[name]=f
    ch=int(next(iter(set().union(*(set(f.channel_no) for f in frames.values())))))
    if mode=='R10' and ch not in _indices:_indices[ch]=ChannelSequenceIndex.load(root/f'channel-{ch}.npz')
    kwargs=dict(clock=CLOCK,channel_index=_indices[ch]) if mode=='R10' else dict(clock_scale=1.)
    record=dict(date=date,code=code,mode=mode,clock=CLOCK if mode=='R10' else 'native',kappa_enabled=False)
    try:
        adapted=sse_to_szse_tables(frames['order'],frames['trade'],frames['cancel'],window_spec=window_spec,**kwargs)
        result=[]
        for name,like in (('order',order),('trade',trade),('cancel',cancel)):
            f=getattr(adapted,name).assign(code=code)
            if name in ('trade','cancel') and len(f):f['side']=frames[name]['_vendor_side'].to_numpy()
            result.append(f[list(like.columns)])
        record.update(status='ok',**adapted.diagnostics)
    except Exception as e:
        result=list(fallback(order,trade,cancel,date=date,code=code));record.update(status='failed',error=f'{type(e).__name__}: {e}')
    log_root=Path(os.environ['SIRUI_R10_ADAPTER_LOG_DIR']);log_root.mkdir(parents=True,exist_ok=True)
    path=log_root/f'{date}-{code}.json'
    temporary=path.with_suffix(f'.{os.getpid()}.tmp')
    temporary.write_text(json.dumps(record,default=str)+'\n',encoding='utf-8')
    temporary.replace(path)
    return tuple(result)

def split_stocks(root):
    summary=json.loads((root/'summary.json').read_text())
    local=Path(os.environ.get('SIRUI_R10_LOCAL_PUBLICATION','/tmp/wenjie-sse-r10-publication-cache-20261010'))
    stocks=local/'stocks';stocks.mkdir(parents=True,exist_ok=True)
    receipts=[]
    for name in ('order','trade','cancel'):
        f=pd.read_parquet(root/f'{name}.parquet')
        raw=load(Path(os.environ['SIRUI_R10_RAW']),name) if name in ('trade','cancel') else None
        if raw is not None:
            vendor=raw[['code','seq','side']].drop_duplicates(['code','seq']).rename(columns={'code':'_source_code','seq':'_orig_seq','side':'_vendor_side'})
            f=f.merge(vendor,on=['_source_code','_orig_seq'],how='left',validate='many_to_one')
            if f['_vendor_side'].isna().any():raise ValueError('vendor side provenance missing')
        for code,g in f.groupby('_source_code',sort=False):
            p=stocks/f'{code}-{name}.parquet';g.sort_values('seq').to_parquet(p,index=False)
            receipts.append(dict(path=p.name,sha256=sha(p),bytes=p.stat().st_size))
    for code in summary['codes']:
        for name in ('order','trade','cancel'):
            p=stocks/f'{code}-{name}.parquet'
            if not p.exists():
                f=pd.read_parquet(root/f'{name}.parquet').iloc[:0];f.to_parquet(p,index=False)
                receipts.append(dict(path=p.name,sha256=sha(p),bytes=p.stat().st_size))
    for p in root.glob('channel-*.npz*'):(local/p.name).write_bytes(p.read_bytes())
    write(local/'identity.json',dict(clock=CLOCK,kappa_enabled=False,source_summary_sha256=sha(root/'summary.json'),files=receipts))
    write(root/'local-stock-cache.json',dict(path=str(local),identity_sha256=sha(local/'identity.json'),files=len(receipts),bytes=sum(r['bytes'] for r in receipts)))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--raw',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--date',required=True)
    a=p.parse_args();prepare(a.raw,a.output,a.date);os.environ['SIRUI_R10_RAW']=str(a.raw);split_stocks(a.output)
