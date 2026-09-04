#!/usr/bin/env python3
"""从最终派生表生成开盘五分钟订单股数分布报告。"""

from __future__ import annotations

import argparse
import hashlib
from html import escape
from pathlib import Path
from typing import Mapping, Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np
import pandas as pd
import yaml


PLOT_NAMES = (
    "01_top100_exact_qty.png",
    "02_exact_rank_frequency.png",
    "03_log_binned_pmf_ccdf.png",
    "04_period_comparison.png",
    "05_monthly_top_qty_heatmap.png",
    "06_remainder100_by_side.png",
)
PERIODS = ("2024", "2025", "2026H1")
COLORS = {
    "all": "#235789",
    "2024": "#235789",
    "2025": "#F18F01",
    "2026H1": "#C73E1D",
    "B": "#2A9D8F",
    "S": "#E76F51",
    "highlight": "#C73E1D",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_config(path: Path) -> dict[str, object]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("报告配置必须是 mapping")
    report = raw.get("report")
    if not isinstance(report, Mapping):
        raise ValueError("报告配置缺少 report")
    return dict(raw)


def _load_tables(root: Path) -> dict[str, pd.DataFrame]:
    paths = {
        "exact": root / "tables/qty_distribution_exact.parquet",
        "log_bins": root / "tables/qty_distribution_log_bins.parquet",
        "remainder100": root / "tables/qty_distribution_remainder100.parquet",
        "summary": root / "tables/qty_summary.parquet",
        "quality": root / "quality/daily_quality.parquet",
    }
    missing = [str(path) for path in paths.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"报告输入缺失: {missing}")
    return {name: pd.read_parquet(path) for name, path in paths.items()}


def _load_daily(root: Path) -> pd.DataFrame:
    paths = sorted((root / "daily").glob("date=*/qty_counts.parquet"))
    if not paths:
        raise FileNotFoundError("报告需要日级 qty_counts.parquet")
    frames = [pd.read_parquet(path) for path in paths]
    daily = pd.concat(frames, ignore_index=True)
    required = {"date", "qty", "side", "order_count"}
    if not required.issubset(daily.columns):
        raise ValueError("日级计数表字段不完整")
    return daily


def _style() -> None:
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": [
                "Noto Sans CJK SC",
                "Microsoft YaHei",
                "SimHei",
                "Arial Unicode MS",
                "DejaVu Sans",
            ],
            "axes.unicode_minus": False,
            "axes.grid": True,
            "grid.alpha": 0.22,
            "figure.facecolor": "white",
            "axes.facecolor": "#FAFAFA",
        }
    )


def _subtitle(daily: pd.DataFrame, total: int, revision: str) -> str:
    dates = daily["date"].astype(str)
    return (
        f"样本 {dates.min()} 至 {dates.max()} ｜ [09:30:00,09:35:00) ｜ "
        f"有效订单 {total:,} ｜ 订单等权 ｜ revision {revision}"
    )


def _save(fig: plt.Figure, path: Path, *, dpi: int) -> None:
    fig.tight_layout()
    fig.savefig(path, dpi=dpi, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def _plot_top_exact(
    exact: pd.DataFrame,
    path: Path,
    *,
    top_n: int,
    size: tuple[float, float],
    dpi: int,
    subtitle: str,
) -> pd.DataFrame:
    top = (
        exact.loc[exact["scope_type"].eq("all")]
        .sort_values("qty_rank", kind="mergesort")
        .head(top_n)
        .copy()
    )
    positions = np.arange(len(top))
    colors = [
        COLORS["highlight"] if int(qty) in {100, 200, 500, 1_000} else COLORS["all"]
        for qty in top["qty"]
    ]
    fig, ax = plt.subplots(figsize=size)
    ax.bar(positions, top["order_mass"], color=colors, width=0.82)
    ax.set_title("全样本高频精确订单股数\n" + subtitle, fontsize=11)
    ax.set_xlabel("订单股数（按频数排序）")
    ax.set_ylabel("订单占比")
    step = max(1, len(top) // 25)
    selected = positions[::step]
    ax.set_xticks(selected, top.iloc[::step]["qty"].astype(str), rotation=70, fontsize=7)
    _save(fig, path, dpi=dpi)
    return top


def _plot_rank_frequency(
    exact: pd.DataFrame,
    path: Path,
    *,
    size: tuple[float, float],
    dpi: int,
    subtitle: str,
) -> None:
    all_rows = exact.loc[exact["scope_type"].eq("all")].sort_values("qty_rank")
    fig, ax = plt.subplots(figsize=size)
    ax.loglog(all_rows["qty_rank"], all_rows["order_count"], color=COLORS["all"])
    ax.set_title("精确订单股数的排名—频数\n" + subtitle, fontsize=11)
    ax.set_xlabel("频数排名")
    ax.set_ylabel("订单数")
    _save(fig, path, dpi=dpi)


def _bin_midpoint(frame: pd.DataFrame) -> np.ndarray:
    return np.sqrt(
        frame["bin_left"].to_numpy(dtype=float)
        * frame["bin_right"].to_numpy(dtype=float)
    )


def _plot_pmf_ccdf(
    log_bins: pd.DataFrame,
    path: Path,
    *,
    size: tuple[float, float],
    dpi: int,
    subtitle: str,
) -> None:
    rows = log_bins.loc[
        log_bins["scope_type"].eq("all") & log_bins["scope_value"].eq("all")
    ].sort_values("bin_index")
    x = _bin_midpoint(rows)
    fig, axes = plt.subplots(2, 1, figsize=size, sharex=True)
    positive = rows["order_mass"].to_numpy(dtype=float) > 0
    axes[0].loglog(x[positive], rows.loc[positive, "order_mass"], color=COLORS["all"])
    axes[0].set_ylabel("PMF")
    axes[1].loglog(x, rows["ccdf"], color=COLORS["all"])
    axes[1].set_ylabel("CCDF")
    axes[1].set_xlabel("订单股数（固定对数分箱）")
    fig.suptitle("订单股数的固定对数分箱\n" + subtitle, fontsize=11)
    _save(fig, path, dpi=dpi)


def _plot_periods(
    log_bins: pd.DataFrame,
    path: Path,
    *,
    size: tuple[float, float],
    dpi: int,
    subtitle: str,
) -> tuple[tuple[float, float], tuple[float, float]]:
    rows = log_bins.loc[log_bins["scope_type"].eq("period")].copy()
    if set(rows["scope_value"].astype(str)) != set(PERIODS):
        raise ValueError("时期分布必须包含 2024、2025 和 2026H1")
    positive_values = rows.loc[rows["order_mass"].gt(0), "order_mass"].to_numpy(float)
    x_all = _bin_midpoint(rows)
    x_limits = (float(x_all.min()), float(x_all.max()))
    y_limits = (float(positive_values.min() * 0.8), float(positive_values.max() * 1.25))
    fig, ax = plt.subplots(figsize=size)
    for period in PERIODS:
        selected = rows.loc[rows["scope_value"].astype(str).eq(period)].sort_values(
            "bin_index"
        )
        positive = selected["order_mass"].gt(0).to_numpy()
        ax.loglog(
            _bin_midpoint(selected)[positive],
            selected.loc[positive, "order_mass"],
            label=period,
            color=COLORS[period],
        )
    ax.set_xlim(*x_limits)
    ax.set_ylim(*y_limits)
    ax.set_title("分时期订单股数分布（共同分箱与坐标轴）\n" + subtitle, fontsize=11)
    ax.set_xlabel("订单股数")
    ax.set_ylabel("订单占比")
    ax.legend()
    _save(fig, path, dpi=dpi)
    return x_limits, y_limits


def _monthly_matrix(daily: pd.DataFrame, top_qty: Sequence[int]) -> pd.DataFrame:
    frame = daily.copy()
    frame["month"] = frame["date"].astype(str).str.slice(0, 7)
    totals = frame.groupby("month", sort=True)["order_count"].sum()
    selected = frame.loc[frame["qty"].isin(top_qty)]
    matrix = selected.pivot_table(
        index="month",
        columns="qty",
        values="order_count",
        aggfunc="sum",
        fill_value=0,
    )
    matrix = matrix.reindex(index=totals.index, columns=list(top_qty), fill_value=0)
    return matrix.div(totals, axis=0)


def _plot_monthly_heatmap(
    matrix: pd.DataFrame,
    path: Path,
    *,
    size: tuple[float, float],
    dpi: int,
    subtitle: str,
) -> None:
    fig, ax = plt.subplots(figsize=size)
    image = ax.imshow(matrix.to_numpy(dtype=float), aspect="auto", cmap="YlOrRd")
    ax.set_title("全样本 Top 订单股数的月度占比\n" + subtitle, fontsize=11)
    ax.set_xlabel("订单股数（全样本 Top 冻结）")
    ax.set_ylabel("月份")
    ax.set_xticks(np.arange(len(matrix.columns)), matrix.columns.astype(str), rotation=70, fontsize=7)
    ax.set_yticks(np.arange(len(matrix.index)), matrix.index.astype(str), fontsize=7)
    fig.colorbar(image, ax=ax, label="当月有效订单占比")
    _save(fig, path, dpi=dpi)


def _plot_remainders(
    remainder: pd.DataFrame,
    path: Path,
    *,
    size: tuple[float, float],
    dpi: int,
    subtitle: str,
) -> tuple[str, ...]:
    sides = tuple(side for side in ("B", "S") if side in set(remainder["side"].astype(str)))
    if sides != ("B", "S"):
        raise ValueError("余数图必须分别包含买单和卖单")
    fig, axes = plt.subplots(2, 1, figsize=size, sharex=True, sharey=True)
    for ax, side, label in zip(axes, sides, ("买单", "卖单"), strict=True):
        rows = remainder.loc[remainder["side"].astype(str).eq(side)].sort_values(
            "remainder100"
        )
        ax.bar(rows["remainder100"], rows["order_mass"], color=COLORS[side], width=0.9)
        ax.set_ylabel(f"{label}占比")
    axes[-1].set_xlabel("qty % 100")
    fig.suptitle("订单股数除以 100 的余数（买卖分开）\n" + subtitle, fontsize=11)
    _save(fig, path, dpi=dpi)
    return sides


def _html_report(
    *,
    root: Path,
    revision: str,
    subtitle: str,
    top: pd.DataFrame,
    summary: pd.DataFrame,
    quality: pd.DataFrame,
    source_hashes: Mapping[str, str],
) -> str:
    top_table = top[["qty_rank", "qty", "order_count", "order_mass", "cumulative_mass"]].to_html(
        index=False,
        table_id="top-table",
        classes="sortable",
        float_format=lambda value: f"{value:.8f}",
    )
    summary_table = summary.to_html(index=False, float_format=lambda value: f"{value:.8f}")
    quality_table = quality.to_html(index=False, float_format=lambda value: f"{value:.6f}")
    sources = "".join(
        f"<li><code>{escape(name)}</code>：<code>{digest}</code></li>"
        for name, digest in source_hashes.items()
    )
    images = "".join(
        f'<figure><img src="plots/{name}" alt="{name}"><figcaption>{name}</figcaption></figure>'
        for name in PLOT_NAMES
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>开盘五分钟订单股数分布</title>
<style>
body{{font-family:"Microsoft YaHei",sans-serif;max-width:1280px;margin:2rem auto;padding:0 1rem;color:#1f2933}}
img{{max-width:100%;height:auto}} table{{border-collapse:collapse;width:100%;font-size:.86rem}}
th,td{{border:1px solid #d8dee4;padding:.35rem;text-align:right}} th{{background:#eef2f6;cursor:pointer}}
code{{overflow-wrap:anywhere}} figure{{margin:2rem 0}} .note{{background:#fff7e6;padding:1rem;border-left:4px solid #f18f01}}
</style></head><body>
<h1>开盘五分钟订单股数分布</h1>
<p>{escape(subtitle)}</p>
<p class="note">研究边界：本报告只描述订单股数分布。整数数量尖峰不能用来判断订单来源、参与者类型或后续价格表现。</p>
<h2>图表</h2>{images}
<h2>全样本高频精确数量</h2>{top_table}
<h2>摘要统计</h2>{summary_table}
<h2>日级质量门</h2>{quality_table}
<h2>数据来源与 SHA-256</h2><ul>{sources}</ul>
<p>业务 revision：<code>{escape(revision)}</code></p>
<script>
document.querySelectorAll('table.sortable th').forEach((th,i)=>th.onclick=()=>{{
const tbody=th.closest('table').tBodies[0];const rows=[...tbody.rows];
rows.sort((a,b)=>Number(a.cells[i].innerText)-Number(b.cells[i].innerText));rows.forEach(r=>tbody.appendChild(r));}});
</script></body></html>"""


def render_report(
    *, output_root: str | Path, revision: str, config_path: str | Path
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    config = Path(config_path).expanduser().resolve()
    raw = _load_config(config)
    report = raw["report"]
    if not isinstance(report, Mapping):
        raise ValueError("报告配置错误")
    size = (
        float(report["figure_width_inches"]),
        float(report["figure_height_inches"]),
    )
    dpi = int(report["plot_dpi"])
    tables = _load_tables(root)
    daily = _load_daily(root)
    exact = tables["exact"]
    total = int(exact.loc[exact["scope_type"].eq("all"), "order_count"].sum())
    subtitle = _subtitle(daily, total, revision)
    plots = root / "plots"
    plots.mkdir(parents=True, exist_ok=True)
    _style()
    top = _plot_top_exact(
        exact,
        plots / PLOT_NAMES[0],
        top_n=int(report["top_exact_qty"]),
        size=size,
        dpi=dpi,
        subtitle=subtitle,
    )
    _plot_rank_frequency(exact, plots / PLOT_NAMES[1], size=size, dpi=dpi, subtitle=subtitle)
    _plot_pmf_ccdf(
        tables["log_bins"], plots / PLOT_NAMES[2], size=size, dpi=dpi, subtitle=subtitle
    )
    x_limits, y_limits = _plot_periods(
        tables["log_bins"], plots / PLOT_NAMES[3], size=size, dpi=dpi, subtitle=subtitle
    )
    top_monthly = top.head(int(report["period_top_exact_qty"]))["qty"].astype(int).tolist()
    monthly = _monthly_matrix(daily, top_monthly)
    _plot_monthly_heatmap(
        monthly, plots / PLOT_NAMES[4], size=size, dpi=dpi, subtitle=subtitle
    )
    remainder_sides = _plot_remainders(
        tables["remainder100"], plots / PLOT_NAMES[5], size=size, dpi=dpi, subtitle=subtitle
    )
    source_paths = {
        "tables/qty_distribution_exact.parquet": root / "tables/qty_distribution_exact.parquet",
        "tables/qty_distribution_log_bins.parquet": root / "tables/qty_distribution_log_bins.parquet",
        "tables/qty_distribution_remainder100.parquet": root / "tables/qty_distribution_remainder100.parquet",
        "tables/qty_summary.parquet": root / "tables/qty_summary.parquet",
        "quality/daily_quality.parquet": root / "quality/daily_quality.parquet",
    }
    source_hashes = {name: _sha256(path) for name, path in source_paths.items()}
    html = _html_report(
        root=root,
        revision=revision,
        subtitle=subtitle,
        top=top,
        summary=tables["summary"],
        quality=tables["quality"],
        source_hashes=source_hashes,
    )
    (root / "order_qty_distribution.html").write_text(html, encoding="utf-8")
    return {
        "valid_order_count": total,
        "plot_names": list(PLOT_NAMES),
        "period_common_x_limits": list(x_limits),
        "period_common_y_limits": list(y_limits),
        "remainder_sides": list(remainder_sides),
        "monthly_top_qty": top_monthly,
        "source_hashes": source_hashes,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args(argv)
    result = render_report(
        output_root=args.output_root,
        revision=args.revision,
        config_path=args.config,
    )
    print(yaml.safe_dump(result, allow_unicode=True, sort_keys=True), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
