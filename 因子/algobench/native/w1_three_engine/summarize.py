"""UTF-8 signed evidence and account readback; no strategy adaptation."""
from pathlib import Path
from datetime import datetime, timezone
from hashlib import file_digest
import gzip, json, shutil, sys

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).parent))
from step0 import PERIODS, hac, part, dump, digest

work,out=map(Path,sys.argv[1:3])
design=json.loads((out/"trial_design.json").read_bytes())
audit=json.loads((out/"step0_physical_audit.json").read_bytes())
inputs=json.loads((work/"w1-inputs.json").read_bytes())
f=pd.read_csv(work/"daily.csv",dtype={"date":str},float_precision="round_trip")
arms={x["name"]:x for x in design["arms"]}
assert sorted(f.arm.unique())==sorted(arms) and len(f)==566*len(arms)
assert f.date.min()=="2024-07-01" and f.date.max()=="2026-10-30"
assert not f.duplicated(["date","arm"]).any()
assert len(arms)==design["trial_count"] and len(arms)<=12
periods={**PERIODS,"normal_ex40":("2024-08-26","2026-06-30")}

def stats(x,period):
    first,last=periods[period]
    return x.loc[x.date.between(first,last)]

def val(x):
    return float(x)

def maxdd(r):
    curve=np.r_[1., np.cumprod(1.+r.to_numpy())]
    return val((curve/np.maximum.accumulate(curve)-1).min())

def risk(x):
    s=hac(x)
    s["compounded"]=val(np.prod(1.+x)-1.)
    return s

profiles={}
daily=[]
for name,g in f.groupby("arm",sort=False):
    a=arms[name]
    assert len(g)==566 and g.date.is_monotonic_increasing
    g=g.copy()
    if a["family"]=="C":
        # Exact dated eligibility is absent, so this is a conditional
        # capacity reference only. No pseudo NAV or Go gate.
        g["margin_fraction"]=g.c_notional/a["capital"]
        for fee in (0,2.5,5):
            g[f"net_{fee:g}bp"]=(g.c_net-g.c_notional*fee/10000.)/a["capital"]
        cards={}
        for period in periods:
            q=stats(g,period)
            cards[period]=dict(days=len(q),mean_notional=val(q.c_notional.mean()),
                mean_margin_fraction=val(q.margin_fraction.mean()),peak_margin_fraction=val(q.margin_fraction.max()),
                conditional_paired_names_mean=val(q.c_paired.mean()),
                fee_sensitivity={f"{fee:g}bp":risk(q[f"net_{fee:g}bp"]) for fee in (0,2.5,5)})
        profiles[name]=dict(config=a,periods=cards,eligible_for_go=False,
            status="RELAXED_ELIGIBILITY_ONLY; stock-day margin whitelist and borrow inventory unavailable")
        continue
    g["previous_nav"]=g.nav.shift(fill_value=a["capital"])
    den=g.previous_nav
    g["account_ret"]=g.nav/den-1
    g["excess_csi2000"]=g.account_ret-g.index2000
    g["excess_csi1000"]=g.account_ret-g.index1000
    g["mixed_benchmark"]=g.index2000 if a["family"]=="A" else .8*g.index2000+.2*g.index1000
    g["excess_mixed"]=g.account_ret-g.mixed_benchmark
    g["opening_cash_weight"]=g.opening_cash/den
    g["cash_drag"]=g.opening_cash_weight*g.index2000
    g["bottom_alpha"]=g.base_pnl/den-(1.-g.opening_cash_weight)*g.index2000
    g["direct_alpha"]=g.direct/den
    g["carry_drag"]=-g.carry/den
    g["im_net"]=g.future_pnl/den
    g["im_basis"]=g.future_basis/den
    g["im_beta"]=g.future_beta/den
    g["excess_ex_im_basis"]=g.excess_csi2000-g.im_basis
    g["excess_ex_all_im"]=g.excess_csi2000-g.im_net
    g["pure_selection_trade"]=g.bottom_alpha+g.direct_alpha-g.carry_drag
    g["u_long"]=g.matched_long/den
    g["u_reverse"]=g.matched_reverse/den
    g["u_total"]=g.u_long+g.u_reverse
    g["u_old_cap"]=g.old_cap/den
    g["unclosed_abs_weight"]=g.carry_abs/den
    r=g.bottom_alpha+g.direct_alpha-g.carry_drag-g.cash_drag+g.im_net-g.excess_csi2000
    assert r.abs().max()<1e-8, (name,r.abs().max())
    assert g.identity.max()<.01 and g.funding_error.max()<.01
    assert (g.cash>=-1e-5).all() and (g.cash+1e-5>=g.margin).all()
    if a["family"]=="A":
        assert (g.future_pnl==0).all()
        assert (g.entry_buy*(1.+.00009)-g.entry_sell*(1.-.00059)).max()<.01
        assert (g.exit_buy*(1.+.00009)-g.exit_sell*(1.-.00059)
                -g.entry_sell*(1.-.00059)+g.entry_buy*(1.+.00009)).max()<.01
    cards={}
    for period in periods:
        q=stats(g,period)
        assert not q.empty
        u=val(q.u_total.mean())
        cards[period]=dict(days=len(q),excess=risk(q.excess_csi2000),
            excess_csi1000=risk(q.excess_csi1000),excess_mixed=risk(q.excess_mixed),
            ex_im_basis=risk(q.excess_ex_im_basis),ex_all_im=risk(q.excess_ex_all_im),
            pure_selection_trade=risk(q.pure_selection_trade),direct_hac=risk(q.direct_alpha),
            bottom_annual=val(q.bottom_alpha.mean()*242),direct_annual=val(q.direct_alpha.mean()*242),
            D_annual=val(q.carry_drag.mean()*242),cash_drag_annual=val(q.cash_drag.mean()*242),
            im_annual=val(q.im_net.mean()*242),im_basis_annual=val(q.im_basis.mean()*242),
            im_beta_annual=val(q.im_beta.mean()*242),u=u,u_long=val(q.u_long.mean()),
            u_reverse=val(q.u_reverse.mean()),m_bp=val(q.direct_alpha.mean()/u*10000.) if u else None,
            old_cap_mean=val(q.u_old_cap.mean()),carry_weight=val(q.unclosed_abs_weight.mean()),
            carry_peak=val(q.unclosed_abs_weight.max()),carry_zero_days=int((q.carry_abs<.01).sum()),
            average_cash_weight=val((q.cash/q.nav).mean()),
            average_stock_weight=val((q.stock_value/q.nav).mean()),
            average_im_notional=val((q.future_actual/q.nav).mean()),
            mean_top_selected=val(q.selected_top.mean()),mean_top_traded=val(q.traded_top.mean()),
            mean_bottom_selected=val(q.selected_bottom.mean()),mean_bottom_traded=val(q.traded_bottom.mean()),
            peak_margin_weight=val((q.margin/q.nav).max()),
            excess_relative_compounded=val(np.prod((1.+q.account_ret)/(1.+q.index2000))-1.),
            account_drawdown=maxdd(q.account_ret),benchmark_drawdown=maxdd(q.index2000),
            base_fee_yuan=val(q.base_fee.sum()),model_impact_yuan=val(q.impact.sum()),
            delay_penalty_yuan=val(q.delay.sum()),max_daily_identity_error=val(q.identity.max()),
            max_unreleased_cash_funding=val(q.funding_error.max()))
    z=cards["normal_ex20"]
    numeric=(z["excess"]["hac95"][0]>0 and z["excess"]["ir"] is not None and z["excess"]["ir"]>=1
             and z["ex_im_basis"]["hac95"][0]>0 and z["pure_selection_trade"]["hac95"][0]>0)
    # E-clock transfer, no exchange event sequencing or live R-clock: do not
    # assert compliant real fills on a purely numeric pass.
    profiles[name]=dict(config=a,periods=cards,numeric_gate=bool(numeric),
        real_execution_verified=False,eligible_for_go=False,
        status="E_CLOCK_CONDITIONAL_ACCOUNT")
    daily.append(g)

daily=pd.concat(daily,ignore_index=True)
assert len(daily)==566*sum(a["family"]!="C" for a in arms.values())
daily.to_csv(out/"daily-ledgers.csv.gz",index=False,compression={"method":"gzip","mtime":0},encoding="utf-8")
for name in ("eta","reverse"):
    with (work/f"{name}-daily.csv").open("rb") as a, gzip.GzipFile(
        filename=str(out/f"{name}-daily.csv.gz"),mode="wb",mtime=0) as b:
        shutil.copyfileobj(a,b)
f.loc[f.family.eq("C")].to_csv(out/"borrow-relaxed-daily.csv.gz",index=False,
    compression={"method":"gzip","mtime":0},encoding="utf-8")
for name in ("w1-inputs.json","sources.json","input-audit.json","audit.resource","sim.resource"):
    shutil.copyfile(work/name,out/name)

# Paired lag sensitivities are already counted as two frozen candidates.
base=daily.loc[daily.arm.eq("A_1pct_pm")].set_index("date")
lag={}
for sec in (5,15):
    g=daily.loc[daily.arm.eq(f"A_1pct_pm_lag{sec}s")].set_index("date")
    assert g.index.equals(base.index)
    p=(g.account_ret-base.account_ret).rename("delta").reset_index()
    lag[str(sec)]={k:hac(stats(p,k).delta) for k in periods}

metrics=dict(schema="w1-three-engine-metrics-v1",decision="NO-GO",winning_architecture=None,
    numeric_pass_arms=[k for k,v in profiles.items() if v.get("numeric_gate")],
    reason="No compliant real execution proven; each account is an E-clock scenario with unverified intrawindow sequencing and Shanghai depth transfer. Numeric gates are separately recorded.",
    trial_count=len(arms),data_blind_months_opened=0,direct_doris_calls=0,
    step0_path=str(out/"step0_physical_audit.json"),step0_sha256=digest(out/"step0_physical_audit.json"),
    reverse_t0_significant=audit["reverse_t0_significant"],architecture_b_enabled=audit["architecture_b_enabled"],
    architecture_b_dev_frozen=audit["architecture_b_dev_frozen"],profiles=profiles,
    paired_latency_delta=lag,borrow_reference_status="PIT security/day eligibility absent; conditional relaxed capacity only. Not a valid C execution.",
    gate="ex20 HAC95 lower>0 and IR>=1, ex IM basis HAC95 lower>0, pure selection/trade HAC95 lower>0; actual execution evidence separately required",
    daily_schema=dict(path=str(out/"daily-ledgers.csv.gz"),rows=len(daily),
       key=["arm","date"],date_bounds=["2024-07-01","2026-10-30"],units="currency yuan; return/weights fraction; account and benchmarks arithmetic daily return",
       columns=list(daily.columns),consumer="W5; conditional scenarios, filter arm, preserve chronology; no actual execution promotion; if W5 rebuilds, use T5 inputs and frozen config, not simply add new alpha to NAV"))
dump(out/"metrics.json",metrics)
dump(out/"daily-schema.json",metrics["daily_schema"])

def pct(x):return f"{100*x:+.2f}%"
def bp(x):return f"{x:+.2f}"
def ci(r,unit="pct"):
    fn=pct if unit=="pct" else bp
    lo,hi=r["hac95"]
    return f"{fn(r['mean'])} [{fn(lo)}, {fn(hi)}]"
def ir(r):return f"{r['ir']:.2f}" if r["ir"] is not None else "缺"
lines=["# W1｜架构破局轨：物理体检与 12 组冻结洁净账簿","",
       "**结论：NO-GO（未签收实盘执行条件）。** "+
       ("有条件数值过线："+", ".join(metrics["numeric_pass_arms"])+"，但仍须两腿时序及盘口可成交性验证。" if metrics["numeric_pass_arms"]
        else "10 条 A/B 连续账户均未同时通过稳态数值门；两条 C 仅是资格放松的理论参考。"),"",
       "## 1. Step 0：先测物理上限，再锁架构","",
       "2024-06 原签收分钟清单有 19 个交易日、399 个股票分钟分片，但本地相关覆盖/分钟分片均为 0；不能连服务器补数。采用 ex-20d（464 日）主口径，完整 484 日并列。所有日收益为同日差值 ×242，HAC 为 5 阶 Bartlett Newey–West。","",
       "| N7 基线（1亿元） | 稳态464日 [HAC95%] | IR | 484日 [HAC95%] | IR |",
       "|---|---:|---:|---:|---:|"]
for key in ("joint_100m_200bp_im","joint_100m_500bp_im","joint_100m_200bp_cash",
            "sz_t7_200bp_im","sz_t7_500bp_im"):
    z=audit["baseline"]["n7"][key]
    x,y=z["normal_ex20"]["excess"],z["normal_484"]["excess"]
    lines.append(f"| {key} | {ci(x)} | {ir(x)} | {ci(y)} | {ir(y)} |")
lines.extend(["","深市 Top5+IM 的稳态总超额数值过线，但剥离整个 IM 后："+ci(audit["baseline"]["n7"]["sz_t7_500bp_im"]["normal_ex20"]["ex_im"])+"，不能单凭总超额晋级。",
              "","| N1 冻结基线 | 464日[HAC95%] | IR | 484日[HAC95%] | IR |","|---|---:|---:|---:|---:|"])
for key,z in audit["baseline"]["n1"].items():
    x,y=z["normal_ex20"]["excess"],z["normal_484"]["excess"]
    lines.append(f"| {key} | {ci(x)} | {ir(x)} | {ci(y)} | {ir(y)} |")
lines.extend(["","### 浓缩富集倍率","",
              "各市场分别排序，深市为老 G2 签收全池，沪市为 N3 已保留的 1,026 代码并集（不是完整沪市全场）。过去 20 个完整交易日的排名命中率于 T-1 截断；高流动只用滞后流动性名次。每月首个可用日冻结等权 K 个目标，日级重算版另存 JSON。没有用当日成交额或事后行业。","",
              "| 等权浓缩 | Top% | Dev-ex20 η | Seen η | 稳态 η | 稳态理论 U | 100m成对BBO容量上限 |",
              "|---|---:|---:|---:|---:|---:|---:|"])
for k,v in audit["eta"].items():
    if "_monthly_" not in k:continue
    z=v["normal_ex20"]
    lines.append(f"| {k.split('_')[0]} | {k[-1]} | {v['dev_ex20']['eta']:.3f} | {v['seen']['eta']:.3f} | {z['eta']:.3f} | {pct(z['u_theory'])} | {pct(z['u_pair_bbo_cap'])} |")
lines.extend(["",f"以 Dev-ex20 最大 η 冻结 `{audit['architecture_b_dev_frozen']}`，因此 B 启用；U 理论 = min(20%,η·p·80%)，成对 BBO 上限另计整手、双方报价覆盖、前20日容量与实际窗量，不是已经持有 K 股的连续实盘成交。","",
              "### Bottom 反向 T+0","",
              "09:35 卖真实可用 bid → 11:00/14:27 买真实可用 ask；一侧全窗无空秒、无交叉、无覆盖缺失且盘口量为正，真实另一侧为空仍可接受。按股日完全配对，扣卖5.9bp、买0.9bp，日期等权；下表为 bp，不年化。报价均为签收窗口均价（并非逐秒点价）。","",
              "| 联合签收池 Bottom | 窗 | Dev净赚[HAC] | Seen净赚[HAC] | 464日净赚[HAC] | 484日净赚[HAC] | 压力净赚[HAC] | 稳态配对覆盖 |",
              "|---|---|---:|---:|---:|---:|---:|---:|"])
for k,v in audit["reverse_t0"].items():
    if not k.startswith("signed_pool_joint"):continue
    a,window=k.rsplit("_",1)
    lines.append(f"| {a.split('_')[-1]} | {window} | {ci(v['dev'],'bp')} | {ci(v['seen'],'bp')} | {ci(v['normal_ex20'],'bp')} | {ci(v['normal_484'],'bp')} | {ci(v['stress'],'bp')} | {pct(v['normal_ex20']['coverage'])} |")
lines.extend(["",f"**reverse_t0_significant: {str(audit['reverse_t0_significant']).lower()}**。六个联合预设假设中，Dev Bonferroni 95% 下界>0、稳态下界>0且 Seen 均值>0 的组合：{', '.join(audit['reverse_significant_hypotheses'])}。各市场与中证2000成分池的同口径完整结果在 Step 0 JSON。W7 卖侧标签分支有统计依据，但压力中反向并不稳定，不能视为独立稳健 Alpha。","",
              "| 分市场 | Bottom | 退出 | Dev[HAC] | Seen[HAC] | 464日[HAC] | 484日[HAC] | 压力[HAC] | 稳态覆盖 |",
              "|---|---|---|---:|---:|---:|---:|---:|---:|"])
for k,v in audit["reverse_t0"].items():
    if not k.startswith(("signed_pool_SZ","signed_pool_SH")):continue
    _,_,market,bottom,window=k.split("_")
    lines.append(f"| {market} | {bottom} | {window} | {ci(v['dev'],'bp')} | {ci(v['seen'],'bp')} | {ci(v['normal_ex20'],'bp')} | {ci(v['normal_484'],'bp')} | {ci(v['stress'],'bp')} | {pct(v['normal_ex20']['coverage'])} |")
lines.extend(["","## 2. Step 1：冻结架构账户对照","",
              f"预登记 {len(arms)} 组；A 4种 p/退出窗＋2种固定尾盘延迟、B 4体量，同一 Dev 冻结 K/p，C 2个资格放松理论参考。资格未获证的 C 不记真实净值、不进入 Go 门。未使用 Seen 或压力挑参数。","",
              "A：100%现货目标、底仓中证2000等权、市场分开排名。在原有底仓真实旧股可卖库存内卖 Bottom，实际净回款后才买 Top；退出卖相同数量的 Top **旧股**（当日买入股不可卖），净回款及同周期余款再买回 Bottom。不得用未来卖款资助买单；关闭失败记结转并下一日优先修复。无固定现金垫，不等于账簿每日日终恰为零现金或零残留；未闭环用真实收盘估值，不能假定全部复原。","",
              "B：80%浓缩等权目标、20%现金/IM名义对冲；月首依 T-1 命中率锁定，日常底仓目标与交易实际成交分开。IM整数手、前日结算定目标、签收收盘成交代理及保证金、手续费和移仓成本，现金中锁定保证金不供现货。全部现货腿（含底仓调仓）叠加 T7 九个 Dev 日拟合的单秒五档可见量 P05（50万上限）、金额/ADV 冲击映射。沪市以深市映射作情景，不是沪市五档实测。","",
              "| 架构 | 464日净超额[HAC95%] | IR | 484日净超额[HAC95%] | IR | Dev | Seen | 压力 | 7月 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"])
for k,v in profiles.items():
    if v["config"]["family"]=="C":continue
    z=v["periods"];x,y=z["normal_ex20"]["excess"],z["normal_484"]["excess"]
    lines.append(f"| {k} | {ci(x)} | {ir(x)} | {ci(y)} | {ir(y)} | {pct(z['dev']['excess']['mean'])} | {pct(z['seen']['excess']['mean'])} | {pct(z['stress']['excess']['mean'])} | {pct(z['july_2026']['excess']['mean'])} |")
lines.extend(["","压力列为82日的日均超额乘242，可能低于-100%，不表示82日账户实际亏损超过本金。实际复合相对收益、账户及基准回撤见 metrics.json。","",
              "### 稳态收益拆账与容量","",
              "所有表内年化贡献以开盘净值为分母，U 为已闭环的正/反两腿入场名义金额之和（不是同一资金的单次规模），M 为其资金加权净赚。D 正号表示拖累。用直接对手价现金流计算，不将沪市缺失数值的中点拆成毛收益和价差。","",
              "| 架构 | U正/反 | M(bp) | 底仓偏离 | 日内纯交易 | D | CashDrag | IM净贡献 | 其中IM贴水/剩余 | 剥离贴水后[HAC95%] | 纯交易/选股[HAC95%] |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
for k,v in profiles.items():
    if v["config"]["family"]=="C":continue
    z=v["periods"]["normal_ex20"]
    lines.append(f"| {k} | {pct(z['u_long'])}/{pct(z['u_reverse'])} | {z['m_bp']:.2f} | {pct(z['bottom_annual'])} | {pct(z['direct_annual'])} | {pct(z['D_annual'])} | {pct(z['cash_drag_annual'])} | {pct(z['im_annual'])} | {pct(z['im_basis_annual'])} | {ci(z['ex_im_basis'])} | {ci(z['pure_selection_trade'])} |")
lines.extend(["","IM 剩余=IM净贡献减以前日实际持有名义乘中证1000同向涨跌（包含基差、结算差和成本），不能称全部可预测贴水。另存剥离所有 IM 损益的结果。","",
              "| B 体量 | 464日对中证2000 | 对中证1000 | 80/20混合 | 484日对中证2000 | 484日对中证1000 | 484日混合 | ex40敏感性 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"])
for k,v in profiles.items():
    if v["config"]["family"]!="B":continue
    z=v["periods"];x,y=z["normal_ex20"],z["normal_484"]
    lines.append(f"| {k} | {ci(x['excess'])} | {ci(x['excess_csi1000'])} | {ci(x['excess_mixed'])} | {ci(y['excess'])} | {ci(y['excess_csi1000'])} | {ci(y['excess_mixed'])} | {ci(z['normal_ex40']['excess'])} |")
lines.extend(["","B 的浓缩篮子第21个交易日才拥有此前20天命中历史；ex20仍含建仓过程，另列 ex40 冷启动敏感性，不能将空仓躲跌当成 Alpha。混合基准是中证2000签收等权与中证1000真实收盘涨跌的80/20固定混合，而非声称两指数同一股票池。","",
              "### 执行质量","",
              "| 架构 | 稳态平均持股 | 平均现金 | IM实际名义 | 未闭环绝对权重均值/峰值 | 完整闭环日数/464 | 平均入场Top成交股数/入选数 |",
              "|---|---:|---:|---:|---:|---:|---:|"])
for k,v in profiles.items():
    if v["config"]["family"]=="C":continue
    z=v["periods"]["normal_ex20"]
    lines.append(f"| {k} | {pct(z['average_stock_weight'])} | {pct(z['average_cash_weight'])} | {pct(z['average_im_notional'])} | {pct(z['carry_weight'])}/{pct(z['carry_peak'])} | {z['carry_zero_days']} | {z['mean_top_traded']:.1f}/{z['mean_top_selected']:.1f} |")
lines.extend(["","### 五至十五秒两腿延迟","",
              "T7 仅有交易所 E-clock 支持；Dev 9日的09:35 Top1买侧 drift，5秒为 "+str(round(arms["A_1pct_pm_lag5s"]["delay_bp"],3))+" bp，15秒为 "+str(round(arms["A_1pct_pm_lag15s"]["delay_bp"],3))+" bp。两次先卖后买的买侧均加该惩罚。尾盘 Bottom 买回延迟与沪市均无实测时钟映射，按相同惩罚搬用仅属敏感性，不称签收实盘。","",
              "| 延迟 | 464日相对0秒配对净超额 | 484日 | Seen | 压力 |","|---|---:|---:|---:|---:|"])
for sec,z in lag.items():
    lines.append(f"| {sec}s | {ci(z['normal_ex20'])} | {ci(z['normal_484'])} | {ci(z['seen'])} | {ci(z['stress'])} |")
lines.extend(["","### C：融券理论参考（真实两融约束缺证据）","",
              "N3 只留三个日期的资格列表条数和聚合探针，不含可核证的逐股逐日两融资质名单；N6 保留衍生指标而未交付资格名单。不能将未知券源当可借，因此严格资格实盘测算阻塞。下表放松资格为全签收可排名池、未保证名单合规，按 Bottom1 双边容量、10%/30%可得率的期望资金上限、100%保证金、不同日借费计算**条件增量**；不含保证金现金拖累，严禁用于晋级或当作整户净超额。","",
              "| 情景 | 平均保证金（万元） | 平均占本金 | 0bp条件年化 | 2.5bp | 5bp |",
              "|---|---:|---:|---:|---:|---:|"])
for k,v in profiles.items():
    if v["config"]["family"]!="C":continue
    z=v["periods"]["normal_ex20"]
    lines.append(f"| {k} | {z['mean_notional']/1e4:.2f} | {pct(z['mean_margin_fraction'])} | {ci(z['fee_sensitivity']['0bp'])} | {ci(z['fee_sensitivity']['2.5bp'])} | {ci(z['fee_sensitivity']['5bp'])} |")
lines.extend(["","## 3. 交付与验收","",
              f"所有 {len(arms)} 个冻结配置各 566 日，实际研发未用 Seen/压力拟合参数；原始数据日期不越 2026-10-30。0 Doris、0 服务器接触、0 盲测、控制面未写。账户每日现金流和净值恒等式最大误差 "+
              f"{daily.identity.max():.3g} 元，未到账资金使用最大误差 {daily.funding_error.max():.3g} 元。T5 方向/历史容量/整手/T+1 函数复用；N1 的签收 IM、T7 Dev 9日冲击拟合与 N3 投影方向状态复用。"+
              "计算主体为 C++，Python 只做已签 Arrow 输入适配、报表和独立核对。","",
              "W5 可读 daily-ledgers.csv.gz（A/B：arm/date 唯一、566日每臂）、daily-schema.json；此表为冻结条件情景，不应直接把新模型增量加在旧 NAV。配置 trial_design.json，Step0 物证 step0_physical_audit.json 及压缩逐日表；metrics.json 含所有分段完整数值。"])
(out/"report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
print(metrics["decision"],"numeric passes",metrics["numeric_pass_arms"],"rows",len(daily))
