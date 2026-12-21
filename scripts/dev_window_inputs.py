"""限尾120个开发日。仅在公司端创建逐日特征与独立报价结果，按提交标记验收。"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import sys
import time

import numpy as np
import pandas as pd
import pyarrow as pa

from dev_f54_days import (BANK, INDEX, PIN, collection_store, columns, doc, raw_array, relative,
                          require, scientific_identity, signed_panel, verify_bank_reference)
from dev_f54_window import recover

PINS = {
    "calendar.txt": "129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94",
    "codes.txt": "0f909a53d6c86d6458dcad9f0233e1b10b0ec0730c8aa1c5a9d359e8762b39db",
    "d4b.scores": "51a4cc90919f33ae93359ab4c3e6487ecdb0335415a034ea7efc30484f434154",
    "prepare-audit.json": "01a8a44a2c21e57625ecd35f03fc9d1fb59bf9bb520ed2830595710273d641b0"
}


def signed(path):
    return sha256(path.read_bytes()).hexdigest()


def write(target, data):
    part = target.with_suffix(".tmp")
    part.write_text(json.dumps(data, allow_nan=False), encoding="utf8")
    os.replace(part, target)


def axes(work):
    require(all(signed(work/name)==digest for name,digest in PINS.items()), "sealed work")
    days = (work/"calendar.txt").read_text().split()[-120:]
    codes = pd.Index((work/"codes.txt").read_text().split())
    require(len(days)==120 and days==sorted(set(days)) and days[0]=="2025-04-10" and
            days[60]=="2025-07-09" and days[-1]=="2025-09-30", "study dates")
    require(len(codes)==2912 and codes.is_unique and codes.is_monotonic_increasing, "code axis")
    return days,codes


def scores(work, days, codes):
    result = {day:np.full(len(codes),np.nan) for day in days}
    axis = {s:i for i,s in enumerate(codes)}
    with (work/"d4b.scores").open("rb") as f:
        for line in f:
            day = line[:10].decode("ascii")
            if day not in result:
                continue
            date,venue,code,ch,value = line.decode("ascii").split()
            if ch=="morning":
                require(date==day and venue=="XSHE" and np.isfinite(float(value)), "morning keys")
                i = axis[code]
                require(np.isnan(result[day][i]), "unique D4b")
                result[day][i] = float(value)
    return result


def project(work, day, n):
    b,s = [(work/key/(day+".bin")).read_bytes() for key in ("projection","support")]
    header = struct.Struct("<10sII7d")
    date,count,width,*_ = header.unpack_from(b)
    require(date.decode("ascii")==day and width==52 and struct.unpack_from("<10sI",s)==(date,count),
            "projection identity")
    ids = np.frombuffer(b, "<u4", count, header.size).astype(int)
    require(np.all(np.diff(ids)>0) and ids[-1]<n and
            np.array_equal(ids,np.frombuffer(s,"<u4",count,14)), "support identity")
    panel, support = np.full((n,52),np.nan),np.full((n,12),np.nan)
    panel[ids] = np.frombuffer(b,"<f8",offset=header.size+4*count).reshape(count,52)
    support[ids] = np.frombuffer(s,"<f8",offset=14+4*count).reshape(count,12)
    observed = np.zeros(n,bool)
    observed[ids] = True
    return panel, support, observed, sha256(b).hexdigest(), sha256(s).hexdigest()


def quotes(panel, support, w, buy):
    i,k = 18+8*w, 3+3*w
    px = panel[:,i+buy]
    ok = ((px>0) & (panel[:,i+2]>0) & (support[:,k+1+buy]>0) & (support[:,k]==0) &
          (panel[:,i+3+buy]==0) & (panel[:,i+5:i+8]==0).all(axis=1) & (panel[:,0]>0))
    return np.where(ok,px*panel[:,0],np.nan)


def source(root, days, names):
    index = doc(INDEX,PIN)
    require(index["exchange"]=="XSHE" and index["columns"]==names, "raw scope")
    bank, = [b for b in index["banks"] if set(days).intersection(b["dates"])]
    require(relative(bank["root"])==BANK and set(days)<=set(bank["dates"]), "bank")
    store = collection_store(bank,exchange="XSHE",hot_root=root)
    require(store.identity_hash==bank["identity_sha256"] and
            scientific_identity(store,"XSHE")==index["scientific_identity"], "science")
    verify_bank_reference(store,bank["acceptance"],days,"XSHE")
    return store,bank["acceptance"]["sha256"]


def run(work, root, count, workers):
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    days,codes = axes(work)
    require(count in (3,60,80,100,120) and 1<=workers<=8, "bounded design")
    days = days[:count]
    names, selected, spec = columns()
    store, bank = source(root,days,names)
    n = len(codes)
    cache = root/"days"
    cache.mkdir(exist_ok=True)
    score = scores(work,days,codes)
    start = time.monotonic()

    def one(day):
        paths = [cache/(day+suffix) for suffix in (".features.npz",".outcomes.npz",".receipt.json")]
        fx,out,receipt = paths
        if receipt.exists():
            a = json.loads(receipt.read_bytes())
            require(a["day"]==day and a["bank"]==bank and a["spec"]==spec and
                    signed(fx)==a["features"] and signed(out)==a["outcomes"], "signed resume")
            return a
        marker = store.read_json("day_receipts/"+day+"/model328/COMMIT.json")
        require(marker["run_identity_sha256"]==store.identity_hash, "commit identity")
        frame,digest,panel_sha,size = signed_panel(store,day,names,marker["receipt_sha256"])
        v,eps,tiny = raw_array(frame,selected)
        states,_,both,_,bad,invalid = recover(v,eps,tiny)
        ids = codes.get_indexer(frame.code)
        require((ids>=0).all() and len(set(ids))==len(ids), "factor keys")
        known = np.zeros(n,bool)
        known[ids] = True
        features = np.full((n,35),np.nan)
        features[ids] = np.column_stack([v.reshape(-1,24),states])
        p,s,seen,ps,ss = project(work,day,n)
        sc = score[day]
        scored = np.isfinite(sc)
        eligible = seen & (p[:,2]>0) & (p[:,0]>0) & (p[:,8]>0) & (p[:,7]==0)
        require(scored.any() and not (scored & ~known).any(), "D4b outside raw keys")
        entry,exit_px = quotes(p,s,0,1),quotes(p,s,1,0)
        complete = np.isfinite(entry+exit_px+quotes(p,s,0,0)+quotes(p,s,1,1))
        np.savez(fx,score=sc,raw=features,eligible=eligible,known=known)
        np.savez(out,entry=entry,exit=exit_px,complete=complete,mark=p[:,1],
                 member=p[:,9]>0,turnover=p[:,15])
        stats = dict(raw=int(known.sum()),scored=int(scored.sum()),observed=int(seen.sum()),
                     scored_outside_seen=int((scored & ~seen).sum()), seen_outside_raw=int((seen & ~known).sum()),
                     eligible=int(eligible.sum()),matches=int((known & scored & seen).sum()),
                     member=int((p[:,9]>0).sum()),states=int(np.isfinite(states).sum()),
                     both=int(both.sum()),conflict=int(bad.sum()),invalid=int(invalid.sum()),
                     entry=int(np.isfinite(entry).sum()),exit=int(np.isfinite(exit_px).sum()))
        a = dict(day=day,bank=bank,spec=spec,receipt=digest,panel=panel_sha,size=size,
                 projection=ps,support=ss,features=signed(fx),outcomes=signed(out),stats=stats)
        write(receipt,a)
        return a

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = []
        for i,res in enumerate(pool.map(one,days),1):
            results.append(res)
            if i%5==0 or i==count:
                print("accepted",i,"elapsed",round(time.monotonic()-start,2),flush=True)
    records = []
    for prev,cur in zip(days,days[1:]):
        with np.load(cache/(prev+".outcomes.npz")) as lag, np.load(cache/(cur+".features.npz")) as x:
            pool = lag["member"] & x["eligible"] & np.isfinite(x["score"])
            require(pool.any() and x["known"][pool].all(), "member score join")
            records.append(int(pool.sum()))
    write(root/f"source-{count}.json",dict(index=PIN,bank=bank,spec=spec,identity=store.identity_hash,
          axis=PINS,days=results,pool_min=min(records),pool_max=max(records),pool_sum=sum(records)))


if __name__=="__main__":
    run(Path(sys.argv[1]),Path(sys.argv[2]),int(sys.argv[3]),int(sys.argv[4]))
