"""Independent sealed output readback. No market-data queries."""
from pathlib import Path
from hashlib import file_digest
import json,sys
import numpy as np
import pandas as pd

out,root=map(Path,sys.argv[1:])
def load(name):
    return json.loads((out/name).read_bytes())
def sha(path):
    with path.open("rb") as f:
        return file_digest(f,"sha256").hexdigest()
def summarize(v):
    # Explicit double loop over lags, independent of the report vectorized implementation.
    x=list(map(float,v));n=len(x);mu=sum(x)/n
    z=[a-mu for a in x]
    var=sum(a*a for a in z)/n
    for lag in range(1,6):
        var+=2*(1-lag/6)*sum(z[i]*z[i-lag] for i in range(lag,n))/n
    h=1.959963984540054*np.sqrt(max(0.,var)/n)
    sd=np.sqrt(sum(a*a for a in z)/(n-1))
    return np.asarray([242*mu,242*(mu-h),242*(mu+h),np.sqrt(242)*mu/sd])

m=load("metrics.json");s=load("step0_physical_audit.json");p=load("trial_design.json")
assert sha(out/"step0_physical_audit.json")==p["audit_sha256"]==m["step0_sha256"]
assert m["trial_count"]==len(p["arms"])<=12
assert m["data_blind_months_opened"]==m["direct_doris_calls"]==0
f=pd.read_csv(out/"daily-ledgers.csv.gz",dtype={"date":str},float_precision="round_trip")
base=pd.read_csv(root/"active/n7-final-confluence-and-hash-fix-20261205/daily-ledgers.csv.gz",
                 dtype={"date":str},float_precision="round_trip")
base=base[base.arm.eq("joint_100m_200bp_im")].set_index("date")
assert len(base)==566
check={};max_hac=0.;max_index=0.
for label,q in f.groupby("arm",sort=False):
    assert q.date.is_unique and q.date.tolist()==base.index.tolist()
    x=q.iloc[20:484]
    assert len(x)==464
    b=m["profiles"][label]["periods"]["normal_ex20"]["excess"]
    est=summarize(x.excess_csi2000)
    max_hac=max(max_hac,float(np.abs(est-[b["mean"],*b["hac95"],b["ir"]]).max()))
    max_index=max(max_index,float(np.abs(q.index2000.to_numpy()-base.index_ret.to_numpy()).max()))
    navcheck=(q.nav-q.cash-q.stock_value).abs().max()
    flowcheck=(q.nav-q.previous_nav-q.base_pnl-q.direct-q.carry-q.future_pnl).abs().max()
    imcheck=(q.future_pnl-q.future_basis-q.future_beta).abs().max()
    assert max(navcheck,flowcheck,imcheck)<.01
    if label.startswith("A_"):
        assert q.future_contracts.eq(0).all()
        assert (q.entry_buy*(1+.00009)-q.entry_sell*(1-.00059)).max()<.01
    check[label]=dict(rows=len(q),nav_partition_error=float(navcheck),
                      daily_nav_flow_error=float(flowcheck),im_partition_error=float(imcheck))
assert max_hac<1e-9 and max_index<1e-12,(max_hac,max_index)
assert f.date.iloc[-1]=="2026-10-30"
report=(out/"report.md").read_text(encoding="utf-8")
assert "????" not in report and "\ufffd" not in report
result=dict(schema="w1-independent-readback-v1",status="passed",rows=len(f),
            arms=len(check),max_hac_ir_delta=max_hac,max_n7_joint_index_daily_delta=max_index,
            max_native_identity_yuan=float(f.identity.max()),max_native_funding_error_yuan=float(f.funding_error.max()),
            arm_checks=check,utf8_report=True,trial_count=m["trial_count"],
            source_date_max=f.date.max())
(out/"verification.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
print("independent sealed readback",result["status"],"HAC/IR",max_hac,"index",max_index)
