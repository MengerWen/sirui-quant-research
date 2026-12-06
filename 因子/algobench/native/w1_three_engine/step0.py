"""Signed baseline readback and daily native physical-audit summary."""
from pathlib import Path
from hashlib import file_digest
import json
import sys

import numpy as np
import pandas as pd

PERIODS = {
    "dev": ("2024-07-01", "2025-09-30"),
    "dev_ex20": ("2024-07-29", "2025-09-30"),
    "seen": ("2025-10-09", "2026-06-30"),
    "normal_ex20": ("2024-07-29", "2026-06-30"),
    "normal_484": ("2024-07-01", "2026-06-30"),
    "stress": ("2026-07-01", "2026-10-30"),
    "july_2026": ("2026-07-01", "2026-07-31"),
    "first20": ("2024-07-01", "2024-07-26"),
}

def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()

def dump(path, obj):
    p = path.with_suffix(path.suffix + ".partial")
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    p.replace(path)

def part(f, period):
    a, b = PERIODS[period]
    return f.loc[f.date.between(a, b)]

def hac(values, scale=242., z=1.959963984540054):
    a = np.asarray(values, dtype=float)
    a = a[np.isfinite(a)]
    n = len(a)
    if n < 2:
        return {"n": n, "mean": None, "hac95": [None, None], "ir": None}
    mu = a.mean()
    x = a - mu
    v = (x @ x) / n
    for lag in range(1, min(6, n)):
        v += 2 * (1-lag/6) * (x[lag:] @ x[:-lag]) / n
    margin = z * np.sqrt(max(v, 0) / n)
    sd = a.std(ddof=1)
    return dict(n=n, mean=float(mu*scale), hac95=[float((mu-margin)*scale),float((mu+margin)*scale)],
                ir=float(mu/sd*np.sqrt(242)) if sd > 0 else None)

def finite(x):
    return float(x) if np.isfinite(x) else None

def baseline(path, arms, initial):
    f = pd.read_csv(path, dtype={"date": str}, float_precision="round_trip")
    assert f.date.max() == "2026-10-30" and f.date.min() == "2024-07-01"
    result = {}
    for key in arms:
        a = f.loc[f.arm.eq(key)].copy().sort_values("date")
        assert len(a) == 566 and a.date.is_unique
        prev = a.nav.shift(fill_value=initial[key])
        a["daily_return"] = a.nav / prev - 1
        a["net_excess"] = a.daily_return - a.index_ret
        a["direct"] = (a.matched_gross-a.matched_price_cost-a.matched_fee)/prev
        a["carry"] = (a.new_carry+a.old_carry)/prev
        a["cash_drag"] = a.opening_cash/prev*a.index_ret
        a["bottom"] = a.base_pnl/prev - (1-a.opening_cash/prev)*a.index_ret
        a["im"] = (a.future_vm-a.future_fee-a.future_roll)/prev
        assert (a.bottom+a.direct+a.carry-a.cash_drag+a.im-a.net_excess).abs().max()<1e-8
        a["u"] = a.matched_buy/prev
        result[key] = {}
        for period in PERIODS:
            q = part(a, period)
            result[key][period] = dict(excess=hac(q.net_excess), ex_im=hac(q.net_excess-q.im),
                direct_annual=float(q.direct.mean()*242), carry_annual=float(q.carry.mean()*242),
                cash_drag_annual=float(q.cash_drag.mean()*242), bottom_annual=float(q.bottom.mean()*242),
                im_annual=float(q.im.mean()*242), u=float(q.u.mean()))
    return result

def main(work, out, root):
    active = root/"active"
    n1 = active/"n1-clean-arch-arena-20261205"
    n7 = active/"n7-final-confluence-and-hash-fix-20261205"
    # Check original signed aggregate input data availability; June manifest
    # provides receipts for 19 sessions, not proof of local contents.
    phase = root/"master-plan-ops/phase2-axis1-plateau"
    run = "rq1m-full-20261031-r01"
    mm = phase/"receipts"/(run+"-manifest.json")
    m = json.loads(mm.read_bytes())
    june = [r["path"] for r in m["files"] if r["path"].startswith("coverage/2024-06-")]
    local_cov = sum((phase/"cache/coverage"/run/p).is_file() for p in june)
    june_stocks = [r["path"] for r in m["files"] if r["path"].startswith("stocks/") and "/2024-06-" in r["path"]]
    local_min = sum((phase/"cache/minutes"/run/p).is_file() for p in june_stocks)
    a1 = ["g2","cash95_50m_200bp_sweep_wf","im95_100m_200bp_sweep_equal","cross100_100m_100bp_split50_wf"]
    a7 = ["joint_100m_200bp_im","joint_100m_500bp_im","joint_100m_200bp_cash",
          "sz_t7_200bp_im","sz_t7_500bp_im","sz_100m_500bp_cash"]
    bases = dict(n1=baseline(n1/"daily-finalists.csv.gz",a1,
                              {k: (50e6 if "50m" in k else 100e6) for k in a1}),
                 n7=baseline(n7/"daily-ledgers.csv.gz",a7,{k:100e6 for k in a7}))
    r = pd.read_csv(work/"reverse-daily.csv",dtype={"date":str})
    e = pd.read_csv(work/"eta-daily.csv",dtype={"date":str})
    assert r.date.nunique()==566 and r.date.max()=="2026-10-30"
    assert e.date.nunique()==546 and e.date.min()=="2024-07-29"
    rev = {}
    for (scope, venue, pct, window), f in r.groupby(["scope","venue","pct","window"]):
        key = f"{scope}_{venue}_bottom{pct}_{'morning' if window==1 else 'close'}"
        rev[key] = {}
        for period in PERIODS:
            q = part(f,period)
            stat = hac(q.net_bp,scale=1.)
            stat.update(selected=int(q.selected.sum()),paired=int(q.paired.sum()),
                        coverage=float(q.paired.sum()/q.selected.sum()),
                        pooled_net_bp=finite((q.net_bp.fillna(0)*q.paired).sum()/q.paired.sum()))
            rev[key][period] = stat
    # Six pre-stated combined signed-pool Bottom hypotheses. A positive
    # familywise Dev lower bound and a positive normal 95% lower bound plus
    # positive Seen mean trigger W7; no architecture parameters picked on Seen.
    # 2-sided 95% Bonferroni z for 6 hypotheses.
    z_bonf = 2.638257273476751
    eligible = []
    for (pct,window), f in r.loc[r.scope.eq("signed_pool") & r.venue.eq("joint")].groupby(["pct","window"]):
        k = f"signed_pool_joint_bottom{pct}_{'morning' if window==1 else 'close'}"
        dev_adjusted = hac(part(f,"dev").net_bp,scale=1.,z=z_bonf)
        rev[k]["dev_bonferroni95"] = dev_adjusted
        if (dev_adjusted["hac95"][0] > 0 and rev[k]["normal_ex20"]["hac95"][0] > 0
                and rev[k]["seen"]["mean"] > 0):
            eligible.append(k)
    eta = {}
    for (j,schedule,pct), f in e.groupby(["basket","schedule","pct"]):
        key = f"{['liq300','liq500','hit300','hit500'][j]}_{schedule}_top{pct}"
        eta[key] = {}
        for period in PERIODS:
            q = part(f,period)
            if q.empty:
                continue
            eta[key][period] = dict(days=len(q),eta=float(q.eta.mean()),
                  eta_hac95=hac(q.eta,scale=1.)["hac95"],
                  p_mkt=float(q.p_mkt.mean()),mean_overlap=float(q.overlap.mean()),
                  k=int(q.k.iloc[0]),rankable_pool_mean=float(q.ranked.mean()),
                  u_theory=float(q.u_theory.mean()),u_pair_bbo_cap=float(q.u_pair_bbo_cap.mean()))
    # Freeze only a high-hit MONTHLY basket from Dev. No use of Seen or stress.
    possible = [k for k in eta if k.startswith("hit") and "_monthly_" in k]
    selected = max(possible,key=lambda k: eta[k]["dev_ex20"]["eta"])
    b_on = eta[selected]["dev_ex20"]["eta"] > 1.5
    result = dict(schema="w1-physical-audit-v1",trial_count=0,data_blind_months_opened=0,
                  direct_doris_calls=0,main_period="normal_ex20",main_sessions=464,
                  warmup=dict(june_sessions_in_receipt=len(june),local_coverage_sessions=local_cov,
                    stock_minute_shards_in_receipt=len(june_stocks),local_stock_minute_shards=local_min,
                    june_projection_20240628=(phase/"daily-projections/2024-06-28.bin").is_file(),
                    decision="ex-20d; June inputs not locally present and June only 19 sessions"),
                  baseline=bases,eta=eta,reverse_t0=rev,reverse_t0_significant=bool(eligible),
                  reverse_significant_hypotheses=eligible,
                  reverse_gate="combined signed pool six tests: Dev 95% Bonferroni lower>0, ex-20d lower>0, Seen mean>0",
                  architecture_b_enabled=b_on,architecture_b_dev_frozen=selected if b_on else None,
                  architecture_b_gate="max Dev-ex20 eta for predeclared 4 monthly high-hit baskets; >1.5",
                  scope="Separate venue ranks; SZ full signed G2 universe, SSE+ N3 projection only 1026 code union (not full Shanghai market). CSI2000 subset also reported.",
                  reverse_contract="per-day equal-weight paired supported entry bid / exit ask, net actual 5.9 and 0.9 bp fees, quote windows, not point data or executable account; no missing-price fill",
                  eta_contract="T-1 20 complete ranked sessions; daily or monthly frozen target K; U theoretical vs 100m 80% stock 20% cash paired BBO/10% capacity upper cap, not continuous holdings",
                  source_hashes={"n1_daily":digest(n1/"daily-finalists.csv.gz"),
                                 "n7_daily":digest(n7/"daily-ledgers.csv.gz"),
                                 "minute_manifest":digest(mm),"native_reverse":digest(work/"reverse-daily.csv"),
                                 "native_eta":digest(work/"eta-daily.csv")})
    dump(out/"step0_physical_audit.json",result)
    print("Step 0",b_on,selected,eta[selected]["dev_ex20"],"reverse significant",eligible,flush=True)

if __name__=="__main__":
    main(*map(Path,sys.argv[1:]))
