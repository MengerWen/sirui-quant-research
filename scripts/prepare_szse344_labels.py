"""B4正式标签、逐日诊断与S9核对；只读已签收来源。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa

import prepare_szse344_model_inputs as sources
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_contract import HORIZONS, immutable_json, load_contract
from algobench.ml.szse344_data import build_labels, enforce_label_floor
from algobench.ml.szse344_inputs import write_input_document
from algobench.ml.szse344_runtime import sha256
from algobench.signal_horizon import build_exit_prices

HOT=sources.HOT
CALENDAR_ROOT=Path('/home/wangly/hdd-store/outputs/sirui/imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01')
CALENDAR_MANIFEST_SHA='1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db'
CALENDAR_SHA='c95fb30b60fe739547bad8f2c763100ddb67d834b5dc30b36a136655502f6627'
ATLAS=Path('/tmp/wangly-szse683-atlas-prices')
ATLAS_SHA='36b6c082cc96eb2e8d45b4d516ba8d08e4fde5173d5805775f8445f5b282ec31'
_calendar=[]
_atlas={}
_features={}
_missing={}
MISSING_REFERENCE_SHA='7ac2e7ab14d0374f10e735c082eaa6a4e5e212d3052b203e86d6e8509cfe8d6f'


def reference_frame(day,l1,codes,calendar,names,halts,*,missing=()):
    """留在池内的新股与退市证券只增加诊断标记。"""
    missing=set(missing);all_codes=set(codes)
    if not missing<=all_codes:raise ContractError('参考缺项不在因子池')
    codes=[c for c in codes if c not in missing]
    work=l1.loc[l1.code.isin(codes)].copy().set_index('code').reindex(codes)
    if set(l1.code)&missing:raise ContractError('已排除的参考缺项出现L1记录')
    if work['date'].isna().any() or l1.loc[l1.code.isin(codes),'code'].duplicated().any():
        raise ContractError('L1参考没有唯一完整覆盖因子池')
    if names['code'].duplicated().any() or not set(codes)<=set(names['code']):
        raise ContractError('证券简称没有唯一完整覆盖因子池')
    known_halts=halts.loc[halts.code.isin(codes)]
    if (halts.code.duplicated().any() or set(halts['code'])!=all_codes
            or known_halts['different'].any() or known_halts.halted_l1.isna().any()
            or not set(halts.loc[halts.halted_l1.isna(),'code'])==missing):
        raise ContractError('停牌逐值核对未通过，不能接受L1派生标记')
    work['halted']=halts.set_index('code')['halted_l1'].reindex(codes).to_numpy(bool)
    listed=pd.to_datetime(work['listed_date'],errors='coerce')
    if listed.isna().any():raise ContractError('上市日期缺失')
    stamps=np.array(calendar,dtype='datetime64[D]')
    age=np.searchsorted(stamps,np.datetime64(day),side='right')-np.searchsorted(stamps,listed.to_numpy(dtype='datetime64[D]'),side='left')
    if (age<1).any():raise ContractError('因子池包含尚未上市证券')
    work['new_listing']=(age<=5)
    names=names.set_index('code').reindex(codes)
    # “退”字覆盖退市整理期；退市日期仅补充最后一日，不外推未知整理期。
    work['delisting']=names['name'].fillna('').astype(str).str.contains('退',regex=False).to_numpy() | pd.to_datetime(work['de_listed_date'],errors='coerce').eq(pd.Timestamp(day))
    work['name_available']=names['name'].notna().to_numpy()
    return work.reset_index()[['date','code','limit_up','limit_down','halted','new_listing','delisting','name_available']]


def complete_label_universe(labels,codes,*,day):
    """参考未知行只保留证券身份和排除原因，不填补参考状态。"""
    result={}
    for horizon,frame in labels.items():
        known=set(frame.code);out=frame.set_index('code').reindex(codes)
        missing=~out.index.isin(known)
        out['date']=day;out['horizon']=horizon;out['common_universe']=True
        flags = ('selection_eligible','label_valid','entry_trade_present','exit_trade_present','no_long','no_short',
                 'entry_quote_present','exit_quote_present','quote_review_required')
        for field in (name for name in flags if name in out):
            out.loc[missing,field]=False;out[field]=out[field].astype(bool)
        for field in ('halted','new_listing','delisting'):
            out[field]=out[field].astype('boolean')
        out.loc[missing,'exclusion_reason']='missing_reference'
        out['missing_reference']=missing
        enforce_label_floor(out, codes, day=day, horizon=horizon)
        result[horizon]=out.rename_axis('code').reset_index()
    return result


def approved_missing_references(halt,supplements):
    """U4仅适用于已核对L1和Doris均为空的136个键。"""
    missing={r['date']:set(r['codes']) for r in supplements['days']}
    if (len(missing)!=119 or sum(map(len,missing.values()))!=136
            or supplements['missing_stock_days']!=136
            or any(supplements['returned_rows'].values())
            or halt['unknown_l1']!=136 or halt['unknown'] or halt['different']!=136):
        raise ContractError('U4参考缺项清单或停牌核对不一致')
    if {r['date']:r['unknown_l1'] for r in halt['days'] if r['unknown_l1']}!={d:len(v) for d,v in missing.items()}:
        raise ContractError('U4逐日参考缺项数量不一致')
    return missing


def minute_day(day,codes):
    """coverage逐证券指定唯一来源，禁止新旧分钟副本交叠。"""
    full=sources.source('full');coverage=full.frame('coverage/'+day+'.parquet')
    coverage=coverage.loc[coverage.rq_code.str.endswith('.XSHE') & coverage.rq_code.str[:6].isin(codes)].copy()
    coverage['code']=coverage.rq_code.str[:6]
    if coverage['code'].duplicated().any() or set(coverage.code)!=set(codes):
        raise ContractError('分钟coverage未完整唯一覆盖因子池')
    frames=[];origins=[]
    for (run_id,relative),group in coverage.groupby(['run_id','path'],dropna=False,sort=True):
        if pd.isna(relative) or not relative:
            if group['rows'].ne(0).any():raise ContractError('分钟coverage正行数但路径缺失')
            continue
        provider=next((sources.source(n) for n in ('full','prior') if sources.source(n).root.name==run_id),None)
        if provider is None:raise ContractError('分钟coverage引用未知运行')
        bars=provider.frame(relative)
        keys=bars['code'] if 'code' in bars else bars['rq_code'].str[:6]
        bars=bars.loc[keys.isin(group.code)].copy()
        counts=keys.loc[keys.isin(group.code)].value_counts().reindex(group.code,fill_value=0)
        unknown=group['rows'].isna().to_numpy()
        if unknown.any() and (provider.root.name!=sources.source('prior').root.name
                or not group.loc[group['rows'].isna(),'status'].eq('prior').all()
                or not counts.iloc[np.flatnonzero(unknown)].isin([0,240]).all()):
            raise ContractError('旧分钟来源的实际行数未通过完整日核对')
        if not np.array_equal(counts.to_numpy()[~unknown],group['rows'].to_numpy()[~unknown]):
            raise ContractError('分钟coverage行数与实际来源不同')
        origin=provider.record(relative)
        if unknown.any():origin={**origin,'actual_selected_rows':int(counts.sum()),
            'actual_code_counts_sha256':sources.logical_hash({str(c):int(n) for c,n in counts.items()})}
        frames.append(bars);origins.append(origin)
    if not frames:raise ContractError('本日分钟线为空')
    return pd.concat(frames,ignore_index=True),origins


def compare_atlas(labels,atlas):
    """相对误差按两边绝对值较大者归一化，保留全部异常键。"""
    comparisons=[];differences=[]
    for horizon,other in (('m10','10m'),('morning','lunch'),('close','close')):
        joined=labels[horizon].merge(atlas,on=['date','code'],how='left',validate='one_to_one',suffixes=('','_atlas'))
        left=joined.raw_return.to_numpy(float);right=joined['ret_'+other].to_numpy(float)
        valid=np.isfinite(left)&np.isfinite(right)
        denominator=np.maximum(np.abs(left),np.abs(right))
        relative=np.divide(np.abs(left-right),denominator,out=np.zeros(len(left)),where=denominator!=0)
        bad=valid & (relative>1e-12)
        comparisons.append(dict(horizon=horizon,both_valid=int(valid.sum()),different=int(bad.sum()),
            maximum_relative_error=float(relative[valid].max(initial=0))))
        for i in np.flatnonzero(bad):
            row=joined.iloc[i]
            entry_same=row.entry_vwap==row.price_entry
            exit_same=row.exit_price==row['price_'+other]
            differences.append(dict(date=row.date,code=row.code,horizon=horizon,formal=float(left[i]),atlas=float(right[i]),
                relative_error=float(relative[i]),entry_formal=float(row.entry_vwap),entry_atlas=float(row.price_entry),
                exit_formal=float(row.exit_price),exit_atlas=float(row['price_'+other]),
                cause='entry_price' if not entry_same else 'exit_price' if not exit_same else 'arithmetic'))
    return comparisons,differences


def label_day(task):
    day,l1=task;feature=_features[day]
    receipt=HOT/'receipts'/('labels-'+day+'.json')
    if receipt.exists():
        row=json.loads(receipt.read_text())
        if (row['code_sha256']!=feature['code_sha256'] or row['atlas_sha256']!=ATLAS_SHA
                or row['reference']['l1_manifest_sha256']!=sources.L1_MANIFEST_SHA
                or row['reference']['names_sha256']!=sha256(HOT/'names'/(day+'.parquet'))
                or row['reference']['halt_sha256']!=sha256(HOT/'halts-v2'/(day+'.parquet'))):
            raise ContractError('标签恢复身份不同')
        for record in row['artifacts'].values():
            if sha256(record['path'])!=record['sha256']:raise ContractError('标签恢复载荷不同')
        return row
    codes=pd.read_parquet(feature['artifacts']['features']['path'],columns=['code']).code
    names=pd.read_parquet(HOT/'names'/(day+'.parquet'))
    halts=pd.read_parquet(HOT/'halts-v2'/(day+'.parquet'))
    missing=_missing.get(day,set())
    reference=reference_frame(day,l1,codes,_calendar,names,halts,missing=missing)
    known=reference.code.tolist()
    bars,origins=minute_day(day,known)
    labels=build_labels(bars,reference,known,day=day)
    for frame in labels.values():
        frame['delisting']=reference.set_index('code').delisting.reindex(frame.code).to_numpy(bool)
    labels=complete_label_universe(labels,codes,day=day)
    fallback=build_exit_prices(bars,codes=known,exits=('09:45','11:29','close')).set_index('code')
    atlas_path=ATLAS/'labels'/(day+'.parquet')
    if sha256(atlas_path)!=_atlas[day]['sha256']:raise ContractError('atlas逐日价格不同')
    comparisons,differences=compare_atlas(labels,pd.read_parquet(atlas_path))
    artifacts={};audit=[]
    for horizon,frame in labels.items():
        path=HOT/'labels'/horizon/(day+'.parquet');frame.to_parquet(path,index=False,compression='zstd')
        artifacts[horizon]=sources.publish_file(path,'labels/'+horizon+'/'+path.name)
        clock={'m10':'09:45','morning':'11:29','close':'close'}[horizon]
        used=fallback['fallback_'+clock].reindex(frame.code,fill_value=False).to_numpy(bool)
        available=~frame.missing_reference
        audit.append(dict(date=day,horizon=horizon,rows=len(frame),valid=int(frame.label_valid.sum()),
            halted=int(frame.halted.sum()),missing_entry=int((available & ~frame.entry_trade_present).sum()),
            missing_exit=int((available & ~frame.exit_trade_present).sum()),no_long=int(frame.no_long.sum()),no_short=int(frame.no_short.sum()),
            new_listing=int(frame.new_listing.sum()),delisting=int(frame.delisting.sum()),
            missing_name=int((~reference.name_available).sum())+len(missing),missing_reference=len(missing),
            fallback_affected=int((used & frame.entry_trade_present.to_numpy(bool)).sum())))
    row=dict(date=day,code_sha256=feature['code_sha256'],atlas_sha256=ATLAS_SHA,
        artifacts=artifacts,minute_sources=origins,reference=dict(l1_manifest_sha256=sources.L1_MANIFEST_SHA,
            names_sha256=sha256(HOT/'names'/(day+'.parquet')),halt_sha256=sha256(HOT/'halts-v2'/(day+'.parquet'))),
        audit=audit,comparisons=comparisons,differences=differences)
    immutable_json(receipt,row);sources.publish_file(receipt,'receipts/'+receipt.name)
    return row


def prepare(workers,*,partial=False):
    global _calendar,_atlas,_features,_missing
    features=json.loads((HOT/'features.json').read_text());_features={r['date']:r for r in features['days']}
    halt=json.loads((HOT/'halt-audit-v2.json').read_text())
    supplement_path=HOT/'reference-supplements.json'
    if sha256(supplement_path)!=MISSING_REFERENCE_SHA:raise ContractError('U4空参考来源签收不同')
    _missing=approved_missing_references(halt,json.loads(supplement_path.read_text()))
    blocked={r['date'] for r in halt['days'] if r['different']!=len(_missing.get(r['date'],()))}
    if blocked and not partial:raise ContractError('全期停牌核对未通过；参考来源待决定')
    pub=sources.ObjectPublication.for_path(CALENDAR_ROOT)
    manifest,msha=pub.read_json(CALENDAR_ROOT/'manifest.json',with_sha256=True)
    calendar,csha=pub.read_json(CALENDAR_ROOT/'calendar.json',with_sha256=True)
    if msha!=CALENDAR_MANIFEST_SHA or csha!=CALENDAR_SHA or not manifest['complete']:
        raise ContractError('独立日历签收不同')
    _calendar=sources.unwrap(calendar)
    if isinstance(_calendar,dict):_calendar=_calendar['dates']
    if not isinstance(_calendar,list) or _calendar!=sorted(set(_calendar)):raise ContractError('独立日历格式不同')
    calendar_path=HOT/'calendar.json';immutable_json(calendar_path,_calendar)
    calendar_record=sources.publish_file(calendar_path,'calendar.json')
    if sha256(ATLAS/'labels.json')!=ATLAS_SHA:raise ContractError('atlas签收清单不同')
    _atlas={r['date']:r for r in json.loads((ATLAS/'labels.json').read_text())['days']}
    components=sources.source('components')
    frames=[components.frame(k) for k in components.files if k.startswith('index_components/') and k.endswith('.parquet')]
    snapshots=pd.concat(frames,ignore_index=True)[['date','code','index_code']]
    snapshots.date=pd.to_datetime(snapshots.date).dt.strftime('%Y-%m-%d')
    component_path=HOT/'constituents.parquet';snapshots.to_parquet(component_path,index=False,compression='zstd')
    constituent_record=sources.publish_file(component_path,'constituents.parquet')
    l1manifest,lsha=sources.ObjectPublication.for_path(sources.L1_ROOT).read_json(sources.L1_ROOT/'manifest.json',with_sha256=True)
    if lsha!=sources.L1_MANIFEST_SHA or not l1manifest['complete']:raise ContractError('L1签收不同')
    rows=[]
    with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as pool:
        for record in l1manifest['files']:
            days=[d for d in features['dates'] if d.startswith(record['month']) and d not in blocked]
            if not days:continue
            frame=sources.read_frame(record)
            for row in pool.map(label_day,[(d,frame.loc[frame.date.eq(d)].copy()) for d in days],chunksize=1):
                rows.append(row);sources.emit('label_day',date=row['date'],completed=len(rows),total=683,
                    s9_differences=len(row['differences']))
    rows.sort(key=lambda r:r['date'])
    if [r['date'] for r in rows]!=[d for d in features['dates'] if d not in blocked]:raise ContractError('标签逐日清单不完整')
    suffix='-partial' if blocked else ''
    audit=pd.DataFrame([dict(a,missing_reference=a.get('missing_reference',0)) for r in rows for a in r['audit']]);audit_path=HOT/('label-audit'+suffix+'.parquet')
    audit.to_parquet(audit_path,index=False,compression='zstd');sources.publish_file(audit_path,audit_path.name)
    comparison=dict(atlas_sha256=ATLAS_SHA,days=len(rows),blocked_dates=sorted(blocked),
        comparisons=[a for r in rows for a in r['comparisons']],
        differences=[a for r in rows for a in r['differences']])
    comparison['passed']=not comparison['differences'] and all(r['both_valid']>0 for r in comparison['comparisons'])
    comparison_path=HOT/('label-comparison'+suffix+'.json')
    immutable_json(comparison_path,comparison);sources.publish_file(comparison_path,comparison_path.name)
    if not comparison['passed']:raise ContractError('S9逐值核对未通过，不能发布完整输入')
    if blocked:
        sources.emit('labels_partial',days=len(rows),blocked_days=len(blocked),s9_passed=comparison['passed'])
        return
    inventory=[dict(**{k:v for k,v in _features[r['date']].items() if k!='artifacts'},
        artifacts={**_features[r['date']]['artifacts'],**r['artifacts']},minute=r['minute_sources'],
        reference={**r['reference'],'missing_reference_codes':sorted(_missing.get(r['date'],())),
            'missing_reference_source_sha256':MISSING_REFERENCE_SHA,'missing_reference_policy':'exclude_label_selection_evaluation',
            'delisting_diagnostic':'未完整识别：简称含退或当日为退市日'}) for r in rows]
    document=write_input_document(load_contract(),HOT,columns=features['columns'],dates=features['dates'],rows=inventory,
        calendar=_calendar,calendar_record=calendar_record,factor_dates=features['dates'],minute_dates=sources.source('full').json('calendar.json'),
        minute_import={n:sources.source(n).identity for n in ('full','prior')},test_end=features['dates'][-1],
        completed_through=features['dates'][-1],constituents=constituent_record)
    sources.publish_file(HOT/'inputs.json','inputs.json')
    sources.emit('labels_complete',input_hash=document['input_hash'],s9_passed=comparison['passed'],
        totals={h:group.select_dtypes('number').sum().to_dict() for h,group in audit.groupby('horizon')})


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--workers',type=int,default=8)
    parser.add_argument('--partial',action='store_true')
    parser.add_argument('--revision',required=True);args=parser.parse_args()
    if os.name!='posix' or os.getuid()!=1007 or not 1<=args.workers<=16:raise ContractError('只能在wangly受限运行')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=sources.REPO,text=True).strip()!=args.revision:
        raise ContractError('执行版本不同')
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    for n in HORIZONS:(HOT/'labels'/n).mkdir(parents=True,exist_ok=True)
    from benchmark_szse344 import coordination_lock
    with coordination_lock(Path('/home/wangly/hdd-store/scratch/sirui/locks/heavy_task.lock')):
        sources.capacity();prepare(args.workers,partial=args.partial)


if __name__=='__main__':main()
