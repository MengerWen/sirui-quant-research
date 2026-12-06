"""Finalize W5 after independent verification, code commit and scoped cleanup."""
from pathlib import Path
from hashlib import file_digest
from datetime import datetime,timezone
import json,sys
o=Path(sys.argv[1]);commit=sys.argv[2]
def rd(p):return json.loads((o/p).read_bytes())
def sha(p):
    with p.open("rb") as f:return file_digest(f,"sha256").hexdigest()
def write(p,obj):(o/p).write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")
m=rd("metrics.json");v=rd("verification.json");cl=rd("cleanup.json")
assert v["passed"] and cl["windows_scratch_absent"] and cl["wsl_scratch_absent"]
assert sha(o/"daily-ledgers.csv.gz")==v["daily_sha256"] and sha(o/"sale-audit.csv.gz")==v["sale_sha256"]
profiles=m["profiles"]
D=rd("trial_design.json")
names=[a["name"] for a in D["arms"]]
def p(name,period="normal_ex20",cap=100):return profiles[f"{name}_{cap}m"]["periods"][period]
def pct(x):return f"{x*100:+.2f}%"
def ci(z):return pct(z["mean"])+f" [{pct(z['hac95'][0])}, {pct(z['hac95'][1])}]"
def waterfall(z):return " | ".join(pct(z[f]) for f in ("bottom_annual","direct_annual","im_annual","im_basis_annual","D_annual","cash_drag_annual"))
q0=p("joint_E0_am");q1=p("joint_E2_am");qk=p("sz_K500");q3=p("sz_K300");q70=p("sz_dual70");q50=p("sz_dual50")
delta=m["paired"]
intro=[
"1. **等权基准仍接近零超额。** 1亿元联合 E0 上午稳态 "+ci(q0["excess"])+f"，IR {q0['excess']['ir']:.2f}；完整484日 {pct(p('joint_E0_am','normal_484')['excess']['mean'])}，前20日空仓/建仓明显抬高完整期读数。相同N7签收基准日收益已精确对齐，T7条件回放并非原一档NAV复刻。",
"2. **外部因子增量小且不能晋级。** 联合上午 E2 相对 E0 "+ci(delta["joint_E2_am-joint_E0_am_100m"]["normal_ex20"]["account_ret"])+
"；尾盘 E1 相对 E0 "+ci(delta["joint_E1_pm-joint_E0_pm_100m"]["normal_ex20"]["account_ret"])+"；同一日历配对虽有微弱正下界，但整个账户净超额下界为负，压力负增量，W2仍是诊断PIT。",
f"3. **同仓低η确实压缩日内交易。** K500目标η={qk['eta_target']:.3f}，实际旧股η={qk['eta_old']:.3f}，U仅{pct(qk['u'])}，底仓偏离{pct(qk['bottom_annual'])}，整户{ci(qk['excess'])}；K300 U={pct(q3['u'])}，整户{ci(q3['excess'])}。K500 7月复合相对{pct(p('sz_K500','july_2026')['relative_compound'])}，防守仍在但实际成仓率低、现金踏空高。",
f"4. **双袖套能恢复库存富集，不能同时保住防守。** 70/30旧股η={q70['eta_old']:.3f}、U={pct(q70['u'])}，稳态 {ci(q70['excess'])}；50/50 η={q50['eta_old']:.3f}、U={pct(q50['u'])}，稳态 {ci(q50['excess'])}。两者7月复合相对分别{pct(p('sz_dual70','july_2026')['relative_compound'])}/{pct(p('sz_dual50','july_2026')['relative_compound'])}，hit袖套在7月的年化底仓偏离{pct(p('sz_dual70','july_2026')['trading_base_alpha_annual'])}/{pct(p('sz_dual50','july_2026')['trading_base_alpha_annual'])}抵消了smart底仓防守。没有合流破墙。",
]
report=(o/"report.md").read_text(encoding="utf-8")
assert "## 7. " not in report
report=report.replace("## 口径与冻结","## 读数结论\n\n"+"\n\n".join(intro)+"\n\n## 口径与冻结",1)
more=["","## 7. W2 逐段配对瀑布（1亿元，年化）","",
      "| 比较 | 段 | 整户净变化[HAC95%] | 底仓变化 | 日内变化 | IM变化 | 其中贴水残余 | D变化 | CashDrag变化 |",
      "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
for a in ("joint_E2_am-joint_E0_am","joint_E1_pm-joint_E0_pm","sz_E2_am-sz_E0_am"):
    for period in ("normal_ex20","normal_484","seen","stress","july_2026"):
        z=delta[a+"_100m"][period]
        more.append(f"| {a} | {period} | {ci(z['account_ret'])} | "+" | ".join(pct(z[x]["mean"]) for x in ("bottom_alpha","direct_alpha","im_net","im_basis","D","cash_drag"))+" |")
more.extend(["","## 8. 484日跨基准与实际风险（1亿元）","",
    "| 结构 | CSI2000 | CSI1000 | 混合 | SZ等权 | SZ混合 | IR | TE | 绝对MDD | 相对MDD |",
    "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
for name in names:
    z=p(name,"normal_484")
    more.append(f"| {name} | "+" | ".join(pct(z[x]["mean"]) for x in ("excess","excess_csi1000","excess_mixed","excess_sz2000","excess_mixed_sz"))+
                f" | {z['excess']['ir']:.2f} | {pct(z['excess']['te'])} | {pct(z['account_mdd'])} | {pct(z['relative_mdd'])} |")
e=v["max_errors"]
more.extend(["","## 9. 独立回读和工程签收","",
    f"- 账簿 {v['accounts']} 户、{v['daily_rows']:,} 行；独立逐股日卖出审计 {v['sale_rows']:,} 行（其中当日有买且有卖 {v['same_day_bought_and_sold_stock_days']:,} 行、双袖套 {v['dual_sale_rows']:,} 行）。开盘经济股数对当日卖出最大浮点误差 {e['sale_old']:.3g}、聪明/日内袖套分别 {e['sale_smart']:.3g}/{e['sale_trading']:.3g}，没有实际超卖。",
    f"- 现金/NAV恒等式最大误差 {max(e['cash_flow'],e['nav_pnl']):.3g} 元，资金未到账使用 {e['funding']} 元，保证金缺口 {e['margin_shortfall']} 元；归因最大误差 {e['waterfall']:.3g}，HAC/IR/TE 最大差 {e['HAC_IR_TE']:.3g}，配对指标最大差 {e['paired_HAC_IR_TE']:.3g}。基准对拍 {e['N7_benchmark']:.3g}。",
    f"- W1输入T7/IM/SSE来源文件和566日逐日方向支持签名都与W1保留源字节相同（w1-inputs.json、sources.json）。附加归因确定性复验 {v['attribution_replay_parity']['common_columns']} 个旧字段全相等，卖出审计原始SHA相等。",
    "- 本地WSL2 C++ GCC12；30日Dev冒烟40.65s，首次566日40户51.24s，归因复验49.56s；峰值1,793,728KiB，无swap；8核租约下有效核0.57，主要是输入IO/审计输出，未扩大并发。Python仅Arrow适配、报表、独立验证。保留3个资源文件。",
    f"- 本地短命分支 t3/w5-three-engine-confluence @ {commit}。无push、无main合并、无服务器接触。D/WSL私有临时区已核验删除 {cl['files']:,} 文件、{cl['bytes']:,} 逻辑字节。E盘签收产物保留，_control 未写。"])
report+="\n".join(more)+"\n"
assert "????" not in report and "\ufffd" not in report
(o/"report.md").write_text(report,encoding="utf-8")
# Callback first, before any delivery.
cb=["[TASK_DONE] W5","业务完成，NO_GO；40户无数值门通过，W1/W2/W3/W6a均NO_GO；诊断组合不能实盘晋级。",
    "10个冻结结构×20/30/50/100M四个固定容量点=40本独立566日账户；容量情景不参与挑参；同结构归因复验55旧字段逐值相等、卖出审计SHA相等。trial_count=10; actual_continuous_accounts=40; data_blind_months_opened=0; direct_doris_calls=0; server_connections=0。",
    "核心1亿元瀑布：每行 净超额[HAC95%] IR | 底仓Alpha | 日内纯交易Alpha | IM净贡献 | 其中贴水残余 | D | CashDrag。年化；D/CashDrag正号为拖累。"]
for period in ("normal_ex20","normal_484"):
    cb.append(("464主口径" if period=="normal_ex20" else "484日完整口径")+":")
    for name in names:
        z=p(name,period)
        cb.append(f"{name}: {ci(z['excess'])} IR={z['excess']['ir']:.2f} | {waterfall(z)}")
cb.append("四体量容量曲线：顺序20/30/50/100M，各格464年化/484年化；七月为100M相对复合；1亿元464对CSI1000/混合基准：")
for name in names:
    cb.append(name+": "+"; ".join(pct(p(name,cap=c)["excess"]["mean"])+"/"+pct(p(name,"normal_484",c)["excess"]["mean"]) for c in (20,30,50,100))+
        f"; July {pct(p(name,'july_2026')['relative_compound'])}; CSI1000/Mix {pct(p(name)['excess_csi1000']['mean'])}/{pct(p(name)['excess_mixed']['mean'])}")
cb.extend([
    "层1 N7已签基准：100M联合Top2/IM原一档 464 +0.42%[-0.72,+1.56]，484 +2.16%[-2.51,+6.82]；W5基准日期日收益对拍最大差6.66e-16，新增T7/连续资金限制条件不同，不称NAV复刻。",
    "层2 Dev冻结上午E2、尾盘E1；联合E2−E0 464 "+ci(delta["joint_E2_am-joint_E0_am_100m"]["normal_ex20"]["account_ret"])+"，E1−E0 "+ci(delta["joint_E1_pm-joint_E0_pm_100m"]["normal_ex20"]["account_ret"])+"，深市E2−E0 "+ci(delta["sz_E2_am-sz_E0_am_100m"]["normal_ex20"]["account_ret"])+"；压力均负增量。各段每项归因见report/metrics。",
    f"层3 深市真实键K500/K300权重全匹配155,873/91,727条；1亿元实际旧股eta {qk['eta_old']:.3f}/{q3['eta_old']:.3f}；目标eta {qk['eta_target']:.3f}/{q3['eta_target']:.3f}；U {pct(qk['u'])}/{pct(q3['u'])}，实际聪明底仓偏离{pct(qk['bottom_annual'])}/{pct(q3['bottom_annual'])}。原W1 -5.77%为20M联合hit300底仓，100M为-4.91%，100M U +0.96%；目标数量eta 5.082（不等于实际旧股富集）。原W3全市场K500独立20bp 464 +2.07%、484 +2.75%、7月+11.84%、压力+17.57%复合相对，不与深市80%实际账盲拼。",
    f"层4 双袖套70/30、50/50旧股eta={q70['eta_old']:.3f}/{q50['eta_old']:.3f}，U={pct(q70['u'])}/{pct(q50['u'])}、日内纯交易{pct(q70['direct_annual'])}/{pct(q50['direct_annual'])}；但7月相对复合{pct(p('sz_dual70','july_2026')['relative_compound'])}/{pct(p('sz_dual50','july_2026')['relative_compound'])}。1亿元70/30七月smart底仓年化+22.77%、hit底仓-53.30%，50/50 +16.83%/-88.98%；实现物理分仓、高eta恢复，却不能兼顾防守。实际平均现货+IM名义{pct(q70['mean_beta'])}/{pct(q50['mean_beta'])}，同户现金及保证金守恒。",
    "口径边界：N3沪市匿名token从未跨接W3 XSHG；深市同仓和双袖套只用真实SZ键；全市场W3另独立核算。10结构上限下无独立深市尾盘整户及纯深市hit300控制（联合尾盘有深市成交分拆，双袖套提供同账户两底仓分拆）；不得把联合W1和深市W3净值差称严格因果替换。T7仅9 Dev E-clock条件冲击，沪市使用深市映射，无R-clock或沪市五档实盘证明。",
    f"独立回读：22,640日账行、3,908,401逐股日卖出记录（493,732同日买卖记录），HAC/IR/TE最大{e['HAC_IR_TE']:.3g}，配对最大{e['paired_HAC_IR_TE']:.3g}；资金/NAV最大{max(e['cash_flow'],e['nav_pnl']):.3g}元，未到账资金0元，保证金缺口0元，T+1逐股开盘旧股超卖误差≤{e['sale_old']:.3g}经济股（浮点舍入），双袖套逐股独立旧股审计无超卖。",
    "原生主跑51.24s/复验49.56s，峰值1,793,728KiB，无swap，8核租约、I/O主导有效核0.57。W1输入来源文件SHA逐字节相同。",
    f"产物：{o.as_posix()}/report.md, metrics.json, manifest.json, daily-ledgers.csv.gz, daily-schema.json, sale-audit.csv.gz, trial_design.json, verification.json, callback.txt。",
    f"自净：D任务热区{cl['files']}文件/{cl['bytes']}逻辑字节，Windows+WSL均不存在；保留E签收产物、本地短命分支 t3/w5-three-engine-confluence @ {commit}。0 push、0 main合并、0服务器接触、_control只读。",
])
(o/"callback.txt").write_text("\n".join(cb)+"\n",encoding="utf-8")
art={}
for f in sorted(o.iterdir()):
    if f.is_file() and f.name not in ("manifest.json","callback-delivery.json"):
        art[f.name]=dict(bytes=f.stat().st_size,sha256=sha(f))
manifest=dict(schema="w5-confluence-manifest-v1",owner_task="W5",wave="day-20261205-three-engine-breakthrough",
    status="COMPLETED_DIAGNOSTIC_NO_GO",decision="NO_GO",git_branch="t3/w5-three-engine-confluence",git_sha=commit,
    base_sha="bebb1adafa66a679d12f7e5b216bb34c9cbd2d79",reused_w1_sha="470719d88df8fd2e3890db78dde0dfd83aefb5f0",
    trial_count=10,actual_continuous_accounts=40,trial_count_basis=m["trial_count_basis"],data_blind_months_opened=0,
    direct_doris_calls=0,server_connections=0,local_commit=True,pushed=False,main_merged=False,server_synced=False,
    run_status="local_WSL2_566_day_replay_and_attribution_verification_complete",upstream_w1_inputs_exact=True,
    upstream_w1_source_manifest_exact=True,verification=v,cleanup=cl,artifact_bytes=sum(x["bytes"] for x in art.values()),
    artifacts=art,created_at=datetime.now(timezone.utc).isoformat(),retention="signed local diagnostics for wave orchestrator; do not delete until consumer release")
write("manifest.json",manifest)
print("sealed",len(art),"artifacts",manifest["artifact_bytes"],"bytes; callback",len((o/"callback.txt").read_bytes()),"bytes")
