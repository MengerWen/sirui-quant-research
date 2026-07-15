from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .book_state import replay_day
from .cluster import ClusterFit, assign_dataframe, check_cluster_health, env_versions, fit_kmeans, fit_reference_and_base
from .cluster_ofi import compute_cluster_ofi, propagate_event_clusters
from .config import Config
from .events import add_snapshot_engine_path, audit_order_types, build_event_stream, load_raw_day_slice
from .features import FEATURE_COLUMNS
from .lifecycle import build_lifecycle
from .naming import correlation_table, name_clusters
from .plots import (
    save_corr_heatmap,
    save_event_composition,
    save_feature_heatmap,
    save_lifecycle_boxplot,
    save_ofi_decomp,
    save_pca_scatter,
    save_sample_order_replay_by_cluster,
    save_stability_metrics,
    save_synthetic_confusion,
    save_umap_scatter,
)
from .profiles import event_composition, feature_profile
from .report import maybe_write_parquet, write_markdown_report
from .returns import compute_returns
from .standardize import StandardizeStats, rolling_zscore
from .validate import generate_synthetic_child_orders, stability_metrics_by_group, synthetic_recovery_confusion, synthetic_recovery_summary


Z_COLUMNS = [f"z_{col}" for col in FEATURE_COLUMNS]


@dataclass(frozen=True)
class ClusterPrepareConsumer:
    """Picklable ClusterLOB preparation consumer for the shared scheduler."""

    cfg: Config
    synthetic_date: str
    date_splits: dict[str, str]
    save: bool

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput

        events = build_event_stream(
            self.cfg.snapshot_engine_root,
            item.order,
            item.trade,
            item.cancel,
            price_scale=self.cfg.price_scale,
        )
        prepared = prepare_day(
            self.cfg,
            code=item.code,
            date=item.date,
            events=events,
        )
        payload = {
            "prepared": prepared,
            "audit": audit_order_types(item.order, item.date, item.code),
        }
        if item.date == self.synthetic_date:
            payload["source_events"] = events
        artifact_paths: tuple[str, ...] = ()
        if self.save:
            split = self.date_splits[item.date]
            out = Path(self.cfg.output_root) / self.cfg.run_name
            artifact_paths = tuple(
                str(out / f"{split}_{name}.parquet")
                for name in ("orders", "lifecycle", "returns", "ofi")
            )
        return ConsumerOutput(artifact_paths=artifact_paths, payload=payload)


def prepare_day(
    cfg: Config,
    *,
    code: str,
    date: str,
    events: pd.DataFrame,
) -> dict[str, object]:
    print(f"[clusterlob] replay/standardize {code} {date}", flush=True)
    replay = replay_day(
        snapshot_engine_root=str(cfg.snapshot_engine_root),
        events=events,
        code=code,
        date=date,
        price_scale=cfg.price_scale,
        event_types_for_cluster=cfg.event_types_for_cluster,
        strict=False,
    )
    standardized, stats = rolling_zscore(
        replay.order_features,
        window=cfg.cluster.window,
        min_window=cfg.cluster.min_window,
        include_current=cfg.cluster.standardize_include_current,
        transform=cfg.cluster.standardize_transform,
        transform_cols=cfg.cluster.standardize_transform_cols,
    )
    eligible = standardized[standardized["eligible_for_cluster"]].copy()
    prepared = {
        "replay": replay,
        "standardized": standardized,
        "eligible": eligible,
        "standardize_stats": stats,
    }
    return prepared


def assign_prepared_day(prepared: dict[str, object], centroids: np.ndarray, *, bucket_minutes: int = 30) -> dict[str, pd.DataFrame]:
    replay = prepared["replay"]
    eligible = prepared["eligible"]
    assigned = assign_dataframe(eligible, centroids, z_cols=Z_COLUMNS) if len(eligible) else eligible.copy()
    clustered_events = propagate_event_clusters(replay.event_records, assigned) if len(assigned) else replay.event_records.copy()
    lifecycle = build_lifecycle(assigned, clustered_events) if len(assigned) else replay.lifecycle.copy()
    returns = compute_returns(replay.midpoints, bucket_minutes=bucket_minutes)
    ofi = compute_cluster_ofi(clustered_events, bucket_minutes=bucket_minutes) if len(assigned) else pd.DataFrame()
    return {
        "clustered_orders": assigned,
        "event_records": clustered_events,
        "order_lifecycle": lifecycle,
        "returns": returns,
        "cluster_ofi": ofi,
    }


def _iter_day_inputs(cfg: Config, dates: list[str]):
    """Yield per-code inputs after exactly one logical load for each date."""
    for date in dates:
        raw = load_raw_day_slice(cfg.snapshot_engine_root, date, cfg.universe)
        for code in cfg.universe:
            order, trade, cancel = raw.for_code(code)
            events = build_event_stream(
                cfg.snapshot_engine_root,
                order,
                trade,
                cancel,
                price_scale=cfg.price_scale,
            )
            yield date, code, order, events


def run_single_day(
    cfg: Config,
    *,
    code: str,
    date: str,
    save: bool | None = None,
    require_sklearn: bool = False,
) -> dict[str, object]:
    do_save = cfg.save if save is None else bool(save)
    raw = load_raw_day_slice(cfg.snapshot_engine_root, date, [code])
    order, trade, cancel = raw.for_code(code)
    events = build_event_stream(
        cfg.snapshot_engine_root,
        order,
        trade,
        cancel,
        price_scale=cfg.price_scale,
    )
    prepared = prepare_day(
        cfg,
        code=code,
        date=date,
        events=events,
    )
    replay = prepared["replay"]
    standardized = prepared["standardized"]
    stats: StandardizeStats = prepared["standardize_stats"]
    eligible = prepared["eligible"]
    if len(eligible) >= cfg.cluster.k:
        fit = fit_kmeans(
            eligible[Z_COLUMNS].to_numpy(dtype=float),
            k=cfg.cluster.k,
            init="k-means++",
            n_init=cfg.cluster.n_init_reference,
            random_state=cfg.cluster.random_state,
            require_sklearn=require_sklearn,
        )
        assigned_bundle = assign_prepared_day(prepared, fit.centroids, bucket_minutes=cfg.bucket_minutes)
        assigned = assigned_bundle["clustered_orders"]
        cluster_health = check_cluster_health(assigned["cluster_id"], k=cfg.cluster.k)
    else:
        fit = None
        assigned = eligible.assign(cluster_id=np.nan, cluster_confidence=np.nan)
        assigned_bundle = {
            "clustered_orders": assigned,
            "event_records": replay.event_records,
            "order_lifecycle": replay.lifecycle,
            "returns": compute_returns(replay.midpoints, bucket_minutes=cfg.bucket_minutes),
            "cluster_ofi": pd.DataFrame(),
        }
        cluster_health = pd.DataFrame()

    clustered_events = assigned_bundle["event_records"]
    lifecycle = assigned_bundle["order_lifecycle"]
    returns = assigned_bundle["returns"]
    ofi = assigned_bundle["cluster_ofi"]
    prof = feature_profile(assigned, lifecycle=lifecycle, events=clustered_events) if len(assigned) else pd.DataFrame()
    corr = correlation_table(ofi, returns) if len(ofi) else pd.DataFrame()
    names = name_clusters(corr, prof, min_abs_corr=cfg.cluster.naming_min_abs_corr) if len(corr) else {}
    composition = event_composition(clustered_events) if len(assigned) else pd.DataFrame()
    audit = audit_order_types(order, date, code)

    out_dir = Path(cfg.output_root) / code / date
    artifacts = {
        "clustered_orders": maybe_write_parquet(assigned, out_dir / "clustered_orders.parquet", save=do_save),
        "order_lifecycle": maybe_write_parquet(lifecycle, out_dir / "order_lifecycle.parquet", save=do_save),
        "cluster_ofi": maybe_write_parquet(ofi, out_dir / "cluster_ofi.parquet", save=do_save),
    }
    report_path = None
    if do_save:
        report_path = write_markdown_report(
            out_dir / "REPORT.md",
            title=f"ClusterLOB C1 {code} {date}",
            quality={
                **replay.quality,
                "insufficient_rows": stats.insufficient_rows,
                "degenerate_std": stats.degenerate_std,
                "used_sklearn": fit.used_sklearn if fit else None,
                "env_versions": env_versions(),
            },
            ord_type_audit=audit,
            centroid_hash=fit.centroid_hash if fit else None,
        )
    return {
        "quality": replay.quality,
        "standardize_stats": stats,
        "fit": fit,
        "cluster_health": cluster_health,
        "cluster_names": names,
        "profile": prof,
        "event_composition": composition,
        "correlation": corr,
        "order_type_audit": audit,
        "artifacts": artifacts,
        "report": report_path,
    }


def run_train_test(
    cfg: Config,
    *,
    save: bool | None = None,
    require_sklearn: bool = False,
    extract_workers: int | None = None,
    compute_workers: int | None = None,
    extraction_executor_factory=None,
    compute_executor_factory=None,
) -> dict[str, object]:
    do_save = cfg.save if save is None else bool(save)
    train_dates = cfg.train_dates
    test_dates = cfg.test_dates
    if not train_dates:
        raise ValueError("train_dates is empty; Phase A needs at least one training date")

    prepared: dict[tuple[str, str, str], dict[str, object]] = {}
    panels: dict[str, list[np.ndarray]] = {code: [] for code in cfg.universe}
    quality_rows: list[dict[str, object]] = []
    stats_rows: list[dict[str, object]] = []
    audits: list[dict[str, object]] = []
    synthetic_date = test_dates[0] if test_dates else train_dates[0]
    all_dates = list(dict.fromkeys([*train_dates, *test_dates]))
    add_snapshot_engine_path(cfg.snapshot_engine_root)
    from snapshot.query_plan import QueryPlan, append_query_telemetry
    from snapshot.scheduler import DailyScheduler, SchedulerSettings

    settings = SchedulerSettings.from_env(
        extract_workers=extract_workers,
        compute_workers=compute_workers,
    )
    scheduler_kwargs = {
        "telemetry_sink": lambda row: append_query_telemetry(
            row, output_root=cfg.output_root
        )
    }
    if extraction_executor_factory is not None:
        scheduler_kwargs["extraction_executor_factory"] = extraction_executor_factory
    if compute_executor_factory is not None:
        scheduler_kwargs["compute_executor_factory"] = compute_executor_factory
    scheduler = DailyScheduler(settings, **scheduler_kwargs)
    scheduler.register(
        "clusterlob",
        ClusterPrepareConsumer(
            cfg=cfg,
            synthetic_date=synthetic_date,
            date_splits={
                **{date: "train" for date in train_dates},
                **{date: "test" for date in test_dates},
            },
            save=do_save,
        ),
    )
    scheduler_run = scheduler.run(
        [QueryPlan.create(date, cfg.universe) for date in all_dates],
        manifest_path=Path(cfg.output_root)
        / cfg.run_name
        / "scheduler_manifest.jsonl",
    )
    failed_dates = [record for record in scheduler_run.dates if record.status == "failed"]
    failed_tasks = [task for task in scheduler_run.tasks if task.status != "done"]
    if failed_dates or failed_tasks:
        details = [record.error for record in failed_dates] + [
            f"{task.date}/{task.code}: {task.error}" for task in failed_tasks
        ]
        raise RuntimeError("ClusterLOB scheduler failures: " + "; ".join(details))
    payloads = {
        (task.date, task.code): task.payload
        for task in scheduler_run.tasks
        if task.consumer == "clusterlob"
    }
    synthetic_events: dict[str, pd.DataFrame] = {}

    for split, dates in [("train", train_dates), ("test", test_dates)]:
        for date in dates:
            for code in cfg.universe:
                payload = payloads[(date, code)]
                item = payload["prepared"]
                prepared[(split, code, date)] = item
                replay = item["replay"]
                stats: StandardizeStats = item["standardize_stats"]
                quality_rows.append({"split": split, **replay.quality})
                stats_rows.append(
                    {
                        "split": split,
                        "code": code,
                        "date": date,
                        "insufficient_rows": stats.insufficient_rows,
                        "degenerate_std": stats.degenerate_std,
                        "transform": stats.transform,
                        "transform_cols": list(stats.transform_cols),
                    }
                )
                audits.append({"split": split, **payload["audit"]})
                if date == synthetic_date:
                    synthetic_events[code] = payload["source_events"]
                if split == "train" and len(item["eligible"]):
                    panels[code].append(item["eligible"][Z_COLUMNS].to_numpy(dtype=float))

    train_panels = {code: np.vstack(parts) for code, parts in panels.items() if parts}
    if not train_panels:
        raise ValueError("no eligible training rows after rolling standardization")
    reference = cfg.cluster.reference_stock if cfg.cluster.reference_stock in train_panels else sorted(train_panels)[0]
    for code, x in train_panels.items():
        print(f"[clusterlob] train panel {code}: rows={x.shape[0]} cols={x.shape[1]}", flush=True)
    print(f"[clusterlob] fitting kmeans reference={reference}", flush=True)
    fits = fit_reference_and_base(
        train_panels,
        reference_stock=reference,
        k=cfg.cluster.k,
        random_state=cfg.cluster.random_state,
        n_init_reference=cfg.cluster.n_init_reference,
        require_sklearn=require_sklearn,
    )

    split_frames: dict[str, dict[str, list[pd.DataFrame]]] = {
        "train": {"orders": [], "events": [], "lifecycle": [], "returns": [], "ofi": []},
        "test": {"orders": [], "events": [], "lifecycle": [], "returns": [], "ofi": []},
    }
    health_rows: list[pd.DataFrame] = []
    for (split, code, date), item in prepared.items():
        fit = fits.get(code)
        if fit is None:
            continue
        print(f"[clusterlob] assign {split} {code} {date}", flush=True)
        bundle = assign_prepared_day(item, fit.centroids, bucket_minutes=cfg.bucket_minutes)
        for key, frame_key in [
            ("orders", "clustered_orders"),
            ("events", "event_records"),
            ("lifecycle", "order_lifecycle"),
            ("returns", "returns"),
            ("ofi", "cluster_ofi"),
        ]:
            if len(bundle[frame_key]):
                split_frames[split][key].append(bundle[frame_key])
        if len(bundle["clustered_orders"]):
            health = check_cluster_health(bundle["clustered_orders"]["cluster_id"], k=cfg.cluster.k)
            health.insert(0, "date", date)
            health.insert(0, "code", code)
            health.insert(0, "split", split)
            health_rows.append(health)

    outputs: dict[str, dict[str, pd.DataFrame]] = {}
    for split, groups in split_frames.items():
        outputs[split] = {name: _concat_or_empty(frames) for name, frames in groups.items()}

    train_corr = correlation_table(outputs["train"]["ofi"], outputs["train"]["returns"]) if len(outputs["train"]["ofi"]) else pd.DataFrame()
    test_corr = correlation_table(outputs["test"]["ofi"], outputs["test"]["returns"]) if len(outputs["test"]["ofi"]) else pd.DataFrame()
    train_profile = (
        feature_profile(outputs["train"]["orders"], lifecycle=outputs["train"]["lifecycle"], events=outputs["train"]["events"])
        if len(outputs["train"]["orders"])
        else pd.DataFrame()
    )
    cluster_names = name_clusters(train_corr, train_profile, min_abs_corr=cfg.cluster.naming_min_abs_corr) if len(train_corr) else {}
    test_profile = (
        feature_profile(outputs["test"]["orders"], lifecycle=outputs["test"]["lifecycle"], events=outputs["test"]["events"])
        if len(outputs["test"]["orders"])
        else pd.DataFrame()
    )
    train_composition = event_composition(outputs["train"]["events"]) if len(outputs["train"]["events"]) else pd.DataFrame()
    stability_table = _stability_table(outputs)
    health_table = _concat_or_empty(health_rows)
    synthetic_result = run_synthetic_recovery(
        cfg,
        code=reference,
        date=synthetic_date,
        events=synthetic_events[reference],
        centroids=fits[reference].centroids,
    )
    print("[clusterlob] synthetic recovery complete", flush=True)

    out_dir = Path(cfg.output_root) / cfg.run_name
    figures: list[str] = []
    artifacts: dict[str, Path | None] = {}
    if do_save:
        out_dir.mkdir(parents=True, exist_ok=True)
        _remove_stale_figures(out_dir)
        np.save(out_dir / "centroids_reference.npy", fits[reference].centroids)
        for split in ["train", "test"]:
            for name, df in outputs[split].items():
                if name == "events":
                    continue
                artifacts[f"{split}_{name}"] = maybe_write_parquet(df, out_dir / f"{split}_{name}.parquet", save=True)
        artifacts["train_correlation"] = maybe_write_parquet(train_corr, out_dir / "train_correlation.parquet", save=True)
        artifacts["test_correlation"] = maybe_write_parquet(test_corr, out_dir / "test_correlation.parquet", save=True)
        artifacts["train_profile"] = maybe_write_parquet(train_profile, out_dir / "train_profile.parquet", save=True)
        artifacts["test_profile"] = maybe_write_parquet(test_profile, out_dir / "test_profile.parquet", save=True)
        artifacts["stability_metrics"] = maybe_write_parquet(stability_table, out_dir / "stability_metrics.parquet", save=True)
        artifacts["cluster_health"] = maybe_write_parquet(health_table, out_dir / "cluster_health.parquet", save=True)
        artifacts["synthetic_assignments"] = maybe_write_parquet(
            synthetic_result["assignments"], out_dir / "synthetic_assignments.parquet", save=True
        )
        artifacts["synthetic_recovery_summary"] = maybe_write_parquet(
            synthetic_result["summary"], out_dir / "synthetic_recovery_summary.parquet", save=True
        )
        artifacts["synthetic_recovery_confusion"] = maybe_write_parquet(
            synthetic_result["confusion"], out_dir / "synthetic_recovery_confusion.parquet", save=True
        )
        if len(train_corr):
            figures.append(str(save_corr_heatmap(train_corr, out_dir / "cluster_corr_heatmap_train.png")))
        if len(test_corr):
            figures.append(str(save_corr_heatmap(test_corr, out_dir / "cluster_corr_heatmap_test.png")))
        if len(train_profile):
            figures.append(str(save_feature_heatmap(train_profile, out_dir / "cluster_feature_heatmap_mean.png", stat="mean")))
            figures.append(str(save_feature_heatmap(train_profile, out_dir / "cluster_feature_heatmap_median.png", stat="median")))
        if len(train_composition):
            figures.append(str(save_event_composition(train_composition, out_dir / "cluster_event_composition.png")))
        if len(outputs["train"]["orders"]):
            figures.append(str(save_pca_scatter(outputs["train"]["orders"], out_dir / "cluster_scatter_pca.png", z_cols=Z_COLUMNS)))
            umap_path = save_umap_scatter(outputs["train"]["orders"], out_dir / "cluster_umap.png", z_cols=Z_COLUMNS)
            if umap_path is not None:
                figures.append(str(umap_path))
        if len(outputs["train"]["ofi"]):
            figures.append(str(save_ofi_decomp(outputs["train"]["ofi"], out_dir / "cluster_ofi_decomp.png")))
        if len(stability_table):
            figures.append(str(save_stability_metrics(stability_table, out_dir / "cluster_stability_entropy.png")))
        if len(outputs["train"]["lifecycle"]):
            figures.append(str(save_lifecycle_boxplot(outputs["train"]["lifecycle"], out_dir / "order_life_and_size_by_cluster.png")))
        if len(outputs["train"]["orders"]) and len(outputs["train"]["lifecycle"]):
            figures.append(
                str(
                    save_sample_order_replay_by_cluster(
                        outputs["train"]["orders"],
                        outputs["train"]["lifecycle"],
                        out_dir / "sample_order_replay_by_cluster.png",
                        feature_cols=FEATURE_COLUMNS,
                    )
                )
            )
        if len(synthetic_result["confusion"]):
            figures.append(str(save_synthetic_confusion(synthetic_result["confusion"], out_dir / "synthetic_recovery_confusion.png")))
        quality_payload = {
            "reference_stock": reference,
            "train_dates": train_dates,
            "test_dates": test_dates,
            "universe": cfg.universe,
            "centroid_hash": fits[reference].centroid_hash,
            "used_sklearn": fits[reference].used_sklearn,
            "env_versions": env_versions(),
            "standardize_transform": cfg.cluster.standardize_transform,
            "standardize_transform_cols": cfg.cluster.standardize_transform_cols,
            "cluster_names": cluster_names,
            "cluster_health_status_counts": health_table["status"].value_counts().to_dict() if len(health_table) else {},
            "cluster_shares_train": _cluster_share_dict(outputs["train"]["orders"]),
            "cluster_shares_test": _cluster_share_dict(outputs["test"]["orders"]),
            "synthetic_recovery": synthetic_result["summary"].to_dict(orient="records")
            if len(synthetic_result["summary"])
            else [],
        }
        artifacts["report"] = write_markdown_report(
            out_dir / "REPORT.md",
            title="ClusterLOB C1 MVP Train/Test",
            quality=quality_payload,
            ord_type_audit={"items": audits},
            centroid_hash=fits[reference].centroid_hash,
            figures=figures,
            conclusion=_report_conclusion(fits[reference].used_sklearn, quality_payload),
        )
        artifacts["evidence_summary"] = _write_evidence_summary(
            out_dir / "EVIDENCE_SUMMARY.md",
            run_name=cfg.run_name,
            quality=quality_payload,
            train_profile=train_profile,
            synthetic_summary=synthetic_result["summary"],
            stability_table=stability_table,
        )

    return {
        "reference_stock": reference,
        "fits": fits,
        "cluster_names": cluster_names,
        "quality": pd.DataFrame(quality_rows),
        "standardize_stats": pd.DataFrame(stats_rows),
        "order_type_audit": pd.DataFrame(audits),
        "cluster_health": health_table,
        "train_correlation": train_corr,
        "test_correlation": test_corr,
        "train_profile": train_profile,
        "test_profile": test_profile,
        "stability_metrics": stability_table,
        "synthetic_recovery": synthetic_result,
        "outputs": outputs,
        "figures": figures,
        "artifacts": artifacts,
    }


def run_synthetic_recovery(
    cfg: Config,
    *,
    code: str,
    date: str,
    events: pd.DataFrame,
    centroids: np.ndarray,
    n_children: int = 200,
    interval_ms: int = 1000,
) -> dict[str, pd.DataFrame]:
    baseline = replay_day(
        snapshot_engine_root=str(cfg.snapshot_engine_root),
        events=events,
        code=code,
        date=date,
        price_scale=cfg.price_scale,
        event_types_for_cluster=cfg.event_types_for_cluster,
        strict=False,
    )
    base_standardized, _ = rolling_zscore(
        baseline.order_features,
        window=cfg.cluster.window,
        min_window=cfg.cluster.min_window,
        include_current=cfg.cluster.standardize_include_current,
        transform=cfg.cluster.standardize_transform,
        transform_cols=cfg.cluster.standardize_transform_cols,
    )
    base_eligible = base_standardized[base_standardized["eligible_for_cluster"]].copy()
    base_assigned = assign_dataframe(base_eligible, centroids, z_cols=Z_COLUMNS) if len(base_eligible) else base_eligible
    qty_samples = base_assigned["qty"] if len(base_assigned) and "qty" in base_assigned.columns else None
    synthetic_parts = [
        generate_synthetic_child_orders(
            start=f"{date} 10:00:00",
            n=n_children,
            interval_ms=interval_ms,
            side="B",
            qty=500,
            price_tick=0,
            price_offset_ticks=offset,
            agent=f"synthetic_{prototype}_buy_{label}",
            prototype=prototype,
            jitter_pct=0.10 if prototype == "twap" else 0.0,
            qty_samples=qty_samples,
            random_state=cfg.cluster.random_state + i,
            code=code,
            date=date,
        )
        for i, (prototype, offset, label) in enumerate(
            [
                ("twap", 0, "join_best"),
                ("vwap", -1, "passive_1tick"),
                ("pov", 1, "cross_1tick"),
            ]
        )
    ]
    synthetic = pd.concat(synthetic_parts, ignore_index=True)
    replay = replay_day(
        snapshot_engine_root=str(cfg.snapshot_engine_root),
        events=events,
        code=code,
        date=date,
        price_scale=cfg.price_scale,
        event_types_for_cluster=cfg.event_types_for_cluster,
        strict=False,
        synthetic_orders=synthetic,
    )
    standardized, _ = rolling_zscore(
        replay.order_features,
        window=cfg.cluster.window,
        min_window=cfg.cluster.min_window,
        include_current=cfg.cluster.standardize_include_current,
        transform=cfg.cluster.standardize_transform,
        transform_cols=cfg.cluster.standardize_transform_cols,
    )
    eligible = standardized[standardized["eligible_for_cluster"]].copy()
    assigned = assign_dataframe(eligible, centroids, z_cols=Z_COLUMNS) if len(eligible) else eligible
    if len(assigned) and "is_synthetic" in assigned.columns:
        synthetic_mask = assigned["is_synthetic"].eq(True)
        synthetic_assigned = assigned[synthetic_mask].copy()
    else:
        synthetic_assigned = pd.DataFrame()
    confusion = (
        synthetic_recovery_confusion(synthetic_assigned)
        if len(synthetic_assigned) and "cluster_id" in synthetic_assigned.columns
        else pd.DataFrame()
    )
    null_assigned = _null_agent_assignments(base_assigned, n=len(synthetic_assigned), side="B", random_state=cfg.cluster.random_state)
    recovery_assignments = pd.concat([synthetic_assigned, null_assigned], ignore_index=True) if len(null_assigned) else synthetic_assigned
    confusion = (
        synthetic_recovery_confusion(recovery_assignments)
        if len(recovery_assignments) and "cluster_id" in recovery_assignments.columns
        else pd.DataFrame()
    )
    summary = (
        synthetic_recovery_summary(recovery_assignments, base_assignments=base_assigned)
        if len(synthetic_assigned) and "cluster_id" in synthetic_assigned.columns
        else pd.DataFrame()
    )
    return {"assignments": recovery_assignments, "confusion": confusion, "summary": summary}


def _null_agent_assignments(base_assigned: pd.DataFrame, *, n: int, side: str, random_state: int) -> pd.DataFrame:
    if not len(base_assigned) or "cluster_id" not in base_assigned.columns:
        return pd.DataFrame()
    pool = base_assigned.copy()
    if "side" in pool.columns:
        pool = pool[pool["side"].astype(str).eq(side)].copy()
    if "ord_type" in pool.columns:
        pool = pool[pool["ord_type"].astype(str).str.upper().eq("L")].copy()
    if not len(pool):
        return pd.DataFrame()
    sample_n = min(int(n), len(pool))
    out = pool.sample(sample_n, replace=False, random_state=random_state).copy()
    out["synthetic_agent"] = "null_agent_same_side_real_L"
    out["is_synthetic"] = False
    return out


def _concat_or_empty(frames: list[pd.DataFrame]) -> pd.DataFrame:
    frames = [df for df in frames if df is not None and len(df)]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def _stability_table(outputs: dict[str, dict[str, pd.DataFrame]]) -> pd.DataFrame:
    frames = []
    for split, items in outputs.items():
        orders = items.get("orders", pd.DataFrame()).copy()
        if len(orders):
            orders["split"] = split
            frames.append(orders)
    combined = _concat_or_empty(frames)
    return stability_metrics_by_group(combined) if len(combined) else pd.DataFrame()


def _cluster_share_dict(orders: pd.DataFrame) -> dict[int, float]:
    if not len(orders) or "cluster_id" not in orders.columns:
        return {}
    shares = orders["cluster_id"].dropna().astype(int).value_counts(normalize=True).sort_index()
    return {int(cluster_id): float(share) for cluster_id, share in shares.items()}


def _remove_stale_figures(out_dir: Path) -> None:
    for name in ["cluster_stability_ari_entropy.png"]:
        path = out_dir / name
        if path.exists():
            path.unlink()


def _report_conclusion(used_sklearn: bool, quality: dict[str, object]) -> list[str]:
    train_shares = quality.get("cluster_shares_train", {})
    max_share = max(train_shares.values()) if isinstance(train_shares, dict) and train_shares else None
    out = [
        f"K-means backend: {'sklearn canonical KMeans' if used_sklearn else 'numpy fallback'}; `used_sklearn` records the branch explicitly.",
    ]
    if max_share is not None:
        out.append(f"Train max cluster share is `{max_share:.6f}`, so the post-FIX1 giant-cluster gate remains visible in the report.")
    out.append("Synthetic recovery is interpreted by lift against same-day base rates and the null same-side real-order control.")
    return out


def _write_evidence_summary(
    path: Path,
    *,
    run_name: str,
    quality: dict[str, object],
    train_profile: pd.DataFrame,
    synthetic_summary: pd.DataFrame,
    stability_table: pd.DataFrame,
) -> Path:
    lines = [
        "# ClusterLOB C1 Phase A Evidence Summary",
        "",
        f"Run: `{run_name}`.",
        "",
        "Scope: single-stock Phase A for `000001.SZ`, using Shenzhen Level-2 order/trade/cancel event streams. This is a detection and attribution artifact, not an alpha or backtest.",
        "",
        "## Inputs And Reproducibility",
        "",
        f"- Centroid hash: `{quality.get('centroid_hash')}`.",
        f"- sklearn canonical backend: `{quality.get('used_sklearn')}`.",
        f"- Environment versions: `{quality.get('env_versions')}`.",
        f"- Standardization: `{quality.get('standardize_transform')}` on `{quality.get('standardize_transform_cols')}` before causal rolling z-score.",
        "",
        "## Cluster Shares",
        "",
        _shares_markdown(quality),
        "",
        "## Cluster Naming",
        "",
        _names_markdown(quality.get("cluster_names", {})),
        "",
        "## Profile Diagnostics",
        "",
        _profile_diagnostics_markdown(train_profile),
        "",
        "## Synthetic Injection Recovery",
        "",
        _df_markdown(synthetic_summary),
        "",
        "## Stability",
        "",
        _stability_markdown(stability_table),
        "",
        "## Conclusion",
        "",
        _evidence_conclusion(quality, train_profile, synthetic_summary),
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _shares_markdown(quality: dict[str, object]) -> str:
    rows = []
    for split in ["train", "test"]:
        shares = quality.get(f"cluster_shares_{split}", {})
        if isinstance(shares, dict):
            row = {"split": split, **{f"cluster {k}": v for k, v in sorted(shares.items())}, "max": max(shares.values()) if shares else np.nan}
            rows.append(row)
    return _df_markdown(pd.DataFrame(rows))


def _names_markdown(names: object) -> str:
    if not isinstance(names, dict):
        return ""
    rows = []
    for cluster_id, item in sorted(names.items()):
        if isinstance(item, dict):
            rows.append({"cluster": cluster_id, **item})
    return _df_markdown(pd.DataFrame(rows))


def _profile_diagnostics_markdown(profile: pd.DataFrame) -> str:
    if not len(profile):
        return ""
    sub = profile[profile["stat"].eq("median")].copy() if "stat" in profile.columns else profile.copy()
    cols = [
        "cluster_id",
        "V",
        "Tm",
        "Tprev",
        "at_best_share",
        "qty_mean",
        "qty_median",
        "fill_ratio_median",
        "event_add_share",
        "event_trade_share",
        "event_cancel_share",
    ]
    cols = [col for col in cols if col in sub.columns]
    return _df_markdown(sub[cols])


def _stability_markdown(stability: pd.DataFrame) -> str:
    if not len(stability):
        return ""
    agg = stability.groupby("split", sort=True).agg(mean_entropy=("entropy", "mean"), mean_max_affiliation=("max_affiliation", "mean"), days=("n", "size")).reset_index()
    return _df_markdown(agg)


def _evidence_conclusion(quality: dict[str, object], profile: pd.DataFrame, synthetic_summary: pd.DataFrame) -> str:
    names = quality.get("cluster_names", {})
    cluster2 = names.get(2, {}) if isinstance(names, dict) else {}
    cluster2_name = cluster2.get("name") if isinstance(cluster2, dict) else None
    pov = synthetic_summary[synthetic_summary["synthetic_agent"].astype(str).str.contains("pov", case=False, na=False)] if len(synthetic_summary) else pd.DataFrame()
    pov_text = ""
    if len(pov):
        row = pov.iloc[0]
        pov_text = f" POV cross-one-tick lands in cluster `{int(row['best_cluster_id'])}` with lift `{float(row['lift']):.6f}`."
    diag_text = ""
    if len(profile) and "at_best_share" in profile.columns:
        sub = profile[profile["stat"].eq("median")].copy() if "stat" in profile.columns else profile.copy()
        if len(sub):
            top_at_best = int(sub.sort_values("at_best_share", ascending=False).iloc[0]["cluster_id"])
            min_tm = int(sub.sort_values("Tm", ascending=True).iloc[0]["cluster_id"]) if "Tm" in sub.columns else top_at_best
            diag_text = f" The highest `at_best_share` cluster is `{top_at_best}` and the smallest `Tm` cluster is `{min_tm}`."
    return (
        f"The run uses sklearn as the canonical backend: `{quality.get('used_sklearn')}`."
        f"{diag_text}{pov_text} Cluster 2 final name is `{cluster2_name}`; mechanical flags remain visible and are not hidden."
    )


def _df_markdown(df: pd.DataFrame) -> str:
    if df is None or not len(df):
        return ""
    frame = df.copy()
    headers = [str(col) for col in frame.columns]
    rows = []
    for _, row in frame.iterrows():
        rows.append([_format_markdown_cell(row[col]) for col in frame.columns])
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines)


def _format_markdown_cell(value: object) -> str:
    if pd.isna(value):
        return ""
    if isinstance(value, float):
        return f"{value:.6f}"
    return str(value).replace("|", "\\|")
