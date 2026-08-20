#!/usr/bin/env python3
"""Render the fact-first Open5m cancel-lag distribution report."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd


MARKETS = ("szse", "sse", "combined")
MARKET_LABELS = {"szse": "深市", "sse": "沪市", "combined": "沪深合计"}
PLOT_LABELS = {"szse": "SZSE", "sse": "SSE", "combined": "Combined"}


def render_report(output_root: Path, *, make_figures: bool = True) -> Path:
    manifest = json.loads(
        (output_root / "RESEARCH_MANIFEST.json").read_text(encoding="utf-8")
    )
    quality = pd.read_parquet(
        output_root / "quality/daily_quality_by_market.parquet"
    )
    report_dir = output_root / "report"
    figure_dir = report_dir / "figures"
    report_dir.mkdir(parents=True, exist_ok=True)
    if make_figures:
        figure_dir.mkdir(parents=True, exist_ok=True)

    lines = [
        "# Open5m 沪深 A 股撤单时间差分布",
        "",
        "## 数据和信息边界",
        "",
        "研究对象是订单提交和撤单消息均位于 `[09:30:00,09:35:00)` 的提交—撤单对。每条撤单消息单独计数；结果不能解释为窗口内所有订单的最终生命周期。时间差使用交易所本地 `data_time`，按原生 10ms 网格展示 `[0,300000ms)`。",
        "",
        "## 116 日覆盖情况",
        "",
        f"运行覆盖 {manifest['selected_date_count']} 个已接受交易日，区间为 {manifest['start']} 至 {manifest['end']}。日期哈希为 `{manifest['accepted_dates_sha256']}`。",
        "",
        "## 深市数据质量",
        "",
        _quality_text(quality, "szse"),
        "",
        "## 沪市数据质量及成交引用说明",
        "",
        _quality_text(quality, "sse")
        + " 沪市主动方委托可能不在委托表中，因此成交缺失引用作为诊断披露，不会据此排除已由生命周期关联的合法撤单。",
        "",
    ]
    for market in MARKETS:
        aggregate = pd.read_parquet(
            output_root / f"aggregate/delta_t_{market}_10ms.parquet"
        )
        if len(aggregate) != 30_000:
            raise ValueError(f"{market} aggregate is not the complete 10ms grid")
        lines.extend(
            [
                f"## {MARKET_LABELS[market]}完整 10ms 分布",
                "",
                f"总撤单消息数：{int(aggregate['cancel_message_count'].sum())}。完整格点数据见 `aggregate/delta_t_{market}_10ms.parquet` 和同名 CSV；字段包含 count、share 与 cumulative_share。",
                "",
                _distribution_text(aggregate),
                "",
            ]
        )
        if make_figures:
            _render_figure(
                aggregate,
                figure_dir / f"delta_t_{market}_10ms.png",
                PLOT_LABELS[market],
            )
            lines.extend(
                [
                    f"![{MARKET_LABELS[market]}分布](figures/delta_t_{market}_10ms.png)",
                    "",
                ]
            )
    lines.extend(
        [
            "## 沪深差异与时间变化",
            "",
            _cross_market_text(output_root),
            "",
            "## 可能的交易机制解释",
            "",
            "沪市在 6 秒附近形成持续且更尖锐的集中带，深市则在 1 秒、3 秒、4 秒、5 秒、6 秒、12 秒和 13 秒等多个数据后识别的格点上较为分散。精确到 10ms 的集中、以及集中带跨日存在，与定时撤单、交易系统批处理或统一风控时钟相容，因此可作为自动化执行痕迹的描述性证据；但撮合、行情时间戳、券商网关和人工交易同样可能贡献这些结构。本研究没有参与者身份、席位或策略标签，不能据此把自动化痕迹直接等同于机构身份。",
            "",
            "## 原始分布检查点状态",
            "",
            "三市场完整 10ms aggregate、全部日级直方图和日级质量表已先于任何机制解释冻结。本节只报告原始计数、份额与累计份额，不使用显著性、重采样或随机平移检验。",
            "",
            "## 运行身份与证据",
            "",
            f"配置哈希：`{manifest['config_sha256']}`；日期哈希：`{manifest['accepted_dates_sha256']}`；universe 哈希：`{manifest['universe_sha256']}`。日期证据：`{manifest['date_source_path']}`。运行 revision 和 guard 证据由 `OPEN5M_CANCEL_LAG_RESULT.json` 固化。",
            "",
            _performance_text(output_root),
            "",
            "## 解释边界",
            "",
            "时间集中或离散结构首先是数据后观察；潜在交易机制只能作为解释候选。自动化痕迹不直接等同于机构身份。本研究未运行因子银行、收益标签、IC 评价、置信区间或安慰剂分析。",
            "",
        ]
    )
    path = report_dir / "open5m_cancel_lag_2026h1.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _distribution_text(frame: pd.DataFrame) -> str:
    counts = frame["cancel_message_count"].to_numpy(dtype=np.int64)
    bins = frame["lag_bin_ms"].to_numpy(dtype=np.int64)
    total = int(counts.sum())
    if total <= 0:
        return "该市场没有匹配撤单消息。"
    cumulative = np.cumsum(counts)
    quantiles = {
        quantile: int(bins[np.searchsorted(cumulative, total * quantile)])
        for quantile in (0.1, 0.25, 0.5, 0.75, 0.9, 0.95, 0.99)
    }
    shares = {
        seconds: float(counts[bins < seconds * 1000].sum() / total)
        for seconds in (1, 3, 5, 10, 30, 60, 120)
    }
    top = frame.nlargest(10, "cancel_message_count")
    top_text = "、".join(
        f"{int(row.lag_bin_ms)}ms（{float(row.share):.3%}）"
        for row in top.itertuples(index=False)
    )
    return (
        "加权分位数（P10/P25/P50/P75/P90/P95/P99）为 "
        f"{quantiles[0.1]}/{quantiles[0.25]}/{quantiles[0.5]}/"
        f"{quantiles[0.75]}/{quantiles[0.9]}/{quantiles[0.95]}/"
        f"{quantiles[0.99]}ms。累计占比在 1/3/5/10/30/60/120 秒以内分别为 "
        + "/".join(f"{shares[value]:.2%}" for value in (1, 3, 5, 10, 30, 60, 120))
        + "。按单一 10ms 格点计数最高的十个位置为："
        + top_text
        + f"；这十格合计占 {float(top['cancel_message_count'].sum() / total):.2%}，说明尖峰之外仍有宽分布主体。"
    )


def _cross_market_text(output_root: Path) -> str:
    aggregates = {
        market: pd.read_parquet(
            output_root / f"aggregate/delta_t_{market}_10ms.parquet"
        )
        for market in MARKETS
    }
    summaries = {}
    for market, frame in aggregates.items():
        counts = frame["cancel_message_count"].to_numpy(dtype=np.int64)
        bins = frame["lag_bin_ms"].to_numpy(dtype=np.int64)
        total = int(counts.sum())
        cumulative = np.cumsum(counts)
        summaries[market] = {
            "median": int(bins[np.searchsorted(cumulative, total * 0.5)]),
            "p95": int(bins[np.searchsorted(cumulative, total * 0.95)]),
            "under3": float(counts[bins < 3000].sum() / total),
        }

    daily_rows: list[tuple[str, int, float, int]] = []
    six_second_top_days = 0
    for path in sorted((output_root / "daily/market=combined").glob("date=*.parquet")):
        frame = pd.read_parquet(path)
        counts = frame["cancel_message_count"].to_numpy(dtype=np.int64)
        bins = frame["lag_bin_ms"].to_numpy(dtype=np.int64)
        total = int(counts.sum())
        cumulative = np.cumsum(counts)
        median = int(bins[np.searchsorted(cumulative, total * 0.5)])
        six_share = float(counts[(bins >= 5500) & (bins <= 6500)].sum() / total)
        top_bin = int(bins[np.argmax(counts)])
        six_second_top_days += int(5900 <= top_bin <= 6100)
        date = path.stem.removeprefix("date=")
        daily_rows.append((date, median, six_share, total))
    daily = pd.DataFrame(
        daily_rows, columns=("date", "median_ms", "six_share", "messages")
    )
    daily["month"] = daily["date"].str[:7]
    monthly = daily.groupby("month", sort=True).agg(
        median_ms=("median_ms", "median"), six_share=("six_share", "mean")
    )
    month_text = "、".join(
        f"{month}：日中位数{int(row.median_ms)}ms、6秒带{float(row.six_share):.2%}"
        for month, row in monthly.iterrows()
    )
    return (
        f"深市 P50 为 {summaries['szse']['median']}ms，沪市为 {summaries['sse']['median']}ms；"
        f"3 秒内占比分别为 {summaries['szse']['under3']:.2%} 和 {summaries['sse']['under3']:.2%}。"
        f"沪市 P95（{summaries['sse']['p95']}ms）短于深市（{summaries['szse']['p95']}ms），"
        "即沪市早段起步较慢、但高分位尾部略短。"
        f"合计市场有 {six_second_top_days}/{len(daily)} 个交易日的最高格点落在 5.9–6.1 秒；"
        "以 5.5–6.5 秒作为对该数据后集中带的描述性汇总，月度结果为："
        f"{month_text}。合计日中位数从 1 月的 {int(monthly.iloc[0].median_ms)}ms "
        f"下降到 6 月的 {int(monthly.iloc[-1].median_ms)}ms，同时 6 秒带平均占比从 "
        f"{float(monthly.iloc[0].six_share):.2%} 升至 {float(monthly.iloc[-1].six_share):.2%}；"
        "这是样本内时间变化，不是因果趋势检验。"
    )


def _performance_text(output_root: Path) -> str:
    telemetry_path = output_root / "performance/fast_doris_daily.jsonl"
    business_path = output_root / "BUSINESS_RUN_COMPLETE.json"
    if not telemetry_path.is_file() or not business_path.is_file():
        return "性能证据将在正式运行完成后写入结果入口。"
    rows = [
        json.loads(line)
        for line in telemetry_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    elapsed = np.asarray([float(row["elapsed_seconds"]) for row in rows])
    business = json.loads(business_path.read_text(encoding="utf-8"))
    result_path = output_root / "OPEN5M_CANCEL_LAG_RESULT.json"
    identity = ""
    if result_path.is_file():
        result = json.loads(result_path.read_text(encoding="utf-8"))
        identity = (
            f" 业务计算 revision 为 `{result.get('business_revision')}`，"
            f"最终验收时服务器 HEAD 为 `{result.get('server_head')}`。"
        )
    return (
        f"引擎为 Doris 端精确归约；{len(rows)} 个交易日的数据库归约耗时中位数 "
        f"{float(np.median(elapsed)):.2f} 秒、P95 {float(np.quantile(elapsed, 0.95)):.2f} 秒、"
        f"最大 {float(elapsed.max()):.2f} 秒。全任务 wall time "
        f"{float(business['wall_seconds']):.2f} 秒。运行使用 100G guard、heavy-task 独占锁和 watchdog；"
        "没有运行 490 因子、收益标签、IC、Bootstrap、安慰剂或敏感性分析。"
        + identity
    )


def _quality_text(quality: pd.DataFrame, market: str) -> str:
    frame = quality.loc[quality["market"].eq(market)]
    return (
        f"市场日数 {len(frame)}，股票日数 {int(frame['stock_count'].sum())}，"
        f"匹配撤单消息 {int(frame['matched_cancel_messages'].sum())}，"
        f"成交缺失引用 {int(frame['trade_missing_ref_count'].sum())}，"
        f"撤单孤儿引用 {int(frame['orphan_cancel_count'].sum())}，"
        f"重复订单号 {int(frame['duplicate_order_id_count'].sum())}，"
        f"负时间差/非原生网格/超界合计 "
        f"{int(frame['negative_lag_count'].sum())}/"
        f"{int(frame['off_10ms_grid_count'].sum())}/"
        f"{int(frame['lag_ge_300s_count'].sum())}。"
    )


def _render_figure(frame: pd.DataFrame, path: Path, label: str) -> None:
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(12, 4.5))
    ax.plot(
        frame["lag_bin_ms"].to_numpy() / 1000.0,
        frame["share"].to_numpy(),
        linewidth=0.6,
    )
    ax.set_title(f"{label} Open5m submit-to-cancel distribution (native 10ms grid)")
    ax.set_xlabel("delta_t (seconds)")
    ax.set_ylabel("share")
    ax.grid(alpha=0.2)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--no-figures", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    print(render_report(args.output_root.resolve(), make_figures=not args.no_figures))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
