#!/usr/bin/env python3
"""Check full-period 5% exceptions and the beginning/end of ST-source lag."""
from datetime import datetime
import argparse
import json
from pathlib import Path
import time
import factor_candidates_round10_support as support
import pandas as pd
import pyarrow as pa
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.durable_control import durable_json
from run_factor_candidates_round8 import native_readback
from sirui_trading_window import BEIJING


def lag_check(frame,days,targets):
    indexed=frame.set_index(['code','date']);forward=[];forward_ok=[]
    for row in targets:
        code,day=row['code'],row['date'];position=days.index(day);trace=[]
        for offset,d in enumerate(days[position:position+6]):
            if (code,d) not in indexed.index:raise ValueError('forward source row absent: '+code+'/'+d)
            a=indexed.loc[(code,d)]
            trace.append(dict(code=code,event_date=day,date=d,offset=offset,is_st=None if pd.isna(a.is_st) else float(a.is_st),special_type=None if pd.isna(a.special_type) else str(a.special_type),limit_category=str(a[support.LIMIT]),prev_close=None if pd.isna(a.prev_close) else float(a.prev_close),limit_up=None if pd.isna(a.limit_up) else float(a.limit_up),limit_down=None if pd.isna(a.limit_down) else float(a.limit_down)))
        passed=len(trace)==6 and trace[0]['is_st']==0 and all(x['is_st']==1 and x['limit_category']=='5%' for x in trace[1:])
        forward_ok.append(dict(code=code,date=day,one_day_lag=passed));forward.extend(trace)
    work=frame.sort_values(['code','date']).copy()
    work['next_is_st']=work.groupby('code',sort=False).is_st.shift(-1)
    work['next_date']=work.groupby('code',sort=False).date.shift(-1)
    selected=work.date.between('2024-01-02','2026-07-03') & work[support.BOARD].eq('主板') & work.is_st.eq(1) & work[support.LIMIT].eq('10%')
    reverse=work.loc[selected,['date','code','market','is_st','special_type',support.LIMIT,'next_date','next_is_st']].copy()
    reverse['next_is_st_zero']=reverse.next_is_st.eq(0)
    forward_pass=len(forward_ok)==24 and all(x['one_day_lag'] for x in forward_ok)
    reverse_pass=len(reverse)>0 and bool(reverse.next_is_st_zero.all())
    return dict(status='one_day_lag_verified' if forward_pass and reverse_pass else 'to_check',forward=forward,forward_summary=forward_ok,forward_pass=forward_pass,
        reverse=json.loads(reverse.to_json(orient='records',force_ascii=False)),reverse_count=len(reverse),reverse_next_zero=int(reverse.next_is_st_zero.sum()),reverse_other=int((~reverse.next_is_st_zero).sum()),reverse_pass=reverse_pass)


def run(args):
    wall=time.perf_counter();cpu=time.process_time();start=datetime.now(BEIJING).isoformat()
    admission=support.require_admission(args.root,args.revision,1);pa.set_cpu_count(1);pa.set_io_thread_count(1)
    old,panel=support.controls();raw=support.references(old)
    f=panel.merge(raw,on=['date','code'],how='left',validate='one_to_one')
    expected=f[support.ST].map({'普通':0.,'ST或风险警示':1.}).astype(float)
    matched=expected.eq(f.is_st) | (expected.isna()&f.is_st.isna())
    if not matched.all():raise ValueError('frozen ST mapping no longer matches signed raw is_st')
    formal=f.loc[f.date.ge('2024-01-02')].copy();formal['candidate']=formal[support.BOARD].eq('主板')&formal.is_st.eq(0)&formal[support.LIMIT].eq('5%')
    grouped=formal.groupby(['code','market'],observed=True).agg(rows=('date','size'),days=('date','nunique'),candidate=('candidate','sum'))
    total=sum(d>='2024-01-02' for d in old['calendar'])
    full=grouped.loc[(grouped.candidate==total)&(grouped.days==total)&(grouped.rows==total)].reset_index()
    partial=grouped.loc[(grouped.candidate==grouped.rows)&(grouped.days<total)].reset_index()
    exceptions=full.code.tolist()
    if '600182' not in exceptions:raise ValueError('600182 full-period source contract differs')
    prior=json.loads((support.base.REPO/'research/factor-candidates/reviews/2026-11-03-round9-checks.json').read_text())['checks']['rows']
    targets=[r for r in prior if r['code']!='600182']
    if len(targets)!=24 or len(set(r['code'] for r in targets))!=24:raise ValueError('round9 target inventory differs')
    lag=lag_check(f,old['calendar'],targets)
    receipt=dict(status='verified',account='wangly',revision=args.revision,start=start,end=datetime.now(BEIJING).isoformat(),admission=admission,
        B=dict(formal_days=total,full_period_exceptions=json.loads(full.to_json(orient='records')),partial_period_candidates=json.loads(partial.to_json(orient='records')),exception_codes=exceptions),
        C=lag,rows=len(f),source_manifest_sha256=_sha256_file(support.R01/'values/manifest.json'),doris_queries=0,new_rq_downloads=0,
        cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-wall)
    path=args.root/'checks.json'
    if path.exists():raise ValueError('new audit RUN_ID required')
    durable_json(path,receipt);native_readback(args.root,[dict(path=str(path),sha256=_sha256_file(path))])
    print(json.dumps(dict(stage='round10_checks',exceptions=exceptions,lag=lag['status'],reverse=lag['reverse_count'],reverse_other=lag['reverse_other'],seconds=receipt['wall_seconds'])),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,required=True);p.add_argument('--revision',required=True);run(p.parse_args())
