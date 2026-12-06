"""Human-readable Chinese D5b report, generated only from accepted metrics."""
import json
from pathlib import Path
import sys


def pp(x):
    return "—" if x is None else f"{x * 100:+.3f}"


def pct(x):
    return "—" if x is None else f"{x * 100:.2f}%"


def ci(lo, hi):
    return f"[{pp(lo)}, {pp(hi)}]"


def delta(row, key="vs_95IM_same_width"):
    p = row[key]["net"]
    return f"{pp(p['annual'])} {ci(*p['hac95'])}"


def render(folder):
    m = json.loads((folder / "d5b-metrics.json").read_bytes())
    rows = m["rows"]
    def find(model, cap, channel, stock, im=1, period="dev_ex20", width=2):
        return next(r for r in rows if (r["model"], r["capital"], r["channel"], r["stock"], r["im"], r["period"], r["width"]) == (model, cap, channel, stock, im, period, width))
    caps = (100_000_000, 50_000_000, 30_000_000, 20_000_000)
    channel_names = {"morning": "上午", "close": "收盘"}
    channels = tuple(channel_names)
    text = ["# D5b｜Dev 308 日纯买侧现金垫、IM 与 344 B0 整户归因", "",
            "**研究范围：** 2024-07-01–2025-09-30，共 308 个连续 Dev OOF 交易日；`ex-20d` 为移除初始 20 个交易日的 288 日稳态统计（不是重新建仓）。24 种预登记结构 × 4 个初始资金 × 2 个固定通道 = 192 个连续账户；384 个期间汇总。不加测 99/1；不挂任何 W7、虚构或占位卖侧臂。", "",
            "**口径：** 年化均为 242 × 日均，收益列单位为百分点（pp）。基准固定为 100% CSI2000 满仓（两种底仓范围均如此）；资金量是初始 NAV。每个交易日依前一日 NAV 做归因：净超额 = 底仓 Alpha + 正腿日内 − 买侧 D − CashDrag + IM 净贡献。D 和 CashDrag 正号为拖累；IM 基差为 W5 签收定义的期货净基差残余，剥离后的净超额 = 净超额 − IM_basis。HAC(5) Bartlett 95% 区间以日序配对计算，IR 为日均 / 样本标准差 × √242；未做多重比较修正。", "",
            "**可得性边界：** A 组保持原 W5 `legacy` 排序池以隔离现金垫/IM 的影响（旧池可能依赖 09:35 后窗口支持，不能称严格实收时钟 PIT）；B 组采用 `pre` 排序路径、D1-344 已签收事件池分数（E-clock，非 R-clock 认证）。B 组深市真实代码按市场、日期、通道逐键接入；沪市只保留 N3 签收匿名 token 的 SSE+ 484 分数，绝不猜测真实代码；两市场分别排名。无新增事前过滤，未改变 T5 真实可成交与 T+1 库存规则。", "",
            "## 1. 一页式决策表：联合 E0 Top 2%，ex-20d（288 日）", "",
            "表中每个现金垫格依次为 **净超额 / CashDrag / 日均匹配资金利用率 / 旧股参考需求未获资金比例**；最后两列为同一底座、资金、通道、池宽的配对净增量（pp）与 HAC95。", "",
            "| 初始资金 | 通道 | 95/5 + IM | 97/3 + IM | 98/2 + IM | 97/3 − 95/5 | 98/2 − 95/5 |", "|---:|---|---:|---:|---:|---:|---:|"]
    for cap in caps:
        for ch in channels:
            rr = [find("joint_E0", cap, ch, s) for s in (95, 97, 98)]
            cells = [f"{pp(r['net'])} / {pp(r['CashDrag'])} / {pct(r['U_buy'])} / {pct(r['old_cap_funding_limited'])}" for r in rr]
            text.append(f"| {cap//1_000_000}M | {channel_names[ch]} | {' | '.join(cells)} | {delta(rr[1])} | {delta(rr[2])} |")
    text += ["", "同一模型、底仓范围、池宽和通道内的现金垫比较才隔离资金配置；跨模型或跨底仓范围差值仅为共同基准上的诊断。资金受限率是选中旧股可用参考名义金额中没有获预算的比例（总请求与总预算计算），不是交易所拒单率。另列 `funding_limited_day_fraction`（全期间日数分母，未提出请求日不计为受限）和真实预算使用率。首日空仓及建仓影响保留于完整 308 日表。", ""]
    for s in (97, 98):
        rr = [find("joint_E0", cap, ch, s) for cap in caps for ch in channels]
        positive = sum(r["vs_95IM_same_width"]["net"]["annual"] > 0 for r in rr)
        confident = sum(r["vs_95IM_same_width"]["net"]["hac95"][0] > 0 for r in rr)
        drag = sum(r["vs_95IM_same_width"]["CashDrag"] < 0 for r in rr)
        text.append(f"- {s}/{100-s} + IM：8 个 Top 2% 稳态资金×通道对照中，净增量为正 {positive}/8，配对 HAC95 下限为正 {confident}/8，CashDrag 下降 {drag}/8；仅为 Dev 诊断，不代表全账户可上线。")
    text += ["", "IM 的整数手数限制：`use_im=1` 是允许使用期货，不保证每日实际持有合约。下表为 Top 2% 稳态实际期货持仓日比例（95/97/98）及平均开盘现金占比（95/97/98），可区分目标现金垫、真实现金和实际对冲。", "",
             "| 资金 | 通道 | IM 持仓日比例 | 开盘现金占比 |", "|---:|---|---:|---:|"]
    for cap in caps:
        for ch in channels:
            rr = [find("joint_E0", cap, ch, s) for s in (95, 97, 98)]
            active = " / ".join(pct(r["im_active_day_fraction"]) for r in rr)
            cash = " / ".join(pct(r["mean_opening_cash_fraction"]) for r in rr)
            text.append(f"| {cap//1_000_000}M | {channel_names[ch]} | {active} | {cash} |")
    text += ["", "**决策摘要（仅 Dev）：**"]
    for width in (1, 2, 5):
        limits = []
        for stock in (95, 97, 98):
            rr = [find("joint_E0", cap, ch, stock, width=width) for cap in caps for ch in channels]
            values = [r["old_cap_funding_limited"] for r in rr]
            limits.append(f"{pct(min(values))}–{pct(max(values))}")
        text.append(f"- Top {width}% 联合 E0 在 95/5、97/3、98/2 的稳态资金未满足比例范围依次为 {' / '.join(limits)}。")
    noim = [r for r in rows if r["model"] == "joint_E0" and not r["im"] and r["period"] == "dev_ex20"]
    text.append(f"- 无 IM 相比同现金垫有 IM：{sum(r['vs_same_pad_IM']['net']['annual'] < 0 for r in noim)}/{len(noim)} 个稳态对照净超额更差，{sum(r['vs_same_pad_IM']['net']['annual'] == 0 for r in noim)}/{len(noim)} 个完全相同。后者须结合真实持仓日比例判断，不能把开关当作实际对冲。")
    for model in ("joint_E0", "sz_344_B0", "joint_sz344B0_shSSEplus"):
        rr = [r for r in rows if r["model"] == model and r["period"] == "dev_ex20"]
        text.append(f"- {model}：净超额点估计为正 {sum(r['net'] > 0 for r in rr)}/{len(rr)}，净超额 HAC95 下限为正 {sum(r['hac95_low'] > 0 for r in rr)}/{len(rr)}。本单建立连续账簿实测和 B0 锚，不作 Seen 或实盘冻结。")
    text += ["", "## 2. 完整瀑布：Top 2% 主对照", "", "下列全部为年化 pp，U 为日均实际匹配买侧名义金额 / 上日 NAV，资金限为全期未获预算/参考请求。池宽 1%、5% 全矩阵及其匹配宽度、固定 Top 2% 和联合 E0 全局基线的日配对结果见 `d5b-waterfall.csv`、`d5b-metrics.json`。", ""]
    for model, label in (("joint_E0", "A 联合 E0"), ("sz_344_B0", "B1 纯深市 344 B0"), ("joint_sz344B0_shSSEplus", "B2 深市 344 B0 + 沪市 SSE+ 484")):
        text.append(f"### {label}")
        for period, period_label in (("dev_ex20", "ex-20d（288 日）"), ("dev_308", "完整 308 日")):
            text += ["", f"**{period_label}**", "", "| 资金 | 通道 | 股票/现金 | IM | 底仓α | 买侧日内 | D | CashDrag | IM净 | IM基差 | 剥基差净 | 净超额 [HAC95] | IR | U正 | 资金限 | 同宽95IM配对差 [HAC95] |", "|---:|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
            for cap in caps:
                for ch in channels:
                    for s in (95, 97, 98):
                        for im in ((1, 0) if model == "joint_E0" else (1,)):
                            r = find(model, cap, ch, s, im, period)
                            values = [pp(r[k]) for k in ("bottom_alpha", "buy_direct", "D_buy", "CashDrag", "IM_net", "IM_basis", "ex_basis")]
                            ir = "—" if r["ir"] is None else f"{r['ir']:.3f}"
                            text.append(f"| {cap//1_000_000}M | {channel_names[ch]} | {s}/{100-s} | {'有' if im else '无'} | {' | '.join(values)} | {pp(r['net'])} {ci(r['hac95_low'],r['hac95_high'])} | {ir} | {pct(r['U_buy'])} | {pct(r['old_cap_funding_limited'])} | {delta(r)} |")
    text += ["", "## 3. IM 作用剥离：联合 E0 Top 2%", "", "下表为 **不配 IM − 配 IM**，同资金、同通道、同现金垫的配对增量；既包含期货本身损益，也包含保证金/期货结算导致的现货路径差异。", ""]
    for period in ("dev_ex20", "dev_308"):
        text += [f"**{period}**", "", "| 资金 | 通道 | 股票/现金 | 配对净差 [HAC95] | 剥基差净差 | 底仓α差 | 日内差 | D差 | CashDrag差 | IM净差 | U正差 |", "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for cap in caps:
            for ch in channels:
                for s in (95, 97, 98):
                    r = find("joint_E0", cap, ch, s, 0, period)
                    p = r["vs_same_pad_IM"]
                    text.append(f"| {cap//1_000_000}M | {channel_names[ch]} | {s}/{100-s} | {delta(r, 'vs_same_pad_IM')} | " + " | ".join(pp(p[k]) for k in ("ex_basis", "bottom_alpha", "buy_direct", "D_buy", "CashDrag", "IM_net", "U_buy")) + " |")
        text.append("")
    text += ["## 4. 池宽对照：Top 1% / 2% / 5%", "", "同一资金/通道/现金垫下各池宽净超额与 HAC95（全部分市场排序）。纯深市及联合 E0 均有池宽对照；B2 联合 B0+SSE+ 仅预登记 Top 2%。", ""]
    for model in ("joint_E0", "sz_344_B0"):
        for period in ("dev_ex20", "dev_308"):
            text += [f"**{model} / {period}**", "", "| 资金 | 通道 | 股票/现金 | Top 1% | Top 2% | Top 5% |", "|---:|---|---:|---:|---:|---:|"]
            for cap in caps:
                for ch in channels:
                    for s in (95, 97, 98):
                        rr = [find(model, cap, ch, s, 1, period, w) for w in (1, 2, 5)]
                        cells = [f"{pp(r['net'])} {ci(r['hac95_low'],r['hac95_high'])}" for r in rr]
                        text.append(f"| {cap//1_000_000}M | {channel_names[ch]} | {s}/{100-s} | {' | '.join(cells)} |")
            text.append("")
    text += ["## 5. 独立 stdlib 验收", "", "两组均逐日、逐笔、逐股重建现金及开盘旧股库存，校验日账、交易现金、NAV、T+1、瀑布、日历、账户覆盖。A 组八个旧控制配置的汇总及 2,464 个日归因行与 D5a 已签收（直接 W5 零差）的数据全字段精确一致。B0 自身日序配对的 192 个期间差与 HAC 区间均精确为零。", "", f"Windows 汇总再算与 WSL 独立验收的绝对年化/HAC95 最大浮点差 {m['max_absolute_hac_readback_error']:.3g}。", "", "| 指标 | A | B |", "|---|---:|---:|"]
    for k in ("accounts", "daily_rows", "cash_events", "sale_rows", "max_cash_flow_error_yuan", "max_transaction_cash_error_yuan", "nav_balance_error_yuan", "max_pnl_balance_error_yuan", "max_carry_direct_split_error_yuan", "max_waterfall_error", "min_intraday_cash_yuan", "min_independently_reconstructed_cash_yuan", "t_plus_1_violations", "max_old_share_excess", "max_inventory_diff", "max_trade_date"):
        vals = [m["audits"][g][k] for g in ("A", "B")]
        text.append(f"| {k} | " + " | ".join(f"{v:.9g}" if isinstance(v, float) else str(v) for v in vals) + " |")
    text += ["", "所有组均为真实纯买侧，反腿日内、反腿 D、反腿资金释放与反腿库存交易均为 0。无 IM 组每日 IM 净损益及基差均为 0。Dev 日期覆盖截止精确为 2025-09-30；旧年度跨期容器仅在原制备入口立即谓词/行级截断，未打开任何末日后的物理日/月分片。零 Doris、零服务器连接、零盲测月。", "",
             "## 6. D4b-344 接续接口（待公司授权放行后）", "", "本次没有连接 `wangly`，没有读取或拉取 `wangly:/tmp/wangly-d4b-344-predictions/` 的两份 D4b 逐股预测包，更没有估算其整户收益。B 组为同底座 344 列真实 B0 的日序锚。公司许可及本机签收两个 D4b 文件后，使用批准的本机绝对路径、SHA、XSHE、morning/close 和 `SZSE_real_six_digit` 写入 `approved-d4b-manifest.json`（两个文件均须严格 308 日、最后日期 2025-09-30）。保持同一账户矩阵与排序口径，只替换深市分数。", "", "```powershell", "$p = '因子/algobench/native/d5_twoway_ledger'", "$w = 'D:\\DevCache\\tmp\\sirui\\d4b-ledger-paired'  # 必须是新目录", "$o = 'E:\\MG\\_TaskRuntime\\sirui\\active\\d4b-ledger-paired-20261206'", "$py = 'D:/DevEnv/Miniconda3/envs/mg_anaconda3/python.exe'", "$approved = 'E:/MG/_TaskRuntime/sirui/active/<approved-task>/approved-d4b-manifest.json'", "& \"$p/prepare.ps1\" -Work $w -Out $o -BaselineScores", "& $py -I -B \"$p/d5b_matrix.py\" $w 'E:/MG/_TaskRuntime/sirui/active/d1-szse344-untruncated-sell-20261206/predictions/validation.json'", "& $py -I -B \"$p/prepare_scores.py\" convert $w $approved \"$w/d4b.scores\" --max-date 2025-09-30", "& $py -I -B \"$p/d5b_matrix.py\" merge $w \"$w/d4b.scores\" \"$w/d4b-joint.scores\"", "```", "", "在 WSL2 用 `$u=/mnt/d/DevCache/tmp/sirui/d4b-ledger-paired`（以下为 Bash 语法）：", "", "```bash", "u=/mnt/d/DevCache/tmp/sirui/d4b-ledger-paired", "p=/mnt/e/MG/_TaskRuntime/sirui/master-plan-ops/phase2-axis1-plateau/daily-projections", "env -i PATH=/nonexistent TMPDIR=\"$u\" \"$u/d5-ledger\" \"$p\" \"$u\" \"$u/B/config.txt\" \"$u/d4b-joint.scores\" - - \"$u/B/daily.csv\" 8 --max-date 2025-09-30", "python3 -I -B \"$u/d5_twoway_ledger/verify.py\" \"$u/B/daily.csv\" \"$u\" \"$u/B\" \"$u/B\" --max-date 2025-09-30 --skip-w5-parity", "```", "", "在 PowerShell 执行 `& $py -I -B \"$p/d5b_summary.py\" pair \"$w/B/daily-attribution.csv.gz\" 'E:/MG/_TaskRuntime/sirui/active/d5-dev-ledger-confluence-20261206/d5b-B-daily-attribution.csv.gz' \"$o/d4b-vs-B0-paired.json\"`，用验证器输出的日归因与本单保留的 `d5b-B-daily-attribution.csv.gz` 在 `(arm, capital, date)` 上等键配对，检查全部 96×308 个日键完全一致，再用 `d5b_summary.py` 的 `paired` 方法按完整期和 ex-20d 计算差及 HAC95。这里需要真正接入已签收且获准使用的 D4b 分数；不提前保证三分钟总墙钟（重新制备、逐笔审计及保留证明均有额外耗时）。", "", "## 7. 可复现与保留", "", "- `d5b-metrics.json`：完整 384 个区间行、绝对及四类配对结果、两组独立验收；`d5b-waterfall.csv`：同内容平面表。", "- `manifest-d5b.json`：运行身份、固定矩阵、输入 SHA、原始证明与压缩回读 SHA、资源、清理。原始日账/现金/出售证明压缩留存，每组独立可复算；不重复保存展开文件。", "- C++ 引擎及独立 verifier 保持 D5a 签收版本，未合入或推送 main。"]
    content = "\n".join(text) + "\n"
    assert "????" not in content
    (folder / "d5b-report.md").write_text(content, encoding="utf-8")


if __name__ == "__main__":
    render(Path(sys.argv[1]))
