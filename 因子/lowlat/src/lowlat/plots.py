from __future__ import annotations

from pathlib import Path

import matplotlib
import numpy as np
import pandas as pd

from .style import apply_style

matplotlib.use("Agg", force=True)


def plot_clock_periodicity(periodicity: pd.DataFrame, *, path: str | Path | None = None):
    import matplotlib.pyplot as plt

    apply_style()
    groups = [g for g in ["order", "cancel", "trade", "all"] if g in set(periodicity["group"])]
    if not groups:
        groups = sorted(periodicity["group"].unique())
    fig, axes = plt.subplots(len(groups), 1, figsize=(10, 2.4 * len(groups)), sharex=True)
    if len(groups) == 1:
        axes = [axes]
    for ax, group in zip(axes, groups):
        part = periodicity[periodicity["group"] == group]
        ax.plot(part["rem_ms"], part["share"], lw=1.0)
        ax.axhline(float(part["expected_share"].iloc[0]), color="#444444", lw=0.8, ls="--")
        ax.set_title(f"HS1 秒内毫秒余数分布 - {group}")
        ax.set_ylabel("占比")
    axes[-1].set_xlabel("秒内毫秒余数")
    fig.tight_layout()
    if path is not None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path)
    return fig


def plot_runs_in_process(rip: pd.DataFrame, *, path: str | Path | None = None):
    import matplotlib.pyplot as plt

    apply_style()
    fig, ax = plt.subplots(figsize=(10, 3.5))
    if len(rip):
        ax.plot(pd.to_datetime(rip["interval_start"]), rip["runs_in_process"], label=">=10 messages")
        ax.plot(pd.to_datetime(rip["interval_start"]), rip["runs_in_process_all"], label="all runs", alpha=0.7)
    ax.set_title("HS4 RunsInProcess 日内强度")
    ax.set_xlabel("时间")
    ax.set_ylabel("时间加权 run 数")
    ax.legend()
    fig.tight_layout()
    if path is not None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path)
    return fig


def plot_runs_sensitivity(sensitivity: pd.DataFrame, *, path: str | Path | None = None):
    import matplotlib.pyplot as plt

    apply_style()
    fig, ax = plt.subplots(figsize=(7.5, 3.8))
    if len(sensitivity):
        for qty_tol, part in sensitivity.groupby("qty_tol"):
            part = part.sort_values("link_window_ms")
            ax.plot(
                part["link_window_ms"],
                part["cancel_link_rate"],
                marker="o",
                label=f"qty_tol={float(qty_tol):.1f}",
            )
    ax.set_title("HS3 sensitivity: cancel link rate")
    ax.set_xlabel("link window ms")
    ax.set_ylabel("linked cancels / total cancels")
    ax.legend()
    fig.tight_layout()
    if path is not None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path)
    return fig


def plot_case_timeline(case_events: pd.DataFrame, *, path: str | Path | None = None):
    import matplotlib.pyplot as plt

    apply_style()
    fig, ax = plt.subplots(figsize=(10, 3.8))
    if len(case_events):
        rel_ms = pd.to_numeric(case_events["rel_ms"], errors="coerce")
        if rel_ms.nunique(dropna=True) <= 1 and "event_idx" in case_events.columns:
            x = pd.to_numeric(case_events["event_idx"], errors="coerce")
            x_label = "同时间戳内消息序号"
        else:
            x = rel_ms
            x_label = "相对首条消息的毫秒"
        if "best_bid" in case_events.columns and case_events["best_bid"].gt(0).any():
            ax.step(x, case_events["best_bid"].replace(0, np.nan), where="post", label="best bid", lw=1.0)
        if "best_ask" in case_events.columns and case_events["best_ask"].gt(0).any():
            ax.step(x, case_events["best_ask"].replace(0, np.nan), where="post", label="best ask", lw=1.0)
        markers = {"order": "o", "cancel": "x", "trade": "s"}
        for etype, part in case_events.groupby("etype"):
            y = part["price"].where(part["price"] > 0)
            if y.notna().any():
                px = x.loc[part.index] if hasattr(x, "loc") else x
                ax.scatter(px, y, marker=markers.get(str(etype), "o"), s=28, label=str(etype))
        title_bits = [
            f"HS6 run_id={int(case_events['run_id'].iloc[0])}",
            f"{case_events['run_side'].iloc[0]}",
            str(case_events["price_trend"].iloc[0]),
            str(case_events["terminal_type"].iloc[0]),
        ]
        ax.set_title(" / ".join(title_bits))
    else:
        ax.set_title("HS6 案例时间轴")
    ax.set_xlabel(x_label if len(case_events) else "相对首条消息的毫秒")
    ax.set_ylabel("价格")
    ax.legend()
    fig.tight_layout()
    if path is not None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path)
    return fig


def plot_response_hazard(hazard: pd.DataFrame, *, path: str | Path | None = None):
    import matplotlib.pyplot as plt

    apply_style()
    fig, ax = plt.subplots(figsize=(10, 3.8))
    labels = {
        "same_side_order": "同侧新挂",
        "same_side_cancel": "同侧撤单",
        "trade_against_improved_quote": "打改善价成交",
    }
    if len(hazard):
        for kind, part in hazard.groupby("response_kind"):
            ax.plot(part["lag_ms"], part["hazard"], label=labels.get(str(kind), str(kind)))
    ax.set_title("HS2 报价改善后的响应风险率")
    ax.set_xlabel("报价改善后的延迟毫秒")
    ax.set_ylabel("hazard")
    ax.legend()
    fig.tight_layout()
    if path is not None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(path)
    return fig


def plot_cross_section(matrix: pd.DataFrame, *, output_dir: str | Path) -> list[Path]:
    """Write the four cross-section figures required by the expansion plan."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = [
        out / "cross_peak_ms_hist.png",
        out / "cross_long_share_by_stratum.png",
        out / "cross_rip_vs_activity.png",
        out / "cross_stability_heatmap.png",
    ]
    _plot_cross_peak_ms_hist(matrix, path=paths[0])
    _plot_cross_long_share_by_stratum(matrix, path=paths[1])
    _plot_cross_rip_vs_activity(matrix, path=paths[2])
    _plot_cross_stability_heatmap(matrix, path=paths[3])
    return paths


def _plot_cross_peak_ms_hist(matrix: pd.DataFrame, *, path: Path):
    import matplotlib.pyplot as plt

    apply_style()
    fig, ax = plt.subplots(figsize=(7.5, 4.0))
    values = pd.to_numeric(matrix.get("all_peak_ms", pd.Series(dtype=float)), errors="coerce").dropna()
    if len(values):
        bins = sorted(values.unique())
        ax.hist(values, bins=max(5, min(30, len(bins))), color="#2f6f9f", alpha=0.85)
        ax.axvline(150, color="#d1495b", lw=1.0, ls="--", label="150ms")
        ax.legend()
    ax.set_title("Cross-section HS1 peak_ms")
    ax.set_xlabel("peak_ms")
    ax.set_ylabel("samples")
    fig.tight_layout()
    fig.savefig(path)
    return fig


def _plot_cross_long_share_by_stratum(matrix: pd.DataFrame, *, path: Path):
    import matplotlib.pyplot as plt

    apply_style()
    fig, ax = plt.subplots(figsize=(7.5, 4.0))
    if len(matrix) and {"stratum", "long_message_share"}.issubset(matrix.columns):
        order = [x for x in ["high", "medium", "low"] if x in set(matrix["stratum"].astype(str))]
        if not order:
            order = sorted(matrix["stratum"].dropna().astype(str).unique())
        data = [pd.to_numeric(matrix.loc[matrix["stratum"].astype(str) == s, "long_message_share"], errors="coerce").dropna() for s in order]
        if any(len(x) for x in data):
            ax.boxplot(data, labels=order, showfliers=False)
            for i, values in enumerate(data, start=1):
                if len(values):
                    ax.scatter(np.full(len(values), i), values, s=18, alpha=0.75)
    ax.axhline(0.60, color="#444444", lw=0.8, ls="--", label="H&S 60%")
    ax.set_title("Long-message share by activity stratum")
    ax.set_xlabel("stratum")
    ax.set_ylabel("long_message_share")
    ax.legend()
    fig.tight_layout()
    fig.savefig(path)
    return fig


def _plot_cross_rip_vs_activity(matrix: pd.DataFrame, *, path: Path):
    import matplotlib.pyplot as plt

    apply_style()
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    if len(matrix):
        x = pd.to_numeric(matrix.get("events", pd.Series(dtype=float)), errors="coerce")
        y = pd.to_numeric(matrix.get("mean_runs_in_process", pd.Series(dtype=float)), errors="coerce")
        board = matrix.get("board", pd.Series("", index=matrix.index)).astype(str)
        for label, part_idx in board.groupby(board).groups.items():
            idx = list(part_idx)
            ax.scatter(x.iloc[idx], y.iloc[idx], s=24, alpha=0.8, label=label or "unknown")
    ax.set_title("RunsInProcess vs daily activity")
    ax.set_xlabel("events")
    ax.set_ylabel("mean_runs_in_process")
    ax.legend()
    fig.tight_layout()
    fig.savefig(path)
    return fig


def _plot_cross_stability_heatmap(matrix: pd.DataFrame, *, path: Path):
    import matplotlib.pyplot as plt

    apply_style()
    fig, ax = plt.subplots(figsize=(9.0, 4.8))
    if len(matrix) and {"code", "date"}.issubset(matrix.columns):
        value_col = "all_peak_ms" if "all_peak_ms" in matrix.columns else "long_message_share"
        pivot = matrix.pivot_table(index="code", columns="date", values=value_col, aggfunc="mean")
        if not pivot.empty:
            im = ax.imshow(pivot.values, aspect="auto", cmap="viridis")
            ax.set_xticks(range(len(pivot.columns)))
            ax.set_xticklabels([str(x) for x in pivot.columns], rotation=45, ha="right")
            ax.set_yticks(range(len(pivot.index)))
            ax.set_yticklabels([str(x) for x in pivot.index])
            fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02, label=value_col)
    ax.set_title("Cross-section stability heatmap")
    ax.set_xlabel("date")
    ax.set_ylabel("code")
    fig.tight_layout()
    fig.savefig(path)
    return fig
