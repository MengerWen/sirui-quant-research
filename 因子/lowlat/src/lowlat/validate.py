from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


def recovery_summary(injected_truth: pd.DataFrame, recovered_runs: pd.DataFrame) -> pd.DataFrame:
    """Compare synthetic injected order ids with recovered runs.

    This is the small, explicit hook for the plan's synthetic injection/recovery
    loop. The injector itself can vary by experiment; the metric is stable.
    """
    if injected_truth.empty:
        return pd.DataFrame([{"truth_runs": 0, "recovered_truth_runs": 0, "recovery_rate": 0.0}])
    recovered_sets = [set(int(x) for x in ids) for ids in recovered_runs.get("order_ids", [])]
    hits = 0
    for row in injected_truth.itertuples(index=False):
        truth_ids = set(int(x) for x in getattr(row, "order_ids"))
        if any(truth_ids and truth_ids.issubset(rec) for rec in recovered_sets):
            hits += 1
    return pd.DataFrame(
        [
            {
                "truth_runs": int(len(injected_truth)),
                "recovered_truth_runs": int(hits),
                "recovery_rate": hits / len(injected_truth) if len(injected_truth) else 0.0,
            }
        ]
    )


def inject_synthetic_repost_runs(
    events: pd.DataFrame,
    *,
    n_runs: int = 3,
    n_orders_per_run: int = 5,
    side: str = "B",
    qty: int = 100,
    price_start_tick: int | None = None,
    price_step_tick: int = 100,
    run_spacing_ms: int = 1000,
    link_lag_ms: int = 10,
    code: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Inject known cancel->repost chains into an event stream.

    The synthetic events are appended after the observed sequence with fresh
    ``order_id``/``seq`` values. This preserves the authoritative
    ``(channel_no, seq)`` ordering while giving the recovery test exact truth.
    """
    if n_runs <= 0:
        return events.copy(), pd.DataFrame(columns=["truth_run_id", "order_ids", "expected_message_count"])
    if n_orders_per_run < 2:
        raise ValueError("n_orders_per_run must be at least 2 to create cancel->repost links")
    ev = events.copy()
    if "event_pos" in ev.columns:
        ev = ev.drop(columns=["event_pos"])
    if ev.empty:
        base_ts = pd.Timestamp("2024-01-02 14:00:00")
        base_seq = 1_000_000
        channel = 1
        code_value = code or "000001"
        price0 = price_start_tick or 10000
    else:
        base_ts = pd.to_datetime(ev["ts"]).max() + pd.to_timedelta(1000, unit="ms")
        base_seq = int(ev["seq"].max()) + 1000
        channel = int(ev["channel_no"].mode().iloc[0])
        code_value = code or str(ev["code"].mode().iloc[0])
        observed_prices = pd.to_numeric(ev.loc[ev["price_tick"] > 0, "price_tick"], errors="coerce").dropna()
        price0 = int(price_start_tick or (observed_prices.median() if len(observed_prices) else 10000))
    synthetic_rows: list[dict[str, object]] = []
    truth_rows: list[dict[str, object]] = []
    seq = base_seq
    order_id = base_seq
    for run_idx in range(n_runs):
        run_order_ids: list[int] = []
        t = base_ts + pd.to_timedelta(run_idx * run_spacing_ms, unit="ms")
        for leg in range(n_orders_per_run):
            oid = order_id
            order_id += 1
            run_order_ids.append(oid)
            price = _synthetic_price(price0, side=side, leg=leg, run_idx=run_idx, price_step_tick=price_step_tick)
            synthetic_rows.append(_synthetic_event(seq, channel, code_value, t, "order", oid, side, qty, price, "L"))
            seq += 1
            if leg < n_orders_per_run - 1:
                t = t + pd.to_timedelta(link_lag_ms, unit="ms")
                synthetic_rows.append(_synthetic_event(seq, channel, code_value, t, "cancel", oid, "", qty, 0, ""))
                seq += 1
                t = t + pd.to_timedelta(link_lag_ms, unit="ms")
        truth_rows.append(
            {
                "truth_run_id": run_idx + 1,
                "order_ids": run_order_ids,
                "side": side,
                "qty": qty,
                "n_orders": n_orders_per_run,
                "expected_message_count": n_orders_per_run + n_orders_per_run - 1,
                "start_ts": t,
            }
        )
        seq += 100
        order_id += 100
    injected = pd.concat([ev, pd.DataFrame(synthetic_rows)], ignore_index=True)
    injected = injected.sort_values(["channel_no", "seq"], kind="mergesort").reset_index(drop=True)
    return injected, pd.DataFrame(truth_rows)


def synthetic_recovery_experiment(
    events: pd.DataFrame,
    *,
    n_runs: int = 3,
    n_orders_per_run: int = 5,
    link_window_ms: int = 100,
    qty_tol: float = 0.0,
    **inject_kwargs,
) -> dict[str, pd.DataFrame]:
    """Inject known runs and check whether HS3 reconstructs them."""
    from .lifecycle import build_lifecycle
    from .runs import build_runs

    injected, truth = inject_synthetic_repost_runs(
        events,
        n_runs=n_runs,
        n_orders_per_run=n_orders_per_run,
        **inject_kwargs,
    )
    lifecycle = build_lifecycle(injected)
    runs, links = build_runs(injected, lifecycle, link_window_ms=link_window_ms, qty_tol=qty_tol, seed_phase=None)
    summary = recovery_summary(truth, runs)
    detail = _recovery_detail(truth, runs)
    return {
        "injected_events": injected,
        "truth": truth,
        "runs": runs,
        "links": links,
        "detail": detail,
        "summary": summary,
    }


def stability_report(
    *,
    output_root: str | Path,
    code: str,
    dates: list[str],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Summarize saved lowlat outputs across dates for D6 stability evidence."""
    daily_rows: list[dict[str, object]] = []
    for date in dates:
        day = Path(output_root) / f"code={code}" / f"date={date}"
        daily_rows.append(_daily_stability_row(day, code=code, date=date))
    daily = pd.DataFrame(daily_rows)
    summary = _stability_summary(daily)
    return daily, summary


def cross_method_consistency(
    runs: pd.DataFrame,
    clustered_orders: pd.DataFrame,
    *,
    n_shuffles: int = 200,
    random_state: int = 20260701,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Measure whether HS3 runs concentrate in ClusterLOB clusters.

    ``clustered_orders`` is expected to contain ``order_id`` and ``cluster_id``.
    The function makes no identity claim; it only checks whether inferred runs
    are behaviorally concentrated in one unsupervised ClusterLOB label.
    """
    if runs.empty or clustered_orders.empty:
        empty = pd.DataFrame(
            columns=[
                "run_id",
                "message_count",
                "n_clustered_orders",
                "dominant_cluster",
                "dominant_share",
                "cluster_entropy",
            ]
        )
        summary = pd.DataFrame(
            [
                {
                    "runs_compared": 0,
                    "mean_dominant_share": 0.0,
                    "long_run_mean_dominant_share": 0.0,
                    "shuffled_mean_dominant_share": 0.0,
                    "dominant_share_lift_vs_shuffle": 0.0,
                    "cluster_distribution": "",
                    "cluster_label_coverage": 0.0,
                }
            ]
        )
        return empty, summary
    cluster_map = clustered_orders.set_index("order_id")["cluster_id"].to_dict()
    rows = _run_cluster_rows(runs, cluster_map)
    detail = pd.DataFrame(rows)
    compared = detail[detail["n_clustered_orders"] > 0]
    long_compared = compared[compared["message_count"] >= 10]
    shuffled_mean = _shuffle_baseline(
        runs,
        clustered_orders,
        n_shuffles=n_shuffles,
        random_state=random_state,
    )
    distribution = _cluster_distribution(clustered_orders)
    coverage = _cluster_label_coverage(runs, cluster_map)
    mean_dominant = float(compared["dominant_share"].mean()) if len(compared) else 0.0
    long_mean = float(long_compared["dominant_share"].mean()) if len(long_compared) else 0.0
    summary = pd.DataFrame(
        [
            {
                "runs_compared": int(len(compared)),
                "mean_dominant_share": mean_dominant,
                "median_dominant_share": float(compared["dominant_share"].median()) if len(compared) else 0.0,
                "long_runs_compared": int(len(long_compared)),
                "long_run_mean_dominant_share": long_mean,
                "shuffled_mean_dominant_share": shuffled_mean,
                "dominant_share_lift_vs_shuffle": mean_dominant - shuffled_mean,
                "cluster_distribution": distribution,
                "cluster_label_coverage": coverage,
            }
        ]
    )
    return detail, summary


def _run_cluster_rows(runs: pd.DataFrame, cluster_map: dict[int, object]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for run in runs.itertuples(index=False):
        labels = [cluster_map.get(int(oid)) for oid in getattr(run, "order_ids") if int(oid) in cluster_map]
        labels = [int(x) for x in labels if pd.notna(x)]
        counts = pd.Series(labels, dtype="int64").value_counts() if labels else pd.Series(dtype="int64")
        total = int(counts.sum())
        if total:
            probs = counts / total
            dominant_cluster = int(counts.index[0])
            dominant_share = float(probs.iloc[0])
            entropy = float(-(probs * np.log(probs)).sum())
        else:
            dominant_cluster = -1
            dominant_share = 0.0
            entropy = 0.0
        rows.append(
            {
                "run_id": int(getattr(run, "run_id")),
                "message_count": int(getattr(run, "message_count")),
                "n_clustered_orders": total,
                "dominant_cluster": dominant_cluster,
                "dominant_share": dominant_share,
                "cluster_entropy": entropy,
            }
        )
    return rows


def _shuffle_baseline(
    runs: pd.DataFrame,
    clustered_orders: pd.DataFrame,
    *,
    n_shuffles: int,
    random_state: int,
) -> float:
    if n_shuffles <= 0 or clustered_orders.empty:
        return 0.0
    ids = clustered_orders["order_id"].astype("int64").to_numpy()
    labels = clustered_orders["cluster_id"].to_numpy()
    rng = np.random.default_rng(int(random_state))
    means: list[float] = []
    for _ in range(int(n_shuffles)):
        shuffled = labels.copy()
        rng.shuffle(shuffled)
        cluster_map = {int(oid): label for oid, label in zip(ids, shuffled)}
        detail = pd.DataFrame(_run_cluster_rows(runs, cluster_map))
        compared = detail[detail["n_clustered_orders"] > 0]
        if len(compared):
            means.append(float(compared["dominant_share"].mean()))
    return float(np.mean(means)) if means else 0.0


def _cluster_distribution(clustered_orders: pd.DataFrame) -> str:
    if clustered_orders.empty or "cluster_id" not in clustered_orders.columns:
        return ""
    shares = clustered_orders["cluster_id"].value_counts(normalize=True).sort_index()
    return ";".join(f"{int(k)}:{float(v):.4f}" for k, v in shares.items())


def _cluster_label_coverage(runs: pd.DataFrame, cluster_map: dict[int, object]) -> float:
    run_ids = [int(oid) for ids in runs.get("order_ids", []) for oid in ids]
    if not run_ids:
        return 0.0
    covered = sum(1 for oid in run_ids if oid in cluster_map and pd.notna(cluster_map[oid]))
    return float(covered / len(run_ids))


def _recovery_detail(injected_truth: pd.DataFrame, recovered_runs: pd.DataFrame) -> pd.DataFrame:
    recovered = [
        (int(run.run_id), set(int(x) for x in run.order_ids), int(run.message_count))
        for run in recovered_runs.itertuples(index=False)
    ] if len(recovered_runs) else []
    rows: list[dict[str, object]] = []
    for truth in injected_truth.itertuples(index=False):
        truth_ids = set(int(x) for x in truth.order_ids)
        matched = [(run_id, msg_count) for run_id, ids, msg_count in recovered if truth_ids and truth_ids.issubset(ids)]
        rows.append(
            {
                "truth_run_id": int(truth.truth_run_id),
                "truth_order_ids": list(truth_ids),
                "expected_message_count": int(truth.expected_message_count),
                "recovered": bool(matched),
                "matched_run_id": int(matched[0][0]) if matched else 0,
                "matched_message_count": int(matched[0][1]) if matched else 0,
            }
        )
    return pd.DataFrame(rows)


def _synthetic_price(base: int, *, side: str, leg: int, run_idx: int, price_step_tick: int) -> int:
    direction = 1 if side == "B" else -1
    return int(base + direction * (leg + run_idx % 3) * price_step_tick)


def _synthetic_event(
    seq: int,
    channel_no: int,
    code: str,
    ts: pd.Timestamp,
    etype: str,
    order_id: int,
    side: str,
    qty: int,
    price_tick: int,
    ord_type: str,
) -> dict[str, object]:
    return {
        "channel_no": int(channel_no),
        "seq": int(seq),
        "ts": ts,
        "etype": etype,
        "code": code,
        "side": side,
        "price_tick": int(price_tick),
        "qty": int(qty),
        "order_id": int(order_id),
        "bid_id": 0,
        "ask_id": 0,
        "ord_type": ord_type,
    }


def _daily_stability_row(day: Path, *, code: str, date: str) -> dict[str, object]:
    row: dict[str, object] = {"code": code, "date": date, "exists": day.exists()}
    summary = _read_parquet(day / "timestamp_resolution_summary.parquet")
    periodicity = _read_parquet(day / "periodicity.parquet")
    runs = _read_parquet(day / "runs.parquet")
    stats = _read_parquet(day / "run_stats_table.parquet")
    rip = _read_parquet(day / "runs_in_process.parquet")
    hazard = _read_parquet(day / "hazard.parquet")
    if len(summary):
        row.update(
            {
                "events": int(summary["events"].iloc[0]),
                "inferred_resolution_ms": int(summary["inferred_resolution_ms"].iloc[0]),
                "distinct_rem_ms": int(summary["distinct_rem_ms"].iloc[0]),
            }
        )
    if len(periodicity):
        for group in ["all", "order", "cancel", "trade"]:
            part = periodicity[periodicity["group"] == group]
            if len(part):
                first = part.iloc[0]
                row[f"{group}_peak_ms"] = int(first["peak_ms"])
                row[f"{group}_peak_share"] = float(first["peak_share"])
                row[f"{group}_kl"] = float(first["kl_divergence"])
    if len(runs):
        row["runs"] = int(len(runs))
        row["long_runs"] = int((runs["message_count"] >= 10).sum())
        row["long_run_share"] = row["long_runs"] / row["runs"] if row["runs"] else 0.0
        row["messages_in_runs"] = int(runs["message_count"].sum())
        row["max_run_messages"] = int(runs["message_count"].max())
    if len(stats):
        long_stats = stats[stats["length_bucket"].isin(["10-14", "15-19", "20-99", "100+"])]
        row["long_message_share"] = float(long_stats["message_share"].sum()) if len(long_stats) else 0.0
    if len(rip):
        row["mean_runs_in_process"] = float(rip["runs_in_process"].mean())
        row["max_runs_in_process"] = float(rip["runs_in_process"].max())
        row["mean_runs_in_process_all"] = float(rip["runs_in_process_all"].mean())
    if len(hazard):
        for kind, part in hazard.groupby("response_kind"):
            if len(part):
                peak = part.loc[part["hazard"].idxmax()]
                row[f"hazard_{kind}_peak_lag_ms"] = int(peak["lag_ms"])
                row[f"hazard_{kind}_peak"] = float(peak["hazard"])
    return row


def _stability_summary(daily: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    numeric = [
        "all_peak_ms",
        "all_peak_share",
        "all_kl",
        "runs",
        "long_run_share",
        "long_message_share",
        "max_run_messages",
        "mean_runs_in_process",
        "max_runs_in_process",
    ]
    for col in numeric:
        if col not in daily.columns:
            continue
        values = pd.to_numeric(daily[col], errors="coerce").dropna()
        if not len(values):
            continue
        rows.append(
            {
                "metric": col,
                "n_days": int(len(values)),
                "mean": float(values.mean()),
                "std": float(values.std(ddof=0)),
                "cv": float(values.std(ddof=0) / values.mean()) if values.mean() else 0.0,
                "min": float(values.min()),
                "max": float(values.max()),
            }
        )
    return pd.DataFrame(rows)


def _read_parquet(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return pd.read_parquet(path)
