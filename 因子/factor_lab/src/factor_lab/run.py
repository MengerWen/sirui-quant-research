from __future__ import annotations

import time
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from .config import Config
from .evaluate import EvalArtifacts, evaluate_panel
from .factors import get_factor
from .io_snap import load_snapshots
from .labels import attach_labels
from .plots import make_primary_plots
from .preprocess import preprocess_panel
from .report import write_report, write_run_notes


def run_pipeline(cfg: Config, *, command: str = "") -> dict[str, Path]:
    started = time.perf_counter()
    cfg.output_root.mkdir(parents=True, exist_ok=True)
    snap, issues = load_snapshots(
        cfg.snapshot_root,
        cfg.universe,
        cfg.dates,
        price_scale=cfg.price_scale,
        session=cfg.session,
    )
    used_dates = sorted(snap["date"].astype(str).unique().tolist())
    factor = get_factor(cfg.factor)
    all_metrics: list[pd.DataFrame] = []
    primary_panel: pd.DataFrame | None = None
    primary_artifacts: EvalArtifacts | None = None

    panel_dir = cfg.output_root / "panels"
    panel_dir.mkdir(parents=True, exist_ok=True)
    combos = [(int(delta), int(W)) for delta in cfg.grids["delta_s"] for W in cfg.grids["W_s"]]
    for delta_s, W_s in tqdm(combos, desc="factor grids"):
        raw = factor.compute(snap, delta_s=delta_s, W_s=W_s, ctx=cfg)
        panel = attach_labels(
            raw,
            snap,
            horizons_s=[int(h) for h in cfg.grids["h_s"]],
            delta_s=delta_s,
            label_base_shift=cfg.label_base_shift,
        )
        winsor_cfg = cfg.preprocess.get("winsor", [0.01, 0.99])
        panel = preprocess_panel(
            panel,
            winsor=(float(winsor_cfg[0]), float(winsor_cfg[1])),
            zscore_window_min=int(cfg.preprocess.get("zscore_window_min", 30)),
        )
        panel_path = panel_dir / f"{cfg.factor}_delta{delta_s}_W{W_s}.parquet"
        panel.to_parquet(panel_path, index=False)
        artifacts = evaluate_panel(
            panel,
            horizons_s=[int(h) for h in cfg.grids["h_s"]],
            labels=cfg.labels,
            min_xs_names=int(cfg.eval.get("min_xs_names", 8)),
            n_groups=[int(n) for n in cfg.eval.get("n_groups", [10, 20])],
            round_trip_cost_bps=float(cfg.eval.get("round_trip_cost_bps", 20)),
            delta_s=delta_s,
        )
        all_metrics.append(artifacts.metrics)
        if delta_s == int(cfg.primary["delta_s"]) and W_s == int(cfg.primary["W_s"]):
            primary_panel = panel
            primary_artifacts = artifacts

    metrics = pd.concat(all_metrics, ignore_index=True) if all_metrics else pd.DataFrame()
    metrics_dir = cfg.output_root / "metrics"
    metrics_dir.mkdir(parents=True, exist_ok=True)
    metrics_path = metrics_dir / f"{cfg.factor}_metrics.csv"
    metrics.to_csv(metrics_path, index=False, encoding="utf-8-sig")

    plot_count = 0
    if primary_panel is not None and primary_artifacts is not None:
        plots = make_primary_plots(
            primary_panel,
            primary_artifacts,
            output_root=cfg.output_root,
            factor=cfg.factor,
            primary_h=int(cfg.primary["h_s"]),
            labels=cfg.labels,
        )
        plot_count = len(plots)

    report_path = write_report(
        output_root=cfg.output_root,
        factor=cfg.factor,
        universe=cfg.universe,
        dates=used_dates,
        metrics=metrics,
        plot_count=plot_count,
    )
    elapsed = time.perf_counter() - started
    notes_path = write_run_notes(
        output_root=cfg.output_root,
        universe=cfg.universe,
        dates=used_dates,
        command=command,
        elapsed_s=elapsed,
        issues=issues,
        metrics=metrics,
    )
    return {
        "metrics": metrics_path,
        "report": report_path,
        "run_notes": notes_path,
        "output_root": cfg.output_root,
    }
