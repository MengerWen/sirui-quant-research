#!/usr/bin/env python3
"""Render the C7 exact-depth descriptive tables without recomputation."""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
import sys
from collections.abc import Sequence

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


PLOT_NAMES = (
    "01_joint_relation_execution.png",
    "02_ratio_exact_all_qty.png",
    "03_exact_depletion_all_depth_qty.png",
    "04_overlap_all_qty.png",
    "05_q_gt_d_depletion_all_qty.png",
    "06_lagged_exact_match.png",
    "07_order_type_price_reach.png",
)


def _load(root: Path, name: str) -> pd.DataFrame:
    path = root / "tables" / name
    if not path.is_file():
        raise FileNotFoundError(path)
    return pd.read_parquet(path)


def _save(fig: plt.Figure, path: Path) -> None:
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _all_scope(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.loc[
        frame["scope_type"].astype(str).eq("all")
        & frame["scope_value"].astype(str).eq("all")
    ].copy()


def _plot_joint(frame: pd.DataFrame, path: Path) -> None:
    relations = ("Q<D", "Q=D", "Q>D")
    statuses = (
        "no_exact_depletion_no_penetration",
        "exact_best_depletion",
        "penetrated_next_level",
    )
    selected = _all_scope(frame)
    counts = selected.pivot_table(
        index="q_relation", columns="execution_status", values="order_count",
        aggfunc="sum", fill_value=0,
    ).reindex(index=relations, columns=statuses, fill_value=0)
    denominator = float(counts.to_numpy().sum())
    masses = counts / denominator if denominator else counts.astype(float)
    fig, ax = plt.subplots(figsize=(11, 5))
    image = ax.imshow(masses.to_numpy(), cmap="Blues", aspect="auto")
    for row in range(len(relations)):
        for column in range(len(statuses)):
            ax.text(column, row, f"{int(counts.iloc[row, column]):,}\n{masses.iloc[row, column]:.3%}", ha="center", va="center")
    ax.set_xticks(range(len(statuses)), statuses, rotation=20, ha="right")
    ax.set_yticks(range(len(relations)), relations)
    ax.set_title("Q relation × execution status")
    fig.colorbar(image, ax=ax, label="pooled order mass")
    _save(fig, path)


def _quantity_rows(frame: pd.DataFrame, event_subset: str, role: str | None = None) -> pd.DataFrame:
    selected = _all_scope(frame)
    selected = selected.loc[selected["event_subset"].astype(str).eq(event_subset)]
    if role is not None:
        selected = selected.loc[selected["quantity_role"].astype(str).eq(role)]
    return selected.sort_values("qty").reset_index(drop=True)


def _plot_quantity_panels(
    series: Sequence[tuple[str, pd.DataFrame]], path: Path, *, title: str
) -> int:
    fig, axes = plt.subplots(
        len(series), 2, figsize=(12, max(4, 3.5 * len(series))), squeeze=False
    )
    points = 0
    for row, (label, frame) in enumerate(series):
        ordered = frame.sort_values("qty")
        ranked = frame.sort_values(["order_count", "qty"], ascending=[False, True])
        points += len(ordered)
        axes[row, 0].scatter(ordered["qty"], ordered["order_count"], s=12)
        if not ordered.empty and ordered["qty"].gt(0).all() and ordered["order_count"].gt(0).all():
            axes[row, 0].set_xscale("log")
            axes[row, 0].set_yscale("log")
        axes[row, 0].set_xlabel("exact quantity")
        axes[row, 0].set_ylabel("order count")
        axes[row, 0].set_title(f"{label}: exact quantity")
        axes[row, 1].scatter(np.arange(1, len(ranked) + 1), ranked["order_count"], s=12)
        if not ranked.empty and ranked["order_count"].gt(0).all():
            axes[row, 1].set_yscale("log")
        axes[row, 1].set_xlabel("frequency rank (all rows)")
        axes[row, 1].set_ylabel("order count")
        axes[row, 1].set_title(f"{label}: rank-frequency")
    fig.suptitle(title)
    _save(fig, path)
    return points


def _plot_lag(frame: pd.DataFrame, path: Path) -> None:
    selected = frame.sort_values("offset_ms")
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.plot(selected["offset_ms"], selected["exact_qty_match_mass"], marker="o")
    ax.axvline(0, color="black", linewidth=1)
    ax.axvspan(0, max(1, int(selected["offset_ms"].max())), alpha=0.08, color="orange", label="future offsets: descriptive only")
    ax.set_xlabel("offset (ms)")
    ax.set_ylabel("exact quantity match mass")
    ax.set_title("Lagged opponent-best exact quantity match")
    ax.legend()
    _save(fig, path)


def _plot_reach(frame: pd.DataFrame, path: Path) -> None:
    selected = frame.copy()
    selected["label"] = selected["dimension_type"].astype(str) + ":" + selected["dimension_value"].astype(str)
    grouped = selected.groupby(["label", "q_relation"], as_index=False)["order_count"].sum()
    pivot = grouped.pivot(index="label", columns="q_relation", values="order_count").fillna(0)
    fig, ax = plt.subplots(figsize=(12, max(4, 0.35 * len(pivot) + 2)))
    pivot.plot(kind="barh", stacked=True, ax=ax)
    ax.set_xlabel("order count")
    ax.set_ylabel("order type / price reach")
    ax.set_title("Q relation by order type and price reach")
    _save(fig, path)


def render_report(*, run_root: str | Path) -> Path:
    root = Path(run_root).resolve()
    plots = root / "plots"
    plots.mkdir(parents=True, exist_ok=True)
    joint = _load(root, "joint_relation_execution.parquet")
    qty = _load(root, "qty_frequency_exact.parquet")
    lag = _load(root, "lagged_depth_match.parquet")
    reach = _load(root, "order_type_price_reach.parquet")
    _plot_joint(joint, plots / PLOT_NAMES[0])
    plotted = {
        PLOT_NAMES[1]: _plot_quantity_panels(
            [("Q=D", _quantity_rows(qty, "ratio_exact_submit_qty"))],
            plots / PLOT_NAMES[1], title="All exact quantities for Q=D",
        ),
        PLOT_NAMES[2]: _plot_quantity_panels(
            [("exact depletion D", _quantity_rows(qty, "exact_depletion_depth_qty"))],
            plots / PLOT_NAMES[2], title="All depth quantities for exact depletion",
        ),
        PLOT_NAMES[3]: _plot_quantity_panels(
            [("Q=D and exact depletion", _quantity_rows(qty, "ratio_exact_and_depletion_qty"))],
            plots / PLOT_NAMES[3], title="All overlap quantities",
        ),
        PLOT_NAMES[4]: _plot_quantity_panels(
            [
                ("Q>D exact depletion: Q", _quantity_rows(qty, "depletion_with_q_gt_d_submit_qty")),
                ("Q>D exact depletion: D", _quantity_rows(qty, "depletion_with_q_gt_d_depth_qty")),
            ],
            plots / PLOT_NAMES[4], title="All Q and D quantities for Q>D exact depletion",
        ),
    }
    _plot_lag(lag, plots / PLOT_NAMES[5])
    _plot_reach(reach, plots / PLOT_NAMES[6])
    manifest = {
        "schema_version": "c7-exact-depth-plot-manifest-v1",
        "all_exact_quantity_rows_drawn": True,
        "quantity_points_by_plot": plotted,
        "plots": list(PLOT_NAMES),
    }
    (plots / "plot_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    run_manifest = {}
    if (root / "run_manifest.json").is_file():
        run_manifest = json.loads((root / "run_manifest.json").read_text(encoding="utf-8"))
    sections = [
        "<h1>C7.1 exact-depth market pattern</h1>",
        f"<p>Revision: {html.escape(str(run_manifest.get('revision', 'pending')))}</p>",
        "<p>Sample window: [09:30:00,09:35:00). Pooled order count is the denominator.</p>",
        "<p>Positive offsets in the lag table are descriptive only.</p>",
    ]
    for name in PLOT_NAMES:
        sections.append(f'<h2>{html.escape(name)}</h2><img src="plots/{html.escape(name)}" alt="{html.escape(name)}">')
    for title, filename, frame in (
        ("Joint relation and execution", "tables/joint_relation_execution.parquet", joint),
        (
            "Complete exact quantity frequencies (all-scope)",
            "tables/qty_frequency_exact.parquet",
            _all_scope(qty),
        ),
        ("Lagged depth match", "tables/lagged_depth_match.parquet", lag),
        ("Order type and price reach", "tables/order_type_price_reach.parquet", reach),
    ):
        sections.append(f"<h2>{html.escape(title)}</h2><p>Source: {html.escape(filename)}</p>")
        if filename == "tables/qty_frequency_exact.parquet":
            sections.append(
                '<pre class="machine-table">'
                + html.escape(frame.to_csv(index=False))
                + "</pre>"
            )
        else:
            sections.append(frame.to_html(index=False, classes="sortable", border=0))
    output = root / "c7_exact_depth_pattern.html"
    output.write_text(
        "<!doctype html><html><head><meta charset='utf-8'><title>C7 exact-depth pattern</title>"
        "<style>body{font-family:sans-serif;max-width:1400px;margin:auto;padding:24px}img{max-width:100%}table{border-collapse:collapse;font-size:12px}th,td{padding:4px 8px;border:1px solid #ddd}.machine-table{max-height:36rem;overflow:auto;font-size:11px}</style>"
        "</head><body>" + "".join(sections) + "</body></html>",
        encoding="utf-8",
    )
    return output


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True, type=Path)
    args = parser.parse_args(argv)
    print(render_report(run_root=args.run_root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
