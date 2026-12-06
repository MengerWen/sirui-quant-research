"""Bounded score/weight adapter for native W5. No server/network access."""
from pathlib import Path
import hashlib,json,sys,struct
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
r,w,o=map(Path,sys.argv[1:4])
def read(p): return json.loads(p.read_bytes())
def sha(p):
    with p.open("rb") as f: return hashlib.file_digest(f,"sha256").hexdigest()
def require(ok,why):
    if not ok: raise ValueError(str(why))
def verify(p,rec): require(sha(p)==rec["sha256"],p)
dates=(w/"calendar.txt").read_text().split()
codes=(w/"codes.txt").read_text().split()
require(len(dates)==566 and dates[-1]=="2026-10-30" and dates[0]=="2024-07-01","calendar")
ix=pd.MultiIndex.from_product([dates,codes],names=["date","code"])
root=r/"active/w2-wangly-ext-factors-20261205/predictions"
rec=read(root/"schema.json")
scores=[];checks=[]
for channel,arm in [("morning","E0"),("close","E0"),("morning","E2"),("close","E1")]:
    rr=next(x for x in rec["files"] if x["channel"]==channel and x["arm"]==arm)
    f=root/rr["path"];verify(f,rr)
    a=pq.read_table(f,columns=["date","code","score"]).to_pandas()
    require(len(a)==rr["rows"] and sorted(a.date.unique())==dates and a.code.str.fullmatch(r"[0-9]{6}").all(),"score dates/key")
    s=a.set_index(["date","code"],verify_integrity=True).score
    require(s.index.isin(ix).all(),"score universe")
    checks.append(dict(file=str(f),sha256=rr["sha256"],rows=len(s),missing=int(s.isna().sum())))
    scores.append(s.reindex(ix).to_numpy().reshape(len(dates),len(codes)))
# Pure arm paired common masks, never promote missing scores.
for u,v in ((0,2),(1,3)):
    require(np.array_equal(np.isfinite(scores[u]),np.isfinite(scores[v])),"W2 mask")
root=r/"active/w3-smart-base-tminus1-20261205"
rec=read(root/"weights/schema.json")
weights=[];events=[]
for k in (300,500):
    rr=next(x for x in rec["files"] if x["K"]==k)
    f=root/"weights"/rr["path"];verify(f,rr)
    a=pq.read_table(f,columns=["date","code","market","weight"]).to_pandas()
    require(len(a)==k*566 and sorted(a.date.unique())==dates and (a.groupby("date").size()==k).all(),"W3 rows")
    require((a.weight>0).all() and np.max(np.abs(a.groupby("date").weight.sum()-1))<1e-12,"W3 weight sum")
    require(not a.duplicated(["date","market","code"]).any(),"W3 duplicate")
    a=a.loc[a.market.eq("XSHE")].copy()
    a.weight/=a.groupby("date").weight.transform("sum")
    s=a.set_index(["date","code"],verify_integrity=True).weight
    missing=s.loc[~s.index.isin(ix)]
    checks.append(dict(file=str(f),sha256=rr["sha256"],rows=len(s),matched=len(s)-len(missing),
                       unmapped_weight_max=float(missing.groupby("date").sum().max()) if len(missing) else 0.))
    weights.append(s.reindex(ix,fill_value=0).to_numpy().reshape(len(dates),len(codes)))
    daily=pd.read_csv(root/"result"/f"daily-K{k}.csv",dtype={"date":str})
    require(daily.date.tolist()==dates,"W3 targets calendar")
    events.append((daily.rebalance|daily.forced).to_numpy(dtype=np.uint8))
with (w/"w5-extra.bin").open("wb") as f:
    f.write(struct.pack("<II",len(dates),len(codes)))
    for t,d in enumerate(dates):
        f.write(d.encode("ascii"))
        for x in scores+weights: f.write(np.asarray(x[t],dtype="<f8").tobytes())
        for x in events: f.write(bytes([int(x[t])]))
(o/"input-adapter-audit.json").write_text(json.dumps(checks,indent=2)+"\n",encoding="utf-8")
