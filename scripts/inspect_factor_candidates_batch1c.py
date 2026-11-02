#!/usr/bin/env python3
"""Inspect bounded L1 fields required by frozen 1c-1 contracts."""
from __future__ import annotations
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
REPO=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(REPO/'因子/algobench/src'),str(REPO/'lv2_snapshot_workspace/src')]
import pyarrow as pa
from algobench.anchors.l1_io import read_l1_day_page
from sirui_trading_window import BEIJING,seconds_until_allowed

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--revision',required=True)
    a=p.parse_args()
    if os.environ.get('USER')!='wangly':raise ValueError('expected wangly')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=a.revision:
        raise ValueError('unpublished checkout identity')
    if seconds_until_allowed(datetime.now(BEIJING)):raise RuntimeError('trading window closed')
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    started=time.perf_counter();events=[];results=[]
    for code,day,exchange in [('000001','2024-01-02','XSHE'),('300750','2026-07-06','XSHE'),
                              ('688041','2026-07-06','XSHG'),('000040','2025-06-25','XSHE')]:
        for table in ('instrument_daily','share_structure'):
            kwargs={} if table=='instrument_daily' else {'columns':('order_book_id','date','circulation_a','total_a')}
            try:
                f=read_l1_day_page(table,day=day,lower=code,upper=code,exchange=exchange,
                                   telemetry=events.append,**kwargs)
                result={'status':'returned','rows':json.loads(f.to_json(orient='records'))}
            except Exception as exc:
                result={'status':'to_check','error_type':type(exc).__name__,'reason':str(exc)[:500]}
            results.append(dict(table=table,code=code,day=day,**result))
    print(json.dumps(dict(at=datetime.now(BEIJING).isoformat(),account='wangly',revision=a.revision,
        samples=results,telemetry=events,wall_seconds=time.perf_counter()-started),ensure_ascii=False))
if __name__=='__main__':main()
