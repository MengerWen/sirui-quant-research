"""Fetch the first-stage XSHG t-1 descriptor subset without fitting parameters."""
from __future__ import annotations
import contextlib
import io
import json
import time
import numpy as np
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import RUN, sha, write
from fetch_grouped_calibration_precheck_rqdata import normalize_response

REQUESTS={
    'get_factor_exposure':{'factors':['size'],'market':'cn'},
    'get_descriptor_exposure':{'descriptors':['one_month_share_turnover','daily_standard_deviation'],'market':'cn'},
    'get_specific_risk':{'horizon':'daily'},
}


def slim_response(raw,api,prior,codes):
    f=normalize_response(raw,api,prior)
    fields=REQUESTS[api].get('factors',REQUESTS[api].get('descriptors',['specific_risk']))
    if len(f) and (set(f.code)-set(codes)):raise ValueError('unrequested XSHG RQ stock')
    missing=set(fields)-set(f.columns)
    if len(f) and missing:raise ValueError('missing requested RQ columns')
    return f.reindex(columns=['rq_date','code',*fields])


def main():
    import rqdatac as rq
    start=time.perf_counter();out=RUN/'features';receipts=[]
    features=pd.read_parquet(out/'l1_features.parquet')
    with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):rq.init()
    for day,f in features.groupby('date',sort=True):
        priors=f.t1.unique()
        if len(priors)!=1 or priors[0]>=day:raise ValueError('RQ requires exact causal t-1')
        prior=str(priors[0]);codes=sorted(f.code.unique());merged=f.copy()
        for api,extra in REQUESTS.items():
            path=out/'rq'/prior/(api+'.parquet');receipt=path.with_suffix('.json')
            if receipt.exists():
                item=json.loads(receipt.read_text())
                if sha(path)!=item['sha256'] or item['requested_codes_sha256']!=__import__('hashlib').sha256('\n'.join(codes).encode()).hexdigest():
                    raise ValueError('RQ checkpoint identity differs')
                normalized=pd.read_parquet(path)
            else:
                before=time.perf_counter()
                kwargs=dict(order_book_ids=[c+'.XSHG' for c in codes],start_date=prior,end_date=prior,
                            model='v2trd',industry_mapping='sws_2021',**extra)
                with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):raw=getattr(rq,api)(**kwargs)
                normalized=slim_response(raw,api,prior,codes)
                path.parent.mkdir(parents=True,exist_ok=True);normalized.to_parquet(path,index=False)
                item=dict(api=api,date=day,requested_date=prior,requested_stocks=len(codes),returned_stocks=len(normalized),
                    requested_codes_sha256=__import__('hashlib').sha256('\n'.join(codes).encode()).hexdigest(),
                    columns=list(normalized.columns),path=str(path),sha256=sha(path),seconds=time.perf_counter()-before,
                    complete_stocks=int(normalized.drop(columns=['rq_date','code']).notna().all(axis=1).sum()),logical_api_calls=1)
                write(receipt,item)
            receipts.append(item)
            values=[c for c in normalized if c not in ('rq_date','code')]
            normalized=normalized.rename(columns={c:'rq_'+c for c in values}).rename(columns={'rq_date':'t1'})
            merged=merged.merge(normalized,on=['code','t1'],how='left',validate='one_to_one')
        risk=pd.to_numeric(merged.rq_specific_risk,errors='coerce')
        merged['log_specific_risk']=np.log(risk.where(risk>0))
        fields=['rq_size','rq_one_month_share_turnover','rq_daily_standard_deviation','log_specific_risk']
        merged['rq_missing_reason']=merged[fields].apply(lambda r:';'.join(c+'_unavailable' for c in fields if pd.isna(r[c])),axis=1)
        path=out/('preopen-'+day+'.parquet');merged.to_parquet(path,index=False)
        print(json.dumps(dict(date=day,stocks=len(merged),missing=merged[fields].isna().sum().to_dict())),flush=True)
    paths=list(out.glob('preopen-*.parquet'))
    panel=pd.concat([pd.read_parquet(p) for p in paths],ignore_index=True)
    panel.to_parquet(out/'preopen-panel.parquet',index=False)
    write(out/'rq-manifest.json',dict(status='complete',receipts=receipts,logical_api_calls=sum(r['logical_api_calls'] for r in receipts),
        model='v2trd',industry_mapping='sws_2021',requests=REQUESTS,initializations=1,seconds=time.perf_counter()-start,
        missing=panel.isna().sum().to_dict(),panel=dict(path=str(out/'preopen-panel.parquet'),sha256=sha(out/'preopen-panel.parquet')),
        credential_transport='SSH stdin and process memory only'))


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps(dict(status='failed',exception_type=type(exc).__name__)),flush=True)
        raise SystemExit(1)
