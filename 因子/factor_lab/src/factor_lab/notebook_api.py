from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import pandas as pd
from matplotlib.figure import Figure
from tqdm import tqdm

from .config import Config, load_config
from .evaluate import EvalArtifacts, evaluate_panel
from .io_snap import load_snapshots
from .labels import attach_labels
from .plots import build_dashboards, save_dashboards
from .preprocess import preprocess_panel
from .report import write_report, write_run_notes

FactorCompute = Callable[..., pd.DataFrame]


@dataclass
class NotebookResult:
    factor_name: str
    metrics: pd.DataFrame
    primary_panel: pd.DataFrame
    primary_artifacts: EvalArtifacts
    used_dates: list[str]
    issues: list[dict[str, str]]
    # in-memory artifacts (no files written by default)
    panels: dict[tuple[int, int], pd.DataFrame] = field(default_factory=dict)
    artifacts_by_grid: dict[tuple[int, int], EvalArtifacts] = field(default_factory=dict)
    figures: dict[str, Figure] = field(default_factory=dict)
    # populated only when save=True
    output_root: Optional[Path] = None
    metrics_path: Optional[Path] = None
    report_path: Optional[Path] = None
    run_notes_path: Optional[Path] = None
    panel_paths: list[Path] = field(default_factory=list)
    plot_paths: list[Path] = field(default_factory=list)

    def show(self) -> None:
        """Render the consolidated dashboards inline (notebook helper)."""
        show_dashboards(self)


def run_notebook_factor(
    compute_factor: FactorCompute,
    *,
    factor_name: str,
    config_path: str | Path = "configs/default.yaml",
    delta_s: list[int] | None = None,
    W_s: list[int] | None = None,
    h_s: list[int] | None = None,
    labels: list[str] | None = None,
    output_root: str | Path | None = None,
    make_plots: bool = True,
    save: bool = False,
) -> NotebookResult:
    """Run a notebook-defined factor through the shared evaluation pipeline.

    The notebook owns only `compute_factor`; every downstream step is the same
    code path used by the package CLI.

    By default (`save=False`) NOTHING is written to disk: panels, metrics and
    figures are kept in memory on the returned result, and figures are rendered
    inline via `result.show()`. Set `save=True` for a batch run that also writes
    panels/metrics/report and ~4 dashboard PNGs.
    """

    cfg = load_config(config_path)
    out_root = Path(output_root).resolve() if output_root is not None else cfg.output_root
    grid_delta = [int(x) for x in (delta_s or cfg.grids["delta_s"])]
    grid_w = [int(x) for x in (W_s or cfg.grids["W_s"])]
    horizons = [int(x) for x in (h_s or cfg.grids["h_s"])]
    label_list = list(labels or cfg.labels)
    primary_h = int(cfg.primary["h_s"])

    snap, issues = load_snapshots(
        cfg.snapshot_root,
        cfg.universe,
        cfg.dates,
        price_scale=cfg.price_scale,
        session=cfg.session,
    )
    snap = ensure_snapshot_segments(snap)
    used_dates = sorted(snap["date"].astype(str).unique().tolist())

    all_metrics: list[pd.DataFrame] = []
    panels: dict[tuple[int, int], pd.DataFrame] = {}
    artifacts_by_grid: dict[tuple[int, int], EvalArtifacts] = {}
    primary_panel = pd.DataFrame()
    primary_artifacts: EvalArtifacts | None = None

    for d_s, w_s in tqdm([(d, w) for d in grid_delta for w in grid_w], desc=f"{factor_name} grids"):
        raw = compute_factor(snap.copy(), delta_s=d_s, W_s=w_s, ctx=cfg)
        raw = normalize_factor_output(raw, snap=snap, factor_name=factor_name, delta_s=d_s, W_s=w_s)
        panel = attach_labels(raw, snap, horizons_s=horizons, delta_s=d_s, label_base_shift=cfg.label_base_shift)
        winsor_cfg = cfg.preprocess.get("winsor", [0.01, 0.99])
        panel = preprocess_panel(
            panel,
            winsor=(float(winsor_cfg[0]), float(winsor_cfg[1])),
            zscore_window_min=int(cfg.preprocess.get("zscore_window_min", 30)),
        )
        artifacts = evaluate_panel(
            panel,
            horizons_s=horizons,
            labels=label_list,
            min_xs_names=int(cfg.eval.get("min_xs_names", 8)),
            n_groups=[int(n) for n in cfg.eval.get("n_groups", [10, 20])],
            round_trip_cost_bps=float(cfg.eval.get("round_trip_cost_bps", 20)),
            delta_s=d_s,
        )
        panels[(d_s, w_s)] = panel
        artifacts_by_grid[(d_s, w_s)] = artifacts
        all_metrics.append(artifacts.metrics)
        if d_s == int(cfg.primary["delta_s"]) and w_s == int(cfg.primary["W_s"]):
            primary_panel = panel
            primary_artifacts = artifacts

    if primary_artifacts is None:
        primary_artifacts = artifacts
        primary_panel = panel
    metrics = pd.concat(all_metrics, ignore_index=True) if all_metrics else pd.DataFrame()

    figures: dict[str, Figure] = {}
    if make_plots:
        figures = build_dashboards(
            primary_panel, primary_artifacts, factor=factor_name, primary_h=primary_h, labels=label_list
        )

    result = NotebookResult(
        factor_name=factor_name,
        metrics=metrics,
        primary_panel=primary_panel,
        primary_artifacts=primary_artifacts,
        used_dates=used_dates,
        issues=issues,
        panels=panels,
        artifacts_by_grid=artifacts_by_grid,
        figures=figures,
    )

    if save:
        _persist(result, cfg=cfg, out_root=out_root, factor_name=factor_name, primary_h=primary_h, labels=label_list)
    return result


def _persist(
    result: NotebookResult,
    *,
    cfg: Config,
    out_root: Path,
    factor_name: str,
    primary_h: int,
    labels: list[str],
) -> None:
    """Opt-in: write panels/metrics/report/run-notes/dashboards to disk."""
    out_root.mkdir(parents=True, exist_ok=True)
    panel_dir = out_root / "panels"
    panel_dir.mkdir(parents=True, exist_ok=True)
    panel_paths: list[Path] = []
    for (d_s, w_s), panel in result.panels.items():
        p = panel_dir / f"{factor_name}_delta{d_s}_W{w_s}.parquet"
        panel.to_parquet(p, index=False)
        panel_paths.append(p)
    metrics_dir = out_root / "metrics"
    metrics_dir.mkdir(parents=True, exist_ok=True)
    metrics_path = metrics_dir / f"{factor_name}_metrics.csv"
    result.metrics.to_csv(metrics_path, index=False, encoding="utf-8-sig")
    plot_paths = save_dashboards(
        result.primary_panel,
        result.primary_artifacts,
        output_root=out_root,
        factor=factor_name,
        primary_h=primary_h,
        labels=labels,
    )
    report_path = write_report(
        output_root=out_root,
        factor=factor_name,
        universe=cfg.universe,
        dates=result.used_dates,
        metrics=result.metrics,
        plot_count=len(plot_paths),
    )
    run_notes_path = write_run_notes(
        output_root=out_root,
        universe=cfg.universe,
        dates=result.used_dates,
        command=f"notebook::{factor_name}::save",
        elapsed_s=0.0,
        issues=result.issues,
        metrics=result.metrics,
        filename=f"RUN_NOTES_{factor_name}.md",
    )
    result.output_root = out_root
    result.metrics_path = metrics_path
    result.report_path = report_path
    result.run_notes_path = run_notes_path
    result.panel_paths = panel_paths
    result.plot_paths = plot_paths


def show_dashboards(result: NotebookResult, names: list[str] | None = None) -> None:
    """Display the in-memory dashboard figures inline, each exactly once."""
    from IPython.display import display

    keys = names if names is not None else list(result.figures.keys())
    for key in keys:
        fig = result.figures.get(key)
        if fig is not None:
            display(fig)


def normalize_factor_output(
    raw: pd.DataFrame,
    *,
    snap: pd.DataFrame,
    factor_name: str,
    delta_s: int,
    W_s: int,
) -> pd.DataFrame:
    required = {"code", "dt", "raw_factor"}
    missing = required.difference(raw.columns)
    if missing:
        raise ValueError(f"factor output missing required columns: {sorted(missing)}")
    out = raw.copy()
    out["code"] = out["code"].astype(str).str.zfill(6)
    out["dt"] = pd.to_datetime(out["dt"])
    if "date" not in out:
        out["date"] = out["dt"].dt.strftime("%Y-%m-%d")
    out["factor_name"] = factor_name
    out["delta_s"] = int(delta_s)
    out["W_s"] = int(W_s)
    meta_cols = ["code", "dt", "segment_id", "mid_price", "micro_price"]
    need_meta = [c for c in meta_cols if c not in out.columns]
    if need_meta:
        meta = snap[meta_cols].drop_duplicates(["code", "dt"], keep="last")
        out = out.merge(meta, on=["code", "dt"], how="left", suffixes=("", "_snap"))
        for col in ("segment_id", "mid_price", "micro_price"):
            snap_col = f"{col}_snap"
            if snap_col in out:
                out[col] = out[col].combine_first(out[snap_col]) if col in out else out[snap_col]
                out = out.drop(columns=[snap_col])
    if out[["segment_id", "mid_price", "micro_price"]].isna().any().any():
        raise ValueError("factor output dt values must align to snapshot grid rows")
    cols = [
        "date",
        "dt",
        "code",
        "segment_id",
        "factor_name",
        "delta_s",
        "W_s",
        "raw_factor",
        "mid_price",
        "micro_price",
    ]
    return out[cols].sort_values(["dt", "code"], kind="mergesort").reset_index(drop=True)


def ensure_snapshot_segments(snap: pd.DataFrame) -> pd.DataFrame:
    if "segment_id" in snap.columns:
        return snap
    frames: list[pd.DataFrame] = []
    for (_, _), grp in snap.groupby(["code", "date"], sort=True):
        g = grp.sort_values("dt", kind="mergesort").copy()
        prev_dt = g["dt"].shift(1)
        dt_ms = (g["dt"] - prev_dt).dt.total_seconds() * 1000.0
        same_100ms_segment = dt_ms.between(50, 150, inclusive="both")
        g["segment_id"] = (~same_100ms_segment.fillna(False)).cumsum().astype(int)
        frames.append(g)
    return pd.concat(frames, ignore_index=True)


def primary_metrics(metrics: pd.DataFrame, *, delta_s: int = 1, W_s: int = 10, h_s: int = 10, label: str = "mid") -> pd.DataFrame:
    return metrics[
        (metrics["delta_s"].astype(int).eq(int(delta_s)))
        & (metrics["W_s"].astype(int).eq(int(W_s)))
        & (metrics["h_s"].astype(int).eq(int(h_s)))
        & (metrics["label"].eq(label))
    ].copy()
