"""Notebook-first plotting: a few consolidated dashboards instead of 35 files.

Design:
- builders return matplotlib `Figure` objects and DO NOT save by default;
- the notebook renders them inline (each figure is `plt.close()`d so it shows
  exactly once when `display(fig)` is called);
- `save_dashboards(...)` is the opt-in file path used by the batch CLI; it sets
  the Agg backend locally so headless runs still work.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.figure import Figure
from scipy import stats

from .evaluate import EvalArtifacts
from .style import MICRO_COLOR, MID_COLOR, apply_style, zero_line


def build_dashboards(
    panel: pd.DataFrame,
    artifacts: EvalArtifacts,
    *,
    factor: str,
    primary_h: int,
    labels: list[str],
) -> dict[str, Figure]:
    """Return a small set of named figures (≈4), not 35 separate files.

    Figures are pyplot-managed (so they have an Agg canvas and render inline via
    `display(fig)`), then immediately closed so they do NOT auto-display when the
    calling cell finishes. The notebook shows them on demand via `show_dashboards`.
    """
    apply_style()
    figs: dict[str, Figure] = {}
    figs["factor_health"] = _factor_health_fig(panel, factor=factor)
    for label in labels:
        figs[f"predictiveness_{label}"] = _predictiveness_fig(
            panel, artifacts, factor=factor, label=label, primary_h=primary_h
        )
    if len(labels) >= 2:
        figs["mid_vs_micro_summary"] = _summary_fig(artifacts, primary_h=primary_h)
    for fig in figs.values():
        plt.close(fig)
    return figs


# --------------------------------------------------------------------------- #
# Figure 1: factor health (label-independent)
# --------------------------------------------------------------------------- #
def _factor_health_fig(panel: pd.DataFrame, *, factor: str) -> Figure:
    fig = plt.figure(figsize=(11, 6.4))
    axes = fig.subplots(2, 2)
    fig.suptitle(f"{factor} · 因子健康度", fontsize=12, fontweight="bold")

    raw = _clean(panel.get("raw_factor"))
    z = _clean(panel.get("factor_z"))

    _hist(axes[0, 0], raw, "原始因子分布", with_normal=False)
    _hist(axes[0, 1], z, "标准化因子分布 (叠正态)", with_normal=True)
    _qq(axes[1, 0], z)
    _intraday(axes[1, 1], panel)

    fig.tight_layout(rect=(0, 0, 1, 0.96))
    return fig


# --------------------------------------------------------------------------- #
# Figure 2: predictiveness for one label
# --------------------------------------------------------------------------- #
def _predictiveness_fig(
    panel: pd.DataFrame,
    artifacts: EvalArtifacts,
    *,
    factor: str,
    label: str,
    primary_h: int,
) -> Figure:
    from matplotlib.figure import Figure as _F

    color = MID_COLOR if label == "mid" else MICRO_COLOR
    ret_col = f"ret_{label}_{primary_h}"
    data = panel.dropna(subset=["factor_z", ret_col]).copy() if ret_col in panel else pd.DataFrame()

    fig = plt.figure(figsize=(12, 6.6))
    axes = fig.subplots(2, 3)
    fig.suptitle(f"{factor} · 预测力 ({label}, h={primary_h}s)", fontsize=12, fontweight="bold")

    _hexbin(axes[0, 0], data, ret_col)
    _binned(axes[0, 1], data, ret_col, color)
    _decile(axes[0, 2], artifacts.group_returns.get((primary_h, label, 10), pd.DataFrame()), color)
    _decay(axes[1, 0], artifacts.decay, label, "IC", "IC 随 horizon 衰减", color)
    _decay(axes[1, 1], artifacts.decay, label, "Rank_IC", "Rank_IC 随 horizon 衰减", color)
    _ls_decay(axes[1, 2], artifacts.decay, label, color)

    fig.tight_layout(rect=(0, 0, 1, 0.96))
    return fig


# --------------------------------------------------------------------------- #
# Figure 3: mid vs micro summary
# --------------------------------------------------------------------------- #
def _summary_fig(artifacts: EvalArtifacts, *, primary_h: int) -> Figure:
    fig = plt.figure(figsize=(13, 4.2))
    axes = fig.subplots(1, 3)
    fig.suptitle("同一因子 · mid vs micro 对比", fontsize=12, fontweight="bold")

    for label, color in (("mid", MID_COLOR), ("micro", MICRO_COLOR)):
        dec = _decay_slice(artifacts.decay, label)
        if not dec.empty:
            axes[0].plot(dec["h_s"], dec["IC"], marker="o", label=label, color=color)
            axes[2].plot(dec["h_s"], dec["Rank_IC"], marker="o", label=label, color=color)
        groups = artifacts.group_returns.get((primary_h, label, 10), pd.DataFrame())
        if not groups.empty:
            axes[1].plot(groups["group"], groups["ret"] * 1e4, marker="o", label=label, color=color)

    axes[0].set_title("IC 衰减"); axes[0].set_xlabel("horizon (s)"); axes[0].set_ylabel("IC")
    axes[1].set_title(f"十分组收益 (h={primary_h}s)"); axes[1].set_xlabel("分组"); axes[1].set_ylabel("bps")
    axes[2].set_title("Rank_IC 衰减"); axes[2].set_xlabel("horizon (s)"); axes[2].set_ylabel("Rank_IC")
    for ax in axes:
        zero_line(ax)
        if ax.get_legend_handles_labels()[0]:
            ax.legend()
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    return fig


# --------------------------------------------------------------------------- #
# panel helpers
# --------------------------------------------------------------------------- #
def _clean(s) -> pd.Series:
    if s is None:
        return pd.Series(dtype="float64")
    return pd.to_numeric(s, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()


def _note(ax, msg: str, title: str = "") -> None:
    ax.clear()
    ax.text(0.5, 0.5, msg, ha="center", va="center", fontsize=9, color="#777777", wrap=True)
    if title:
        ax.set_title(title)
    ax.set_xticks([]); ax.set_yticks([]); ax.grid(False)


def _hist(ax, s: pd.Series, title: str, *, with_normal: bool) -> None:
    if s.empty:
        _note(ax, "无可用数据", title); return
    ax.hist(s, bins=80, density=True, alpha=0.6, color=MID_COLOR, edgecolor="none")
    if with_normal and len(s) > 3 and s.std(ddof=1) > 0:
        xs = np.linspace(s.quantile(0.001), s.quantile(0.999), 300)
        ax.plot(xs, stats.norm.pdf(xs, s.mean(), s.std(ddof=1)), color=MICRO_COLOR, lw=1.4, label="正态参考")
        try:
            s.sample(min(len(s), 50000), random_state=0).plot.kde(ax=ax, color="#edae49", lw=1.1, label="KDE")
        except Exception:
            pass
        ax.legend()
    ax.set_title(title); ax.set_ylabel("density")


def _qq(ax, s: pd.Series) -> None:
    if len(s) < 3:
        _note(ax, "无可用数据", "QQ 图"); return
    (osm, osr), (slope, inter, _) = stats.probplot(
        s.sample(min(len(s), 20000), random_state=0), dist="norm", fit=True
    )
    ax.plot(osm, osr, linestyle="none", marker="o", ms=2, color=MID_COLOR, alpha=0.5)
    ax.plot(osm, slope * osm + inter, color=MICRO_COLOR, lw=1.2)
    ax.set_title("标准化因子 QQ 图"); ax.set_xlabel("理论分位"); ax.set_ylabel("样本分位")


def _intraday(ax, panel: pd.DataFrame) -> None:
    if panel.empty or "dt" not in panel:
        _note(ax, "无可用数据", "日内均值/波动"); return
    tmp = panel.dropna(subset=["factor_z"]).copy()
    tmp["minute"] = tmp["dt"].dt.strftime("%H:%M")
    agg = tmp.groupby("minute")["factor_z"].agg(["mean", "std"])
    if agg.empty:
        _note(ax, "无可用数据", "日内均值/波动"); return
    x = np.arange(len(agg))
    ax.plot(x, agg["mean"].to_numpy(), color=MID_COLOR, lw=1.1, label="mean")
    ax.plot(x, agg["std"].to_numpy(), color=MICRO_COLOR, lw=1.0, alpha=0.85, label="std")
    step = max(1, len(agg) // 8)
    ax.set_xticks(x[::step]); ax.set_xticklabels(agg.index[::step], rotation=45, ha="right")
    zero_line(ax)
    ax.set_title("日内 factor_z 均值/波动"); ax.legend()


def _hexbin(ax, data: pd.DataFrame, ret_col: str) -> None:
    if len(data) < 5:
        _note(ax, "样本不足", "因子 vs 收益 (hexbin)"); return
    hb = ax.hexbin(data["factor_z"], data[ret_col] * 1e4, gridsize=45, mincnt=1, cmap="viridis", linewidths=0)
    ax.figure.colorbar(hb, ax=ax, label="count", shrink=0.85)
    zero_line(ax)
    ax.set_title("因子 vs 未来收益"); ax.set_xlabel("factor_z"); ax.set_ylabel("收益 (bps)")


def _binned(ax, data: pd.DataFrame, ret_col: str, color: str) -> None:
    if len(data) < 10 or data["factor_z"].nunique() < 2:
        _note(ax, "样本不足", "分桶因子 vs 收益"); return
    d = data.copy()
    bins = min(50, d["factor_z"].nunique())
    d["bin"] = pd.qcut(d["factor_z"].rank(method="first"), q=bins, labels=False, duplicates="drop")
    agg = d.groupby("bin").agg(x=("factor_z", "mean"), y=(ret_col, "mean"))
    ax.plot(agg["x"], agg["y"] * 1e4, marker="o", ms=2.5, lw=1.0, color=color)
    zero_line(ax)
    ax.set_title("分桶因子 vs 平均收益"); ax.set_xlabel("factor_z 桶均值"); ax.set_ylabel("收益 (bps)")


def _decile(ax, groups: pd.DataFrame, color: str) -> None:
    if groups.empty:
        _note(ax, "无可用数据", "十分组收益"); return
    ax.bar(groups["group"].astype(int).astype(str), groups["ret"] * 1e4, color=color, alpha=0.85)
    zero_line(ax)
    ax.set_title("十分组平均收益"); ax.set_xlabel("分组"); ax.set_ylabel("收益 (bps)")


def _decay_slice(decay: pd.DataFrame, label: str) -> pd.DataFrame:
    if decay.empty:
        return pd.DataFrame()
    mode = "cross_section" if (decay["ic_mode"].eq("cross_section") & decay["IC"].notna()).any() else "pooled"
    return decay[(decay["label"].eq(label)) & (decay["ic_mode"].eq(mode))].sort_values("h_s")


def _decay(ax, decay: pd.DataFrame, label: str, metric: str, title: str, color: str) -> None:
    d = _decay_slice(decay, label)
    if d.empty or metric not in d:
        _note(ax, "无可用数据", title); return
    ax.plot(d["h_s"], d[metric], marker="o", color=color)
    zero_line(ax)
    ax.set_title(title); ax.set_xlabel("horizon (s)"); ax.set_ylabel(metric)


def _ls_decay(ax, decay: pd.DataFrame, label: str, color: str) -> None:
    d = _decay_slice(decay, label)
    if d.empty or "LS_ret_bps" not in d:
        _note(ax, "无可用数据", "多空收益 vs 成本"); return
    ax.plot(d["h_s"], d["LS_ret_bps"], marker="o", color=color, label="LS 毛收益")
    ax.set_title("多空毛收益 (bps) 随 horizon"); ax.set_xlabel("horizon (s)"); ax.set_ylabel("bps")
    zero_line(ax)
    ax.legend()


# --------------------------------------------------------------------------- #
# opt-in file path for the batch CLI (≈4 files, not 35)
# --------------------------------------------------------------------------- #
def save_dashboards(
    panel: pd.DataFrame,
    artifacts: EvalArtifacts,
    *,
    output_root: Path,
    factor: str,
    primary_h: int,
    labels: list[str],
) -> list[Path]:
    import matplotlib

    matplotlib.use("Agg")  # headless, local to the save path
    out_dir = output_root / "plots" / factor
    out_dir.mkdir(parents=True, exist_ok=True)
    figs = build_dashboards(panel, artifacts, factor=factor, primary_h=primary_h, labels=labels)
    written: list[Path] = []
    for name, fig in figs.items():
        path = out_dir / f"{name}.png"
        fig.savefig(path, bbox_inches="tight")
        written.append(path)
    return written


# Backwards-compatible alias used by run.py / older callers.
def make_primary_plots(
    panel: pd.DataFrame,
    artifacts: EvalArtifacts,
    *,
    output_root: Path,
    factor: str,
    primary_h: int,
    labels: list[str],
) -> list[Path]:
    return save_dashboards(
        panel, artifacts, output_root=output_root, factor=factor, primary_h=primary_h, labels=labels
    )
