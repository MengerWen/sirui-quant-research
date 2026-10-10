"""Corroborate XSHG PIT calendar/membership without computing factors."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import sys
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.anchors.sse_reference import load_reference,sha256,ORDINARY_CODE


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--reference-root',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--days',nargs='*',default=[])
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    import rqdatac as rq
    start=time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):rq.init()
    initialization=time.perf_counter()-start
    manifest=json.loads((a.reference_root/'manifest.json').read_text())
    calendar=manifest['dates']
    if a.days:
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            calendar=[str(d) for d in rq.get_trading_dates(manifest['dates'][0],manifest['dates'][-1])]
    comparisons=[]
    for day in a.days:
        before=time.perf_counter()
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            raw=rq.all_instruments(type='CS',date=day)
        raw['code']=raw.order_book_id.astype(str).str[:6]
        sse=raw.loc[raw.order_book_id.astype(str).str.endswith('.XSHG')].copy()
        sse.to_parquet(a.output/f'instruments-{day}.parquet',index=False)
        selected=sse.loc[sse.code.str.fullmatch(ORDINARY_CODE)]
        formal=load_reference(a.reference_root,[day],require_accepted=False)
        left=set(formal.code);right=set(selected.code)
        comparisons.append(dict(date=day,reference_count=len(left),rq_count=len(right),
            reference_only=sorted(left-right),rq_only=sorted(right-left),
            non_ordinary=sse.loc[~sse.code.str.fullmatch(ORDINARY_CODE),['code','symbol']].to_dict('records'),
            seconds=time.perf_counter()-before,source_sha256=sha256(a.output/f'instruments-{day}.parquet')))
    with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
        st_probe=rq.is_st_stock(['600190.XSHG'],'2024-05-31','2024-06-05')
    st_probe.to_parquet(a.output/'st-probe.parquet')
    receipt=dict(schema_version='xshg-rq-corroboration-v1',rqdatac_version=rq.__version__,initialization_seconds=initialization,
        queries=1+bool(a.days)+len(a.days),calendar_source='live RQData' if a.days else 'retained reference calendar',
        calendar_days=len(calendar),calendar_missing=sorted(set(manifest['dates'])-set(calendar)),
        calendar_extra=sorted(set(calendar)-set(manifest['dates'])),comparisons=comparisons,total_seconds=time.perf_counter()-start,
        st_probe_sha256=sha256(a.output/'st-probe.parquet'),credential_transport='SSH stdin, process memory only')
    (a.output/'receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(dict(status='complete',queries=receipt['queries'],seconds=receipt['total_seconds'])),flush=True)


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(json.dumps(dict(status='failed',exception_type=type(exc).__name__)),flush=True)
        raise SystemExit(1)
