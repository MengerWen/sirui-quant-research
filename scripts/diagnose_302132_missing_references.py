"""2026-06-30 的有界引用诊断；原始逐笔仅驻留 wenjie 内存。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import time
from unittest.mock import patch

import numpy as np
import pandas as pd

runpy.run_path(str(Path(__file__).resolve().with_name('_bootstrap.py')))
from algobench.audits.server_inputs import OLD, ROOT, load_raw, sha, write
from snapshot import io as gateway, bounded_page_io as bounded
from snapshot.query_plan import QueryPlan

DAY = '2026-06-30'
CODE = '302132'
OLD_CODE = '300114'


class QueryBudget:
    def __init__(self, output):
        self.path = output/'query-ledger.json'
        self.rows = json.loads(self.path.read_text()) if self.path.exists() else []

    @contextmanager
    def install(self):
        original = bounded._read_one
        def counted(spec, **kwargs):
            if len(self.rows) >= 30:
                raise RuntimeError('W9 query budget exhausted')
            row = dict(query=len(self.rows)+1,table=spec.table,code_range=spec.code_range,
                date=spec.date,status='started',columns=list(spec.columns))
            self.rows.append(row)
            write(self.path,self.rows)
            begin = time.perf_counter()
            before = asdict(kwargs['metrics'])
            try:
                result = original(spec,**kwargs)
                row['status'] = 'completed'
                return result
            except Exception as error:
                row.update(status='failed',error=str(error))
                raise
            finally:
                row['seconds'] = time.perf_counter()-begin
                after = asdict(kwargs['metrics'])
                row['metrics'] = {k:after[k]-before[k] for k in after}
                write(self.path,self.rows)
        with patch.object(bounded,'_read_one',counted):
            yield


@contextmanager
def query_schema(table,columns,extra_predicate=None):
    original = gateway.build_select_sql
    def statement(spec):
        if spec.date != DAY or spec.code_range is None or spec.table != table:
            raise ValueError('W9 only permits the authorized day and bounded table')
        sql = original(spec)
        if extra_predicate:
            sql = sql.rstrip(';')+' AND ('+extra_predicate+');'
            gateway._validate_generated_select(spec,sql)
        if table == 'snapshot':
            sql = re.sub(r'\bdata_time\b','source_event_time',sql)
        elif table == 'diagnostic_instrument':
            sql = sql.replace('FROM diagnostic_instrument','FROM l1.instrument_daily')
        return sql
    with patch.dict(gateway.TABLE_COLUMNS,{table:tuple(columns)}), \
         patch.object(gateway,'_STRING_COLUMNS',gateway._STRING_COLUMNS | set(columns)), \
         patch.object(gateway,'build_select_sql',statement):
        yield


def read_range(table,codes,columns,*,bounds=None,predicate=None,cutoff=None):
    with query_schema(table,columns,predicate):
        plan = QueryPlan.for_research(DAY,codes,tables=(table,),columns_by_table={table:columns},
            data_time_upper_bound=cutoff)
        spec = plan.code_range_spec(table,codes)
        if bounds is not None:
            left,right = bounds
            spec = replace(spec,codes=tuple(f'{i:06}' for i in range(int(left),int(right)+1)),code_range=bounds)
        metrics = gateway.StreamMetrics()
        frames = gateway.load_table_code_range(spec,arrow_threads=4,metrics=metrics)
        return pd.concat(list(frames.values()),ignore_index=True) if frames else pd.DataFrame(columns=columns)


def sequence_summary(frame):
    output = []
    for channel,group in frame.groupby('channel_no',sort=True):
        seq = np.sort(group.seq.astype('int64').unique())
        gaps = np.diff(seq)-1
        output.append(dict(channel=int(channel),rows=len(group),unique_sequences=len(seq),
            first=int(seq[0]),last=int(seq[-1]),gap_intervals=int((gaps>0).sum()),
            absent_sequence_positions=int(gaps[gaps>0].sum()),duplicates=len(group)-len(seq)))
    return output


def frame_digest(frame,columns):
    selected = frame.loc[:,list(columns)].copy()
    for column in columns:
        if column in ('data_time','received_time'):
            selected[column]=pd.to_datetime(selected[column],format='mixed').astype('datetime64[ns]').astype('int64')
        elif column in ('code','side','ord_type'):
            selected[column]=selected[column].astype(str).str.strip()
        else:
            selected[column]=pd.to_numeric(selected[column],errors='raise').astype('float64')
    selected=selected.sort_values(list(columns),kind='stable').reset_index(drop=True)
    return hashlib.sha256(pd.util.hash_pandas_object(selected,index=False).to_numpy().tobytes()).hexdigest()


def verify_cache(output):
    """按字段语义核对三次有界页，避免文本格式差异冒充数据变更。"""
    budget=QueryBudget(output)
    rows=[]
    with budget.install():
        for table in ('order','trade','cancel'):
            cached=load_raw(OLD/'szse-input',table,codes={CODE})
            columns=tuple(cached.columns)
            live=read_range(table,[CODE],columns,cutoff=DAY+' 09:35:00')
            rows.append(dict(table=table,cache_rows=len(cached),doris_rows=len(live),
                semantic_equal=frame_digest(cached,columns)==frame_digest(live,columns),
                cache_canonical_sha256=frame_digest(cached,columns),doris_canonical_sha256=frame_digest(live,columns)))
    result=dict(date=DAY,code=CODE,records=rows,total_query_count=len(budget.rows),
        raw_rows_persisted=0,comparison='时间戳转纳秒、数值统一精度、字符串去外部空格后稳定排序；保留全部字段及重复行')
    write(output/'cache-semantic-verification.json',result)
    print(json.dumps(dict(cache_equal=all(r['semantic_equal'] for r in rows),queries=len(budget.rows))),flush=True)


def cached_evidence(output):
    certificate = json.loads((ROOT/'reports/2026-10/2026-10-10-sse-reconstructed-sequence-evidence/results/szse-input-receipt.json').read_text())
    raw = {}
    for table in ('order','trade','cancel'):
        manifest = OLD/'szse-input'/f'{table}-complete.json'
        raw[table] = load_raw(manifest.parent,table)
    order,trade = raw['order'],raw['trade']
    own_order, own_trade = order.loc[order.code.eq(CODE)],trade.loc[trade.code.eq(CODE)]
    missing = own_trade.loc[~own_trade.bid_id.isin(own_order.order_id) | ~own_trade.ask_id.isin(own_order.order_id)]
    window = missing.loc[pd.to_datetime(missing.data_time,format='mixed').ge(DAY+' 09:30:00')
                         & pd.to_datetime(missing.data_time,format='mixed').lt(DAY+' 09:35:00')]
    absent = sorted(set(window.loc[~window.bid_id.isin(own_order.order_id),'bid_id'])
                    | set(window.loc[~window.ask_id.isin(own_order.order_id),'ask_id']))
    messages = pd.concat([frame.assign(table=name).loc[:,['code','channel_no','seq','data_time','table']]
                          for name,frame in raw.items()],ignore_index=True)
    near = []
    channels = set(window.channel_no)
    for oid in absent:
        for channel in channels:
            same = messages.loc[messages.channel_no.eq(channel)].sort_values('seq',kind='stable')
            lower = same.loc[same.seq.lt(oid)].tail(2)
            upper = same.loc[same.seq.gt(oid)].head(2)
            exact = same.loc[same.seq.eq(oid)]
            near.append(dict(order_id=int(oid),channel=int(channel),
                sequence_present=len(exact),sequence_codes=sorted(exact.code.unique().tolist()),
                previous=lower.to_dict('records'),following=upper.to_dict('records')))
    rejects = []
    by_order = {c:set(f.order_id) for c,f in order.groupby('code',sort=False)}
    for code,rows in trade.groupby('code',sort=False):
        if not code.startswith(('00','30')): continue
        ids = by_order.get(code,set())
        bad = ~rows.bid_id.isin(ids) | ~rows.ask_id.isin(ids)
        if bad.any():
            rejects.append(dict(date=DAY,code=code,trade_rows=int(bad.sum()),
                first_time=str(rows.loc[bad,'data_time'].min()),last_time=str(rows.loc[bad,'data_time'].max())))
    receipt = dict(date=DAY,code=CODE,cache_rows={name:int(frame.code.eq(CODE).sum()) for name,frame in raw.items()},
        window_missing_trade_records=window.to_dict('records'),missing_order_ids=[int(i) for i in absent],
        same_channel_neighbors=near,existing_cache_reference_rejections=rejects,
        source_manifests={name:dict(path=str(OLD/'szse-input'/f'{name}-complete.json'),
            sha256=sha(OLD/'szse-input'/f'{name}-complete.json')) for name in raw},
        cached_sequence_gaps_are_interleaved_securities=True)
    write(output/'cached-evidence.json',receipt)
    return raw,receipt,certificate


def snapshots_summary(frame,trades):
    if frame.empty:
        return dict(rows=0)
    selected = frame.sort_values('source_event_time',kind='stable').copy()
    trades = trades.sort_values(['data_time','channel_no','seq'],kind='stable')
    times = pd.to_datetime(trades.data_time,format='mixed').to_numpy(dtype='datetime64[ns]').astype('int64')
    cumulative = np.r_[0,np.cumsum(pd.to_numeric(trades.qty).to_numpy('int64'))]
    count = np.searchsorted(times,pd.to_datetime(selected.source_event_time,format='mixed').to_numpy(dtype='datetime64[ns]').astype('int64'),side='right')
    volume_difference = pd.to_numeric(selected.total_volume).to_numpy()-cumulative[count]
    count_difference = pd.to_numeric(selected.num_trades).to_numpy()-count
    rows = []
    for hour,positions in selected.groupby(pd.to_datetime(selected.source_event_time,format='mixed').dt.floor('30min')).indices.items():
        ix = np.asarray(positions)
        rows.append(dict(time=str(hour),snapshots=len(ix),volume_diff_min=float(volume_difference[ix].min()),
            volume_diff_max=float(volume_difference[ix].max()),count_diff_min=float(count_difference[ix].min()),
            count_diff_max=float(count_difference[ix].max())))
    mismatch = (volume_difference!=0) | (count_difference!=0)
    return dict(rows=len(selected),exact_timestamp_matches=int((~mismatch).sum()),
        first_mismatch=str(selected.source_event_time.iloc[np.flatnonzero(mismatch)[0]]) if mismatch.any() else None,
        final_snapshot_volume=float(pd.to_numeric(selected.total_volume).iloc[-1]),
        final_trade_volume=int(cumulative[-1]),final_snapshot_count=float(pd.to_numeric(selected.num_trades).iloc[-1]),
        final_trade_count=len(trades),half_hour=rows,
        snapshot_volume_occurs_in_trade_cumulative=int(np.isin(pd.to_numeric(selected.total_volume),cumulative).sum()))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--verify-cache-only',action='store_true')
    args=parser.parse_args()
    if os.environ.get('USER')!='wenjie' or os.name!='posix':
        parser.error('只能在 wenjie 运行')
    args.output.mkdir(parents=True,exist_ok=True)
    if args.verify_cache_only:
        verify_cache(args.output)
        return 0
    if (args.output/'diagnosis.json').exists():
        print('已保存诊断；不重复 SQL',flush=True)
        return 0
    raw,local,certificate=cached_evidence(args.output)
    budget=QueryBudget(args.output)
    result=dict(date=DAY,code=CODE,missing_order_ids=local['missing_order_ids'],daily={},snapshots={},instruments=[],lookup=[])
    with budget.install():
        try:
            live={}
            for code in (CODE,OLD_CODE):
                live[code]={}
                for table in ('order','trade','cancel'):
                    columns=tuple(raw[table].columns)
                    frame=read_range(table,[code],columns)
                    live[code][table]=frame
                    cached=raw[table].loc[raw[table].code.eq(code)]
                    opening=frame.loc[pd.to_datetime(frame.data_time,format='mixed').lt(DAY+' 09:35:00')]
                    result['daily'][code+':'+table]=dict(rows=len(frame),before_0935_rows=len(opening),
                        sequence=sequence_summary(frame),cache_rows=len(cached),
                        opening_equals_cache=frame_digest(opening,columns)==frame_digest(cached,columns))
                for table,columns in (
                    ('snapshot',('code','source_event_time','total_volume','num_trades')),
                    ('diagnostic_instrument',('code','name','exchange','status','listed_date','de_listed_date'))):
                    frame=read_range(table,[code],columns)
                    if table=='snapshot':
                        result['snapshots'][code]=snapshots_summary(frame,live[code]['trade'])
                    else:
                        result['instruments'].extend(frame.to_dict('records'))
                write(args.output/'diagnosis-progress.json',result)
            seeds=set(raw['order'].code.unique()) | set(certificate.get('reference_seed_codes',[]))
            other=json.loads((ROOT/'reports/2026-10/2026-10-10-sse-reconstructed-sequence-evidence/results/sse-catalog-2024-01-02-receipt.json').read_text())
            seeds=sorted(seeds | set(other['reference_seed_codes']) | {CODE,OLD_CODE})
            predicate=' OR '.join(f'order_id = {int(oid)}' for oid in local['missing_order_ids'])
            if not predicate:
                raise ValueError('没有缺失订单号，不发全证券委托查询')
            offset,width,left=0,80,0
            while offset<len(seeds):
                page=seeds[offset:offset+width]
                offset+=len(page)
                right=999999 if offset==len(seeds) else (int(page[-1])+int(seeds[offset]))//2
                columns=('code','order_id','channel_no','seq','data_time','side','price','qty','ord_type')
                found=read_range('order',page,columns,bounds=(f'{left:06}',f'{right:06}'),predicate=predicate)
                result['lookup'].extend(found.to_dict('records'))
                result.setdefault('lookup_ranges',[]).append([f'{left:06}',f'{right:06}'])
                left=right+1
                width=512
                write(args.output/'diagnosis-progress.json',result)
            result['lookup_covers_all_security_codes']=left==1000000
            result['status']='completed'
        except Exception as error:
            result.update(status='partial',error=str(error))
    result['query_count']=len(budget.rows)
    result['raw_rows_exported']=0
    result['diagnostic_subset_only']=True
    write(args.output/'diagnosis.json',result)
    print(json.dumps(dict(status=result['status'],queries=len(budget.rows),lookup_rows=len(result['lookup']))),flush=True)
    return 0


if __name__=='__main__':
    raise SystemExit(main())
