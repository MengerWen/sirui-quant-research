from __future__ import annotations
from pathlib import Path
import os, sys, io, re, json, time, pickle, subprocess, threading, hashlib
from datetime import date,timedelta
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
from snapshot.account_sql import query_slot
from snapshot.bounded_page_io import _BudgetRaw, seconds_until_page_allowed
from snapshot import io as gateway
from sirui_trading_window import ActiveTimer
ROOT=Path("/tmp/wenjie-p2-exp-t2")
CUT="2025-09-30"; START="2024-01-02"
MAX_BYTES=64<<20; MAX_ROWS=1_000_000; TIMEOUT=120
STAT={}; LOCK=threading.Lock()
def query(sql, table, day, meta=False):
    started=time.monotonic()
    if not meta:
        assert START<=day<=CUT or day in ["2000-01-04","2005-02-23","2010-04-16","2012-06-01","2013-03-15"]
        assert f"date = '{day}'" in sql and f"date <= '{CUT}'" in sql
    with query_slot():
        while (remaining:=seconds_until_page_allowed(TIMEOUT))>0: time.sleep(min(60.,remaining))
        p=subprocess.Popen(["mysql","--login-path=l2","--database=l1","--batch","--quick","--skip-column-names","--default-character-set=utf8mb4"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0)
        stderr=gateway._StderrDrain(p.stderr); stderr.start()
        raw=_BudgetRaw(p.stdout,started=time.perf_counter(),max_bytes=MAX_BYTES,max_rows=MAX_ROWS)
        expired=threading.Event()
        def abort():
            expired.set()
            if gateway._process_running(p): p.kill()
        timer=ActiveTimer(TIMEOUT,abort); timer.daemon=True; timer.start()
        completed=False
        try:
            p.stdin.write((sql+";\n").encode()); p.stdin.close()
            data=io.BufferedReader(raw,buffer_size=1<<20).read()
            completed=True
        finally:
            timer.cancel()
            if not completed and gateway._process_running(p): gateway._terminate_process(p)
            p.stdout.close(); rc=gateway._wait_process(p); stderr.join()
        if expired.is_set() or rc: raise RuntimeError(f"{table}/{day} SQL failed: {gateway._safe_diagnostic(stderr.text())}")
    rows=[x.split("\t") for x in data.decode().splitlines()]
    if not meta: assert all(x[0]==day and x[0]<=CUT for x in rows), (table,day)
    with LOCK:
        s=STAT.setdefault(table,dict(queries=0,rows=0,bytes=0,max_rows=0,max_bytes=0,seconds=0.0,first_nonempty=None,last_nonempty=None))
        s["queries"]+=1;s["rows"]+=len(rows);s["bytes"]+=len(data);s["max_rows"]=max(s["max_rows"],len(rows));s["max_bytes"]=max(s["max_bytes"],len(data));s["seconds"]+=time.monotonic()-started
        if rows and day:
            s["first_nonempty"]=min(x for x in [day,s["first_nonempty"]] if x);s["last_nonempty"]=max(x for x in [day,s["last_nonempty"]] if x)
    return rows
def select(table,day,cols,cond=""):
    return query(f"SELECT date,{','.join(cols)} FROM `{table}` WHERE date = '{day}' AND date <= '{CUT}'"+(f" AND {cond}" if cond else ""),table,day)
def get_manifest(day):
    rows=select("ingest_manifest",day,["dataset","status","source_rows","target_rows"])
    assert len({r[1] for r in rows})==len(rows)
    return {r[1]:r[2:] for r in rows}
def confirmed(m, table, n=None):
    a=m.get(table)
    return bool(a and a[0].lower()=="loaded" and a[1]==a[2] and a[1]!="NULL" and (n is None or int(a[2])==n))
def num(x):
    return float(x) if x!="NULL" else np.nan
def astock(code, exchange):
    return (exchange=="XSHG" and code.startswith(("600","601","603","605","688","689"))) or (exchange=="XSHE" and code.startswith(("000","001","002","003","300","301")))
def keyed(rows):
    d={r[1]:r[2:] for r in rows}
    assert len(d)==len(rows), "duplicate key"
    return d
