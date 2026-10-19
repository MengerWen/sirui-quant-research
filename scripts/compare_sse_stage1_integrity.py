"""Snapshot cumulative totals and prior published passive-order references."""
from __future__ import annotations
import argparse
from decimal import Decimal
import json
from pathlib import Path
import numpy as np
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import Budget, RUN, SAMPLE, TABLES, collect, load_raw, bounded_snapshot_sql, write
from snapshot.io import TABLE_COLUMNS

FLOW = {t:tuple(c for c in TABLE_COLUMNS[t] if c!='received_time') for t in TABLES}

def references(o,t,c):
    first=o.groupby('order_id').seq.min() if len(o) else pd.Series(dtype=float)
    rows=[]
    for side,column in [('B','ask_id'),('S','bid_id'),('N','bid_id'),('N','ask_id')]:
        f=t.loc[t.side.eq(side),['seq',column]].rename(columns={column:'order_id'})
        before=f.order_id.map(first)
        missing=before.isna() | before.ge(f.seq)
        rows.extend(f.loc[missing].assign(type='trade',side=side).to_dict('records'))
    before=c.order_id.map(first)
    missing=before.isna() | before.ge(c.seq)
    rows.extend(c.loc[missing,['seq','order_id']].assign(type='cancel').to_dict('records'))
    return dict(trade_missing_A=sum(r['type']=='trade' for r in rows),
                cancel_missing_A=sum(r['type']=='cancel' for r in rows),
                total_references=int(t.side.isin(['B','S']).sum()+2*t.side.eq('N').sum()+len(c)),
                samples=rows[:20])

def snapshot_pages(day,codes,budget,schema):
    names=set(schema.field)
    date_col=next((c for c in ['date','trade_date','trading_date'] if c in names),None)
    code_col=next((c for c in ['code','security_id','order_book_id','nescsecurityid'] if c in names),None)
    time_col=next((c for c in ['data_time','source_event_time','mdtime','event_time','timestamp'] if c in names),None)
    if not all([date_col,code_col,time_col]):
        return pd.DataFrame(),dict(status='schema_unavailable',fields=sorted(names))
    values=[c for c in ['num_trades','total_volume','total_buy_count','total_sell_count',
                        'cancel_buy_count','cancel_sell_count','cancel_buy_qty','cancel_sell_qty'] if c in names]
    columns=[date_col,code_col,time_col,*sorted(set(values)-{date_col,code_col,time_col})]
    def page(lo,hi):
        suffix='.SH' if code_col=='nescsecurityid' else '.XSHG' if code_col=='order_book_id' else ''
        if time_col=='mdtime': bound='93500000'
        else: bound="'"+day+" 09:35:00'"
        sql='SELECT '+','.join('`'+c+'`' for c in columns)+f" FROM l2.snapshot WHERE `{date_col}` = '{day}' AND `{code_col}` >= '{lo}{suffix}' AND `{code_col}` <= '{hi}{suffix}' AND `{time_col}` < {bound}"
        from snapshot.bounded_page_io import PageBudgetExceeded
        try:
            return [bounded_snapshot_sql(sql,columns,budget,stage='snapshot-contrast',day=day)]
        except PageBudgetExceeded:
            if lo==hi: raise
            mid=(int(lo)+int(hi))//2
            return page(lo,f'{mid:06}')+page(f'{mid+1:06}',hi)
    frames=[]
    for prefix in sorted(set(c[:3] for c in codes)):
        subset=[c for c in codes if c.startswith(prefix)]
        frames.extend(page(min(subset),max(subset)))
    out=pd.concat(frames,ignore_index=True) if frames else pd.DataFrame(columns=columns)
    if len(out):
        out['code']=out[code_col].str.split('.').str[0].str.zfill(6)
        out=out.loc[out.code.isin(codes)]
    return out,dict(status='available' if len(out) else 'no_snapshot_rows',date_column=date_col,code_column=code_col,time_column=time_col,fields=columns)

def cumulative(row):
    result={}
    def flatten(x):
        if isinstance(x,dict):
            for k,v in x.items():
                if isinstance(v,dict): flatten(v)
                elif isinstance(v,(int,float,str)): result[k.lower().replace('_','')]=v
    flatten(row)
    for k,v in row.items():
        if 'json' in k.lower() or 'payload' in k.lower():
            try:
                decoded=str(v).replace('\\"','"').replace('\\n','\n').replace('\\t','\t').replace('\\\\','\\')
                flatten(json.loads(decoded))
            except (ValueError,TypeError): pass
    pairs={}
    for key,candidates in {'trades':['numtrades','totalnumtrades','tradecount','totaltradecount'],
                           'volume':['totalvolumetrade','totaltradevolume','cumvolume','totalvolume'],
                           'orders':['totalordernum','totalnumorders','ordercount'],
                           'cancels':['totalcancelnum','totalnumcancels','cancelcount']}.items():
        for name in candidates:
            if name in result:
                try: pairs[key]=int(Decimal(str(result[name])))
                except (ArithmeticError,ValueError,TypeError): pass
                break
    for key,a,b in [('orders','totalbuycount','totalsellcount'),('cancels','cancelbuycount','cancelsellcount'),
                    ('cancel_qty','cancelbuyqty','cancelsellqty')]:
        if a in result and b in result:
            try: pairs[key]=int(Decimal(str(result[a])))+int(Decimal(str(result[b])))
            except (ArithmeticError,ValueError,TypeError): pass
    return pairs

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dates',nargs='+')
    a=p.parse_args()
    out=RUN/'integrity'
    days=a.dates or json.loads((out/'comparison-dates.json').read_text())
    codes=json.loads(SAMPLE.read_text())['codes']
    budget=Budget()
    budget.install('stock-message-contrast')
    schema=pd.read_csv(out/'snapshot-schema.csv',dtype=str).fillna('')
    results=[]
    receipts=[]
    for day in days:
        raw=out/f'contrast-raw-{day}'
        collect(day,raw,FLOW,selected=codes,all_codes=False,selected_page_width=4)
        frames={t:load_raw(raw,t,codes=codes) for t in TABLES}
        snapshots,evidence=snapshot_pages(day,codes,budget,schema)
        snapshots.to_parquet(out/f'{day}-snapshots.parquet',index=False)
        receipts.append(dict(date=day,**evidence))
        for code in codes:
            o,t,c=(frames[k].loc[frames[k].code.eq(code)].copy() for k in TABLES)
            refs=references(o,t,c)
            sf=snapshots.loc[snapshots.code.eq(code)] if len(snapshots) else pd.DataFrame()
            row=dict(date=day,code=code,**refs,snapshot_available=bool(len(sf)),exact_match=None,
                     trade_rows=len(t),cancel_rows=len(c),order_rows=len(o))
            if len(sf):
                tc=evidence['time_column']
                last=sf.sort_values(tc,kind='stable').iloc[-1]
                stamp=str(last[tc])
                if tc=='mdtime':
                    stamp=f'{int(stamp):09d}'
                    stamp=f'{day} {stamp[:2]}:{stamp[2:4]}:{stamp[4:6]}.{stamp[6:]}'
                cut=pd.Timestamp(stamp)
                totals=cumulative(last.to_dict())
                ft=t.loc[pd.to_datetime(t.data_time).lt(cut)]
                fo=o.loc[pd.to_datetime(o.data_time).lt(cut)]
                fc=c.loc[pd.to_datetime(c.data_time).lt(cut)]
                observed=dict(trades=len(ft),volume=int(ft.qty.sum()),orders=len(fo),cancels=len(fc),
                              cancel_qty=int(fc.qty.sum()))
                row.update(snapshot_time=str(cut),snapshot_totals=totals,doris_totals=observed,
                           exact_match=bool(totals['trades']==observed['trades'] and totals['volume']==observed['volume'])
                           if {'trades','volume'}.issubset(totals) else None,
                           optional_matches={k:totals[k]==observed[k] for k in ['orders','cancels','cancel_qty'] if k in totals})
            results.append(row)
        write(out/'stock-comparison.json',dict(dates=days,stock_days=results,snapshot_receipts=receipts,budget=budget.value))
        print(json.dumps(dict(date=day,stock_days=len(codes),snapshot_rows=len(snapshots))),flush=True)

if __name__=='__main__': main()
