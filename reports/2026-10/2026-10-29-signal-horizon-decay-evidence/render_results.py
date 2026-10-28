"""从服务器汇总表生成完整测量表和静态收益曲线。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties
import numpy as np
import pandas as pd


EXITS = ("09:40", "09:45", "09:50", "09:55", "10:00", "10:05", "10:15", "10:35",
         "11:05", "11:29", "13:00", "13:30", "14:00", "14:30", "14:56", "close")
GROUP_EXITS = ("09:45", "10:05", "10:35", "close")
QS = (.01, .02, .05, .1, .2, .3, .5)
STATES = {"M1": "开盘大盘涨跌", "M2": "近期大盘波动", "M3_IC": "IC 年化基差",
          "M3_IM": "IM 年化基差", "M4": "信号离散度", "M5": "IM 开盘相对涨跌",
          "M6": "前一日大盘涨跌", "M7": "前一日市场成交额比"}
GROUPS = {"C1": "流通市值", "C2": "板块", "C3": "前一日个股涨跌", "C4": "开盘跳空", "C5": "开盘成交额比"}


def number(value, *, digits=2, highlight=False):
    if pd.isna(value):
        return "缺失"
    label = f"{value:.{digits}f}"
    return f"**{label}**" if highlight and value > 30 else label


def table(headers, rows):
    return "\n".join(["| " + " | ".join(headers) + " |",
                      "|" + "|".join("---" for _ in headers) + "|",
                      *("| " + " | ".join(map(str, row)) + " |" for row in rows)])


def curve(summary, root):
    font = Path("C:/Windows/Fonts/msyh.ttc")
    if font.exists():
        plt.rcParams["font.family"] = FontProperties(fname=str(font)).get_name()
    plt.rcParams["axes.unicode_minus"] = False
    fig, ax = plt.subplots(figsize=(10, 5.1), layout="constrained")
    for q, color, marker in ((.05, "#3378A5", "o"), (.1, "#D48131", "s"), (.2, "#52834D", "^")):
        part = summary.loc[summary.metric.eq("A") & summary.q.eq(q)].sort_values("minutes")
        ax.plot(part.minutes, part["mean"], color=color, marker=marker, markersize=4,
                linewidth=1.7, label=f"q = {q:.0%}")
    ax.axhline(30, color="#777777", linestyle="--", linewidth=1, label="30 bp")
    ax.axhline(0, color="#555555", linewidth=.7)
    ax.set(xlabel="距 09:35 的交易分钟数（午休不计）", ylabel="双边平均每笔毛收益 A（bp）",
           title="深市冻结信号的持有周期曲线")
    ax.set_xticks([5, 10, 30, 60, 90, 115, 145, 175, 205, 235])
    ax.grid(axis="y", alpha=.2)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(frameon=False, ncol=4, loc="upper left")
    fig.savefig(root / "horizon_curve.png", dpi=180)
    plt.close(fig)


def grouped_table(frame, category, names):
    rows = []
    means = frame.loc[frame.metric.eq("A")]
    excess = frame.loc[frame.metric.eq("A_excess")]
    joined = means.merge(excess, on=[category, "group", "exit", "q"], suffixes=("", "_excess"), validate="one_to_one")
    assert np.allclose(joined["mean"], joined["mean_excess"], equal_nan=True, atol=1e-10)
    for (label, group, q), part in means.groupby([category, "group", "q"], sort=True):
        part = part.set_index("exit").reindex(GROUP_EXITS)
        if part[["days", "long_trades", "short_trades"]].nunique().max() > 1:
            raise ValueError("出场时点的天数或交易笔数有变化，须逐时点列出")
        text = {"main": "主板", "growth": "创业板"}.get(str(group), str(group))
        base = part.iloc[0]
        rows.append([names.get(label, label), text, f"{q:.0%}",
                     *(number(v, highlight=True) for v in part["mean"]),
                     int(base.days), f"{int(base.long_trades):,} / {int(base.short_trades):,}"])
    return table(["分组", "档", "q", "10 分钟", "30 分钟", "60 分钟", "收盘", "天数", "多 / 空笔数"], rows)


def render(root):
    summary = pd.read_csv(root / "summary.csv")
    states = pd.read_csv(root / "market_states.csv")
    groups = pd.read_csv(root / "stock_groups.csv", dtype={"group": str})
    periods = pd.read_csv(root / "periods.csv")
    audit = json.loads((root / "diagnostics.json").read_text(encoding="utf-8"))
    analysis = json.loads((root / "analysis.json").read_text(encoding="utf-8"))
    assert len(summary) == len(EXITS) * len(QS) * 10
    a = summary.loc[summary.metric.eq("A")]
    peaks = [a.loc[a.q.eq(q)].sort_values(["mean", "minutes"], ascending=[False, True]).iloc[0] for q in (.2, .1, .05)]
    over = a.loc[a["mean"].gt(30)].sort_values(["q", "minutes"])
    lines = ["# 深市信号的持有周期、集中度与状态测量", "",
             "；".join(f"q = {r.q:.0%} 的峰值在{'收盘' if r['exit'] == 'close' else r['exit']}（{int(r.minutes)} 交易分钟），A 为 **{r['mean']:.2f}bp**" for r in peaks) + "。",
             "", f"全期主表有 {len(over)} 个格子超过 30bp。" +
             ("按集中度列为：" + "；".join(f"q={q:.0%}：" + "、".join("收盘" if x == "close" else x for x in part["exit"]) for q, part in over.groupby("q")) + "。" if len(over) else ""),
             "", "这里的每笔定义为多头集合均值 L、空头集合收益取负后的均值 S，再算 A = (L + S) / 2；可能与邹哥的口径不同。多空差为 2A。全部数值为毛收益，不计成本；旧 328 列模型的已观察测试期只作选周期近似。",
             "", "## 持有周期与集中度", "",
             f"{analysis['days']} 个交易日按天等权。钟点为出场分钟的开始，收盘取 15:00 收盘价；午休不计入持有分钟。下表单位均为 bp，粗体表示未四舍五入值超过 30bp。", ""]
    for metric, title in (("A", "原始收益 A"), ("A_excess", "超额收益 A")):
        part = summary.loc[summary.metric.eq(metric)].pivot(index="exit", columns="q", values="mean")
        minutes = summary.drop_duplicates("exit").set_index("exit").minutes
        rows = [["收盘" if clock == "close" else clock, int(minutes[clock]),
                 *(number(part.loc[clock, q], highlight=True) for q in QS)] for clock in EXITS]
        lines.extend([f"### {title}", "", table(["出场", "分钟", *(f"q={q:.0%}" for q in QS)], rows), ""])
    lines.extend(["A 的原始收益与超额收益相同：L 扣去全池均值、S 加回同一个均值，在 (L + S) / 2 中抵消。L、S 的超额值仍分别保存在完整汇总 CSV 中。", "",
                  "### 多头与空头", ""])
    rows = []
    for clock in EXITS:
        part = summary.loc[summary["exit"].eq(clock)].set_index(["q", "metric"])
        rows.append(["收盘" if clock == "close" else clock,
                     *(number(part.loc[(q, m), "mean"]) for q in (.1, .2) for m in ("L", "S", "L_excess", "S_excess"))])
    lines.extend([table(["出场", "10% L", "10% S", "10% L超额", "10% S超额", "20% L", "20% S", "20% L超额", "20% S超额"], rows), "",
                  "### IC 与截面波动", ""])
    rows = []
    for clock in EXITS:
        part = summary.loc[summary["exit"].eq(clock) & summary.q.eq(.2)].set_index("metric")
        rows.append(["收盘" if clock == "close" else clock, number(part.loc["IC", "mean"], digits=4),
                     number(part.loc["sigma", "mean"]), number(part.loc["A", "std"]), number(part.loc["A", "t"]),
                     f"{part.loc['A', 'positive_fraction']:.1%}", int(part.loc["A", "days"])])
    lines.extend([table(["出场", "平均 RankIC", "平均 σ（bp）", "20% A 日标准差", "20% A t", "20% A 正收益日", "天数"], rows), "",
                  "完整均值、日标准差、t 值、正收益日占比和天数见 `summary.csv`；IC 无单位，其他收益及 σ 的均值、标准差单位为 bp。t 为普通逐日均值 t 值，未作序列相关修正。", "",
                  "![不同集中度的每笔毛收益曲线](2026-10-29-signal-horizon-decay-evidence/horizon_curve.png)", "",
                  "## 分时期", "", "表中 A 的原始值与超额值相同，单位 bp。完整各指标统计见 `periods.csv`。", ""])
    rows = []
    for (kind, period, q), part in periods.loc[periods.metric.eq("A")].groupby(["period_type", "period", "q"], sort=True):
        part = part.set_index("exit").reindex(GROUP_EXITS)
        rows.append([period, f"{q:.0%}", *(number(v, highlight=True) for v in part["mean"]), int(part.iloc[0].days)])
    lines.extend([table(["时期", "q", "10 分钟", "30 分钟", "60 分钟", "收盘", "天数"], rows), "",
                  "## 市场状态", "", "每个状态按全期数值从低到高分三档，同值按日期排序。档 1/2/3 表示低/中/高；IC 与 IM 基差分别分档。表中为原始及超额 A（两者相同），单位 bp；多空笔数为该状态所有日期的方向剔除后笔数。", "",
                  grouped_table(states, "state", STATES), "",
                  "## 个股分组", "", "每天在当日有效股票池内分档，并在各组内重新按分数选择两端。数值组的 1/2/3 为低/中/高。表中为原始及超额 A（两者相同），单位 bp；超额基准仍是当天完整股票池，未改成组内均值。", "",
                  grouped_table(groups, "grouping", GROUPS), "",
                  "市场状态阈值用了整个测试期，只用于描述。多个分组、周期和集中度产生大量格子，粗体仅标记超过 30bp，不构成可执行交易规则或独立样本结论。", "",
                  "## 数据覆盖与分组缺失", ""])
    coverage = pd.read_csv(root / "price_coverage.csv")
    lines.extend([table(["出场", "出场回退笔数", "定价股票日", "回退比例"],
                        [[r.exit, f"{int(r.fallback_count):,}", f"{int(r.priced_stock_days):,}", f"{r.fallback_fraction:.4%}"] for r in coverage.itertuples()]), ""])
    missing_entry = sum(d["missing_entry"] for d in audit["days"])
    lines.extend([f"信号原有合格股票日共 {sum(d['signal_eligible'] for d in audit['days']):,}，分钟进场价格缺失剔除 {missing_entry:,}。", "",
                  table(["市场状态", "缺失天数", "低 / 中 / 高天数"], [[STATES.get(x["state"], x["state"]), x["missing_days"], " / ".join(str(x["group_counts"].get(str(g), 0)) for g in (1, 2, 3))] for x in audit["state_coverage"]]), ""])
    group_missing = {label: sum(d["missing_groups"][label] for d in audit["days"]) for label in GROUPS}
    lines.extend([table(["个股分组", "缺失股票日"], [[GROUPS[k], v] for k, v in group_missing.items()]), ""])
    if not analysis.get("opening_amount_available", True):
        lines.extend(["C5 尚未测量：米筐首根分钟线包含开盘集合竞价，严格 09:30–09:35 的连续交易成交额无法单独取得。保留 PLAN 原定义；是否允许含集合竞价的近似值仍待用户决定。", ""])
    for name, frame in (("全期", summary), ("市场状态", states), ("个股分组", groups), ("时期", periods)):
        selected = frame.loc[frame.metric.eq("A") & frame["mean"].gt(30)].copy()
        selected["table"] = name
        if name == "全期":
            above = [selected]
        else:
            above.append(selected)
    pd.concat(above, ignore_index=True).to_csv(root / "over_30bp.csv", index=False)
    curve(summary, root)
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    (args.output or args.evidence / "results.md").write_text(render(args.evidence), encoding="utf-8")
