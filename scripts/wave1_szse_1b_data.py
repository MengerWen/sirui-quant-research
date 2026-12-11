"""Read the signed Shenzhen research cohort; no database, external writes or future rows."""
from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from collections import defaultdict
from time import perf_counter

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq

from wave1_szse_1b_core import (
    END, START, FEE, HORIZONS, WINDOWS, Slots, code_column, date_bound, event_pool,
    full_slots, lagged_cost, lagged_volatility, require, strict_quote,
)
from algobench.ml.open5m_330_data import (
    SCALE_ABSOLUTE_FLOOR, SCALE_RELATIVE_MULTIPLIER, robust_scale, soft_compress,
)

ROOT = "/home/wangly/hdd-store/outputs/sirui/"
BANK = ROOT + "published/szse-model328-factor-bank/"
COLLECTION = BANK + "szse-incremental-completion-20261101/result-collection-final.json"
QUOTES = ROOT + "szse344-quotes-v3-20261104-01a1a0ce/collection.json"
L1 = ROOT + "factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/"
MINUTES = ROOT + "imported/wenjie/rqdata-1m/rq1m-full-20261031-r01/"
MINUTES_PRIOR = ROOT + "imported/wenjie/rqdata-1m/rq1m-szse-signal-20261029-r01/"
FROZEN = ROOT + "wangly-factor-strategy-comparison-20261116-01a1e428/frozen.json"
SOURCES = {
    COLLECTION: "3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6",
    QUOTES: "75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5",
    L1+"manifest.json": "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a",
    MINUTES+"TRANSFER_MANIFEST.json": "1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f",
    MINUTES+"coverage_index.json": "3e5049016e780900f7b8650439a0835e2470126cc5fff96771640848639cf073",
    MINUTES_PRIOR+"TRANSFER_MANIFEST.json": "51bea75412779bda89d2752ceeaae7729a0a20969da188b45845f6939c7da3d2",
    FROZEN: "04de66d3cbd27d3f008e3ed1b23d8da8dc346922dd62371026e832e6a21dd19b",
}

QCOLS = ["date","code","window","bid_mean","ask_mean","mid_mean","bid_qty_mean","ask_qty_mean",
         "no_bid_seconds","no_ask_seconds","both_missing_seconds","uncovered_seconds","crossed_count",
         "missing_quote","start_quote_present","start_search_complete"]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def atomic_json(path, obj):
    tmp = path.with_suffix(path.suffix+".partial")
    tmp.write_text(json.dumps(obj, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    os.replace(tmp, path)


def keyhash(codes):
    from algobench.formal_model328_manifest import content_hash
    return content_hash(sorted(codes))


class SignedReader:
    """Use Arrow's compiled S3 read path, with the existing loopback account alias."""
    def __init__(self):
        require(os.environ.get("HOME") == "/home/wangly", "Wrong account")
        a=json.loads((Path.home()/".mc/config.json").read_text())["aliases"]["sirui-wangly"]
        require(a["url"].rstrip("/")=="http://127.0.0.1:9000","Wrong S3 endpoint")
        self.fs=pafs.S3FileSystem(endpoint_override="127.0.0.1:9000", scheme="http",
            access_key=a["accessKey"], secret_key=a["secretKey"], region="us-east-1")

    def read(self, path, sha=None, size=None):
        if path.startswith(ROOT):
            with self.fs.open_input_file("wangly/outputs/sirui/"+path[len(ROOT):]) as f:
                data=f.read()
        else:
            require(path.startswith("/tmp/wangly-w2-ext-factors/in/") and
                    Path(path).name==sha+".parquet","Unapproved relay path")
            data=Path(path).read_bytes()
        if size is not None:
            require(len(data)==size,"Signed input byte count mismatch")
        if sha is not None:
            require(digest(data)==sha,"Signed input hash mismatch")
        return data

    def json(self, path, sha=None):
        return json.loads(self.read(path,sha or SOURCES.get(path)))

    def frame(self, rec, columns=None, *, day=None, mixed=False):
        path=rec.get("persistent_path") or rec["path"]
        # Raw signed bytes remain in server memory. No intermediate unfiltered
        # table or physical mixed container is ever persisted.
        buf=pa.BufferReader(self.read(path,rec["sha256"],rec.get("bytes")))
        t=read_projection(buf, columns, mixed=mixed)
        f=t.to_pandas()
        f["date"]=date_bound(f,expected=day)
        return f


def read_projection(source, columns=None, *, mixed=False):
    """Arrow predicate is part of the original load, then assert its output."""
    filters = None
    if mixed:
        p=pq.ParquetFile(source)
        dtype=p.schema_arrow.field("date").type
        cutoff = END if pa.types.is_string(dtype) or pa.types.is_large_string(dtype) else pd.Timestamp(END).date()
        filters=[("date","<=",cutoff)]
        source.seek(0)
    table=pq.read_table(source,columns=columns,filters=filters,use_threads=False)
    d=table.column("date").to_pandas()
    date_bound(pd.DataFrame({"date":d}))
    return table


def aligned(frame, *, day=None):
    frame=frame.copy()
    frame["date"]=date_bound(frame,expected=day)
    frame["code"]=code_column(frame["code"])
    require(not frame.duplicated(["date","code"]).any(),"Duplicate signed stock-day")
    return frame


def g2_sources(reader, config):
    frames=defaultdict(list)
    for obj in config["objects"]:
        f=aligned(reader.frame(obj,["date","code",*obj["fields"]],mixed=obj["year"]==2026))
        require(f.date.str[:4].eq(str(obj["year"])).all(),"Annual object identity differs")
        require(f.date.ge(START).all(),"Unexpected G2 prehistory")
        frames[tuple(obj["fields"])].append(f.set_index(["date","code"]))
    panels=[]
    for cols, group in frames.items():
        f=pd.concat(group,axis=0,verify_integrity=True)
        require(f.index.is_unique,"G2 duplicate keys")
        panels.append(f)
    combined=pd.concat(panels,axis=1,join="outer",verify_integrity=True)
    require(set(combined.columns)==set(config["fields"]) and len(combined.columns)==34,"G2 frozen column mismatch")
    return combined[config["fields"]]


def l1_history(reader, dates):
    manifest=reader.json(L1+"manifest.json")
    frames=[]
    for rec in manifest["files"]:
        if "2023-12" <= rec["month"] <= END[:7]:
            df=reader.frame(rec,["date","code","market","prev_close","close","volume","limit_up","limit_down","ex_cum_factor"])
            df=aligned(df[df.market=="szse"])
            require(df.date.str[:7].eq(rec["month"]).all(),"L1 monthly partition mismatch")
            frames.append(df)
    l1=pd.concat(frames,ignore_index=True)
    require(not l1.duplicated(["date","code"]).any(),"Duplicate L1 history keys")
    l1["daily_r"]=(l1.close/l1.prev_close-1).where((l1.volume>0)&(l1.prev_close>0)&(l1.close>0))
    # Signed L1 semantics: null cumulative factor for existing row means no
    # adjustment yet. A genuinely absent stock-day is not imputed.
    l1["ex_cum_factor"]=l1.ex_cum_factor.fillna(1.)
    require(l1.ex_cum_factor.gt(0).all(),"Nonpositive signed adjustment factor")
    full_dates=sorted(l1.date.unique())
    require(set(dates)<=set(full_dates),"Missing L1 session")
    return l1.set_index(["date","code"]),full_dates


def get_days(reader):
    col=reader.json(COLLECTION)
    quote=reader.json(QUOTES)
    dates=[d for d in col["dates"] if START<=d<=END]
    require(len(dates)==601 and dates==sorted(set(dates)) and dates[-1]==END,"Wrong calendar")
    require(dates==[d for d in quote["dates"] if START<=d<=END] and len(col["columns"])==344,"Quote/feature calendar mismatch")
    daybank={}
    for bank in col["banks"]:
        for d in bank["dates"]:
            if START<=d<=END:
                require(d not in daybank, "Repeated panel date")
                daybank[d]=bank
    require(set(daybank)==set(dates),"Incomplete canonical collection")
    require(len({v["root"] for v in daybank.values()})==1 and
            next(iter(daybank.values()))["root"]==BANK+"corrected344-v3-production-20261029T160636Z/factor-bank",
            "Different corrected344 source")
    # Bank acceptance is independently bound by the signed collection.
    bank=next(iter(daybank.values()))
    reader.json(bank["acceptance"]["path"],bank["acceptance"]["sha256"])
    by_quote={x["date"]:x["artifacts"] for x in quote["days"] if START<=x["date"]<=END}
    require(set(by_quote)==set(dates),"Missing quote days")
    return dates,col["columns"],daybank,by_quote


def robust_scale_matrix(raw, threshold=6):
    """R1 panel transform; preserve scalar finite support and fallback order.

    The rare std fallback deliberately uses the established compact-column
    reduction, since replacing it with a masked matrix reduction can change
    floating-point summation order.
    """
    raw = np.asarray(raw, dtype=np.float64)
    require(raw.ndim == 2, "Feature matrix must have two dimensions")
    finite = np.isfinite(raw)
    out = np.full(raw.shape, np.nan, dtype=np.float64)
    active = np.flatnonzero(finite.any(axis=0))
    if not len(active):
        return out.astype("float32")
    x = np.where(finite[:, active], raw[:, active], np.nan)
    center = np.nanmedian(x, axis=0)
    scale = np.nanmedian(np.abs(x - center), axis=0) * 1.4826
    tolerance = np.maximum(SCALE_ABSOLUTE_FLOOR,
                           SCALE_RELATIVE_MULTIPLIER * np.nanmax(np.abs(x), axis=0))
    good = np.isfinite(scale) & (scale > tolerance)
    fallback = np.flatnonzero(~good)
    if len(fallback):
        q25, q75 = np.nanquantile(x[:, fallback], (0.25, 0.75), axis=0, method="linear")
        scale[fallback] = (q75 - q25) / 1.349
        good = np.isfinite(scale) & (scale > tolerance)
    if good.any():
        vals = (x[:, good] - center[good]) / scale[good]
        out[:, active[good]] = soft_compress(vals, threshold=threshold)
    for j in active[~good]:
        out[:, j] = robust_scale(raw[:, j], threshold=threshold).values
    return out.astype("float32")


def load_day(reader, day, base_columns, bank, quote, g2):
    receipt=reader.json(bank["root"]+"/day_receipts/"+day+"/model328/receipt.json")
    require(receipt["date"]==day and receipt["run_identity_sha256"]==bank["identity_sha256"],"Panel receipt mismatch")
    panels=[a for a in receipt["artifacts"] if a["role"]=="panel"]
    require(len(panels)==1,"Panel receipt must bind one panel")
    panel=aligned(reader.frame(panels[0],["date","code",*base_columns],day=day),day=day)
    require(keyhash(panel.code)==receipt["stock_keys_sha256"],"Signed stock key hash mismatch")
    panel=panel.sort_values("code",kind="stable")
    stocks=panel.code.to_numpy()
    key=pd.MultiIndex.from_frame(panel[["date","code"]])
    ext=g2.reindex(key)
    present=key.isin(g2.index)
    raw=np.column_stack([panel[base_columns].to_numpy(float),ext.to_numpy(float)])
    require(not np.isinf(raw).any(),"Infinite feature")
    # Applies the existing R1 definition, including missingness preservation,
    # on the full signed day, identically for the 344 anchor and 378 arms.
    X=robust_scale_matrix(raw)
    quotes=reader.frame(quote["windows"],QCOLS,day=day)
    quotes["code"]=code_column(quotes.code)
    require(not quotes.duplicated(["code","window"]).any() and set(quotes.window)==set(WINDOWS),
            "Window keys mismatch")
    qby={}
    for w in WINDOWS:
        q=quotes.loc[quotes.window==w].set_index("code")
        require(set(q.index)==set(stocks),"Quote and corrected344 stock keys differ")
        q=q.reindex(stocks)
        p=q[["bid_mean","ask_mean","mid_mean"]].to_numpy(float)
        real_side=np.column_stack([strict_quote(q,"bid"),strict_quote(q,"ask")])
        # A limit-price backfill must not masquerade as a genuine midpoint.
        p[~real_side.all(axis=1),2]=np.nan
        qby[w]=(p,real_side,q.start_quote_present)
    label=aligned(reader.frame(quote["morning"],["date","code","halted"],day=day),day=day).set_index("code")
    require(set(label.index)==set(stocks),"Halt-reference and panel keys differ")
    halt=label.reindex(stocks).halted
    known,pool=event_pool(halt,qby["entry"][2])
    trade=known & ~halt.astype("boolean").fillna(True).to_numpy(bool)
    # Code is necessary inside this account, never in any exported audit.
    return stocks,X,np.isfinite(raw).sum(axis=0),int(present.sum()),qby,known,pool,trade


def minute_source_records(reader, dates):
    """Follow the signed coverage index, including prior-root stock shards."""
    roots={}
    for root in (MINUTES,MINUTES_PRIOR):
        manifest=reader.json(root+"TRANSFER_MANIFEST.json")
        run=Path(root).name
        marker=reader.json(root+"_IMPORT_VERIFIED")
        require(manifest["run_id"]==run and marker["run_id"]==run and
                marker["manifest_sha256"]==SOURCES[root+"TRANSFER_MANIFEST.json"],
                "Signed minute import identity differs")
        roots[run]=(root,{r["path"]:r for r in manifest["files"]})
    coverage=reader.json(MINUTES+"coverage_index.json")
    by_date={Path(r["path"]).stem:r for r in coverage["files"]
             if START<=Path(r["path"]).stem<=END}
    require(set(by_date)==set(dates),"Signed minute coverage calendar differs")
    full_root,full_records=roots[Path(MINUTES).name]
    require(full_records["coverage_index.json"]["sha256"]==SOURCES[MINUTES+"coverage_index.json"],
            "Coverage index not bound by import manifest")
    return roots,by_date


def routed_minute_objects(coverage, wanted, date, roots):
    """Yield only explicitly signed shards for the requested stock-day support."""
    require(coverage.date.eq(date).all() and not coverage.rq_code.duplicated().any(),
            "Minute coverage stock-day keys differ")
    require(coverage.status.isin(["returned","prior","missing"]).all(),"Unknown minute coverage status")
    sub=coverage[coverage.rq_code.isin(wanted)&coverage.status.ne("missing")]
    for (run,rel), group in sub.groupby(["run_id","path"],sort=False,dropna=False):
        require(run in roots and isinstance(rel,str) and rel.startswith("stocks/") and
                (date in rel.split("/") or Path(rel).stem==date),
                "Unregistered signed minute shard")
        root,records=roots[run]
        require(rel in records,"Signed minute shard absent")
        r=dict(records[rel],path=root+rel)
        yield run,r,group.rq_code


def read_minute_shards(reader, date, routes, workers=8):
    """Bound decoded shard residency and consume in the signed route order."""
    from itertools import islice

    require(1 <= workers <= 8, "Minute read concurrency outside budget")
    routes = iter(routes)
    columns = ["date", "rq_code", "timestamp", "close", "volume"]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        while batch := list(islice(routes, workers)):
            jobs = [ex.submit(reader.frame, rec, columns, day=date) for _, rec, _ in batch]
            for (run, _, requested), job in zip(batch, jobs, strict=True):
                yield run, requested, job.result()


def minute_proxies(reader, date, wanted_bid, wanted_ask, stocks, low, high, roots, coverage_record):
    """First traded minute away from the blocked side's limit, as a proxy.

    Genuine signed quotes have priority on the same session. This proxy is
    used only if none of the four windows gives a strict side.
    """
    bid=np.full(len(stocks),np.nan)
    ask=np.full(len(stocks),np.nan)
    wanted=stocks[wanted_bid|wanted_ask]
    reads=defaultdict(int)
    if not len(wanted):
        return bid,ask,reads,0
    root,full_records=roots[Path(MINUTES).name]
    cov_path=coverage_record["path"]
    cov_ref=full_records[cov_path]
    require(cov_ref["sha256"]==coverage_record["sha256"],"Coverage partition signature differs")
    cov=reader.frame(dict(cov_ref,path=root+cov_path),
                     ["date","rq_code","status","run_id","path"],day=date)
    stock_idx=pd.Index(stocks)
    wanted_rq=pd.Index(wanted)+".XSHE"
    covered=0
    for run,requested,f in read_minute_shards(reader, date, routed_minute_objects(cov,wanted_rq,date,roots)):
        covered+=len(requested)
        reads[run]+=1
        f=f.loc[f.rq_code.isin(requested)].copy()
        require(not f.duplicated(["rq_code","timestamp"]).any(),"Duplicate signed minute key")
        f=f.loc[f.volume.gt(0)&f.close.gt(0)].copy()
        if f.empty:
            continue
        code=code_column(f.rq_code)
        idx=stock_idx.get_indexer(code)
        require((idx>=0).all(),"Minute proxy key mismatch")
        ts=pd.to_datetime(f.timestamp)
        require(ts.dt.strftime("%Y-%m-%d").eq(date).all(),"Minute timestamp outside partition")
        price=f.close.to_numpy(float)
        f["pos"]=idx
        for mask,bound,direction,out in ((wanted_bid,low,1,bid),(wanted_ask,high,-1,ask)):
            usable=mask[idx]&np.isfinite(bound[idx])&((price-bound[idx])*direction>1e-8)
            found=f.loc[usable].sort_values("timestamp",kind="stable").drop_duplicates("pos")
            out[found.pos.to_numpy(int)]=found.close.to_numpy(float)
    require(covered<=len(wanted),"Duplicate minute coverage assignment")
    return bid,ask,reads,len(wanted)-covered


def prepare(work, reader):
    started=perf_counter()
    dates,base,daybank,by_quote=get_days(reader)
    conf=json.loads(Path(__file__).with_name("wave1_szse_1b_g2.json").read_text(encoding="utf-8"))
    require(len(conf["fields"])==34,"G2 exact width")
    g2=g2_sources(reader,conf)
    print("G2 signatures and bounded projection complete",flush=True)
    l1, l1_dates=l1_history(reader,dates)
    # Use the signed L1 security universe as the dense grid, not a future-derived
    # filter: every date has its own independent eligible/presence mask.
    stocks=np.array(sorted(set(l1.index.get_level_values("code"))|set(g2.index.get_level_values("code"))),dtype=str)
    ix=pd.Index(stocks)
    n,m=len(dates),len(stocks)
    def grid(col,full=False):
        return l1[col].unstack("code").reindex(index=l1_dates if full else dates,columns=stocks)
    vol, fallback=lagged_volatility(grid("daily_r",full=True))
    sigma=vol.reindex(dates).to_numpy()
    vol_fallback=fallback.reindex(dates).to_numpy()
    factor=grid("ex_cum_factor").to_numpy()
    low=grid("limit_down").to_numpy()
    high=grid("limit_up").to_numpy()
    l1_traded=grid("volume").to_numpy()>0
    shape=(n,m)
    X=np.full((*shape,378),np.nan,dtype="float32")
    price=np.full((4,*shape,3),np.nan)
    real=np.zeros((4,*shape,2),bool)
    presence=np.zeros(shape,bool)
    pool=np.zeros(shape,bool)
    known=np.zeros(shape,bool)
    trade=np.zeros(shape,bool)
    finite=np.zeros((n,378),np.int64)
    day_rows=np.zeros(n,np.int64)
    matched=np.zeros(n,np.int64)
    # Bound IO concurrency and pending decoded day results.
    with ThreadPoolExecutor(max_workers=8) as ex:
        for j in range(0,n,16):
            jobs=[ex.submit(load_day,reader,dates[t],base,daybank[dates[t]],by_quote[dates[t]],g2)
                  for t in range(j,min(j+16,n))]
            for t,fut in zip(range(j,min(j+16,n)),jobs,strict=True):
                code,arr,cnt,gm,qby,hk,elig,tr=fut.result()
                ids=ix.get_indexer(code)
                require((ids>=0).all(),"Panel security absent from signed L1/G2 grid")
                presence[t,ids]=True
                X[t,ids]=arr
                finite[t]=cnt
                day_rows[t]=len(code)
                matched[t]=gm
                pool[t,ids]=elig
                known[t,ids]=hk
                trade[t,ids]=tr
                for w,name in enumerate(WINDOWS):
                    price[w,t,ids],real[w,t,ids]=qby[name][:2]
            print(f"Panel days {min(j+16,n)}/{n}",flush=True)
    require((finite.sum(axis=0)>0).all(),"Entire feature unavailable")
    require((finite[:,344:].sum(axis=0)>0).all(),"Missing frozen G2 column")
    require((matched>0).all(),"Missing G2 keys for complete session")
    require(int(presence.sum())==int(day_rows.sum()),"Grid stock-day mismatch")
    del g2,l1
    # Signed quote offsets are strictly ordered; do not consult any later
    # session when constructing event eligibility or cost predictors.
    px=np.full((2,*shape),np.nan)
    mid=np.full((2,*shape),np.nan)
    proxy=np.zeros((2,*shape),bool)
    for w in range(4):
        for s in (0,1):
            valid=trade & real[w,:,:,s] & ~np.isfinite(px[s])
            px[s,valid]=price[w,:,:,s][valid]
            mid[s,valid]=price[w,:,:,2][valid]
    roots,coverage_by_date=minute_source_records(reader,dates)
    pending=np.zeros((2,m),bool)
    reads=defaultdict(int)
    missing_minute_coverage=0
    for t,day in enumerate(dates):
        # Subsequent inventory exit support is independent of factor
        # presence; the signed traded-minute and positive L1 volume are
        # direct evidence, even for a stock no longer in the factor pool.
        wants=pending & l1_traded[t] & ~np.isfinite(px[:,t])
        if wants.any():
            b,a,count,missing=minute_proxies(reader,day,wants[0],wants[1],stocks,low[t],high[t],
                                            roots,coverage_by_date[day])
            missing_minute_coverage+=missing
            for key,num in count.items():
                reads[key]+=num
            for s,v in ((0,b),(1,a)):
                mask=np.isfinite(v)
                px[s,t,mask]=mid[s,t,mask]=v[mask]
                proxy[s,t,mask]=True
        pending &= ~np.isfinite(px[:,t])
        # Pending exit side is opposite the entry side; two horizon cohorts
        # share the earliest later execution lookup.
        pending[0] |= pool[t]&real[0,t,:,1]&(~real[2,t,:,0]|~real[3,t,:,0])
        pending[1] |= pool[t]&real[0,t,:,0]&(~real[2,t,:,1]|~real[3,t,:,1])
        if t%60==59:
            print(f"Delayed price sessions {t+1}/{n}; signed minute objects {dict(reads)}",flush=True)
    require(reads[Path(MINUTES_PRIOR).name]>0,"Prior minute source was never consumed")
    slots={}
    costs={}
    cost_fallback={}
    for hi,h in enumerate(HORIZONS,start=2):
        for side in ("buy","sell"):
            es, xs=(1,0) if side=="buy" else (0,1)
            a=full_slots(eligible=pool,entry_real=real[0,:,:,es],entry_px=price[0,:,:,es],
                entry_mid=price[0,:,:,2],exit_real=real[hi,:,:,xs],exit_px=price[hi,:,:,xs],
                exit_mid=price[hi,:,:,2],next_px=px[xs],next_mid=mid[xs],next_proxy=proxy[xs],
                factor=factor,terminal_mark=low if side=="buy" else high,sell=side=="sell")
            slots[h,side]=a
            c,miss=lagged_cost(pd.DataFrame(a.quote_cost))
            costs[h,side]=c.to_numpy()
            cost_fallback[h,side]=int((miss.to_numpy()&pool).sum())
    manifest=dict(schema="wave1-szse-1b-prepared-v1",mixed_container_io_filtered=True,
        max_date=dates[-1],min_date=dates[0],dates=dates,days=n,rows=int(presence.sum()),
        base_columns=base,g2_columns=conf["fields"],stock_key_match_rows=int(matched.sum()),
        stock_key_missing_rows=int((day_rows-matched).sum()),g2_key_match_by_day=matched.tolist(),
        day_rows=day_rows.tolist(),finite_by_column=finite.sum(axis=0).tolist(),
        missing_by_column=(presence.sum()-finite.sum(axis=0)).tolist(),
        dates_with_finite_by_column=(finite>0).sum(axis=0).tolist(),
        sources=SOURCES,g2_object_sha256=[r["sha256"] for r in conf["objects"]],
        halt_known=int(known.sum()),eligible=int(pool.sum()),vol_fallback=int((vol_fallback & pool).sum()),
        cost_fallback={f"{h}-{s}":v for (h,s),v in cost_fallback.items()},minute_proxy_objects=sum(reads.values()),minute_proxy_objects_by_source=dict(reads),
        minute_proxy_missing_signed_coverage=missing_minute_coverage,
        label_audit={f"{h}-{s}":dict(entered=int(v.entered.sum()),same_day=int(v.same_day.sum()),
            delayed=int(((v.maturity>np.arange(n)[:,None])&v.entered).sum()),
            censored=int(v.marked.sum()),proxy=int(v.via_proxy.sum()),
            unpriced=int((v.entered&~np.isfinite(v.actual)).sum()))
            for (h,s),v in slots.items()},
        prep_seconds=perf_counter()-started,fee_bp=FEE*1e4,
        quote_proxy_policy="first strict window on next available session; if no strict window, first valid signed traded minute away from price limit; marked unresolved is censored",
        hold_clock="E-clock window and minute proxies; no claim of continuous first fill or R-clock")
    # Only the 601-day filtered dataset is checkpointed, in private tmpfs.
    arrays={"X":X,"pool":pool,"sigma":sigma}
    for (h,s),slot in slots.items():
        for k,v in vars(slot).items():
            arrays[f"{h}-{s}-{k}"]=v
        arrays[f"{h}-{s}-cost"]=costs[h,s]
    directory=work/"prepared"
    directory.mkdir(exist_ok=False)
    hashes={}
    for name,v in arrays.items():
        dest=directory/(name+".npy")
        np.save(dest,v,allow_pickle=False)
        hashes[dest.name]=file_sha(dest)
    manifest["array_sha256"]=hashes
    atomic_json(directory/"manifest.json",manifest)
    return manifest


def load_prepared(work):
    directory=work/"prepared"
    manifest=json.loads((directory/"manifest.json").read_text())
    require(manifest["days"]==601 and manifest["max_date"]==END and manifest["mixed_container_io_filtered"] is True,"Prepared calendar not signed")
    values={}
    for name,sha in manifest["array_sha256"].items():
        path=directory/name
        require(file_sha(path)==sha,"Prepared array checksum mismatch")
        values[path.stem]=np.load(path,mmap_mode="r",allow_pickle=False)
    slots={}
    costs={}
    for h in HORIZONS:
        for s in ("buy","sell"):
            slots[h,s]=Slots(**{k:values[f"{h}-{s}-{k}"] for k in Slots.__dataclass_fields__})
            costs[h,s]=values[f"{h}-{s}-cost"]
    return manifest,values["X"],values["pool"],values["sigma"],slots,costs
