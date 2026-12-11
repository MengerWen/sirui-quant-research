"""Check ST/name disagreements against the signed, date-partitioned SZSE name cache."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

REPO=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(REPO))
from research.wave1_phi import START, END, require_day
from prepare_szse344_model_inputs import L1_ROOT, L1_MANIFEST_SHA
from algobench.artifact_io import ObjectPublication
from research.wave1_phi import st_name_counts

ROOT=Path("/tmp/wangly-wave1-phi-1a1")
NAMES=Path("/home/wangly/hdd-store/outputs/sirui/model-szse344-b/20261102-01a1901d/b45-20261103")
NAMES_SHA="418190bdb2fcc37d9e03af70ad1e61d90af5f2509e234c2075e296e6fc00ca08"
REF=None
PUB=None
MANIFEST=None

def frame(pub,path,sha,cols):
    with TemporaryDirectory(dir=ROOT) as temp:
        local=Path(temp)/"part.parquet"
        pub.stage_verified(path,local,expected_sha256=sha,maximum_bytes=64*1024**2)
        return pq.read_table(local,columns=cols,use_threads=False).to_pandas()

def audit(day):
    require_day(day)
    stage=ROOT/"full/stage"/(day+".npz")
    with np.load(stage,allow_pickle=False) as f: codes=f["codes"]
    l1=REF[day]
    f=pd.DataFrame({"rq_code":codes}).merge(l1,on="rq_code",how="left",validate="one_to_one")
    rec=MANIFEST[day]["artifact"]
    target=NAMES/"names"/(day+".parquet")
    if Path(rec["persistent_path"])!=target: raise ValueError("name source path differs")
    names=frame(PUB,target,rec["sha256"],["date","code","name"])
    if not names.date.eq(day).all() or names.code.duplicated().any():raise ValueError("name day identity differs")
    names["rq_code"]=names.code.astype(str).str.zfill(6)+".XSHE"
    f=f.merge(names[["rq_code","name"]],on="rq_code",how="left",validate="one_to_one")
    out={}
    for market,mask in (("sse",f.rq_code.str.endswith(".XSHG")),("szse",f.rq_code.str.endswith(".XSHE"))):
        g=f[mask]
        counts=st_name_counts(g.is_st,g.name)
        counts["limit5_candidate"]=int(((g.prev_close>0)&(np.rint(g.limit_up*100)==np.floor(g.prev_close*105+.5))&
                   (np.rint(g.limit_down*100)==np.floor(g.prev_close*95+.5))&(g.is_st==0)).sum())
        out[market]=counts
    return day,out

def main():
    global REF, PUB, MANIFEST
    if os.environ.get("USER")!="wangly":raise ValueError("unexpected account")
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    a=json.loads((ROOT/"full/aggregate.json").read_text())
    days=a["identity"]["selected"]
    if len(days)!=601 or any(not START<=d<=END for d in days):raise ValueError("frozen date scope differs")
    PUB=ObjectPublication.for_path(NAMES)
    names,sha=PUB.read_json(NAMES/"names.json",with_sha256=True)
    if sha!=NAMES_SHA:raise ValueError("name manifest differs")
    MANIFEST={r["date"]:r for r in names["days"] if START<=r["date"]<=END}
    if sorted(MANIFEST)!=days:raise ValueError("name calendar coverage differs")
    pub=ObjectPublication.for_path(L1_ROOT)
    m,digest=pub.read_json(L1_ROOT/"manifest.json",with_sha256=True)
    if digest!=L1_MANIFEST_SHA or not m["complete"]:raise ValueError("L1 identity differs")
    REF={}
    for r in m["files"]:
        month=r["month"]
        if not START[:7]<=month<=END[:7]:continue
        path=L1_ROOT/(month+".parquet")
        if Path(r["path"])!=path:raise ValueError("unexpected L1 path")
        f=frame(pub,path,r["sha256"],["code","date","market","is_st","prev_close","limit_up","limit_down"])
        if not f.date.str.startswith(month).all() or f.date.max()>END:raise ValueError("L1 out of range")
        f["rq_code"]=f.code.astype(str).str.zfill(6)+f.market.map({"sse":".XSHG","szse":".XSHE"})
        REF.update({day:g.drop(columns=["date","code","market"]) for day,g in f.groupby("date") if day in days})
    totals={}
    with ProcessPoolExecutor(max_workers=12,mp_context=mp.get_context("fork")) as pool:
        for day,result in pool.map(audit,days):
            for period in ("all",day[:4] if day[:4]!="2026" else "2026H1"):
                for market,stats in result.items():
                    row=totals.setdefault(period,{}).setdefault(market,{})
                    for k,v in stats.items():row[k]=row.get(k,0)+v
    result={"days":601,"names_manifest_sha256":sha,"l1_manifest_sha256":digest,"sql_queries":0,
            "scope":{"sse":"name source not available in signed wangly cache; unknown, not zero",
                     "szse":"all 601 signed daily historical name files verified"},
            "by_period":totals}
    path=ROOT/"st-diagnostics.json"
    raw=json.dumps(result,ensure_ascii=False,indent=2).encode()
    with path.open("xb") as f: f.write(raw)
    assert path.read_bytes()==raw
    print(json.dumps({"sha256":hashlib.sha256(raw).hexdigest(),**result["by_period"]["all"]}),flush=True)

if __name__=="__main__":main()
