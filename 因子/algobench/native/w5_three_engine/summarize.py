"""W5 fixed-run reports. No choice of parameters based on evaluated returns."""
from pathlib import Path
from datetime import datetime,timezone
from hashlib import file_digest
import gzip,json,shutil,sys
import numpy as np
import pandas as pd

r,w,o=map(Path,sys.argv[1:4])
sys.path.insert(0,str(Path(__file__).parent.parent/"w1_three_engine"))
from step0 import PERIODS,hac,digest,dump

d=json.loads((o/"trial_design.json").read_bytes())
arms={a["name"]:a for a in d["arms"]}
f=pd.read_csv(w/"daily2.csv",dtype={"date":str},float_precision="round_trip")
original=pd.read_csv(w/"daily.csv",dtype={"date":str},float_precision="round_trip")
assert f[original.columns].equals(original), "attribution-only deterministic replay changed previously emitted values"
assert digest(w/"daily.csv.sales.csv")==digest(w/"daily2.csv.sales.csv"), "sale audit changed"
parity=dict(original_rows=len(original),common_columns=len(original.columns),all_common_columns_exact=True,sale_audit_sha256=digest(w/"daily2.csv.sales.csv"))
del original
dates=(w/"calendar.txt").read_text().split()
assert len(f)==40*566 and not f.duplicated(["arm","capital","date"]).any()
assert set(f.arm)==set(arms) and set(f.capital)==set(d["capital_scenarios"])
assert f.date.min()=="2024-07-01" and f.date.max()=="2026-10-30"
periods={**PERIODS,"normal_ex40":("2024-08-26","2026-06-30"),"all_566":(dates[0],dates[-1])}

def part(g,k):
    a,b=periods[k]
    return g[g.date.between(a,b)]
def v(x):return float(x)
def maxdd(r):
    q=np.r_[1.,np.cumprod(1.+np.asarray(r))]
    return v((q/np.maximum.accumulate(q)-1).min())
def risk(x):
    q=hac(x)
    q.update(te=v(x.std(ddof=1)*np.sqrt(242)),sum_daily=v(x.sum()),compounded=v(np.prod(1.+x)-1.))
    return q
def enrich(g,name,capital):
    a=arms[name]
    g=g.copy()
    assert g.date.tolist()==dates
    g["previous_nav"]=g.nav.shift(fill_value=capital)
    den=g.previous_nav
    g["account_ret"]=g.nav/den-1
    g["excess_csi2000"]=g.account_ret-g.index2000
    g["excess_csi1000"]=g.account_ret-g.index1000
    g["excess_sz2000"]=g.account_ret-g.index_sz
    g["mixed_benchmark"]=a["stock_fraction"]*g.index2000+(1-a["stock_fraction"])*g.index1000
    g["mixed_sz_benchmark"]=a["stock_fraction"]*g.index_sz+(1-a["stock_fraction"])*g.index1000
    g["excess_mixed"]=g.account_ret-g.mixed_benchmark
    g["excess_mixed_sz"]=g.account_ret-g.mixed_sz_benchmark
    g["cash_drag"]=g.opening_cash/den*g.index2000
    g["bottom_alpha"]=g.base_pnl/den-(1-g.opening_cash/den)*g.index2000
    g["cash_drag_sz"]=g.opening_cash/den*g.index_sz
    g["bottom_alpha_sz"]=g.base_pnl/den-(1-g.opening_cash/den)*g.index_sz
    g["smart_alpha"]=g.smart_base_pnl/den-g.smart_value.shift(fill_value=0)/den*g.index2000
    g["trading_base_alpha"]=g.bottom_alpha-g.smart_alpha
    g["direct_alpha"]=g.direct/den
    g["direct_alpha_sz"]=g.trade_sz_direct/den
    g["direct_alpha_sh"]=g.trade_sh_direct/den
    g["D"]=-g.carry/den
    g["im_net"]=g.future_pnl/den
    g["im_basis"]=g.future_basis/den
    g["im_beta"]=g.future_beta/den
    g["ex_basis"]=g.excess_csi2000-g.im_basis
    g["pure_selection_trade"]=g.bottom_alpha+g.direct_alpha-g.D
    g["u"]=g.matched_long/den
    g["u_sz"]=g.trade_sz_matched/den
    g["u_sh"]=g.trade_sh_matched/den
    g["beta_notional"]=(g.stock_value+g.future_actual)/g.nav
    g["cash_weight"]=g.cash/g.nav
    g["stock_weight"]=g.stock_value/g.nav
    g["im_weight"]=g.future_actual/g.nav
    g["smart_weight"]=g.smart_value/g.nav
    g["trading_weight"]=g.trade_value/g.nav
    g["carry_weight"]=g.carry_abs/den
    assert (g.bottom_alpha+g.direct_alpha+g.im_net-g.D-g.cash_drag-g.excess_csi2000).abs().max()<1e-10
    assert (g.bottom_alpha_sz+g.direct_alpha+g.im_net-g.D-g.cash_drag_sz-g.excess_sz2000).abs().max()<1e-10
    assert (g.direct_alpha_sz+g.direct_alpha_sh-g.direct_alpha).abs().max()<1e-10
    assert (g.im_basis+g.im_beta-g.im_net).abs().max()<1e-10
    assert (g.smart_base_pnl+g.trading_base_pnl-g.base_pnl).abs().max()<1e-6
    assert g.identity.max()<.01 and g.funding_error.max()<.01 and g.base_funding_error.max()<.01
    assert g.old_inventory_error.max()<1e-8 and (g.cash+1e-6>=g.margin).all()
    return g
def cards(g):
    p={}
    for k in periods:
        q=part(g,k)
        annual=lambda s:v(q[s].mean()*242.)
        u=v(q.u.mean())
        p[k]=dict(days=len(q),excess=risk(q.excess_csi2000),excess_csi1000=risk(q.excess_csi1000),
          excess_sz2000=risk(q.excess_sz2000),excess_mixed=risk(q.excess_mixed),excess_mixed_sz=risk(q.excess_mixed_sz),
          ex_im_basis=risk(q.ex_basis),pure_selection_trade=risk(q.pure_selection_trade),direct_hac=risk(q.direct_alpha),
          bottom_annual=annual("bottom_alpha"),bottom_sz_annual=annual("bottom_alpha_sz"),
          direct_annual=annual("direct_alpha"),D_annual=annual("D"),cash_drag_annual=annual("cash_drag"),
          smart_alpha_annual=annual("smart_alpha"),trading_base_alpha_annual=annual("trading_base_alpha"),
          cash_drag_sz_annual=annual("cash_drag_sz"),im_annual=annual("im_net"),im_basis_annual=annual("im_basis"),
          im_beta_annual=annual("im_beta"),u=u,m_bp=v(q.direct_alpha.mean()/u*10000.) if u else None,
          u_sz=v(q.u_sz.mean()),u_sh=v(q.u_sh.mean()),direct_sz_annual=annual("direct_alpha_sz"),
          direct_sh_annual=annual("direct_alpha_sh"),eta_target=v(q.eta_target.mean()),eta_old=v(q.eta_old.mean()),
          old_cap=v((q.old_cap/q.previous_nav).mean()),mean_stock=v(q.stock_weight.mean()),mean_cash=v(q.cash_weight.mean()),
          mean_im=v(q.im_weight.mean()),mean_beta=v(q.beta_notional.mean()),beta_min=v(q.beta_notional.min()),
          beta_max=v(q.beta_notional.max()),mean_smart=v(q.smart_weight.mean()),mean_trading=v(q.trading_weight.mean()),
          mean_carry=v(q.carry_weight.mean()),peak_carry=v(q.carry_weight.max()),base_fee_yuan=v(q.base_fee.sum()),
          impact_yuan=v(q.impact.sum()),mean_matched_names=v(q.traded_top.mean()),mean_selected_names=v(q.selected_top.mean()),
          relative_compound=v(np.prod((1.+q.account_ret)/(1.+q.index2000))-1.),
          relative_compound_sz=v(np.prod((1.+q.account_ret)/(1.+q.index_sz))-1.),
          account_compound=v(np.prod(1.+q.account_ret)-1.),benchmark_compound=v(np.prod(1.+q.index2000)-1.),
          account_mdd=maxdd(q.account_ret),benchmark_mdd=maxdd(q.index2000),
          relative_mdd=maxdd((1.+q.account_ret)/(1.+q.index2000)-1),
          relative_mdd_sz=maxdd((1.+q.account_ret)/(1.+q.index_sz)-1),
          smart_turnover_buy=v((q.smart_new_buy/q.previous_nav).sum()),
          smart_turnover_sell=v((q.smart_old_sell/q.previous_nav).sum()),
          max_identity=v(q.identity.max()),max_funding=v(q.funding_error.max()),max_base_funding=v(q.base_funding_error.max()))
    return p
profiles={};groups={};daily=[]
for (name,c),g in f.groupby(["arm","capital"],sort=False):
    c=int(c);g=enrich(g,name,c)
    x=cards(g);q=x["normal_ex20"]
    gate=(q["excess"]["hac95"][0]>0 and q["excess"]["ir"] is not None and q["excess"]["ir"]>=1 and
          q["ex_im_basis"]["hac95"][0]>0 and q["pure_selection_trade"]["hac95"][0]>0)
    key=f"{name}_{c//1000000}m"
    profiles[key]=dict(config={**arms[name],"capital":c},periods=x,numeric_gate=bool(gate),
                       eligible_for_go=False,status="SIGNED_INPUT_CONDITIONAL_LEDGER" if name in ("joint_E0_am","joint_E0_pm","sz_E0_am") else "DIAGNOSTIC_ONLY")
    groups[name,c]=g
    daily.append(g)
daily=pd.concat(daily,ignore_index=True)
daily.to_csv(o/"daily-ledgers.csv.gz",index=False,compression={"method":"gzip","mtime":0},encoding="utf-8")
# Retain the raw stock/day old inventory proof; panel IDs are only internal
# (especially SSE anonymous synthetic IDs), never a crosswalk to real codes.
with (w/"daily2.csv.sales.csv").open("rb") as a, gzip.GzipFile(filename=str(o/"sale-audit.csv.gz"),mode="wb",mtime=0,compresslevel=6) as b:
    shutil.copyfileobj(a,b)
pairs=[("joint_E2_am","joint_E0_am"),("joint_E1_pm","joint_E0_pm"),("sz_E2_am","sz_E0_am"),
       ("sz_K500","sz_K300"),("sz_dual70","sz_K500"),("sz_dual50","sz_K500")]
paired={}
for a,b in pairs:
    for c in d["capital_scenarios"]:
        x,y=groups[a,c],groups[b,c]
        assert x.date.tolist()==y.date.tolist()
        z=x[["date"]].copy()
        for col in ("account_ret","bottom_alpha","direct_alpha","im_net","im_basis","D","cash_drag","u"):
            z[col]=x[col].to_numpy()-y[col].to_numpy()
        paired[f"{a}-{b}_{c//1000000}m"]={k:{col:risk(part(z,k)[col]) for col in z.columns if col!="date"} for k in periods}

# Signed N7 and W1 are controls, not additional W5 replay trials. N7 1-depth
# accounts and W1 architecture B are different execution/constitution contracts;
# verify benchmark identity, don't assert NAV parity of the new T7 W5 engine.
n7path=r/"active/n7-final-confluence-and-hash-fix-20261205/daily-ledgers.csv.gz"
n7=pd.read_csv(n7path,dtype={"date":str},float_precision="round_trip")
n7refs={}
index_err=[]
for name in ("joint_50m_200bp_im","joint_100m_200bp_im","sz_50m_200bp_im","sz_100m_200bp_im","sz_t7_200bp_im"):
    g=n7[n7.arm.eq(name)].sort_values("date").copy()
    if g.empty:continue
    c=50e6 if "50m" in name else 100e6
    assert g.date.tolist()==dates
    q=groups["joint_E0_am" if name.startswith("joint") else "sz_E0_am",int(c)]
    index_err.append(v(np.max(np.abs(g.index_ret.to_numpy()-q["index2000" if name.startswith("joint") else "index_sz"].to_numpy()))))
    den=g.nav.shift(fill_value=c)
    g["net"]=g.nav/den-1-g.index_ret
    g["bottom"]=g.base_pnl/den-(1-g.opening_cash/den)*g.index_ret
    g["direct"]=(g.matched_gross-g.matched_price_cost-g.matched_fee)/den
    g["D"]=-(g.new_carry+g.old_carry)/den
    g["cash_drag"]=g.opening_cash/den*g.index_ret
    g["IM"]=(g.future_vm-g.future_fee-g.future_roll)/den
    g["IM_basis"]=g.IM-g.future_actual.shift(fill_value=0)/den*q.index1000.to_numpy()
    assert (g.bottom+g.direct-g.D-g.cash_drag+g.IM-g.net).abs().max()<1e-8
    n7refs[name]={k:dict(excess=risk(part(g,k).net),**{col:v(part(g,k)[col].mean()*242) for col in ("bottom","direct","D","cash_drag","IM","IM_basis")}) for k in periods}
w1path=r/"active/w1-three-engine-arch-20261205/metrics.json"
w1=json.loads(w1path.read_bytes())
w1refs={k:v0["periods"] for k,v0 in w1["profiles"].items() if k.startswith("B_")}
w1eta=json.loads((w1path.parent/"step0_physical_audit.json").read_bytes())["eta"]["hit300_monthly_top1"]
w3root=r/"active/w3-smart-base-tminus1-20261205"
w3refs={}
for k in (300,500):
    g=pd.read_csv(w3root/"result"/f"daily-K{k}.csv",dtype={"date":str})
    assert g.date.tolist()==dates
    g["excess"]=g.return_20-g.benchmark
    w3refs[f"K{k}"]={x:dict(excess=risk(part(g,x).excess),
          relative_compound=v(np.prod((1+part(g,x).return_20)/(1+part(g,x).benchmark))-1),
          relative_mdd=maxdd((1+part(g,x).return_20)/(1+part(g,x).benchmark)-1),
          weekly_turnover=v(part(g,x).loc[part(g,x).rebalance,"turnover_20"].mean())) for x in periods}

schemas=dict(schema="w5-daily-v1",key=["arm","capital","date"],rows=len(daily),dates=dates,
             units="currency CNY except ratios/returns in fractions and counts/eta; quantity audit uses economic shares",
             columns=list(daily.columns),sale_audit=dict(path="sale-audit.csv.gz",key=["arm","capital","date","panel_id"],
                 columns=["date","arm","capital","panel_id","old","bought","sold","smart_old","smart_sold"],
                 semantics="native opening old inventory and cumulative same-day fills per sold stock; panel_id is opaque index; independent check sold<=old, smart_sold<=smart_old, sold-smart_sold<=old-smart_old; no SSE real code identity"))
dump(o/"daily-schema.json",schemas)
metrics=dict(schema="w5-three-engine-v1",decision="NO_GO",winning_architecture=None,eligible_for_go=False,
     reason="W1/W2/W3/W6a no Go; diagnostic conditions only, no R-clock or full SSE five-depth validation",
     trial_count=10,actual_continuous_accounts=40,trial_count_basis=d["trial_count_basis"],
     data_blind_months_opened=0,direct_doris_calls=0,server_connections=0,trial_design_sha256=digest(o/"trial_design.json"),
     numeric_pass_arms=[k for k,z in profiles.items() if z["numeric_gate"]],
     profiles=profiles,paired=paired,n7_reference=n7refs,n7_benchmark_max_abs_error=max(index_err),
     w1_hit300_reference=w1refs,w1_hit300_eta=w1eta,w3_full_market_independent=w3refs,replay_parity=parity,
     upstream_sha256={"n7_daily":digest(n7path),"w1_metrics":digest(w1path),
                      "w3_daily_K300":digest(w3root/"result/daily-K300.csv"),"w3_daily_K500":digest(w3root/"result/daily-K500.csv")},
     daily_schema=schemas)
dump(o/"metrics.json",metrics)
def pct(x):return f"{x*100:+.2f}%"
def ci(q):return f"{pct(q['mean'])} [{pct(q['hac95'][0])}, {pct(q['hac95'][1])}]"
def fmt(z):return f"{z:.2f}" if z is not None else "缺"
def waterfall(q):
    return " | ".join([pct(q[c]) for c in ("bottom_annual","direct_annual","im_annual","im_basis_annual","D_annual","cash_drag_annual")])
lines=["# W5｜三引擎合流洁净连续账簿","",
       "**结论：NO-GO。** 上游 W1、W2、W3、W6a 未通过各自强门控；本轮只能提供同一撮合条件下的诊断对照，不能升级至实盘。",
       "",
       "## 口径与冻结",
       "",
       "10 个结构配置；20/30/50/100 百万元四个定死的规模情景各自从初始资本连续滚动，实际 40 本账，各 566 日。规模只作容量读数，不用于择优。Dev 308、Seen 176、压力 82、7 月 23；ex-20d 主口径 464 天从 2024-07-29 起，484 日含冷启动。样本上界 2026-10-30。",
       "W2 Dev 纯臂排序锁定上午 E2（+0.4320bp）、尾盘 E1（+1.0520bp），未由 Seen/压力选臂；两通道联合各有 E0/E2 或 E0/E1 配对，深市独立账户另给上午 E0/E2。收盘源的深市边际分拆由联合簿的逐日深市成交直接归因给出；无另立深市收盘整户（不扩增配置）。",
       "全期 T7 仅 9 个 Dev 日 E-clock 冲击和可见量 P05 条件映射，沪市借用深市映射而非沪市五档实测；无可验证 R-clock。日内用 09:36 单根、T-1 20 日同窗中位数和当日实际成交量上限；尾盘 14:28–14:57。直接按对手价现金流扣费，不使用沪市的数值 mid。",
       "联合用 N3 SSE+ 484列原投影与深市 N2/W2 E0 中性化老 G2，各市场分别排序。层1 95%等权现货目标、5% IM；Top2% 固定。同仓 W3 K300/K500 用深市真实代码独立盘，归一化深市袖套权重，80%现货和20% IM。目标在 W3 周度/强制日锁定份额，未成交目标随后重试；每笔聪明底仓调仓单边至少10bp，另有 T7 冲击。所有卖出使用开盘旧股，买入绝不增加当日可卖量。",
       "双袖套按80%现货袖套的70/30、50/50分配给 K500 与深市 hit300；后者按过去20个完整市场排名日 Top2% 命中次数与滞后流动性在月首锁定300名、Top1%交易。双袖套拥有不同实际/旧股库存，同一股票重合也不借用聪明底仓旧股；共享同一账户现金、IM整数手保证金与每股每窗成交上限。仅日内袖套的20%资金可供主动买入，IM以收盘实际现金为目标补足名义敞口（整数手及期货涨跌导致实际并非精确100%）。",
       "N3 沪市代码匿名；只按独立投影核算沪市，不与 W3 XSHG 真实码连接。全市场 W3 独立回读另列。W3 同仓、双袖套的对中证2000超额含深市地域/股票池跟踪差，不能与联合 W1 hit300 或全市场 W3 原超额直接做无偏归因；另报深市成分等权。",
       "",
       "## 1. 1亿元核心瀑布（年化日均×242，D/CashDrag正号为拖累）",
       "",
       "净超额 = 底仓 Alpha + 日内纯交易 Alpha + IM净贡献 − D − CashDrag；贴水残余包含基差、实际期货/指数跟踪差、手续费及移仓，并非纯可预测贴水。HAC(5) Bartlett 95%区间、IR及跟踪误差均基于同日净超额。",
       ""]
for period in ("normal_ex20","normal_484"):
    lines.extend([f"### {period}","",
      "| 结构 | 净超额[HAC95%] | IR | TE | 底仓 | 日内 | IM | 贴水残余 | D | CashDrag | U | eta(旧股) |",
      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
    for name in arms:
        q=profiles[f"{name}_100m"]["periods"][period]
        lines.append(f"| {name} | {ci(q['excess'])} | {fmt(q['excess']['ir'])} | {pct(q['excess']['te'])} | {waterfall(q)} | {pct(q['u'])} | {q['eta_old']:.3f} |")
    lines.append("")
lines.extend(["## 2. 风险和跨基准（1亿元）","",
      "| 结构 | Dev年化 | Seen年化 | 压力年化 | 七月年化 | 七月复合相对 | 压力复合相对 | 稳态账户MDD | 稳态相对MDD | 稳态CSI1000 | 混合基准 | 深市等权 |",
      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
for name in arms:
    z=profiles[f"{name}_100m"]["periods"];q=z["normal_ex20"]
    lines.append(f"| {name} | {pct(z['dev']['excess']['mean'])} | {pct(z['seen']['excess']['mean'])} | {pct(z['stress']['excess']['mean'])} | {pct(z['july_2026']['excess']['mean'])} | {pct(z['july_2026']['relative_compound'])} | {pct(z['stress']['relative_compound'])} | {pct(q['account_mdd'])} | {pct(q['relative_mdd'])} | {pct(q['excess_csi1000']['mean'])} | {pct(q['excess_mixed']['mean'])} | {pct(q['excess_sz2000']['mean'])} |")
lines.extend(["","七月和压力年化是各段均值×242，不是当段累计收益。混合基准为各结构预定现货比例×中证2000＋IM比例×中证1000；深市结构另存同样比例的深市成分混合参照。","",
       "## 3. 容量曲线（四个固定本金，非最优选择）","",
       "| 结构 | 本金/百万元 | 464年化 | 484年化 | 464底仓 | 464日内 | 464 IM | 其中贴水 | 464 D | 464 CashDrag | U | 七月累计相对 |",
       "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
for name in arms:
    for c in d["capital_scenarios"]:
        z=profiles[f"{name}_{c//1000000}m"]["periods"];q=z["normal_ex20"]
        lines.append(f"| {name} | {c//1000000} | {pct(q['excess']['mean'])} | {pct(z['normal_484']['excess']['mean'])} | {waterfall(q)} | {pct(q['u'])} | {pct(z['july_2026']['relative_compound'])} |")
lines.extend(["","## 4. W2 配对诊断与 W3 合流机制","",
       "| 对照(1亿元) | 464配对变化[HAC95%] | 484 | Seen | 压力 | 七月 | 464底仓变化 | 日内变化 | IM变化 | D变化 | CashDrag变化 |",
       "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
for a,b in pairs:
    z=paired[f"{a}-{b}_100m"];q=z["normal_ex20"]
    lines.append(f"| {a}−{b} | {ci(q['account_ret'])} | {pct(z['normal_484']['account_ret']['mean'])} | {pct(z['seen']['account_ret']['mean'])} | {pct(z['stress']['account_ret']['mean'])} | {pct(z['july_2026']['account_ret']['mean'])} | "+ " | ".join(pct(q[x]["mean"]) for x in ("bottom_alpha","direct_alpha","im_net","D","cash_drag"))+" |")
lines.extend(["","### 同仓与分仓的实际库存效应","",
       "| 1亿元结构 | eta(目标K) | eta(可卖交易旧股) | U | M(bp) | W3现货净值占比 | 交易袖套现货净值占比 | 现货 | IM | 现金 | 现货+IM名义 |",
       "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
for name in ("sz_K500","sz_K300","sz_dual70","sz_dual50"):
    q=profiles[f"{name}_100m"]["periods"]["normal_ex20"]
    lines.append(f"| {name} | {q['eta_target']:.3f} | {q['eta_old']:.3f} | {pct(q['u'])} | {fmt(q['m_bp'])} | {pct(q['mean_smart'])} | {pct(q['mean_trading'])} | {pct(q['mean_stock'])} | {pct(q['mean_im'])} | {pct(q['mean_cash'])} | {pct(q['mean_beta'])} |")
lines.extend(["","W1 原联合 hit300 及 W3 原全市场组合不是上述深市同仓账的同池等价替换；下面各自保留独立数字，不错误拼接 NAV。","",
       "| W1 hit300联合原账(1亿元) | 464 | 484 |","|---|---:|---:|"])
z=w1refs["B_100m_hit300_monthly_top1"]
for field in ("bottom_annual","direct_annual","im_annual","im_basis_annual","D_annual","cash_drag_annual","u"):
    lines.append(f"| {field} | {pct(z['normal_ex20'][field])} | {pct(z['normal_484'][field])} |")
lines.extend(["","| W3原全市场独立20bp底仓 | 464年化[HAC95%] | 484 | 压力复合相对 | 7月复合相对 |","|---|---:|---:|---:|---:|"])
for k,z in w3refs.items():
    lines.append(f"| {k} | {ci(z['normal_ex20']['excess'])} | {ci(z['normal_484']['excess'])} | {pct(z['stress']['relative_compound'])} | {pct(z['july_2026']['relative_compound'])} |")
lines.extend(["","## 5. N7 基准锚点与物理验收","",
       f"N7 已签日级基准回读对齐最大差 {max(index_err):.3g}；N7 原一档账户与 W5 五档冲击/可见深度账户入口不同，不伪称 NAV 逐值复现。N7 原签收基线在下表，W5 新四规模读数见上。",
       "",
       "| N7签收参考 | 464[HAC95%] | 484[HAC95%] | 底仓464 | 日内464 | IM净464 | 贴水残余464 | D464 | CashDrag464 |","|---|---:|---:|---:|---:|---:|---:|---:|---:|"])
for name,z in n7refs.items():
    q=z["normal_ex20"];lines.append(f"| {name} | {ci(q['excess'])} | {ci(z['normal_484']['excess'])} | "+" | ".join(pct(q[x]) for x in ("bottom","direct","IM","IM_basis","D","cash_drag"))+" |")
lines.extend(["",f"数值门（464日净超额 HAC 下界>0、IR≥1、剥离贴水下界>0且纯选股/交易下界>0）通过的账户：{', '.join(metrics['numeric_pass_arms']) or '无'}。即使数值通过也不能升级诊断。逐日账簿包括现金流、净值、保证金、已配对交易、未闭环结转和实际袖套敞口， sale-audit 为逐股日所有卖出旧股审计。","",
       "数据盲区访问 0、Doris 0、服务器连接 0。独立回读与清理另见 verification.json、manifest.json。"])
lines.extend(["","## 6. 两袖套底仓损益独立拆账及 W1 比较边界","",
       "同仓 W3 低换手目标实际成交受 09:36、过去20日容量与整手约束，聪明底仓原日频全市场绩效不能直接移植。两袖套的 smart_base_pnl 按实际聪明底仓持股市值变化及其买卖现金流计算，hit袖套底仓损益为差额；不将已闭环交易利润算作底仓。以下 bottom Alpha 分解为 smart 按其上一日市值权重扣基准收益，余项归交易底仓（同原W1底仓口径，余项包含结转头寸的基准权重差）。","",
       "| 1亿元结构 | 464 smart底仓 | 464 hit底仓 | 7月 smart底仓(年化) | 7月 hit底仓(年化) | 压力 smart底仓 | 压力 hit底仓 |",
       "|---|---:|---:|---:|---:|---:|---:|"])
for name in ("sz_K500","sz_K300","sz_dual70","sz_dual50"):
    z=profiles[f"{name}_100m"]["periods"]
    lines.append(f"| {name} | "+" | ".join(pct(z[p][k]) for p in ("normal_ex20","july_2026","stress") for k in ("smart_alpha_annual","trading_base_alpha_annual"))+" |")
lines.extend(["","| W1原联合hit300规模 | 464底仓 | 464净超额 | 464 U | 484底仓 | 484净超额 |",
          "|---|---:|---:|---:|---:|---:|"])
for name,z in w1refs.items():
    lines.append(f"| {name} | {pct(z['normal_ex20']['bottom_annual'])} | {pct(z['normal_ex20']['excess']['mean'])} | {pct(z['normal_ex20']['u'])} | {pct(z['normal_484']['bottom_annual'])} | {pct(z['normal_484']['excess']['mean'])} |")
lines.extend(["",f"原W1 hit300 的 -5.77% 是2000万元联合账464天底仓偏离，不是1亿元时的值；W1 1亿元原值 -4.91%。原W1月度hit300 Top1 的464日目标数量eta={w1eta['normal_ex20']['eta']:.3f}，不是实际成交旧股eta。W3的 +2.07% 是全市场K500独立20bp日频账超额，不是深市80%实际底仓Alpha。两者不能做无偏相减。",
"没有额外运行纯深市hit300整户（第11个结构），因此同仓替换的跨市场效应不能完全剥离；两袖套内部提供同一真实资金条件的hit与K500分拆。这里的工作是在固定诊断条件下验证机制，不伪装成匹配实验。",
"额外的审计字段复跑系同一冻结结构/本金/样本的确定性复验，22,640行原有全部字段精确相等，逐股卖出审计SHA一致；没有新增试验或重新选择臂。"])
(o/"report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
print("W5",len(daily),"daily rows",len(profiles),"accounts; numeric",metrics["numeric_pass_arms"])
