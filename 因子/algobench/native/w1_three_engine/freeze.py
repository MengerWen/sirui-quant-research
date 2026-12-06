"""Freeze candidate identities before producing any Step 1 account returns."""
from pathlib import Path
import json, sys
from datetime import datetime, timezone
from hashlib import sha256

work, out = map(Path, sys.argv[1:])
audit = out/"step0_physical_audit.json"
physical = json.loads(audit.read_bytes())
x = json.loads((work/"w1-inputs.json").read_bytes())
arms = []
def add(name, family, capital, pct, exit_window, basket=-1, delay_seconds=0,
        delay_bp=0., availability=0.):
    arms.append(dict(name=name,family=family,capital=capital,pct=pct,exit_window=exit_window,
                     basket=basket,delay_seconds=delay_seconds,delay_bp=delay_bp,
                     borrow_availability=availability))
for p in (1,2):
    for window,h in ((1,"am"),(2,"pm")):
        add(f"A_{p}pct_{h}","A",100e6,p,window)
for seconds in (5,15):
    add(f"A_1pct_pm_lag{seconds}s","A",100e6,1,2,
        delay_seconds=seconds,delay_bp=max(0.,x["delay"][f"close_100_{seconds}"]))
if physical["architecture_b_enabled"]:
    key=physical["architecture_b_dev_frozen"]
    j=["liq300","liq500","hit300","hit500"].index(key.split("_")[0])
    pct=int(key[-1])
    for capital in (20,30,50,100):
        add(f"B_{capital}m_{key}","B",capital*1e6,pct,1,j)
# C is a pair of theoretical relaxed-eligibility scenarios only. No daily
# PIT lending whitelist has been handed off; these cannot be called compliant
# executions or contribute to promotion.
for a in (.1,.3):
    add(f"C_relaxed_{int(a*100)}pct","C",100e6,1,2,availability=a)
assert len(arms)<=12 and len({a["name"] for a in arms})==len(arms)
cfg="\n".join(" ".join(str(a[k]) for k in
    ("name","family","capital","pct","exit_window","basket","delay_seconds","delay_bp",
     "borrow_availability")) for a in arms)+"\n"
p=out/"trial_design.json"
assert not p.exists(), "one immutable pre-registration"
p.write_text(json.dumps(dict(schema="w1-stage1-frozen-v1",
    frozen_at=datetime.now(timezone.utc).isoformat(),trial_count=len(arms),arms=arms,
    audit_sha256=sha256(audit.read_bytes()).hexdigest(),
    cfg_sha256=sha256(cfg.encode("ascii")).hexdigest(),
    rule="A fixed p1/2 x am/pm, two p1 PM delay scenarios; B Dev-ex20 eta maximum; C relaxed eligibility only. No Seen/pressure selection.",
    t7="9 Dev days only; E-clock price/visible depth map, Shanghai application is explicitly a transfer scenario.",
    delay="Dev-only 09:35 G2 Top1 ask drift. Both sequential buy legs charged; buy-back/SH drift unobserved so sensitivity only.",
    c_eligibility="PIT stock-day margin eligibility not present locally; C relaxed-eligibility upper-cap only, never promoted."),
    ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
(work/"w1.cfg").write_text(cfg,encoding="ascii",newline="\n")
print(len(arms),"frozen configurations")
