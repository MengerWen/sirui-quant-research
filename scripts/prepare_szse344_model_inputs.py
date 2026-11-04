"""读取已封存来源，准备B4日级输入和旧预测复现；不连接米筐。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from algobench.artifact_io import ObjectPublication
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_contract import immutable_json, load_contract
from algobench.ml.szse344_data import preprocess_features
from algobench.ml.szse344_runtime import sha256
from algobench.signal_horizon import build_exit_prices, evaluate_day, summarize_daily
from algobench.signal_horizon_study import read_signal
from build_factor_result_collection import load_collection
from cleanup_s3_retired_trials import client
from result_transfer_contract import _validate_relative_path
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES

REPO=Path(__file__).resolve().parents[1]
HOT=Path('/tmp/wangly-szse344-b45-20261103-01a1901d')
CONTROL=Path('/home/wangly/.local/state/sirui/szse344-b45-20261103-01a1901d')
PARENT=Path('/home/wangly/hdd-store/outputs/sirui/model-szse344-b/20261102-01a1901d')
OUTPUT=PARENT/'b45-20261103'
IMPORTS=Path('/home/wangly/hdd-store/outputs/sirui/imported/wenjie')
COLLECTION=Path('/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/szse-incremental-completion-20261101/result-collection-final.json')
COLLECTION_SHA='3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6'
SOURCE_SPECS={
    'full':('rqdata-1m/rq1m-full-20261031-r01','1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f'),
    'prior':('rqdata-1m/rq1m-szse-signal-20261029-r01','51bea75412779bda89d2752ceeaae7729a0a20969da188b45845f6939c7da3d2'),
    'components':('rqdata-index-components/rq-components-202312-202610-r01','c939bf4d07b17cdb3b996dc4ef7f2ca521a7bc612a205cfae7b1b954be3f13a2'),
    'futures':('rqdata-futures-contracts/rq-futures-contracts-20261102-r01','121199cdfd45bd31205e811183f4e9cd1a9330bea169f39c53f81e42594933ee'),
    'prediction':('model-szse344-b45/szse344-old-predictions-20261103-r01','bc395f329b0b54ecaafd0eae92aaa80bbafd0bee6978d7c873029c9e18969650'),
}
_collection=None
_sources={}
_suspensions=None
L1_ROOT=Path('/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs')
L1_MANIFEST_SHA='ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a'


def emit(event,**values):
    print(json.dumps(dict(event=event,utc=datetime.now(timezone.utc).isoformat(),**values),ensure_ascii=False),flush=True)


def read_frame(record,*,columns=None):
    """逐个完整签收后解码，日间不保留原始分钟副本。"""
    path=Path(record['path'])
    with TemporaryDirectory(prefix='source-',dir=HOT/'reads') as temporary:
        local=Path(temporary)/'part.parquet'
        publication=ObjectPublication.for_path(path)
        if publication is None:raise ContractError('正式来源须位于已登记服务器存储')
        publication.stage_verified(path,local,expected_sha256=record['sha256'],maximum_bytes=64*1024**2)
        return pq.ParquetFile(local).read(columns=columns).to_pandas()


def unwrap(value):
    if isinstance(value,dict) and set(value)=={'value','sha256'}:
        from algobench.anchors.rqdata_minute_dataset import canonical_hash
        if canonical_hash(value['value'])!=value['sha256']:raise ContractError('封存元数据校验和不同')
        return value['value']
    return value['value'] if isinstance(value,dict) and set(value)=={'value'} else value


class SealedImport:
    def __init__(self,name):
        relative,expected=SOURCE_SPECS[name]
        self.root=IMPORTS/relative
        self.publication=ObjectPublication.for_path(self.root)
        self.manifest,digest=self.publication.read_json(self.root/'TRANSFER_MANIFEST.json',with_sha256=True)
        marker,marker_sha=self.publication.read_json(self.root/'_IMPORT_VERIFIED',with_sha256=True)
        if (digest!=expected or marker['manifest_sha256']!=digest or marker['run_id']!=self.root.name
                or self.manifest['run_id']!=self.root.name or marker['producer']!='wenjie'
                or marker['producer_host']!='dataserver-1'):
            raise ContractError('封存来源身份不一致：'+name)
        self.files={_validate_relative_path(r['path']):r for r in self.manifest['files']}
        if len(self.files)!=len(self.manifest['files']):raise ContractError('封存来源路径重复')
        self.identity=dict(root=str(self.root),manifest_sha256=digest,marker_sha256=marker_sha)

    def record(self,relative):
        row=self.files[_validate_relative_path(relative)]
        return dict(path=str(self.root/relative),sha256=row['sha256'],bytes=row['bytes'])

    def json(self,relative):
        value,digest=self.publication.read_json(self.root/relative,with_sha256=True)
        if digest!=self.files[relative]['sha256']:raise ContractError('封存JSON内容不同')
        return unwrap(value)

    def frame(self,relative,*,columns=None):
        return read_frame(self.record(relative),columns=columns)


def source(name):
    if name not in _sources:_sources[name]=SealedImport(name)
    return _sources[name]


def listing(objects,prefix,*,page_size=1000):
    rows=[];token=None
    while True:
        page=objects.page(prefix,token=token,limit=page_size);rows.extend(page['rows'])
        if page['complete']:return rows
        if page['next_token']==token or not page['next_token']:raise ContractError('有界清单未推进')
        token=page['next_token']
        if len(rows)>12000:raise ContractError('任务对象数超过登记上限')


def capacity(*,own_snapshot=None):
    """沿生产原基数及已核实退役记录准入，不用较低摘要重置基数。"""
    objects=client('wangly');account=objects.account()
    pub=ObjectPublication.for_path(PARENT)
    retired=Path('/home/wangly/hdd-store/outputs/sirui/storage-cleanup/2026-10-30-z3-retirement')
    receipt,digest=pub.read_json(retired/'receipt.json',with_sha256=True)
    if digest!='d37619bde0544dd80f0c942b7f2e6445d0ecb5d19fe3f8a11d8b6a7d6eddd943':
        raise ContractError('原退役回执改变')
    plan,plan_sha=pub.read_json(retired/'plan.json',with_sha256=True)
    if plan_sha!='0cd86770ca37efbfef2a9c03431d6ed8e0eed4289699e2a48904f8edd8fe1c76':
        raise ContractError('原退役计划改变')
    targets=[entry['target'] for entry in plan['entries']]
    with ThreadPoolExecutor(max_workers=16) as pool:absent=list(pool.map(lambda r:objects.absent(r['key']),targets))
    if len(targets)!=516 or not all(absent):raise ContractError('退役抵扣对象并非全部缺失')
    cert=listing(objects,'outputs/sirui/storage-cleanup/2026-10-30-z3-retirement/')
    credit=sum(r['bytes'] for r in targets)-sum(r['bytes'] for r in cert)
    fixed=410_773_425_621+44_997_199_835+40_661_468+13_252_556-credit
    inventory_identity=None
    if own_snapshot is None:
        own=listing(objects,PARENT.relative_to('/home/wangly/hdd-store').as_posix()+'/')
        kept=sum(r['bytes'] for r in own)+source('prediction').files['test_predictions.parquet']['bytes']
    else:
        path,expected=own_snapshot;path=Path(path)
        if path.parent!=CONTROL or sha256(path)!=expected:raise ContractError('容量清单凭证身份不同')
        previous=json.loads(path.read_text())
        if (previous['account']['name']!='wangly' or previous['covered_credit']!=0
                or previous['own_envelope_bytes']!=10*1024**3
                or previous['projected_bytes']>previous['account']['details']['quota']['quota']):
            raise ContractError('容量清单凭证未通过原包络准入')
        fixed=max(fixed,previous['receiving_existing_floor']);kept=previous['own_kept_bytes']
        inventory_identity=dict(path=str(path),sha256=expected,
            basis='complete_b4_inventory_no_parent_s3_writes_during_cost_trials')
    received=sum(sum(r['bytes'] for r in source(n).files.values())+
        sum(source(n).publication.object_size(source(n).root/f) for f in ('TRANSFER_MANIFEST.json','_SUCCESS','_IMPORT_VERIFIED'))
        for n in ('full','components','futures'))
    projected=max(account['size'],fixed+received+kept)+7*1024**3+10*1024**3+20_000_000_000
    quota=subprocess.check_output(['quota','-w'],text=True,stderr=subprocess.DEVNULL)
    row=next(line.split() for line in quota.splitlines() if '/dev/' in line)
    if (int(row[3])-int(row[1]))*1024<SYSTEM_FREE_RESERVE_BYTES+32*1024**2:
        raise ContractError('系统盘余量不足')
    if projected>account['details']['quota']['quota']:raise ContractError('S3容量准入未通过')
    report=dict(account=account,quota=quota,fixed_production_baseline=410_773_425_621,
        release_credit=credit,receiving_existing_floor=fixed,own_kept_bytes=kept,imported_bytes=received,
        projected_bytes=projected,own_envelope_bytes=10*1024**3,covered_credit=0,
        other_pending_bytes=7*1024**3,failure_reserve_bytes=20_000_000_000)
    if inventory_identity is not None:report['own_inventory_receipt']=inventory_identity
    immutable_json(CONTROL/('capacity-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'.json'),report)
    return report


def publish_file(path,relative):
    target=OUTPUT/relative;pub=ObjectPublication.for_path(target);objects=client('wangly')
    if objects.absent(target.relative_to('/home/wangly/hdd-store').as_posix()):pub.upload(path,target)
    digest=sha256(path)
    if pub.readback_sha256(target)!=digest:raise ContractError('已发布输入字节不同')
    return dict(path=str(path),sha256=digest,bytes=path.stat().st_size,persistent_path=str(target))


def feature_day(day):
    receipt=HOT/'receipts'/('features-'+day+'.json')
    store=_collection.store_for(day)
    origin=store.receipt_hash(day,'model328')
    if receipt.exists():
        row=json.loads(receipt.read_text())
        if row['receipt_sha256']!=origin or sha256(row['artifacts']['features']['path'])!=row['artifacts']['features']['sha256']:
            raise ContractError('已签收特征或来源改变')
        return row
    panel=_collection.read_day(day)
    scaled=preprocess_features(panel,{c:'stock' for c in _collection.columns})
    path=HOT/'features'/(day+'.parquet');scaled.to_parquet(path,index=False,compression='zstd')
    row=dict(date=day,rows=len(panel),production_identity=store.identity_hash,receipt_sha256=origin,
        code_sha256=logical_hash(panel['code'].tolist()),artifacts={'features':publish_file(path,'features/'+path.name)})
    immutable_json(receipt,row)
    publish_file(receipt,'receipts/'+receipt.name)
    return row


def prepare_features(workers):
    global _collection
    if sha256(COLLECTION)!=COLLECTION_SHA:raise ContractError('683日因子集合SHA不同')
    _collection=load_collection(COLLECTION,hot_root=HOT/'collection')
    if len(_collection.dates)!=683 or len(_collection.columns)!=344:raise ContractError('因子集合规模不同')
    load_contract().folds(_collection.dates)
    rows=[]
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as pool:
        for row in pool.map(feature_day,_collection.dates,chunksize=1):
            rows.append(row)
            if sum(r['artifacts']['features']['bytes'] for r in rows)>7*1024**3:raise ContractError('正式特征包络超限')
            emit('feature_day',date=row['date'],completed=len(rows),total=683)
    document=dict(collection_sha256=COLLECTION_SHA,columns=_collection.columns,dates=_collection.dates,days=rows)
    immutable_json(HOT/'features.json',document);publish_file(HOT/'features.json','features.json')


def security_names_day(day):
    """1a未保留的证券简称按单日公共L1网关补齐。"""
    receipt=HOT/'receipts'/('names-'+day+'.json')
    if receipt.exists():
        row=json.loads(receipt.read_text())
        if sha256(row['artifact']['path'])!=row['artifact']['sha256']:
            raise ContractError('已签收证券简称内容不同')
        return row
    from algobench.anchors.l1_io import fetch_l1_day
    events=[]
    frame=fetch_l1_day('instrument_daily',day=day,exchange='XSHE',
        ranges=(('000000','099999'),('300000','399999')),
        columns=('order_book_id','date','name','status'),telemetry=events.append)
    if frame.empty or not frame['date'].eq(day).all():raise ContractError('L1简称返回为空或日期不同')
    frame['code']=frame['order_book_id'].str[:6]
    path=HOT/'names'/(day+'.parquet');frame.to_parquet(path,index=False,compression='zstd')
    row=dict(date=day,provider='DorisL1',table='instrument_daily',telemetry=events,
        artifact=publish_file(path,'names/'+path.name))
    immutable_json(receipt,row);publish_file(receipt,'receipts/'+receipt.name)
    return row


def prepare_names(workers):
    days=json.loads((HOT/'features.json').read_text())['dates']
    rows=[]
    with ProcessPoolExecutor(max_workers=min(2,workers),mp_context=mp.get_context('fork')) as pool:
        for row in pool.map(security_names_day,days,chunksize=1):
            rows.append(row);emit('security_names_day',date=row['date'],completed=len(rows),total=len(days))
    immutable_json(HOT/'names.json',dict(days=rows));publish_file(HOT/'names.json','names.json')


def inspect_reference_fields(workers):
    from algobench.anchors.l1_io import read_l1_day_page
    rows=[]
    for table in ('instrument_daily','daily_bar'):
        events=[]
        frame=read_l1_day_page(table,day='2024-01-02',lower='000001',upper='000001',
            exchange='XSHE',inspect_all=True,max_bytes=1<<20,max_rows=2,telemetry=events.append)
        rows.append(dict(table=table,columns=list(frame.columns),rows=len(frame),telemetry=events))
    immutable_json(HOT/'reference-fields.json',dict(inspections=rows))
    publish_file(HOT/'reference-fields.json','reference-fields.json')
    emit('reference_fields',inspections=rows)


def l1_halt_flags(frame):
    """只消费现有L1适配器的停牌标记，不消费它生成的复权价格。"""
    from algobench.anchors.l1_fetch import build_adjusted_daily
    bars=frame[['date','code','open','close','volume']].copy()
    bars['order_book_id']=bars['code'].astype(str)+'.XSHE'
    # 停牌标记与复权因子无关；同键单位因子不改变标记，也不读取无关价格来源。
    factors=bars[['order_book_id','date']].assign(ex_cum_factor=1.)
    result=build_adjusted_daily(bars,factors,anchor_date=str(bars['date'].max()))
    return pd.Series(result['is_suspended'].to_numpy(bool),index=result['code'].str[:6])


def halt_audit_day(task):
    day,l1,feature=task
    receipt=HOT/'receipts'/('halts-v2-'+day+'.json')
    if receipt.exists():
        row=json.loads(receipt.read_text())
        if (row['code_sha256']!=feature['code_sha256'] or row['l1_manifest_sha256']!=L1_MANIFEST_SHA
                or sha256(row['artifact']['path'])!=row['artifact']['sha256']):
            raise ContractError('已签收停牌核对材料改变')
        return row
    codes=pd.read_parquet(feature['artifacts']['features']['path'],columns=['code'])['code']
    if logical_hash(codes.tolist())!=feature['code_sha256']:raise ContractError('特征股票键改变')
    l1=l1.loc[l1['code'].isin(codes)].copy()
    if l1['code'].duplicated().any():raise ContractError('L1本日因子池键重复')
    primary=l1_halt_flags(l1).reindex(codes).astype('boolean')
    if _suspensions is None:
        known={c[:6] for c in source('full').json('universes/'+day+'.json') if c.endswith('.XSHE')}
        check=source('full').json('checks/XSHE/'+day+'/summary.json')
        anomalies=source('full').frame('checks/XSHE/'+day+'/anomalies.parquet')
        if not check['passed'] or check['incomplete_codes'] or check['overfull_codes']:
            raise ContractError('原分钟检查未通过完整日验收')
        flags=pd.Series(dtype=bool) if anomalies.empty else anomalies.set_index('code')['is_suspended']
        origins=dict(check_source=source('full').record('checks/XSHE/'+day+'/summary.json'),
            anomaly_source=source('full').record('checks/XSHE/'+day+'/anomalies.parquet'))
    else:
        flags=_suspensions[day];known=set(flags.index)
        origins=dict(comparison_source=source('suspension').identity)
    if not flags.isin([True,False]).all():raise ContractError('封存停牌检查含未知标记')
    secondary=pd.Series([bool(flags.get(c,False)) if c in known else pd.NA for c in codes],index=codes,dtype='boolean')
    comparison=pd.DataFrame(dict(date=day,code=codes.to_numpy(),halted_l1=pd.array(primary,dtype='boolean'),
        halted_sealed=pd.array(secondary,dtype='boolean'),in_minute_universe=[c in known for c in codes]))
    comparison['different']=(comparison['halted_sealed'].isna() | comparison['halted_l1'].isna()
        | comparison['halted_l1'].ne(comparison['halted_sealed']).fillna(True))
    path=HOT/'halts-v2'/(day+'.parquet');path.parent.mkdir(exist_ok=True)
    comparison.to_parquet(path,index=False,compression='zstd')
    row=dict(date=day,rows=len(comparison),different=int(comparison['different'].sum()),
        unknown=int(comparison['halted_sealed'].isna().sum()),unknown_l1=int(primary.isna().sum()),l1_halted=int(primary.sum()),
        code_sha256=feature['code_sha256'],l1_manifest_sha256=L1_MANIFEST_SHA,
        artifact=publish_file(path,'halts-v2/'+path.name),l1_source_month=day[:7],**origins)
    immutable_json(receipt,row)
    return row


def audit_halts(workers):
    global _suspensions
    SOURCE_SPECS['suspension']=('factor-candidates-reference/fc-round8-suspensions-20261102-r01',
        '5cc33102f65eb25eaa67228b1228656a02f020c2640d6aeae98be21d8557cfce')
    sealed=source('suspension')
    frames=[sealed.frame(k,columns=['date','rq_code','is_suspended']) for k in sealed.files
        if k.startswith('states/') and k.endswith('.parquet')]
    comparison=pd.concat(frames,ignore_index=True)
    comparison=comparison.loc[comparison.rq_code.str.endswith('.XSHE') & comparison.date.ge('2024-01-02')].copy()
    comparison['code']=comparison.rq_code.str[:6]
    if comparison.duplicated(['date','code']).any() or not comparison.is_suspended.isin([True,False]).all():
        raise ContractError('封存停牌参考键或布尔值不合法')
    _suspensions={d:f.set_index('code').is_suspended for d,f in comparison.groupby('date',sort=True)}
    prepared=json.loads((HOT/'features.json').read_text());by_day={r['date']:r for r in prepared['days']}
    publication=ObjectPublication.for_path(L1_ROOT)
    manifest,digest=publication.read_json(L1_ROOT/'manifest.json',with_sha256=True)
    if digest!=L1_MANIFEST_SHA or not manifest['complete']:raise ContractError('1a L1签收改变')
    rows=[]
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as pool:
        for record in manifest['files']:
            days=[d for d in prepared['dates'] if d.startswith(record['month'])]
            if not days:continue
            frame=read_frame(record)
            tasks=[(d,frame.loc[frame.date.eq(d)].copy(),by_day[d]) for d in days]
            for row in pool.map(halt_audit_day,tasks,chunksize=1):
                rows.append(row);emit('halt_audit_day',date=row['date'],completed=len(rows),total=683,different=row['different'])
    rows.sort(key=lambda r:r['date'])
    report=dict(l1_manifest_sha256=digest,method='existing_l1_fetch.build_adjusted_daily.is_suspended',
        comparison_source=sealed.identity,days=rows,rows=sum(r['rows'] for r in rows),
        different=sum(r['different'] for r in rows),unknown=sum(r['unknown'] for r in rows),
        unknown_l1=sum(r.get('unknown_l1',0) for r in rows),
        passed=len(rows)==683 and not any(r['different'] for r in rows))
    immutable_json(HOT/'halt-audit-v2.json',report);publish_file(HOT/'halt-audit-v2.json','halt-audit-v2.json')
    emit('halt_audit',passed=report['passed'],rows=report['rows'],different=report['different'],unknown=report['unknown'])


def supplement_reference_day(task):
    day,codes=task;receipt=HOT/'receipts'/('reference-supplement-'+day+'.json')
    if receipt.exists():
        row=json.loads(receipt.read_text())
        if row['codes']!=codes or any(sha256(r['path'])!=r['sha256'] for r in row['artifacts'].values()):
            raise ContractError('参考补查恢复内容不同')
        return row
    from algobench.anchors.l1_io import fetch_l1_day
    tables={'daily_bar':('date','order_book_id','open','close','volume','high','low','limit_up','limit_down'),
        'instrument_daily':('date','order_book_id','name','status','listed_date','de_listed_date')}
    artifacts={};counts={};events=[]
    for table,columns in tables.items():
        frame=fetch_l1_day(table,day=day,exchange='XSHE',ranges=tuple((c,c) for c in codes),
            columns=columns,telemetry=events.append)
        if not frame.empty and (not frame['date'].eq(day).all()
                or not frame['order_book_id'].str[:6].isin(codes).all()):
            raise ContractError('参考补查日期或股票不同')
        frame['code']=frame['order_book_id'].str[:6] if 'order_book_id' in frame else pd.Series(dtype=str)
        path=HOT/'reference-supplements'/(table+'-'+day+'.parquet')
        path.parent.mkdir(exist_ok=True);frame.to_parquet(path,index=False,compression='zstd')
        artifacts[table]=publish_file(path,'reference-supplements/'+path.name);counts[table]=len(frame)
    row=dict(date=day,codes=codes,artifacts=artifacts,rows=counts,telemetry=events,provider='DorisL1')
    immutable_json(receipt,row);publish_file(receipt,'receipts/'+receipt.name)
    return row


def supplement_references(workers):
    audit=json.loads((HOT/'halt-audit-v2.json').read_text());tasks=[]
    for row in audit['days']:
        if row.get('unknown_l1',0):
            frame=pd.read_parquet(row['artifact']['path'])
            tasks.append((row['date'],sorted(frame.loc[frame.halted_l1.isna(),'code'].tolist())))
    rows=[]
    with ProcessPoolExecutor(max_workers=min(2,workers),mp_context=mp.get_context('fork')) as pool:
        for row in pool.map(supplement_reference_day,tasks,chunksize=1):
            rows.append(row);emit('reference_supplement_day',date=row['date'],completed=len(rows),total=len(tasks),rows=row['rows'])
    report=dict(days=rows,missing_stock_days=sum(len(r['codes']) for r in rows),
        returned_rows={t:sum(r['rows'][t] for r in rows) for t in ('daily_bar','instrument_daily')})
    immutable_json(HOT/'reference-supplements.json',report);publish_file(HOT/'reference-supplements.json','reference-supplements.json')
    emit('reference_supplements',missing_stock_days=report['missing_stock_days'],returned_rows=report['returned_rows'])


def reproduce_day(item):
    day,scores=item;bars=source('prior').frame('stocks/'+day+'.parquet')
    prices=build_exit_prices(bars,codes=scores['code'],exits=('09:45','close'))
    daily,diagnostic,_=evaluate_day(scores,prices,quantiles=(.1,.2),exits=('09:45','close'))
    return daily,dict(date=day,**diagnostic)


def reproduce(workers):
    record=source('prediction').record('test_predictions.parquet')
    with TemporaryDirectory(prefix='prediction-',dir=HOT/'reads') as temporary:
        local=Path(temporary)/'predictions.parquet'
        source('prediction').publication.stage_verified(Path(record['path']),local,
            expected_sha256=record['sha256'],maximum_bytes=64*1024**2)
        panel=read_signal(local)
    work=[];audit=[]
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as pool:
        for daily,row in pool.map(reproduce_day,list(panel.groupby('date',sort=True)),chunksize=1):
            work.append(daily);audit.append(row);emit('reproduce_day',date=row['date'],completed=len(work),total=176)
    actual=summarize_daily(pd.concat(work,ignore_index=True),metrics=('L','S','A'))
    expected=pd.read_csv(REPO/'reports/2026-10/2026-10-29-signal-horizon-decay-evidence/summary.csv',float_precision='round_trip')
    expected=expected.loc[expected['exit'].isin(('09:45','close')) & expected.q.isin((.1,.2)) & expected.metric.isin(('L','S','A'))]
    keys=['exit','minutes','q','metric'];joined=actual.merge(expected,on=keys,suffixes=('_actual','_expected'),validate='one_to_one')
    differences=[]
    for _,r in joined.iterrows():
        if np.float64(r['mean_actual']).view(np.uint64)!=np.float64(r['mean_expected']).view(np.uint64):
            differences.append({**{k:r[k] for k in keys},'actual':r['mean_actual'],'expected':r['mean_expected']})
    report=dict(passed=len(joined)==12 and not differences,prediction=record,
        prior_import=source('prior').identity,days=len(work),differences=differences,summary=actual.to_dict('records'),daily_audit=audit)
    immutable_json(HOT/'reproduction.json',report);publish_file(HOT/'reproduction.json','reproduction.json')
    emit('reproduction',passed=report['passed'],differences=len(differences))


def remaining_sources(workers):
    failures=[]
    for name,run in (('reproduction',reproduce),('names',prepare_names),('halt-audit',audit_halts)):
        try:run(workers)
        except Exception as error:
            failures.append(dict(phase=name,type=type(error).__name__,message=str(error)))
            emit('source_phase_error',**failures[-1])
    if failures:
        immutable_json(CONTROL/('source-errors-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'.json'),failures)
        raise ContractError('来源工作项失败，其他独立项已继续；查看逐项错误')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase',choices=('features','names','reproduce','inspect-reference','halts-audit','remaining-sources','reference-supplements'))
    parser.add_argument('--workers',type=int,default=16)
    parser.add_argument('--revision',required=True)
    args=parser.parse_args()
    if os.name!='posix' or os.getuid()!=1007 or not 1<=args.workers<=16:raise ContractError('只能在wangly受限运行')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=args.revision:
        raise ContractError('执行版本不同')
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    for name in ('reads','features','receipts','names','halts'):(HOT/name).mkdir(parents=True,exist_ok=True)
    CONTROL.mkdir(parents=True,exist_ok=True)
    from benchmark_szse344 import coordination_lock
    with coordination_lock(Path('/home/wangly/hdd-store/scratch/sirui/locks/heavy_task.lock')):
        admitted=capacity();emit('admitted',projected_bytes=admitted['projected_bytes'])
        {'features':prepare_features,'names':prepare_names,'reproduce':reproduce,
            'inspect-reference':inspect_reference_fields,'halts-audit':audit_halts,
            'remaining-sources':remaining_sources,'reference-supplements':supplement_references}[args.phase](args.workers)


if __name__=='__main__':main()
