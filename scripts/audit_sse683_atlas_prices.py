"""将沪市因子股票键左连接已签收标签，分别核对无分钟与时点无成交。"""
import argparse
import io
import json
from pathlib import Path
import time

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import _bootstrap
from algobench.formal_factor_collection import FactorCollection
from algobench.formal_model328_manifest import content_hash
from build_factor_result_collection import collection_store, load_collection
from cleanup_s3_retired_trials import client
from atlas_market import SSE_CONTRACT
from prepare_sse683_atlas_prices import sealed_reader, safe_member, factor_price_coverage, MANIFEST_SHA
from szse683_atlas_prices import sha, write_json, HORIZONS

K2_SHA='9215b254648d430d3bca627358dbbd48faf17a0429626b4b5790728473aa83a2'


def signed_codes(day, codes, expected_sha):
    codes=sorted(str(c).zfill(6) for c in codes)
    if len(set(codes))!=len(codes) or content_hash(codes)!=expected_sha:
        raise ValueError('股票键与生产run_identity不同：'+day)
    return pd.DataFrame(dict(date=day,code=codes))


def suspended_codes(frame):
    if not {'code','bars','is_suspended'}<=set(frame) or frame.code.duplicated().any():
        raise ValueError('封存停牌记录键异常')
    return set(frame.loc[frame.bars.eq(0)&frame.is_suspended.eq(True),'code'].astype(str).str.zfill(6))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--prices',type=Path,required=True)
    p.add_argument('--full-root',type=Path,required=True)
    source=p.add_mutually_exclusive_group(required=True)
    source.add_argument('--base-request',type=Path)
    source.add_argument('--collection',type=Path)
    p.add_argument('--source-sha256',required=True)
    p.add_argument('--keys',type=Path,help='矩阵scratch根；新增期复用其keys和matrix-days签收')
    p.add_argument('--segment',choices=('base','increment','full'),default='base')
    p.add_argument('--hot-root',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    input_path=a.base_request or a.collection
    if sha(input_path.read_bytes())!=a.source_sha256:raise ValueError('因子引用源SHA改变')
    if a.base_request and (a.segment!='base' or a.keys):p.error('历史引用请求只用于601日阶段目录股票键')
    if a.collection and not a.keys:p.error('集合核对必须提供矩阵scratch股票键')
    if a.output.exists():raise ValueError('覆盖核对输出已存在')
    started=time.monotonic();read=sealed_reader(client('wenjie'))
    full=json.loads(read(a.full_root/'manifest.json',MANIFEST_SHA))
    files={r['path']:r for r in full['files']}
    refs={}
    if a.base_request:
        request=json.loads(a.base_request.read_bytes())
        if request['exchange']!='XSHG':raise ValueError('请求不是沪市')
        banks=[]
        for item in request['banks']:
            dates=[d for d in item['dates'] if d<='2026-06-30']
            if dates:banks.append(dict(store=collection_store(item,exchange='XSHG',hot_root=a.hot_root),dates=dates,acceptance=item['acceptance']))
        collection=FactorCollection(banks,exchange='XSHG')
        k2=json.loads(read(a.full_root/'checks/K2-factor-pools.json',K2_SHA))
        catalog_ref,=k2['catalogs']
        catalog=json.loads(read(Path(catalog_ref['path']),catalog_ref['sha256']))
        refs['factor_catalog']=catalog_ref
    else:
        collection=load_collection(a.collection,hot_root=a.hot_root)
    if collection.exchange!='XSHG' or len(collection.columns)!=340:raise ValueError('集合市场或列数不同')
    dates=[d for d in collection.dates if a.segment=='full' or (d<='2026-06-30')==(a.segment=='base')]
    if len(dates)!={'base':601,'increment':82,'full':683}[a.segment]:raise ValueError('因子日期覆盖不同')
    manifest_raw=read(a.prices/'labels.json');labels_manifest=json.loads(manifest_raw)
    if labels_manifest['contract']!=SSE_CONTRACT or not labels_manifest['complete'] or len(labels_manifest['dates'])!=683:
        raise ValueError('标签合同或完整覆盖不同')
    labels_index={r['date']:r for r in labels_manifest['days']}
    rows=[]
    for day in dates:
        identity_sha=collection.store_for(day).identity['stock_keys_sha256'][day]
        if a.base_request:
            codes=catalog['days'][day]['requested_codes']
        else:
            marker=json.loads((a.keys/'matrix-days'/f'{day}.json').read_bytes())
            key_path=a.keys/'keys'/f'{day}.parquet';raw=key_path.read_bytes()
            if sha(raw)!=marker['keys_sha256']:raise ValueError('矩阵股票键SHA改变')
            frame=pq.read_table(io.BytesIO(raw)).to_pandas()
            if not frame.date.eq(day).all():raise ValueError('矩阵股票键日期不同')
            codes=frame.code.tolist()
        keys=signed_codes(day,codes,identity_sha)
        reference=labels_index[day]
        labels=pq.read_table(io.BytesIO(read(Path(reference['path']),reference['sha256']))).to_pandas()
        anomaly=f'checks/XSHG/{day}/anomalies.parquet';ref=files[anomaly]
        frame=pq.read_table(io.BytesIO(read(safe_member(a.full_root,anomaly),ref['sha256']))).to_pandas()
        result=factor_price_coverage(keys,labels,suspended_codes(frame))
        if a.base_request:
            k2_row,=[r for r in k2['days'] if r['date']==day]
            if len(keys)!=k2_row['required_codes'] or sorted(result['missing_minutes_suspended']+result['missing_minutes_other'])!=sorted(k2_row['missing_codes']):
                raise ValueError('601日因子键覆盖与封存K2不同')
        rows.append(dict(date=day,stock_keys_sha256=identity_sha,label_sha256=reference['sha256'],anomaly_sha256=ref['sha256'],**result))
        if len(rows)%25==0:print(json.dumps(dict(event='coverage_day',completed=len(rows),total=len(dates),elapsed_seconds=time.monotonic()-started)),flush=True)
    suspended=sum(len(r['missing_minutes_suspended']) for r in rows)
    other=sum(len(r['missing_minutes_other']) for r in rows)
    document=dict(schema='sse683-factor-price-coverage-v1',passed=other<=100,segment=a.segment,dates=len(rows),stock_days=sum(r['stock_days'] for r in rows),
        source_path=str(input_path),source_sha256=a.source_sha256,label_manifest_sha256=sha(manifest_raw),minute_manifest_sha256=MANIFEST_SHA,
        sources=refs,missing_minutes=dict(suspended=suspended,other=other),invalid_marks_with_minutes={h:sum(r['invalid_marks_with_minutes'][h] for r in rows) for h in HORIZONS},
        days=rows,elapsed_seconds=time.monotonic()-started)
    write_json(a.output,document)
    print(json.dumps({k:v for k,v in document.items() if k not in ('days','sources')},ensure_ascii=False),flush=True)
    if not document['passed']:raise SystemExit('非停牌无分钟股票日超过100，保留覆盖明细并停止')


if __name__=='__main__':main()
