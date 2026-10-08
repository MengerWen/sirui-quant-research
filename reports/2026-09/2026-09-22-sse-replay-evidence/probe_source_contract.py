"""只读抽查沪深事件引用关系，仅向标准输出写汇总诊断。"""
import json
import sys
import time
from pathlib import Path

ROOT = Path('/home/wenjie/src/sirui-quant-research')
sys.path.insert(0, str(ROOT / 'lv2_snapshot_workspace/src'))
from snapshot.query_plan import QueryPlan
from snapshot.io import iter_table_by_code
import pandas as pd

started = time.perf_counter()
results = []
for day, codes in [('2024-01-02', ('600000',)),
                   ('2026-06-30', ('000001', '600000', '688981'))]:
    plan = QueryPlan.create(day, codes, data_time_upper_bound=day + ' 09:35:00')
    stock = {code: {} for code in codes}
    for spec in plan.specs():
        for code, frame in iter_table_by_code(spec):
            stock[code][spec.table] = frame
    for code, tables in stock.items():
        if len(tables) != 3:
            results.append(dict(day=day, code=code, missing_tables=list(set(('order','trade','cancel'))-set(tables))))
            continue
        order, trade, cancel = (tables[t] for t in ('order','trade','cancel'))
        def decode(s):
            return s.map(lambda v: v.decode('ascii') if isinstance(v, bytes) else str(v))
        ids = pd.Index(order.order_id)
        out = dict(day=day, code=code, rows={t: len(f) for t,f in tables.items()},
                   channels=sorted(set(int(v) for f in tables.values() for v in f.channel_no)),
                   duplicate_order_ids=int(ids.duplicated().sum()),
                   order_id_eq_seq=int((order.order_id==order.seq).sum()),
                   order_type_counts=decode(order.ord_type).value_counts().to_dict(),
                   trade_side_counts=decode(trade.side).value_counts(dropna=False).to_dict(),
                   zero_qty_orders=int((order.qty==0).sum()),
                   nonpositive_qty_rows={t:int((f.qty<=0).sum()) for t,f in tables.items()})
        if ids.is_unique:
            submit_seq=order.set_index('order_id').seq
            submit_ts=pd.to_datetime(order.set_index('order_id').data_time)
            before_any=set()
            legs={}
            for name in ('bid_id','ask_id'):
                mapped=trade[name].map(submit_seq)
                before=mapped.notna() & (trade.seq<mapped)
                before_any.update(int(x) for x in trade.loc[before,name])
                legs[name]=dict(absent_before_cutoff=int(mapped.isna().sum()),
                                trade_before_order=int(before.sum()),
                                order_before_trade=int((mapped.notna() & (trade.seq>mapped)).sum()),
                                absent_by_trade_side=decode(trade.loc[mapped.isna(),'side']).value_counts().to_dict())
            out['trade_refs']=legs
            out['orders_with_prior_trade']=len(before_any)
            canc_seq=cancel.order_id.map(submit_seq)
            out['cancel_ref_absent']=int(canc_seq.isna().sum())
            out['cancel_before_order']=int((canc_seq.notna() & (cancel.seq<canc_seq)).sum())
            out['cancel_of_order_with_prior_trade']=int(cancel.order_id.isin(before_any).sum())
            lag=(pd.to_datetime(cancel.data_time)-cancel.order_id.map(submit_ts)).dt.total_seconds()
            out['cancel_negative_time_lag']=int((lag<0).sum())
        allseq=pd.concat([f[['channel_no','seq','data_time']] for f in tables.values()]).sort_values(['channel_no','seq'])
        out['duplicate_event_keys']=int(allseq.duplicated(['channel_no','seq']).sum())
        times=pd.to_datetime(allseq.data_time).astype('datetime64[ns]')
        out['time_reversals_in_sequence']=int((times.diff().dt.total_seconds()<0).sum())
        out['timestamp_not_on_10ms_grid']=int(((times.astype('int64')//1_000_000)%10!=0).sum())
        results.append(out)
        print(json.dumps(out,ensure_ascii=False),flush=True)
print(json.dumps({'elapsed_seconds':time.perf_counter()-started,'stock_days':len(results),'raw_rows_written':0}),flush=True)
