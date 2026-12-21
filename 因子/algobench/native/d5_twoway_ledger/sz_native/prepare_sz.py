"""Rebuild the frozen N04/Phase2 52-column SZ projection on wangly.

Only company-local, signed existing objects; no SQL/RQ or external transfer.
The legacy N04 daily/quote/minute definitions are reproduced (including its
industry timestamp convention), not silently replaced with a new experiment.
T5 aligned and support arrays are assembled from the very same minute read.
The executable consumes a separate scalar full-market benchmark, never N3.
"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
import argparse
import json
import struct
import subprocess
import sys
import time

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
sys.path.insert(0, str(HERE.parent))
from prepare_scores import bounded, native  # existing independently keyed score adapter
from n1_prepare import require

FIRST, LAST = "2024-07-01", "2025-09-30"
S3 = "sirui-wangly/wangly/outputs/sirui/"
N05 = "wangly-n05-p1-20261121/"
DAILY = "factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/"
REF = "imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01/"
FX = "imported/wenjie/rqdata-futures-contracts/rq-futures-contracts-20261102-r01/"
QUOTE = "szse344-quotes-v3-20261104-01a1a0ce/"
MINUTE = "imported/wenjie/rqdata-1m/"
FULL, PRIOR = "rq1m-full-20261031-r01", "rq1m-szse-signal-20261029-r01"
PINS = {FULL: "213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed",
        PRIOR: "8db32c822a5b34dc7155fce94ed8ebda40eee6298bc83fe6b2d48debf8134d6f"}
DAILY_COLS = ("factor", "close", "reference", "open", "limit_up", "limit_down", "volume", "retired",
              "executable", "weight", "index_liquidity_weight", "market_liquidity_weight", "beta",
              "log_mcap", "industry_id", "total_turnover", "sig_morning", "sig_close")
QUOTE_COLS = ("bid_mean", "ask_mean", "mid_mean", "no_bid_seconds", "no_ask_seconds",
              "uncovered_seconds", "crossed_count", "missing_quote")
WINS = ("entry", "morning", "close")
SAMPLE = (575, 576, 577, 578, 660, 661, 662, 663, 894, 895, 896, 897, 898)
WINDOW_ENDS = ((576, 577, 578), (661, 662, 663), (896, 897, 898), (895, 896, 897))
SCORE_PINS = {"morning": "e3da241dbb19bbf4eea66fd11ed7f283d6cfe2bfa78247ca86865ac68fd9714e",
              "close": "194613e48d06ec03afdd09426e436d426e465a57c10159d2cc0f01997c8199ed"}


def relative(path):
    if path.startswith("/home/wangly/hdd-store/outputs/sirui/"):
        path = path.split("outputs/sirui/", 1)[1]
    p = PurePosixPath(path)
    require(not p.is_absolute() and ".." not in p.parts and str(p) == path, "unsafe source key")
    return path


def fetch(key, digest):
    payload = subprocess.check_output(["mc", "cat", "--quiet", S3 + relative(key)], timeout=120)
    require(sha256(payload).hexdigest() == digest, (key, "source SHA"))
    return payload


def batches(records):
    """Read a bounded set of objects with one mc process, splitting by signed size."""
    if not records:
        return []
    b = subprocess.check_output(["mc", "cat", "--quiet", *[S3 + relative(key) for key, _ in records]], timeout=180)
    at, pieces = 0, []
    for key, rec in records:
        n = rec["bytes"]
        part = b[at:at+n]
        require(len(part) == n and sha256(part).hexdigest() == rec["sha256"], (key, "source SHA/bytes"))
        pieces.append(part)
        at += n
    require(at == len(b), "trailing object bytes")
    return pieces


def doc(key, digest):
    return json.loads(fetch(key, digest))


def table(data, columns, *, start=None, stop=None, strict=False):
    if strict:
        pf = pq.ParquetFile(BytesIO(data))
        idx = pf.schema.names.index("date")
        for i in range(pf.num_row_groups):
            stats = pf.metadata.row_group(i).column(idx).statistics
            require(stats and stats.has_min_max and start <= str(stats.min) <= str(stats.max) <= stop,
                    "physical Dev date fence")
    filters = [("date", ">=", start), ("date", "<=", stop)] if start is not None else None
    t = pq.read_table(BytesIO(data), columns=columns, filters=filters, use_threads=False)
    if filters:
        # Signed G2 OOF uses dictionary-encoded date categories, which are
        # unordered in Arrow's pandas conversion. Compare the ISO values.
        require(t["date"].to_pandas().astype(str).between(start, stop).all(), "logical date fence")
    return t


def read_scalars(path, calendar):
    cfg = json.loads(path.read_bytes())
    require(set(cfg) == {"impact", "delay", "index2000"}, "only the three scalar inputs may be present")
    require(len(cfg["impact"]) == 126 and np.isfinite(cfg["impact"]).all(), "126 impact scalars")
    require(all(cfg["impact"][i] > 0 for i in range(4,126,7)), "positive impact depth")
    keys = {f"{h}_{b}_{d}" for h in ("morning", "close") for b in (100,500) for d in (5,15)}
    require(set(cfg["delay"]) == keys and np.isfinite(list(cfg["delay"].values())).all(), "8 delay scalars")
    require(sorted(cfg["index2000"]) == calendar and np.isfinite(list(cfg["index2000"].values())).all(),
            "external full-market benchmark calendar")
    return cfg


def futures_data(cal, dates):
    transfer = doc(FX+"TRANSFER_MANIFEST.json", "121199cdfd45bd31205e811183f4e9cd1a9330bea169f39c53f81e42594933ee")
    info_rec, = [r for r in transfer["files"] if PurePosixPath(r["path"]).name == "contract_information.json"]
    info = json.loads(fetch(FX+"contract_information.json", info_rec["sha256"]))["value"]
    tape = table(fetch(FX+"daily.parquet", "d4a79de45d3188a025590373c834a2374ef23c5dfb6ba3b511d5f3ec946f34b8"),
                 ["date", "rq_code", "settlement", "close"], start=cal[0], stop=LAST).to_pandas()
    require(not tape.duplicated(["date", "rq_code"]).any(), "IM source duplicate")
    tape = tape.set_index(["date", "rq_code"])
    contracts = {code:r for code,r in info.items() if code.startswith("IM") and code[2:].isdigit()}
    def marks(days):
        rows, prior = [], None
        for date in days:
            current = min((c for c,m in contracts.items() if m["listed_date"] <= date < m["last_trading_date"]),
                          key=lambda c:contracts[c]["last_trading_date"])
            r = tape.loc[(date,current)]
            rolling = prior is not None and prior != current
            rows.append(dict(date=date, contract=current, close=r.close, settle=r.settlement,
                multiplier=contracts[current]["contract_multiplier"], margin_rate=.15,
                roll_cost_bp=2. if rolling else 0., is_roll_day=rolling,
                old_settle=tape.loc[(date,prior),"settlement"] if rolling else np.nan))
            prior=current
        result=pd.DataFrame(rows).set_index("date")
        require((result[["close","settle","multiplier"]]>0).all().all(), "IM marks")
        return result
    risk=marks(cal)
    out=marks(dates)
    prev=dict(zip(cal[1:],cal))
    extra={}
    for day,r in out.iterrows():
        prevday=prev[day]
        old=out.loc[prevday,"contract"] if prevday in out.index else r.contract
        extra[day]=(float(tape.loc[(prevday,r.contract),"settlement"]),float(r.close),
                    float(tape.loc[(day,old),"close"]))
        require(np.isfinite(extra[day]).all() and min(extra[day])>0 and r.multiplier==200, "IM extra")
    return risk,out,extra


def read_g2(n05, dates, workers):
    """Frozen N04 Dev G2 means; independent from the new official B0 input."""
    report=ROOT/"reports/2026-11/2026-11-10-model-szse344-factor-comparison.json"
    data=report.read_bytes()
    require(sha256(data).hexdigest()==n05["model"]["oof_receipt_sha256"], "OOF receipt SHA")
    d=json.loads(data)
    registry=json.loads((report.parent/"2026-11-08-model-szse344-baseline-registration.json").read_bytes())
    out=[]
    for channel in ("morning","close"):
        rows=[r for r in d["signed_oof_inventory"]["receipts"] if r["comparison"]["scheme"]=="G2" and r["horizon"]==channel]
        expected={(r["tree_id"],r["seed"]):r for r in registry["objects"] if r["kind"]=="oof_prediction" and r["horizon"]==channel}
        found={(r["tree_id"],r["seed"]):r for r in rows}
        require(len(rows)==25 and found.keys()==expected.keys(), "G2 grid identity")
        rows=[found[key] for key in sorted(found)]
        for row in rows:
            require(row["iteration"]==expected[(row["tree_id"],row["seed"])]["iteration"] and
                    row["comparison"]["input_hash"]==d["dedup"]["frozen"]["schemes"]["G2"]["input_hash"], "G2 member identity")
        def read(row):
            rec=row["prediction"]
            b=fetch(rec["path"],rec["sha256"])
            require(len(b)==rec["bytes"], "G2 bytes")
            a=table(b,["date","code","score"],start=FIRST,stop=LAST,strict=True).to_pandas()
            require(a.score.dtype==np.float32 and np.isfinite(a.score).all() and len(a)==row["prediction_rows"], "G2 member values")
            return a
        with ThreadPoolExecutor(max_workers=workers) as pool:
            frames=list(pool.map(read,rows))
        keys=frames[0][["date","code"]]
        require(sorted(keys.date.unique())==dates and not keys.duplicated().any(), "G2 keys/calendar")
        require(all(f[["date","code"]].equals(keys) for f in frames), "G2 ordered keys")
        out.append(keys.assign(**{"sig_"+channel:np.mean([f.score.to_numpy() for f in frames],axis=0,dtype=np.float64)}))
    return out


def stock_days(cal, dates, risk_fx, workers, *, risk_flags=False):
    """N04 stock_days formulas, identical source pins and history start (May 2024)."""
    n05=doc(N05+"summary.json", "d49ee2f3a22906e903857e76cd17db6f11de248f4652e587eb38dc22017eb287")
    rec,=[r for r in n05["objects"] if PurePosixPath(r["path"]).name=="roster.parquet"]
    require(rec["sha256"]=="c09bb633bf91d95d7f7ef64c121e592ca4c46cb869886880701e4aad7dde347b", "N04 roster identity")
    roster=table(fetch(rec["path"],rec["sha256"]),["date","code","csi2000","industry","industry_asof"],start=FIRST,stop=LAST).to_pandas()
    require(sorted(roster.date.unique())==dates and not roster.duplicated(["date","code"]).any() and
            roster.csi2000.notna().all(), "CSI2000 roster")
    daily=doc(DAILY+"manifest.json", "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a")
    rows=[r for r in daily["files"] if "2024-05"<=r["month"]<="2025-09"]
    require(len(rows)==17, "daily source months")
    fields=["date","code","market","listed_date","de_listed_date","open","close","prev_close","limit_up","limit_down",
            "volume","total_turnover","ex_cum_factor","circulation_a"]
    if risk_flags:
        fields.append("is_st")
    def read(r):
        b=fetch(r["path"],r["sha256"])
        require(len(b)==r["bytes"], "daily source bytes")
        a=table(b,fields).to_pandas()
        require(a.date.str.startswith(r["month"]).all() and a.date.le(LAST).all(), "daily partition date")
        return a.loc[a.market.eq("szse")].drop(columns="market")
    with ThreadPoolExecutor(max_workers=workers) as pool:
        p=pd.concat(list(pool.map(read,rows)),ignore_index=True)
    require(not p.duplicated(["date","code"]).any(), "daily keys")
    p=p.sort_values(["code","date"])
    g=p.code
    positive=p.close.where(p.close.gt(0))
    prior_raw=positive.groupby(g).ffill().groupby(g).shift()
    actions=p.ex_cum_factor.gt(0)
    ratio=p.ex_cum_factor/p.ex_cum_factor.where(actions).groupby(g).ffill().groupby(g).shift()
    ratio=ratio.where(ratio.gt(0)).combine_first(prior_raw/p.prev_close.where(p.prev_close.gt(0)))
    p["factor"]=ratio.where(actions & ratio.gt(0),1.).groupby(g).cumprod()
    p["econ_close"]=(positive*p.factor).groupby(g).ffill()
    p["econ_open"]=p.open.where(p.open.gt(0))*p.factor
    calendar=[d for d in cal if p.date.min()<=d<=dates[-1]]
    require(calendar==cal,"risk calendar start")
    turnover=p.pivot(index="date",columns="code",values="total_turnover").reindex(calendar)
    roll=turnover.where(turnover>=0).rolling(20,min_periods=20)
    median=roll.median().shift(1)
    ranks=median.where(median>0).rank(pct=True,axis=1,method="average")
    adv=roll.mean().shift(1)
    prior=dict(zip(calendar[1:],calendar[:-1]))
    cap=(p.circulation_a*positive).where(p.circulation_a.gt(0)).groupby(g).shift().where(p.date.map(prior).eq(p.date.groupby(g).shift()))
    p["log_mcap"]=np.log(cap.where(cap.gt(0)))
    p["daily_return"]=(p.econ_close/p.econ_close.groupby(g).shift()-1).where(p.date.map(prior).eq(p.date.groupby(g).shift()))
    wide=p.pivot(index="date",columns="code",values="daily_return").reindex(calendar)
    im=risk_fx.old_settle.where(risk_fx.is_roll_day,risk_fx.settle)/risk_fx.settle.shift(1)-1
    pair=pd.DataFrame(np.broadcast_to(im.to_numpy()[:,None],wide.shape),index=wide.index,columns=wide.columns).where(wide.notna())
    beta=wide.rolling(60,min_periods=20).cov(im).div(pair.rolling(60,min_periods=20).var()).shift(1)
    if risk_flags:
        require(p.is_st.dropna().isin([0, 1]).all(), "ST flag values")
        prev = p.date.map(prior).eq(p.date.groupby(g).shift())
        p["prior_normal"] = prev & p.is_st.groupby(g).shift().eq(0).fillna(False)
    chosen=p.loc[p.date.isin(dates)].copy()
    keys=pd.MultiIndex.from_frame(chosen[["date","code"]])
    def align(a):return a.loc[dates].stack(future_stack=True).reindex(keys).to_numpy()
    chosen["adv_20d_yuan"],chosen["liquidity_rank"],chosen["beta"]=align(adv),align(ranks),align(beta)
    members=pd.MultiIndex.from_frame(roster.loc[roster.csi2000,["date","code"]])
    chosen["member"]=keys.isin(members)
    # Original signed membership is a positive flag, never inferred from scores.
    require(len(members.difference(keys))==0,"CSI2000 roster member missing from signed L1")
    manifest=doc(REF+"manifest.json","1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db")
    records={r["snapshot_date"]:r for r in manifest["files"] if r["kind"]=="industry"}
    asof={d:max(s for s in records if s<(pd.Timestamp(d)-pd.Timedelta(days=1)).date().isoformat()) for d in dates}
    pieces=[]
    for stamp in sorted(set(asof.values())):
        rec=records[stamp]
        part=table(fetch(REF+rec["path"],rec["sha256"]),["code","industry","mode"]).to_pandas()
        require(part["mode"].isin(["historical","missing"]).all() and not part.code.duplicated().any(),"industry identity")
        part=part.loc[part["mode"].eq("historical"),["code","industry"]]
        pieces.append(part.assign(code=part.code.str[:6],industry_asof=stamp))
    inds=pd.concat(pieces,ignore_index=True)
    names=sorted(set(inds.industry.dropna())-{"","unknown"})
    require(len(names)==31,"frozen N04 industry encoding")
    inds["industry_id"]=inds.industry.map({v:k for k,v in enumerate(names)}).astype("Int64")
    chosen["industry_asof"]=chosen.date.map(asof)
    chosen=chosen.merge(inds.drop(columns="industry"),on=["code","industry_asof"],how="left",validate="many_to_one")
    chosen["retired"]=chosen.de_listed_date.fillna("").ne("") & chosen.de_listed_date.fillna("").lt(chosen.date)
    chosen["executable"]=chosen.prev_close.gt(0) & chosen.listed_date.astype(str).lt(chosen.date) & ~chosen.retired
    chosen["weight"]=(chosen.member & ~chosen.retired).astype(float)
    hi=chosen.liquidity_rank.gt(2/3) & ~chosen.retired
    chosen["market_liquidity_weight"]=hi.astype(float)
    chosen["index_liquidity_weight"]=(hi & chosen.member).astype(float)
    for col in ("weight","market_liquidity_weight","index_liquidity_weight"):
        total=chosen.groupby("date")[col].transform("sum")
        require(total.gt(0).all(),col)
        chosen[col]/=total
    for col in ("limit_up","limit_down"):chosen[col]=chosen[col].where(chosen[col].gt(0))
    chosen=chosen.drop(columns=["open","close"]).rename(columns={"econ_open":"open","econ_close":"close"})
    chosen["reference"]=chosen.prev_close.where(chosen.prev_close.gt(0))
    for scores in read_g2(n05,dates,workers):
        chosen=chosen.merge(scores,on=["date","code"],how="left",validate="one_to_one")
    chosen=chosen.sort_values(["date","code"])
    require(chosen.factor.gt(0).all() and chosen.code.str.fullmatch(r"[0-9]{6}").all(),"daily projected factor/key")
    return chosen,dict(roster_rows=len(roster),member_rows=len(members),daily_rows=len(chosen),industry_snapshots=len(pieces))


def minutes(day, frame, records, *, prefix=None):
    cov=records[FULL][f"coverage/{day}.parquet"]
    b,=batches([(MINUTE+FULL+"/"+cov["path"],cov)])
    coverage=table(b,["rq_code","status","run_id","path","rows"]).to_pandas()
    require(coverage.rq_code.is_unique,"coverage keys")
    part=coverage[coverage.rq_code.str.endswith(".XSHE") & coverage.status.isin(["prior","returned"])]
    groups=list(part.groupby(["run_id","path"],sort=True))
    requests=[]
    for (run,key),_ in groups:
        require(run in PINS and relative(key).endswith("/"+day+".parquet"),"minute identity")
        requests.append((MINUTE+run+"/"+key,records[run][key]))
    caps=np.full((len(frame),4),np.nan);hilo=np.full((len(frame),3,2),np.nan)
    exits=np.full((len(frame),4),np.nan);support=np.full((len(frame),12),np.nan)
    turn=0.
    for ((run,key),group),payload in zip(groups,batches(requests),strict=True):
        fields=["rq_code","timestamp","total_turnover","low","high"]
        if prefix is not None:
            fields.extend(["close", "volume"])
        bars=table(payload,fields)
        require(len(bars)==records[run][key]["rows"], "minute rows")
        stamp=bars["timestamp"].to_numpy().astype("datetime64[m]")
        session=stamp.astype("datetime64[D]")
        require((session==np.datetime64(day)).all(),"minute date")
        minute=(stamp-session).astype("timedelta64[m]").astype(int)
        idx=pc.index_in(bars["rq_code"],value_set=pa.array(group.rq_code.tolist())).to_numpy()
        amt,lo,hi=(bars[k].to_numpy() for k in ("total_turnover","low","high"))
        valid=np.isfinite(idx);turn+=float(np.nansum(amt[valid]))
        require(not np.any((amt[valid]<0)&np.isfinite(amt[valid])),"negative minute turnover")
        row=idx[valid].astype(np.int64);grid=minute[valid]
        require(((571<=grid)&(grid<=690)|(781<=grid)&(grid<=900)).all(),"minute session")
        slots=np.where(grid<=690,grid-571,grid-781+120)
        require(len(np.unique(row*240+slots))==len(row),"minute keys")
        rendered=np.bincount(row,minlength=len(group))
        require((group.rows.eq(rendered)|(group.status.eq("prior")&group.rows.isna())).all(),"coverage row counts")
        mapper=frame.index.get_indexer(group.rq_code.str[:6]);mapped=mapper>=0
        if prefix is not None:
            # 09:34 为分钟结束标签，仅作事件时间代理。
            picked = grid == 574
            target = mapper[row[picked]]
            for k, field in enumerate(("close", "volume")):
                vals = bars[field].to_numpy()[valid][picked]
                prefix[target[target >= 0], k] = vals[target >= 0]
        mats=np.full((3,len(group),len(SAMPLE)),np.nan)
        for j,m in enumerate(SAMPLE):
            sel=grid==m
            for k,col in enumerate((amt,lo,hi)):mats[k,row[sel],j]=col[valid][sel]
        for j,w in enumerate(WINDOW_ENDS):
            sel=[SAMPLE.index(i) for i in w];a=mats[0][:,sel]
            totals=np.where(np.isfinite(a).all(axis=1),a.sum(axis=1),np.nan)
            caps[mapper[mapped],j]=totals[mapped]
        for j,w in enumerate(WINDOW_ENDS[:3]):
            sel=[SAMPLE.index(i) for i in w]
            hilo[mapper[mapped],j,0]=mats[1][:,sel].min(axis=1)[mapped]
            hilo[mapper[mapped],j,1]=mats[2][:,sel].max(axis=1)[mapped]
        # T5 aligned/support semantics: complete exact windows, positive highs,
        # nonnegative amounts and (entry only) positive low.
        for w,(start,length) in enumerate(((575,1),(660,30),(867,30))):
            sel=valid & (minute>start) & (minute<=start+length)
            rr,ss=idx[sel].astype(int),minute[sel]-start-1
            a=np.full((len(group),length),np.nan);h=a.copy()
            a[rr,ss],h[rr,ss]=amt[sel],hi[sel]
            good=((np.isfinite(a)&(a>=0))&(np.isfinite(h)&(h>0))).all(axis=1)&mapped
            if w==0:
                l=np.full_like(a,np.nan);l[rr,ss]=lo[sel]
                good&=np.isfinite(l[:,0])&(l[:,0]>0)
                support[mapper[good],:3]=np.column_stack((a[good,0],l[good,0],h[good,0]))
            else:
                exits[mapper[good],2*(w-1):2*w]=np.column_stack((a[good].sum(axis=1),h[good].max(axis=1)))
    return caps,hilo,exits,support,turn,len(requests)


def day_project(day, frame, codes, fx, quotes, records, work):
    prefix = np.full((len(frame), 2), np.nan) if "prior_normal" in frame else None
    cap,hilo,exits,support,turn,objects=minutes(day,frame,records,prefix=prefix)
    if prefix is not None:
        close, volume = prefix.T
        lower = frame.limit_down.to_numpy(dtype=float, na_value=np.nan)
        clear = np.isfinite(prefix).all(axis=1) & (volume > 0) & (lower > 0) & (close > lower)
        flags = np.zeros(len(codes), dtype=np.uint8)
        ids = codes.get_indexer(frame.index)
        require((ids >= 0).all(), "risk axis")
        flags[ids] = frame.prior_normal.to_numpy(dtype=np.uint8) + 2 * clear.astype(np.uint8)
        (work/"risk"/(day+".bin")).write_bytes(day.encode("ascii")+flags.tobytes())
    rec=quotes[day]
    b,=batches([(relative(rec["path"]),rec)])
    quote=table(b,["date","code","window",*QUOTE_COLS,"window_seconds","both_missing_seconds","bid_qty_mean","ask_qty_mean",
                   "start_quote_present","start_quote_time"]).to_pandas()
    require(quote.date.eq(day).all() and not quote.duplicated(["code","window"]).any(),"quote keys")
    q=[]
    for j,w in enumerate(WINS):
        sel=quote.loc[quote.window.eq(w)].set_index("code")
        require(sel.window_seconds.eq(60 if j==0 else 1800).all(),"quote window length")
        sel=sel.reindex(frame.index)
        q.append(sel[list(QUOTE_COLS)].astype(float).to_numpy())
        support[:,3+j*3:6+j*3]=sel[["both_missing_seconds","bid_qty_mean","ask_qty_mean"]].to_numpy()
    panel=np.column_stack((frame[list(DAILY_COLS)].to_numpy(dtype=float),*q,cap,hilo.reshape(len(frame),6)))
    require(panel.shape==(len(frame),52) and frame.index.is_unique,"52 field projection")
    ids=codes.get_indexer(frame.index).astype("<u4")
    require((np.diff(ids.astype(np.int64))>0).all(),"sorted projection keys")
    stamp=day.encode("ascii");count=len(frame);ids_bytes=ids.tobytes()
    tail=(fx.settle,fx.old_settle,fx.multiplier,fx.margin_rate,fx.roll_cost_bp,float(fx.is_roll_day),turn)
    (work/"projection"/(day+".bin")).write_bytes(struct.pack("<10sII7d",stamp,count,52,*tail)+ids_bytes+panel.astype("<f8").tobytes())
    (work/"aligned"/(day+".bin")).write_bytes(struct.pack("<10sI4H",stamp,count,661,690,868,897)+ids_bytes+exits.astype("<f8").tobytes())
    (work/"support"/(day+".bin")).write_bytes(struct.pack("<10sI",stamp,count)+ids_bytes+support.astype("<f8").tobytes())
    # Exact source-keyed content receipt, no per-security data in the audit.
    # NaN payload bits may vary across Arrow builds; canonicalize them.
    p=panel.copy();p[np.isnan(p)]=np.nan
    col_sha=[sha256(p[:,i].astype("<f8").tobytes()).hexdigest() for i in range(52)]
    # File SHA cannot be compared across code-axis subsets; actual ordered key
    # identity and each column's value receipt can.
    return dict(day=day,rows=count,member_count=int((panel[:,9]>0).sum()),column_sha=col_sha,
                key_sha=sha256("\n".join(frame.index).encode("ascii")).hexdigest(),minute_objects=objects)


def main(work, prediction_dir, workers, *, risk_flags=False):
    require(1<=workers<=8,"1..8 read/parse workers")
    require(not work.exists(),"fresh task work directory required")
    work.mkdir(parents=True)
    for folder in ("projection","aligned","support"):(work/folder).mkdir()
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    quote=doc(QUOTE+"collection.json","75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5")
    dates=[d for d in quote["dates"] if FIRST<=d<=LAST]
    require(len(dates)==308 and dates==sorted(set(dates)) and dates[0]==FIRST and dates[-1]==LAST,"Dev calendar")
    cal=[d for d in quote["dates"] if "2024-05-01"<=d<=LAST]
    cfg=read_scalars(HERE/"dev-scalars.json",dates)
    (work/"calendar.txt").write_text("\n".join(dates)+"\n",encoding="ascii")
    (work/"impact.bin").write_bytes(struct.pack("<126d",*cfg["impact"]))
    with (work/"index2000.bin").open("xb") as f:
        f.write(struct.pack("<I",len(dates)))
        for day in dates:f.write(struct.pack("<10sd",day.encode("ascii"),cfg["index2000"][day]))
    started=time.monotonic()
    risk,fx,extra=futures_data(cal,dates)
    if risk_flags:
        (work/"risk").mkdir()
    chosen,audit=stock_days(cal,dates,risk,workers,risk_flags=risk_flags)
    codes=pd.Index(sorted(chosen.code.unique()))
    (work/"codes.txt").write_text("\n".join(codes)+"\n",encoding="ascii")
    (work/"joint-codes.txt").write_bytes((work/"codes.txt").read_bytes())
    print("signed stock days",len(chosen),"elapsed",time.monotonic()-started,flush=True)
    manifests={run:doc(MINUTE+run+"/manifest.json",sha) for run,sha in PINS.items()}
    require(all(m["complete"] and m["adjust_type"]=="none" for m in manifests.values()),"minute manifests")
    records={run:{x["path"]:x for x in m["files"]} for run,m in manifests.items()}
    quotes={r["date"]:r["artifacts"]["windows"] for r in quote["days"] if r["date"] in dates}
    require(set(quotes)==set(dates),"quote calendar")
    groups={d:g.set_index("code") for d,g in chosen.groupby("date",sort=False)}
    index_days=["2024-06-28",*dates]
    def index_close(day):
        key=f"indices/{day}.parquet";rec=records[FULL][key]
        b,=batches([(MINUTE+FULL+"/"+key,rec)])
        a=table(b,["rq_code","timestamp","close"]).to_pandas()
        require(a.timestamp.dt.strftime("%Y-%m-%d").eq(day).all(),"index day")
        v=a.loc[a.rq_code.eq("000852.XSHG") & a.timestamp.dt.strftime("%H:%M").eq("15:00"),"close"]
        require(len(v)==1 and v.iloc[0]>0,"CSI1000 close")
        return float(v.iloc[0])
    with ThreadPoolExecutor(max_workers=workers) as pool:
        closes=dict(zip(index_days,pool.map(index_close,index_days)))
    with (work/"w1-extra.bin").open("xb") as f:
        f.write(struct.pack("<III",len(dates),len(codes),0))
        for prev,day in zip(index_days,dates):
            f.write(struct.pack("<10s4d",day.encode("ascii"),*extra[day],closes[day]/closes[prev]-1))
            f.write(groups[day].reindex(codes)[["adv_20d_yuan","liquidity_rank"]].to_numpy(dtype="<f8").tobytes())
    # Explicitly reproduce F1's missing-June-capacity diagnostic. No warmup
    # observations are manufactured or written; native default still rejects it.
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results=[]
        for result in pool.map(lambda d:day_project(d,groups[d],codes,fx.loc[d],quotes,records,work),dates):
            results.append(result)
            if len(results)%20==0:print("projected",len(results),"elapsed",time.monotonic()-started,flush=True)
    frames=[]
    for channel in ("morning","close"):
        a=bounded(prediction_dir/(channel+"-b0.parquet"),["date","code","score"],SCORE_PINS[channel])
        frames.append(native(a,dates,codes,venue="XSHE",channel=channel))
    scores=pd.concat(frames,ignore_index=True).sort_values(["date","market","code","channel"])
    scores.to_csv(work/"buy.scores",index=False,header=False,sep=" ",float_format="%.17g")
    configs=[]
    for stock in (95,97,98):
        for pct in (1,2,5):
            for ch,channel in (("am","morning"),("pm","close")):
                for capital in (20_000_000,30_000_000,50_000_000,100_000_000):
                    configs.append([f"sz_344_B0_{stock}_{100-stock}_IM_top{pct}_{ch}",capital,channel,"pre","sz",str(stock/100),"1",str(pct),"0","0","0","0","0","0"])
    (work/"grid.cfg").write_text("\n".join(" ".join(map(str,r)) for r in configs)+"\n",encoding="ascii")
    (work/"trial-design.json").write_text(json.dumps(dict(configs=configs,max_date=LAST,risk_trial_count=0,risk_preregistered_count=0),indent=2)+"\n",encoding="utf-8")
    # Aggregate each field's day-ordered receipt rather than transmitting any
    # source codes, rows, predictions, or per-stock mappings.
    combined=lambda vals:sha256("".join(vals).encode("ascii")).hexdigest()
    audit.update(days=len(dates),codes=len(codes),member_min=min(r["member_count"] for r in results),
        member_max=max(r["member_count"] for r in results),projected_rows=sum(r["rows"] for r in results),
        minute_objects=sum(r["minute_objects"] for r in results),column_sha256=[combined([r["column_sha"][i] for r in results]) for i in range(52)],
        ordered_keys_sha256=combined([r["key_sha"] for r in results]),mixed_container_io_filtered=True,
        warmup_capacity=False,b0_finite_rows=[len(x) for x in frames],elapsed_seconds=time.monotonic()-started)
    (work/"prepare-audit.json").write_text(json.dumps(audit,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    print("prepare complete",len(dates),len(configs),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("work",type=Path)
    p.add_argument("prediction_dir",type=Path)
    p.add_argument("--workers",type=int,default=8)
    p.add_argument("--without-warmup",action="store_true",required=True)
    a=p.parse_args()
    main(a.work,a.prediction_dir,a.workers)
