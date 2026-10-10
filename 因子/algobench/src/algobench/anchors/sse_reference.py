"""Independent XSHG daily membership and raw L1 tradability reference."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd
from . import l1_io

SCHEMA='xshg-pit-reference-v1'
ORDINARY_CODE=r'(?:60[0135]|688)\d{3}'
TABLES=('instrument_daily','daily_bar','st_status','share_structure')


def sha256(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1<<20),b''): digest.update(chunk)
    return digest.hexdigest()


def reference_root(cfg):
    return Path(getattr(cfg,'raw',{}).get('l1',{}).get('xshg_reference_root',
                Path(cfg.output_root)/'anchors/raw/reference/XSHG/v1'))


def build_day(day,instruments,bars,st,shares):
    """Membership uses listing intervals, with ST/suspension as nullable annotations."""
    source=instruments.copy()
    if not source.exchange.eq('XSHG').all(): raise ValueError('XSHG reference contains another exchange')
    source['code']=source.order_book_id.astype('string').str[:6]
    source=source.loc[source.code.str.fullmatch(ORDINARY_CODE,na=False)].copy()
    listed=pd.to_datetime(source.listed_date,errors='coerce')
    delisted_text=source.de_listed_date.fillna('').replace({'0000-00-00':'','None':''})
    delisted=pd.to_datetime(delisted_text,errors='coerce')
    if listed.isna().any() or (delisted_text.ne('') & delisted.isna()).any():
        raise ValueError('invalid XSHG listing interval')
    active=listed.le(pd.Timestamp(day)) & (delisted.isna() | delisted.ge(pd.Timestamp(day)))
    out=source.loc[active].copy()
    out['listed_date']=listed.loc[active].dt.strftime('%Y-%m-%d')
    out['de_listed_date']=delisted.loc[active].dt.strftime('%Y-%m-%d').fillna('')
    out['date']=day
    out['rq_code']=out.order_book_id
    out['security_type']='CS'
    out['symbol']=out['name']
    out['listing_age_days']=(pd.Timestamp(day)-listed.loc[active]).dt.days.astype('Int64')
    out['is_new_listing_60d']=out.listing_age_days.lt(60).astype('boolean')
    if out.code.duplicated().any(): raise ValueError('duplicate XSHG member code')
    for table in (bars,st,shares):
        if table.duplicated(['order_book_id','date']).any(): raise ValueError('duplicate XSHG source instrument/day')
        out=out.merge(table,on=['order_book_id','date'],how='left',validate='one_to_one')
    flags=pd.to_numeric(out.is_st,errors='coerce')
    if (flags.notna() & ~flags.isin([0,1])).any(): raise ValueError('invalid XSHG ST state')
    out['is_st']=flags.astype('boolean')
    volume=pd.to_numeric(out.volume,errors='coerce')
    circulation=pd.to_numeric(out.circulation_a,errors='coerce')
    out['is_suspended']=volume.eq(0).astype('boolean').mask(volume.isna(),pd.NA)
    out['is_tradable']=volume.gt(0).astype('boolean').mask(volume.isna(),pd.NA)
    valid=circulation.notna() & np.isfinite(circulation) & circulation.gt(0)
    out['turnover_rate']=volume/circulation.where(valid)
    out['schema_version']=SCHEMA
    out['provider']='DorisL1'
    return out.sort_values('code',kind='stable').reset_index(drop=True)


def build_reference(root,dates,*,revision,reader=l1_io.fetch_l1_day,ranges=None,source_calendar=None):
    """Fetch single days; checkpoint raw and normalized monthly shards."""
    root=Path(root)
    root.mkdir(parents=True,exist_ok=True)
    manifest_path=root/'manifest.json'
    requested=sorted(set(dates))
    if not requested: raise ValueError('empty XSHG reference dates')
    manifest=(json.loads(manifest_path.read_text()) if manifest_path.exists() else
        dict(schema_version=SCHEMA,exchange='XSHG',revision=revision,status='building',
             source='company Doris l1 single-day raw pages',months={},telemetry=[]))
    if manifest['schema_version']!=SCHEMA or manifest['exchange']!='XSHG': raise ValueError('reference identity differs')
    scope=[list(x) for x in (ranges or (('600000','605999'),('688000','689999')))]
    if manifest.get('scope_ranges',scope)!=scope: raise ValueError('reference code scope differs')
    manifest['scope_ranges']=scope
    if manifest['status']=='accepted' and requested!=manifest['dates']:
        raise ValueError('accepted reference cannot be extended in place')
    if manifest['status']=='accepted': return manifest
    manifest['revision']=revision
    manifest.setdefault('execution_revisions',[])
    if revision not in manifest['execution_revisions']: manifest['execution_revisions'].append(revision)
    manifest['status']='building'
    if source_calendar is not None:
        identity=dict(path=str(source_calendar),sha256=sha256(source_calendar))
        if manifest.get('source_calendar',identity)!=identity: raise ValueError('calendar source changed')
        manifest['source_calendar']=identity
    started=time.perf_counter()
    for month in sorted(set(d[:7] for d in requested)):
        days=[d for d in requested if d.startswith(month)]
        previous=manifest['months'].get(month)
        cached_sources={}
        if previous:
            if set(previous['dates']).difference(days): raise ValueError('requested dates omit cached month members')
            for item in previous['files']:
                if sha256(root/item['path'])!=item['sha256']: raise ValueError('reference checkpoint hash differs')
                if item['dataset'] in TABLES: cached_sources[item['dataset']]=pd.read_parquet(root/item['path'])
            if previous['dates']==days: continue
        raw={t:[] for t in TABLES}
        outputs=[]
        measurements=[]
        for day in days:
            fetched=({t:f.loc[f.date.eq(day)].copy() for t,f in cached_sources.items()}
                if previous and day in previous['dates'] else
                {t:reader(t,day=day,telemetry=measurements.append,**(dict(ranges=ranges) if ranges else {})) for t in TABLES})
            for t,f in fetched.items(): raw[t].append(f)
            result=build_day(day,*(fetched[t] for t in TABLES))
            outputs.append(result)
            print(json.dumps(dict(date=day,members=len(result),unknown_st=int(result.is_st.isna().sum()),
                unknown_suspension=int(result.is_suspended.isna().sum()))),flush=True)
        files=[]
        for name,frames in {**raw,'universe':outputs}.items():
            path=root/name/f'{month}.parquet'
            path.parent.mkdir(parents=True,exist_ok=True)
            frame=pd.concat(frames,ignore_index=True)
            frame.to_parquet(path,index=False)
            files.append(dict(dataset=name,path=str(path.relative_to(root)),sha256=sha256(path),rows=len(frame)))
        manifest['months'][month]=dict(dates=days,files=files,
            daily_counts={d:len(f) for d,f in zip(days,outputs)},normalization_revision=revision)
        manifest['telemetry'].extend(measurements)
        manifest['seconds']=time.perf_counter()-started
        manifest_path.write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    manifest.update(status='complete',dates=requested,seconds=time.perf_counter()-started,
        query_count=sum(x['query_count'] for x in manifest['telemetry']),
        bytes_read=sum(x['bytes_read'] for x in manifest['telemetry']),
        read_rows=sum(x['read_rows'] for x in manifest['telemetry']))
    manifest_path.write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    return manifest


def load_reference(root,dates,*,require_accepted=True):
    root=Path(root).resolve()
    path=root/'manifest.json'
    manifest=json.loads(path.read_text())
    allowed=('accepted',) if require_accepted else ('complete','accepted')
    if manifest.get('schema_version')!=SCHEMA or manifest.get('exchange')!='XSHG' or manifest.get('status') not in allowed:
        raise ValueError('XSHG reference schema/exchange/acceptance differs')
    if manifest.get('acceptance'):
        receipt=manifest['acceptance']
        if sha256(receipt['audit_path'])!=receipt['audit_sha256']: raise ValueError('XSHG acceptance audit hash differs')
    if set(dates).difference(manifest['dates']): raise ValueError('XSHG dates outside reference coverage')
    pieces=[]
    for month in sorted(set(d[:7] for d in dates)):
        item=next(x for x in manifest['months'][month]['files'] if x['dataset']=='universe')
        shard=(root/item['path']).resolve()
        if not shard.is_relative_to(root) or sha256(shard)!=item['sha256']: raise ValueError('XSHG reference shard hash differs')
        frame=pd.read_parquet(shard)
        if len(frame)!=item['rows'] or not frame.schema_version.eq(SCHEMA).all(): raise ValueError('XSHG content identity differs')
        pieces.append(frame.loc[frame.date.isin(dates)])
    result=pd.concat(pieces,ignore_index=True).sort_values(['date','code'],kind='stable').reset_index(drop=True)
    if result.duplicated(['date','code']).any() or not result.exchange.eq('XSHG').all(): raise ValueError('XSHG content member identity differs')
    result.attrs['xshg_reference_identity']=dict(schema_version=SCHEMA,manifest_sha256=sha256(path),root=str(root))
    return result
