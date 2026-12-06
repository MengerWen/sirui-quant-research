"""Freeze W5 structure set before any replay, with fixed four-point capacity scenarios."""
from pathlib import Path
import json, sys, datetime, hashlib

def sha(p): return hashlib.file_digest(p.open("rb"),"sha256").hexdigest()
def dump(p,x): p.write_text(json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
r,o=map(Path,sys.argv[1:3])
w2=r/"active/w2-wangly-ext-factors-20261205/metrics.json"
m=json.loads(w2.read_bytes())
assert m["dev_freeze"]["morning"]["dev_order"]==["e2","e1"]
assert m["dev_freeze"]["close"]["dev_order"]==["e1","e2"]
# A fixed two-channel pair is not a channel search. Only the Dev-first pure arm is replayed.
arms=[]
def add(name,layer,scope,channel,signal,base,stock,pct,smart=0.):
    arms.append(dict(name=name,layer=layer,scope=scope,channel=channel,signal=signal,base=base,
                     stock_fraction=stock,top_pct=pct,smart_share=smart,eligible_for_go=False))
add("joint_E0_am",1,"joint","morning","E0","equal",.95,2)
add("joint_E0_pm",1,"joint","close","E0","equal",.95,2)
add("joint_E2_am",2,"joint","morning","E2","equal",.95,2)
add("joint_E1_pm",2,"joint","close","E1","equal",.95,2)
add("sz_E0_am",2,"SZ","morning","E0","equal",.95,2)
add("sz_E2_am",2,"SZ","morning","E2","equal",.95,2)
add("sz_K500",3,"SZ","morning","E0","K500",.80,1,1.)
add("sz_K300",3,"SZ","morning","E0","K300",.80,1,1.)
add("sz_dual70",4,"SZ","morning","E0","K500_hit300",.80,1,.70)
add("sz_dual50",4,"SZ","morning","E0","K500_hit300",.80,1,.50)
assert len(arms)==10
# Replays at the four fixed capital points are mandatory capacity scenarios, not extra candidate structures.
x=dict(schema="w5-frozen-v1",frozen_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
       date_bounds=["2024-07-01","2026-10-30"],trial_count=len(arms),
       trial_count_basis="10 structural configurations; 4 fixed capital scenarios each (40 separate continuous accounts); no optimization over AUM, channel, Seen or stress",
       capital_scenarios=[20000000,30000000,50000000,100000000],arms=arms,
       dev_selection={"source_sha256":sha(w2),"morning":"E2","close":"E1",
                      "morning_dev_bp":m["dev_freeze"]["morning"]["dev_judgments"]["e2"]["dev_selection_mean_bp"],
                      "close_dev_bp":m["dev_freeze"]["close"]["dev_judgments"]["e1"]["dev_selection_mean_bp"]},
       rule="fixed 2% N7 reference; W1 hit300 monthly on SZ past 20 dates, Top1 morning; W3 smart weekly/forced target, 20bp round-trip floor, plus conditional T7 impact; 80/20 physical stock/IM target for W3 arms; dual smart fractions of 80% stock sleeve; one account, separate smart/trading shares; no SSE token crosswalk",
       t7="W1/N1 pinned nine Dev E-clock model; no R-clock; SSE transfer scenario",
       gate="No eligible upgraded upstream; numeric gates are diagnostic only; ex20 HAC lower>0, IR>=1, ex IM residual and pure selection/trade HAC lower>0")
if (o/"trial_design.json").exists(): raise ValueError("freeze exists")
dump(o/"trial_design.json",x)
