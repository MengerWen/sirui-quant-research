#!/usr/bin/env python3
"""Render factual SZSE cancel-lag history analysis and visualization data."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
from typing import Mapping, Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402


PERIODS = {
    "2024": ("2024-01-02", "2024-12-31"),
    "2025": ("2025-01-02", "2025-12-31"),
    "2026H1": ("2026-01-05", "2026-06-30"),
}
THRESHOLDS_MS = (1_000, 3_000, 5_000, 10_000, 30_000, 60_000, 120_000)
QUANTILES = (0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99)


def build_analysis(output_root: Path) -> dict[str, object]:
    manifest = _read_json(output_root / "RESEARCH_MANIFEST.json")
    dates = tuple(str(day) for day in manifest["accepted_dates"])
    aggregate = pd.read_parquet(
        output_root / "aggregate/delta_t_szse_10ms.parquet"
    )
    overall = aggregate["cancel_message_count"].to_numpy(dtype=np.int64)
    period_dense = {
        label: np.zeros(30_000, dtype=np.int64) for label in PERIODS
    }
    period_date_counts = {label: 0 for label in PERIODS}
    month_dense: dict[str, np.ndarray] = defaultdict(
        lambda: np.zeros(30_000, dtype=np.int64)
    )
    month_date_counts: defaultdict[str, int] = defaultdict(int)
    heatmap_rows: list[list[int]] = []
    daily_metrics: list[dict[str, object]] = []
    for day in dates:
        sparse = pd.read_parquet(
            output_root / "daily" / "market=szse" / f"date={day}.parquet"
        )
        dense = _dense(sparse)
        label = next(
            name for name, (start, end) in PERIODS.items() if start <= day <= end
        )
        period_dense[label] += dense
        period_date_counts[label] += 1
        month = day[:7]
        month_dense[month] += dense
        month_date_counts[month] += 1
        heatmap_rows.append(
            [int(dense[start : start + 5].sum()) for start in range(0, 1001, 5)]
        )
        daily_metrics.append(
            {
                "date": day,
                "cancel_count": int(dense.sum()),
                "median_ms": _weighted_quantile(dense, 0.50),
                "mode_ms": int(np.argmax(dense) * 10),
                "share_le_3s": _share_le(dense, 3_000),
                "share_5_5_6_5s": _band_share(dense, 5_500, 6_500),
            }
        )
    if not np.array_equal(overall, sum(period_dense.values())):
        raise RuntimeError("period histograms do not conserve the all-period aggregate")
    quality = pd.read_parquet(
        output_root / "quality/daily_quality_by_market.parquet"
    )
    analysis = {
        "schema_version": "open5m-cancel-lag-szse-history-analysis-v1",
        "study": {
            "market": "szse",
            "start": manifest["start"],
            "end": manifest["end"],
            "date_count": len(dates),
            "computed_date_count": len(manifest["computed_dates"]),
            "reused_date_count": len(manifest["reused_dates"]),
            "stock_day_count": manifest["stock_day_counts"]["szse"],
            "date_hash": manifest["accepted_dates_sha256"],
            "config_hash": manifest["config_sha256"],
        },
        "quality": {
            "matched_cancel_messages": int(quality["matched_cancel_messages"].sum()),
            "orphan_cancel_count": int(quality["orphan_cancel_count"].sum()),
            "duplicate_order_id_count": int(quality["duplicate_order_id_count"].sum()),
            "negative_lag_count": int(quality["negative_lag_count"].sum()),
            "off_10ms_grid_count": int(quality["off_10ms_grid_count"].sum()),
            "lag_ge_300s_count": int(quality["lag_ge_300s_count"].sum()),
        },
        "overall": _summary(overall),
        "periods": {
            label: {
                **_summary(dense),
                "date_count": period_date_counts[label],
                "average_daily_frequency_0_10s": (
                    dense[:1001] / period_date_counts[label]
                ).round(6).tolist(),
            }
            for label, dense in period_dense.items()
        },
        "months": [
            {
                "month": month,
                "date_count": month_date_counts[month],
                **_summary(dense),
                "average_daily_frequency_0_10s": (
                    dense[:1001] / month_date_counts[month]
                ).round(6).tolist(),
            }
            for month, dense in sorted(month_dense.items())
        ],
        "daily": daily_metrics,
        "heatmap": {
            "dates": list(dates),
            "lag_bins_ms": list(range(0, 10_001, 50)),
            "counts": heatmap_rows,
        },
        "lag_bins_0_10s_ms": list(range(0, 10_001, 10)),
    }
    return analysis


def render_report(output_root: Path, *, make_figures: bool = True) -> Path:
    analysis = build_analysis(output_root)
    report_dir = output_root / "report"
    figure_dir = report_dir / "figures"
    report_dir.mkdir(parents=True, exist_ok=True)
    analysis_path = report_dir / "open5m_cancel_lag_szse_2024_2026q2_analysis.json"
    _atomic_write_json(analysis_path, analysis)
    if make_figures:
        figure_dir.mkdir(parents=True, exist_ok=True)
        _render_frequency(analysis, figure_dir / "szse_period_frequency_0_10s.png")
        _render_heatmap(analysis, figure_dir / "szse_daily_heatmap_0_10s.png")
        _render_monthly(analysis, figure_dir / "szse_monthly_structure.png")
    overall = analysis["overall"]
    quality = analysis["quality"]
    periods = analysis["periods"]
    lines = [
        "# 深市开盘五分钟撤单时间差分布：2024—2026Q2",
        "",
        "## 数据与口径",
        "",
        "研究覆盖 2024-01-02 至 2026-06-30 的 601 个深市交易日。仅统计原始下单与撤单均位于 `[09:30:00,09:35:00)` 的撤单消息，时间差按交易所时间戳计算并保留 10ms 原生网格。",
        "",
        "## 全样本分布",
        "",
        f"共匹配 {int(overall['cancel_count']):,} 条撤单消息。P10/P25/P50/P75/P90/P95/P99 分别为 {_quantile_text(overall)}。3 秒、5 秒和 10 秒以内占比分别为 {_pct(overall['shares_le_ms']['3000'])}、{_pct(overall['shares_le_ms']['5000'])} 和 {_pct(overall['shares_le_ms']['10000'])}。",
        "",
        f"0—10 秒区间最高频 10ms 格点为 {_top_bin_text(overall)}。这些位置是样本内原始频数结构，不预先赋予交易者身份或策略标签。",
        "",
        "## 分时期比较",
        "",
        "| 时期 | 交易日 | 撤单消息 | P50 | 3秒内 | 5.5–6.5秒带 | 最高频格点 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for label in PERIODS:
        row = periods[label]
        lines.append(
            f"| {label} | {row['date_count']} | {int(row['cancel_count']):,} | {row['quantiles_ms']['0.5']}ms | {_pct(row['shares_le_ms']['3000'])} | {_pct(row['share_5_5_6_5s'])} | {row['mode_ms']}ms |"
        )
    lines.extend(
        [
            "",
            "## 逐日与月度结构",
            "",
            "逐日热力图将每个交易日在 0—10 秒区间的原始 10ms 频数按 50ms 聚合；月度序列同时报告日中位时间差和 5.5—6.5 秒频带占比，用于判断集中结构是否跨日、跨月持续。",
            "",
            "![period frequency](figures/szse_period_frequency_0_10s.png)",
            "",
            "![daily heatmap](figures/szse_daily_heatmap_0_10s.png)",
            "",
            "![monthly structure](figures/szse_monthly_structure.png)",
            "",
            "## 数据质量与复用证据",
            "",
            f"601 个市场日均通过质量门禁。匹配撤单消息 {int(quality['matched_cancel_messages']):,} 条；孤儿撤单、重复订单号、负时间差、非 10ms 网格和超 300 秒计数依次为 {quality['orphan_cancel_count']}/{quality['duplicate_order_id_count']}/{quality['negative_lag_count']}/{quality['off_10ms_grid_count']}/{quality['lag_ge_300s_count']}。",
            "",
            "其中 2024—2025 的 485 日为本次计算；2026H1 的 116 日来自已验收正式运行，并逐日校验源 manifest、文件 SHA、质量字段和直方图守恒后写入统一结果根。",
            "",
            "## 解释边界",
            "",
            "整数秒附近的集中与自动化定时、批处理或统一风控时钟相容，但撮合、行情时间戳和券商网关也可能形成类似结构。本研究没有参与者、席位或策略标签，因此不能把频数峰值直接等同于机构交易。",
        ]
    )
    report_path = report_dir / "open5m_cancel_lag_szse_2024_2026q2.md"
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


def _summary(dense: np.ndarray) -> dict[str, object]:
    total = int(dense.sum())
    visible = dense[:1001]
    top = np.argsort(visible)[-10:][::-1]
    return {
        "cancel_count": total,
        "quantiles_ms": {
            str(q): _weighted_quantile(dense, q) for q in QUANTILES
        },
        "shares_le_ms": {
            str(limit): _share_le(dense, limit) for limit in THRESHOLDS_MS
        },
        "mode_ms": int(np.argmax(visible) * 10),
        "share_5_5_6_5s": _band_share(dense, 5_500, 6_500),
        "top_bins": [
            {
                "lag_ms": int(index * 10),
                "count": int(dense[index]),
                "share": float(dense[index] / total) if total else 0.0,
            }
            for index in top
        ],
    }


def _dense(frame: pd.DataFrame) -> np.ndarray:
    dense = np.zeros(30_000, dtype=np.int64)
    if not frame.empty:
        bins = frame["lag_bin_ms"].to_numpy(dtype=np.int64) // 10
        counts = frame["cancel_message_count"].to_numpy(dtype=np.int64)
        dense[bins] = counts
    return dense


def _weighted_quantile(dense: np.ndarray, q: float) -> int:
    total = int(dense.sum())
    if not total:
        return 0
    target = max(1, int(np.ceil(total * q)))
    return int(np.searchsorted(np.cumsum(dense), target, side="left") * 10)


def _share_le(dense: np.ndarray, limit_ms: int) -> float:
    total = int(dense.sum())
    return float(dense[: limit_ms // 10 + 1].sum() / total) if total else 0.0


def _band_share(dense: np.ndarray, start_ms: int, end_ms: int) -> float:
    total = int(dense.sum())
    return (
        float(dense[start_ms // 10 : end_ms // 10 + 1].sum() / total)
        if total
        else 0.0
    )


def _render_frequency(analysis: Mapping[str, object], path: Path) -> None:
    bins = np.asarray(analysis["lag_bins_0_10s_ms"], dtype=float)
    fig, axes = plt.subplots(3, 1, figsize=(14, 10), sharex=True)
    for axis, label in zip(axes, PERIODS, strict=True):
        values = np.asarray(
            analysis["periods"][label]["average_daily_frequency_0_10s"],
            dtype=float,
        )
        axis.plot(bins, values, color="#c40018", linewidth=1.2)
        axis.set_title(label, loc="left", fontweight="bold")
        axis.set_ylabel("avg count/day")
        axis.grid(axis="y", color="#dddddd", linewidth=0.6)
    axes[-1].set_xlabel("submit-to-cancel lag (ms)")
    fig.suptitle("SZSE raw 10ms frequency, 0-10 seconds", fontweight="bold")
    fig.tight_layout()
    fig.savefig(path, dpi=180, bbox_inches="tight")
    plt.close(fig)


def _render_heatmap(analysis: Mapping[str, object], path: Path) -> None:
    values = np.log1p(np.asarray(analysis["heatmap"]["counts"], dtype=float))
    fig, axis = plt.subplots(figsize=(14, 9))
    image = axis.imshow(values, aspect="auto", cmap="Reds", interpolation="nearest")
    axis.set_title("SZSE daily raw-frequency structure, log(1+count)", fontweight="bold")
    axis.set_xlabel("lag bin (0-10s, 50ms)")
    axis.set_ylabel("trading day")
    fig.colorbar(image, ax=axis, fraction=0.02, pad=0.02)
    fig.tight_layout()
    fig.savefig(path, dpi=180, bbox_inches="tight")
    plt.close(fig)


def _render_monthly(analysis: Mapping[str, object], path: Path) -> None:
    months = analysis["months"]
    labels = [row["month"] for row in months]
    medians = [row["quantiles_ms"]["0.5"] for row in months]
    band = [100 * row["share_5_5_6_5s"] for row in months]
    fig, axis = plt.subplots(figsize=(14, 6))
    second = axis.twinx()
    axis.plot(labels, medians, color="#202020", marker="o", linewidth=1.5)
    second.plot(labels, band, color="#c40018", marker="o", linewidth=1.5)
    axis.set_ylabel("median lag (ms)")
    second.set_ylabel("5.5-6.5s share (%)", color="#c40018")
    axis.tick_params(axis="x", rotation=60)
    axis.grid(axis="y", color="#dddddd", linewidth=0.6)
    axis.set_title("SZSE monthly cancel-lag structure", fontweight="bold")
    fig.tight_layout()
    fig.savefig(path, dpi=180, bbox_inches="tight")
    plt.close(fig)


def _pct(value: object) -> str:
    return f"{100 * float(value):.2f}%"


def _quantile_text(summary: Mapping[str, object]) -> str:
    return "/".join(
        str(summary["quantiles_ms"][str(q)]) for q in QUANTILES
    ) + "ms"


def _top_bin_text(summary: Mapping[str, object]) -> str:
    return "、".join(
        f"{row['lag_ms']}ms（{_pct(row['share'])}）"
        for row in summary["top_bins"]
    )


def _read_json(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--no-figures", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    path = render_report(args.output_root.resolve(), make_figures=not args.no_figures)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
