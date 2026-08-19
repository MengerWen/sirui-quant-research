#!/usr/bin/env python3
"""Render the fact-first Open5m cancel-lag distribution report."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Mapping

import pandas as pd


MARKETS = ("szse", "sse", "combined")
MARKET_LABELS = {"szse": "深市", "sse": "沪市", "combined": "沪深合计"}


def render_report(output_root: Path, *, make_figures: bool = True) -> Path:
    import json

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
        "## 359 日覆盖情况",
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
            ]
        )
        if make_figures:
            _render_figure(aggregate, figure_dir / f"delta_t_{market}_10ms.png", MARKET_LABELS[market])
            lines.extend(
                [
                    f"![{MARKET_LABELS[market]}分布](figures/delta_t_{market}_10ms.png)",
                    "",
                ]
            )
    lines.extend(
        [
            "## 原始分布检查点状态",
            "",
            "三市场完整 10ms aggregate、全部日级直方图和日级质量表已先于任何机制解释冻结。本节只报告原始计数、份额与累计份额，不使用显著性、重采样或随机平移检验。",
            "",
            "## 运行身份与证据",
            "",
            f"配置哈希：`{manifest['config_sha256']}`；日期哈希：`{manifest['accepted_dates_sha256']}`；universe 哈希：`{manifest['universe_sha256']}`。日期证据：`{manifest['date_source_path']}`。运行 revision 和 guard 证据由 `OPEN5M_CANCEL_LAG_RESULT.json` 固化。",
            "",
            "## 解释边界",
            "",
            "时间集中或离散结构首先是数据后观察；潜在交易机制只能作为解释候选。自动化痕迹不直接等同于机构身份。本研究未运行因子银行、收益标签、IC 评价、置信区间或安慰剂分析。",
            "",
        ]
    )
    path = report_dir / "open5m_cancel_lag_2025_2026h1.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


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
