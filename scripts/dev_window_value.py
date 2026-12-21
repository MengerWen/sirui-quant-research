"""固定开发期三次扩窗，仅在公司端按已成熟结果拟合和评估边际名额。"""
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np

from dev_window_inputs import axes, require, signed, write
from verify import hac

NAMES = ("D4b", "A", "B", "C")
FEATURES = (25,36,47)
CUTS = (60,80,100)


def load_day(folder, day, kind):
    path = folder/"days"/(day+"."+kind+".npz")
    manifest = json.loads((folder/"days"/(day+".receipt.json")).read_bytes())
    require(manifest["day"]==day and signed(path)==manifest[kind], "independent day")
    with np.load(path,allow_pickle=False) as a:
        return dict(a)


def decisions(x, prior):
    score = x["score"]
    pool = np.flatnonzero(prior["member"] & x["eligible"] & np.isfinite(score))
    require(len(pool)>100 and x["known"][pool].all(), "prior constituent alignment")
    ranked = pool[np.argsort(-score[pool],kind="stable")]
    top, width = (len(pool)*2+99)//100, (len(pool)*5+99)//100
    head, other = ranked[:top],ranked[top:]
    r = x["raw"][other]
    state = r[:,24:]
    known = np.isfinite(state).sum(axis=1)
    strength = np.fmax(r[:,0],r[:,1])
    active = strength>0
    low = active & (strength<=np.quantile(strength[active],.10)) if active.any() else active
    turnover = prior["turnover"][other]
    valid = np.isfinite(turnover) & (turnover>=0)
    require(valid.any(), "prior activity")
    groups = dict(partial=(known>0)&(known<11), complete_state=known==11, no_state=known==0,
                  low_activity=valid & (turnover<=np.quantile(turnover[valid],.25)),
                  unknown_activity=~valid, low_strength=low)
    features = np.column_stack([score[other],r[:,:24],~np.isfinite(state),state])
    require(features.shape==(len(other),47) and not np.isinf(features).any(), "feature design")
    member = prior["member"]
    alignment = dict(prior=int(member.sum()),unqualified=int((member & ~x["eligible"]).sum()),
                     missing_score=int((member & x["eligible"] & ~np.isfinite(score)).sum()),
                     scored=int(len(pool)), without_panel=int((member & ~x["known"]).sum()))
    require(alignment["prior"]==alignment["unqualified"]+alignment["missing_score"]+len(pool),
            "previous member denominator")
    return dict(head=head,other=other,width=width-top,x=features,groups=groups,alignment=alignment)


def outcomes(entry, exit_price, mark, *, final):
    # A pending exit cannot become a training label via a terminal mark.
    require(entry.shape==exit_price.shape==mark.shape, "label axes")
    n,k = entry.shape
    bought = np.isfinite(entry)
    carried = bought & ~np.isfinite(exit_price)
    matured = np.broadcast_to(np.arange(n)[:,None],(n,k)).copy()
    net = np.zeros_like(entry)
    next_exit,next_t = np.full(k,np.nan),np.full(k,n,int)
    last = np.full(k,np.nan)
    if final:
        for close in mark:
            last = np.where(np.isfinite(close)&(close>0),close,last)
    for t in reversed(range(n)):
        good = np.isfinite(exit_price[t])
        next_exit = np.where(good,exit_price[t],next_exit)
        next_t = np.where(good,t,next_t)
        used = bought[t]
        matured[t,used] = next_t[used]
        value = np.where(next_t<n,next_exit,last)
        net[t,used] = 1e4*(value[used]/entry[t,used]-1.)-6.8
    pending = matured==n
    require(np.array_equal(np.isfinite(net),np.ones_like(pending) if final else ~pending),
            "mature or individually marked")
    return dict(net=net, bought=bought, carried=carried, marked=pending, matured=matured)


def labels(folder, days, *, final):
    data = [load_day(folder,d,"outcomes") for d in days]
    a = {key:np.stack([d[key] for d in data]) for key in ("entry","exit","mark","complete")}
    r = outcomes(a["entry"],a["exit"],a["mark"],final=final)
    r.update(incomplete=~a["complete"])
    return r


def fit(x, y):
    require(len(x)==len(y) and np.isfinite(y).all(), "training targets")
    seen = np.isfinite(x)
    means = np.nansum(x,axis=0)/np.maximum(seen.sum(axis=0),1)
    z = np.where(seen,x-means,0.)
    scale = np.sqrt(np.mean(z*z,axis=0))
    scale[scale<1.e-12] = 1.
    z /= scale
    gram = z.T@z/len(y)
    rhs = z.T@(y-y.mean())/len(y)
    models = []
    for size in FEATURES:
        system = gram[:size,:size]+.1*np.eye(size)
        weight = np.linalg.solve(system,rhs[:size])
        require(np.linalg.norm(system@weight-rhs[:size])<1.e-8, "ridge residual")
        models.append(weight)
    return means,scale,models


def select(x, models):
    mean,scale,weights = models
    z = np.where(np.isfinite(x["x"]),(x["x"]-mean)/scale,0.)
    w = x["width"]
    picks = {"D4b":np.arange(w)}
    for arm,coef in zip(NAMES[1:],weights,strict=True):
        values = z[:,:len(coef)]@coef
        require(np.isfinite(values).all(), "finite ranking")
        picks[arm] = np.argsort(-values,kind="stable")[:w]
    for idx in picks.values():
        require(len(set(idx))==w and not np.intersect1d(x["head"],x["other"][idx]).size, "fixed slots")
    return picks


def train(frame, land, start):
    xx,yy = [],[]
    for i in range(1,start):
        ids = frame[i]["other"]
        ok = land["matured"][i,ids]<start
        realized = land["net"][i,ids[ok]]
        require(len(realized)>0, "mature risk set")
        xx.append(frame[i]["x"][ok])
        yy.append(realized-realized.mean())
    n = sum(map(len,yy))
    return fit(np.vstack(xx),np.concatenate(yy)),n


def prior_info(folder, day):
    path = folder/"days"/(day+".outcomes.npz")
    manifest = json.loads((folder/"days"/(day+".receipt.json")).read_bytes())
    require(manifest["day"]==day and signed(path)==manifest["outcomes"],"lagged member file")
    with np.load(path,allow_pickle=False) as x:
        return {k:x[k] for k in ("member","turnover")}


def forecast(folder,days):
    frame, chosen, folds = {}, {}, []
    for start in CUTS:
        for i in range(1,start):
            if i not in frame:
                frame[i] = decisions(load_day(folder,days[i],"features"),prior_info(folder,days[i-1]))
        land = labels(folder,days[:start],final=False)
        models,n = train(frame,land,start)
        sig = sha256()
        for t in range(start,start+20):
            row = decisions(load_day(folder,days[t],"features"),prior_info(folder,days[t-1]))
            frame[t] = row
            chosen[t] = select(row,models)
            for idx in (row["head"],*(row["other"][chosen[t][key]] for key in NAMES)):
                sig.update(np.asarray(idx,dtype="<i4").tobytes())
        folds.append(dict(start=days[start],end=days[start+19],training_through=days[start-1],
                          training_days=start-1,mature_rows=n,
                          pending_excluded=sum(len(frame[j]["other"]) for j in range(1,start))-n,
                          prediction_sha256=sig.hexdigest(),
                          fit_sha256=sha256(np.concatenate([*models[:2],*models[2]]).tobytes()).hexdigest()))
    require(len(chosen)==60, "held dates")
    return frame,chosen,folds

def summarize(values):
    z = np.asarray(values,dtype=float)
    require(len(z)==60 and np.isfinite(z).all(), "complete date denominator")
    return dict(mean_bp=float(z.mean()),hac95_bp=[x/242 for x in hac(z.tolist())["hac95"]],
                blocks_bp=z.reshape(3,20).mean(axis=1).tolist(),positive_days=int((z>0).sum()))


def population(net, flags, mask):
    n = int(mask.sum())
    per_day = mask.sum(axis=1)
    total = np.where(mask,net,0.).sum(axis=1)
    return dict(slots=n,days=int((per_day>0).sum()),distinct=int(mask.any(axis=0).sum()),
                positive=int((mask & (net>0)).sum()),sum_net_bp=float(total.sum()),
                mean_bp=float(total.sum()/n) if n else None,
                **{key:int((mask & val).sum()) for key,val in flags.items()})


def describe(frame,chosen,land,days):
    net = land["net"][60:]
    other = np.zeros_like(net,bool)
    head = other.copy()
    selected = {arm:other.copy() for arm in NAMES}
    groups = {k:other.copy() for k in frame[60]["groups"]}
    for i in range(60):
        x = frame[i+60]
        other[i,x["other"]] = True
        head[i,x["head"]] = True
        for arm,idx in chosen[i+60].items():
            selected[arm][i,x["other"][idx]] = True
        for k,v in x["groups"].items():
            groups[k][i,x["other"]] = v
    width = selected["D4b"].sum(axis=1)
    flags = dict(no_buy=~land["bought"][60:],carried=land["carried"][60:],
                 terminal_mark=land["marked"][60:],quote_incomplete=land["incomplete"][60:])
    groups.update(flags)
    groups["normal_exit"] = ~(flags["no_buy"]|flags["carried"])
    def stats(mask):
        return population(net,flags,mask)
    def grouped(mask):
        return dict(total=stats(mask),groups={k:stats(mask&group) for k,group in groups.items()})
    def contribution(mask, denom=width):
        return np.where(mask,net,0.).sum(axis=1)/denom
    def slots(mask):
        return dict(**grouped(mask),daily=summarize(contribution(mask,mask.sum(axis=1))))
    cards = {}
    for arm,m in selected.items():
        require(np.array_equal(m.sum(axis=1),width) and not (m&head).any(), "head and width")
        old = selected["D4b"]
        cards[arm] = dict(tail=slots(m),combined=dict(**stats(m|head),
                          daily=summarize(contribution(m|head,(m|head).sum(axis=1)))),
                          new_to_5=grouped(m&~old),removed_from_5=grouped(old&~m),
                          retained=stats(m&old))
    comparisons = {}
    for left,right in (("C","B"),("B","A"),("C","A"),("A","D4b"),("B","D4b"),("C","D4b")):
        a,b = selected[left],selected[right]
        add,remove = a&~b,b&~a
        require(np.array_equal(add.sum(axis=1),remove.sum(axis=1)), "matched changes")
        diff = add.astype(float)-remove
        contrib = net*diff/width[:,None]
        delta = contrib.sum(axis=1)
        require(np.max(np.abs(delta-contribution(a)+contribution(b)))<1e-9, "paired decomposition")
        omit = delta.mean()-contrib.mean(axis=0)
        months = np.array([d[:7] for d in days[60:]])
        breakdown = {}
        for k,mask in groups.items():
            breakdown[k] = dict(incoming=stats(add&mask),outgoing=stats(remove&mask),
                                delta_per_slot_bp=float(np.where(mask,contrib,0.).sum(axis=1).mean()))
        combined = np.sum(diff*net,axis=1)/(head.sum(axis=1)+width)
        comparisons[left+"-"+right] = dict(**summarize(delta),changed=stats(add),replaced=stats(remove),
            share_changed=float(add.sum()/width.sum()),combined=summarize(combined),
            omit_one_as_cash_bp=[float(omit.min()),float(omit.max())],
            omit_month_bp={m:float(delta[months!=m].mean()) for m in sorted(set(months))},
            months_bp={m:float(delta[months==m].mean()) for m in sorted(set(months))},
            group_effects=breakdown)
    aligned = {k:sum(frame[i]["alignment"][k] for i in range(60,120)) for k in frame[60]["alignment"]}
    require(aligned["scored"]==int((head|other).sum()), "common denominators")
    return dict(alignment=aligned,head=dict(**stats(head),daily=summarize(contribution(head,head.sum(axis=1)))),
                eligible=stats(head|other),nonhead=grouped(other),arms=cards,paired=comparisons)


def selftest():
    x = np.array([[10.,np.nan,10.],[10.,10.,10.],[10.,10.,10.]])
    b = np.array([[np.nan,10.,11.],[9.,np.nan,10.],[11.,12.,10.]])
    m = np.full_like(x,9.)
    a = outcomes(x[:2],b[:2],m[:2],final=False)
    require(a["net"][0,1]==0 and np.isnan(a["net"][1,1]) and a["matured"][0,0]==1 and
            abs(a["net"][0,0]+1006.8)<1.e-7, "delayed exit")
    marked = outcomes(x[:2],b[:2],m[:2],final=True)
    require(marked["marked"][1,1] and abs(marked["net"][1,1]+1006.8)<1.e-7,"terminal mark")
    z = np.zeros((120,47))
    z[:,0],z[:,1],z[:,2] = np.arange(120),np.nan,1.
    z[0,2] = 0
    models = fit(z[:60],z[:60,0])
    require(models[0][1]==0 and 0<models[0][2]<1, "missing and valid zero")
    row = dict(width=3,x=z[60:70],other=np.arange(5,15),head=np.arange(5))
    before = select(row,models)
    z[70:] = 1e6
    after = select(row,models)
    require(all(np.array_equal(before[k],after[k]) for k in NAMES), "future feature isolation")


def evaluate(work,folder):
    days,_ = axes(work)
    selftest()
    frame,picks,folds = forecast(folder,days)
    write(folder/"fits.json",dict(folds=folds))
    land = labels(folder,days,final=True)
    out = describe(frame,picks,land,days)
    out.update(folds=folds,first=days[60],last=days[-1],sessions=60,
               source_sha256=signed(folder/"source-120.json"))
    write(folder/"comparison.json",out)


if __name__=="__main__":
    evaluate(Path(sys.argv[1]),Path(sys.argv[2]))
