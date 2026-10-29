"""从已回读的汇总与回执生成本轮报告，不重算研究指标。"""
from pathlib import Path
import json
import math

import pandas as pd

HERE = Path(__file__).resolve().parent
REPORT = HERE.parent / "2026-10-29-signal-horizon-followup.md"
TIMES = ("09:45", "10:05", "10:35", "11:29", "close")
LABELS = {"09:45": "10分钟", "10:05": "30分钟", "10:35": "60分钟", "11:29": "11:29", "close": "收盘"}
SCORING = {"original": "原分数", "residual": "残差", "fitted": "拟合值"}


def number(value, places=4):
    return f"{value:.{places}f}" if pd.notna(value) and math.isfinite(float(value)) else "—"


def table(columns, rows):
    return "\n".join(["| " + " | ".join(map(str, columns)) + " |", "|" + "---|" * len(columns)] +
                      ["| " + " | ".join(map(str, row)) + " |" for row in rows]) + "\n"


def stats(frame, metric):
    row = frame.loc[frame["metric"].eq(metric)].iloc[0]
    return " / ".join(number(row[c], 6 if metric == "IC" and c != "t" else 4) for c in ("mean", "std", "t"))


def render():
    previous = REPORT.read_text(encoding="utf-8")
    retained = previous[previous.index("## 新增部分的复用评核"):].split("\n## 数据身份与验收")[0].rstrip()
    summaries, results = {}, {}
    lines = ["# 深市信号周期补充测量", ""]
    for variant in ("n1a", "n1b"):
        path = HERE / f"{variant}-summary.csv"
        if not path.exists():
            lines += ["N1b：行业取数与测量安排在 2026-10-29 北京时间 15:00 后执行。当前没有 N1b 数值，不据此视作行业数据不可用。", ""]
            continue
        data = pd.read_csv(path)
        summaries[variant] = data
        result = results[variant] = json.loads((HERE / f"{variant}.json").read_text())
        a = data.loc[data["metric"].eq("A")].pivot(index=["q", "exit"], columns="scoring", values="mean")
        rows = []
        for q in (.05, .1, .2):
            ratios = [a.loc[(q, h), "residual"] / a.loc[(q, h), "original"] for h in TIMES]
            rows.append([f"{q:.0%}"] + [number(x, 6) for x in ratios])
        lines += [f"**{variant.upper()}：残差 A ÷ 同池原分数 A**（先按天汇总 A，再求两者均值之比）：", "",
                  table(["q"] + [LABELS[h] for h in TIMES], rows), "",
                  f"**{variant.upper()}：拟合值 A（bp）**：", "",
                  table(["q"] + [LABELS[h] for h in TIMES], [[f"{q:.0%}"] + [number(a.loc[(q, h), "fitted"]) for h in TIMES] for q in (.05, .1, .2)]), "",
                  f"逐日回归 R² 均值 **{result['r2_mean']:.6f}**；残差与原分数秩逐日 Pearson 相关的均值 **{result['residual_original_rank_correlation_mean']:.6f}**。", ""]
    lines += ["N2：C3 前一日涨跌、C5 开盘成交额比的高档减低档在两半全部为正；M1 开盘大盘涨跌的高档减低档在两半全部为负。C2 主板减创业板在前半全部为正、后半全部为负。C1 流通市值在 10 分钟和收盘同号（均为负），30、60 分钟异号；C4 开盘跳空仅 10 分钟同号（均为负），其余异号。两种 q 的结论相同。48 格中同号 30 格，异号 18 格。", "",
        "N1a 的收盘比值较 10 分钟低：q=5%、10%、20% 分别下降约 1.79、3.95、5.38 个百分点，60 分钟时下降更多；比值随周期的变化并不单调。拟合值打分的 A 从 10 分钟到收盘明显增大。这里只描述既定控制变量与收益的关系，不作因果归因，也不把分组结果直接当交易规则。", "",
        "原分数、残差、拟合值都在同一完整样本股票池上评估。百分位秩为平均秩 ÷ N − 0.5，含截距逐日最小二乘；连续特征均在剔除缺失后的 N1 股票池内取秩，板块为创业板=1、主板=0。行业哑变量采用全期固定参考类别，预测、收益、方向剔除与价格口径沿用主测量。每笔定义为剔除不可交易方向后的集合均值；双边 A=(L+S)/2，与邹哥的原始口径可能不同。", "",
        "## N1 全部时点", "",
        "下表的单元格顺序均为“逐日均值 / 逐日样本标准差 / t 值”，L、S、A 的前两项单位为 bp，RankIC 无量纲。t=均值÷样本标准差×√天数，按天等权；n 顺序为 L/S/A/IC。13:00 使用 13:01 根，主测量显示该根越界率较高（3.2087%），仍只作诊断。", ""]
    for variant, data in summaries.items():
        for scoring, name in SCORING.items():
            for q in (.05, .1, .2):
                part = data.loc[data["scoring"].eq(scoring) & data["q"].eq(q)]
                rows = []
                for (clock, minutes), frame in part.groupby(["exit", "minutes"], sort=False):
                    n = "/".join(str(int(frame.loc[frame["metric"].eq(m), "days"].iloc[0])) for m in ("L", "S", "A", "IC"))
                    rows.append([clock, minutes] + [stats(frame, m) for m in ("L", "S", "A", "IC")] + [n])
                rows.sort(key=lambda r: r[1])
                lines += [f"### {variant.upper()} · {name} · q={q:.0%}", "", table(["时点", "交易分钟", "L", "S", "A", "RankIC", "n"], rows), ""]
        result = results[variant]
        lines += [f"### {variant.upper()} 回归", "",
                  table(["R²分位", "值"], [[q, number(v, 6)] for q, v in result["r2_quantiles"].items()]), "",
                  f"N1 股票日 {result['N1_stock_days']:,}，剔除特征缺失 {result['missing_feature_stock_days']:,}，回归秩不足 {result['rank_deficient_days']} 天；行业参考类别 {result.get('industry_reference') or '不适用'}。执行代码 `{result['revision']}`。", ""]
        coefs = pd.read_csv(HERE / f"{variant}-coefficients.csv")
        lines += [table(["特征", "系数逐日均值", "逐日标准差", "t", "天数"],
            [[r.feature, number(r.mean, 6), number(r.std, 6), number(r.t), r.count] for r in coefs.itertuples()]), ""]
    signs = pd.read_csv(HERE / "n2-signs.csv")
    lines += ["## N2 两半差值", "", "除 C2 为主板−创业板外，差值均为高档−低档，单位 bp。两半分别为 2025-10 至 2026-02、2026-03 至 2026-06；M1 继续使用主测量的全期分档。", "",
        table(["分组", "时点", "q", "前半差值", "后半差值", "同号"], [[r.grouping, r.exit, f"{r.q:.0%}", number(r.half1_difference_bp), number(r.half2_difference_bp), "是" if r.sign_relation == "same" else "否"] for r in signs.itertuples()]), "",
        "## N2 分半 A", "", "各格为“均值bp / 样本标准差bp / t / 天数”；交易笔数保留在对应 CSV 中。", ""]
    n2 = pd.read_csv(HERE / "n2-summary.csv", dtype={"group": str})
    a = n2.loc[n2["metric"].eq("A") & n2["period"].ne("full")]
    rows = []
    for key, frame in a.groupby(["grouping", "group", "exit", "minutes", "q"], sort=True):
        vals = []
        for half in ("2025-10..2026-02", "2026-03..2026-06"):
            r = frame.loc[frame["period"].eq(half)].iloc[0]
            vals.append(" / ".join([number(r[c]) for c in ("mean", "std", "t")] + [str(int(r["days"]))]))
        rows.append([key[0], key[1], key[2], f"{key[4]:.0%}"] + vals)
    lines += [table(["分组", "档", "时点", "q", "前半", "后半"], rows), "", "## 第4节全期分组 A 与 t 值", "",
        "A 的原始与超额口径在定义下相同；下表仍分别列出。均值与标准差为 bp。市场状态阈值使用整个测试期，仅作描述；格子多，不从中挑选最优格子下结论。", ""]
    stocks = n2.loc[n2["period"].eq("full") & n2["grouping"].ne("M1")]
    markets = pd.read_csv(HERE / "full-market-states.csv", dtype={"group": str}).rename(columns={"state": "grouping"})
    full = pd.concat([stocks, markets])
    rows = []
    for key, frame in full.loc[full["metric"].isin(("A", "A_excess"))].groupby(["grouping", "group", "exit", "q"], sort=True):
        raw = frame.loc[frame["metric"].eq("A")].iloc[0]
        excess = frame.loc[frame["metric"].eq("A_excess")].iloc[0]
        rows.append([key[0], key[1], key[2], f"{key[3]:.0%}", number(raw["mean"]), number(excess["mean"]), number(raw["std"]), number(raw["t"]), int(raw["days"]), int(raw["long_trades"] + raw["short_trades"])])
    lines += [table(["分组", "档", "时点", "q", "A原始", "A超额", "标准差", "t", "天数", "笔数"], rows), "", retained, "",
        "## 数据身份与验收", "",
        "信号 SHA-256 `5011c1cad00b4eeb3f5cfac5157d043ff444bc80c19d3fec66cf875f170961ab`；分钟线 RUN_ID `rq1m-szse-signal-20261029-r01`，manifest SHA-256 `8db32c822a5b34dc7155fce94ed8ebda40eee6298bc83fe6b2d48debf8134d6f`。复用原分析的出场价格表，不重新构建、不复制原始分钟数据。逐日原价格表 SHA 见 `n1a-price-inputs.json`。N2 五份输入 SHA 见 `n2.json`，原始回读逐文件字节与 SHA 见 `readback-n1a.json`。", "",
        "N1a 三天 K5 已通过（首日、中间日、末日），独立使用 pandas 平均秩、带列主元 QR 最小二乘及逐股排序均值，与 numpy 最小二乘及公共评估比较；截面向量按最大绝对元素归一化，A 按标量相对误差比较，均不超过 1e-10。主测量 K1–K4 的历史验收继续有效，本轮不重跑取数与传输。", ""]
    if (HERE / "k6.json").exists():
        lines += ["K6：`" + json.dumps(json.loads((HERE / "k6.json").read_text()), ensure_ascii=False) + "`。", ""]
    else:
        lines += ["K6 与 N1b 后的联合检查待行业阶段结束后执行。行业阶段尚未发起下载，当前米筐下载调用为 0。", ""]
    lines += ["本机指定入口最终相关回归 39 项通过，5.58 秒；控制器墙钟 7.734 秒。覆盖行业历史、最新回退、窗口先检查、额度不足、缓存哈希、平均秩、截距回归、缺失剔除、同池三套打分、板块异号、t 值和三日完整合成流程。代码不包含模型请求；当前主会话的模型和强度见 `model-usage.json`。一次性 heartbeat 继续同一聊天，工具没有模型覆盖字段，沿用已核对的聊天配置；续跑启动后仍须核对实际 turn_context，不能把默认配置称为强制白名单。", "",
        "## 运行与资源", "", "全部业务为一个进程、原生线程1、nice19、ionice c3、CPUQuota=100%、内存上限8 GiB。guard 控制哨兵另计；没有进入 heavy_task。以下时间为北京时间，资源读取原始 guard。", ""]
    rows = []
    for phase in ("n2", "n1a", "industry", "n1b", "checks"):
        path = HERE / f"{phase}-guard.json"
        if not path.exists():
            continue
        g = json.loads(path.read_text())
        usage = g["resource_usage"]
        start, end = [pd.Timestamp(g[k]).tz_convert("Asia/Shanghai").strftime("%H:%M:%S") for k in ("start_ts", "end_ts")]
        rows.append([phase, start + "–" + end, g["exit_code"], number(usage["wall_seconds"], 3), number(usage["cpu_usage_seconds"], 3), number(usage["average_effective_cores"], 3), number(usage["memory_peak_bytes"] / 2**30, 3)])
    lines += [table(["阶段", "2026-10-29北京时段", "退出码", "guard墙钟秒", "CPU秒", "平均有效核", "峰值GiB"], rows), "",
        "N1a 业务墙钟112.618秒、CPU64.225秒，约4,487股票日/秒；其中引用与身份8.619秒、原价格读取27.799秒、开盘五根列读取22.064秒、回归2.559秒、评估46.859秒。以上阶段只有墙钟分项，CPU为业务总量，未声称单阶段CPU或16核性能。新增回归耗时占业务墙钟约2.27%；主要时间花在读取与公共评估。阶段持久化、回读和收尾计入总墙钟。", "",
        "## 存储与交付状态", "",
        "开工系统盘配额10,000,000 KiB，已用6,643,488 KiB，余量约3.44 GB；共享/tmp为tmpfs，可用394,587,717,632字节。账户摘要167,160,585,697字节、S3硬配额644,245,094,400字节；摘要无实时覆盖水位。沿用已批准其他任务的385 GB待写、8 GB未签收、8 GiB引擎及64 GB故障包络，加入本轮24 MiB峰值后约632.78 GB，仍在配额内。原始容量记录见 `preflight-api.log`，不把共享/tmp或S3摘要波动归因于本任务。", "",
        "分析结果根 `/home/wenjie/hdd-store/outputs/sirui/signal-horizon-decay/signal-followup-20261029-r01/`。N1a逐日指标25,344行，2,136,330字节，仅在wenjie持久保存；仓库只收小型汇总和验证证据。", "",
        table(["事项", "当前状态"], [["本机提交", "PLAN b45124f8；计算层54e8a48e；行业适配c03c7b7d，均按本任务路径提交"],
            ["GitHub推送", "已确认main包含上述SHA；行业适配经52d73cf9合并已发布"],
            ["服务器检出", "独立detached检出/tmp/wenjie-signal-horizon-followup-20261029-r01，N2/N1a执行SHA54e8a48e；为后续行业阶段保留"],
            ["服务器运行", "N2和N1a已完成；行业与N1b等待15:00后的允许窗口；K6待联合验收"],
            ["后续执行", "当前聊天的一次性15:00续跑已登记；最终结果回读后清理本任务检出"],
            ["范围", "wangly未使用；两台正式运行检出未同步、未修改；未查Doris、未训练或重算因子"]]), ""]
    REPORT.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(json.dumps(dict(report=str(REPORT), bytes=REPORT.stat().st_size, variants=list(results))))


if __name__ == "__main__":
    render()
