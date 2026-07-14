from __future__ import annotations

import pandas as pd

from .events import standardize_events
from .runs import build_runs


def runs_in_process(
    runs: pd.DataFrame,
    *,
    interval_minutes: int = 10,
    min_msgs: int = 10,
) -> pd.DataFrame:
    if runs.empty:
        return pd.DataFrame(columns=["code", "interval_start", "runs_in_process", "runs_in_process_all"])
    rows: list[dict[str, object]] = []
    interval = pd.to_timedelta(int(interval_minutes), unit="min")
    for code, group in runs.groupby("code"):
        start = pd.to_datetime(group["start_ts"]).min().floor(f"{interval_minutes}min")
        end = pd.to_datetime(group["end_ts"]).max().ceil(f"{interval_minutes}min")
        t = start
        while t < end:
            t_end = t + interval
            long_value = _weighted_overlap(group[group["message_count"] >= min_msgs], t, t_end)
            all_value = _weighted_overlap(group, t, t_end)
            rows.append(
                {
                    "code": code,
                    "interval_start": t,
                    "interval_end": t_end,
                    "interval_minutes": interval_minutes,
                    "min_msgs": min_msgs,
                    "runs_in_process": long_value,
                    "runs_in_process_all": all_value,
                }
            )
            t = t_end
    return pd.DataFrame(rows)


def run_stats_table(runs: pd.DataFrame) -> pd.DataFrame:
    bins = [
        ("3-4", 3, 4),
        ("5-9", 5, 9),
        ("10-14", 10, 14),
        ("15-19", 15, 19),
        ("20-99", 20, 99),
        ("100+", 100, 10**12),
    ]
    if runs.empty:
        return pd.DataFrame(
            columns=[
                "length_bucket",
                "runs",
                "run_share",
                "messages",
                "message_share",
                "active_executions",
                "active_execution_rate",
                "passive_executions",
                "passive_execution_rate",
                "total_execution_rate",
            ]
        )
    total_runs = len(runs)
    total_messages = int(runs["message_count"].sum())
    rows: list[dict[str, object]] = []
    for label, lo, hi in bins:
        part = runs[(runs["message_count"] >= lo) & (runs["message_count"] <= hi)]
        n = len(part)
        messages = int(part["message_count"].sum())
        active = int(part["active_executed"].sum()) if n else 0
        passive = int(part["passive_executed"].sum()) if n else 0
        rows.append(
            {
                "length_bucket": label,
                "runs": n,
                "run_share": n / total_runs if total_runs else 0.0,
                "messages": messages,
                "message_share": messages / total_messages if total_messages else 0.0,
                "active_executions": active,
                "active_execution_rate": active / n if n else 0.0,
                "passive_executions": passive,
                "passive_execution_rate": passive / n if n else 0.0,
                "total_execution_rate": int((part["active_executed"] | part["passive_executed"]).sum()) / n if n else 0.0,
            }
        )
    return pd.DataFrame(rows)


def sweep_runs(
    events: pd.DataFrame,
    lifecycle: pd.DataFrame,
    *,
    qty_tols: tuple[float, ...] = (0.0, 0.1, 0.2),
    link_windows_ms: tuple[int, ...] = (50, 100, 300),
    seed_phase: str | None = "cont",
) -> pd.DataFrame:
    """Run HS3 sensitivity grid for quantity tolerance and link window."""
    ev = standardize_events(events)
    cancels = ev[ev["etype"] == "cancel"]
    if seed_phase is not None and "phase" in cancels.columns:
        cancels = cancels[cancels["phase"] == seed_phase]
    total_cancels = int(len(cancels))
    rows: list[dict[str, object]] = []
    for qty_tol in qty_tols:
        for window in link_windows_ms:
            runs, links = build_runs(
                ev,
                lifecycle,
                link_window_ms=int(window),
                qty_tol=float(qty_tol),
                seed_phase=seed_phase,
            )
            rip = runs_in_process(runs)
            messages = int(runs["message_count"].sum()) if len(runs) else 0
            long_runs = runs[runs["message_count"] >= 10] if len(runs) else runs
            rows.append(
                {
                    "qty_tol": float(qty_tol),
                    "link_window_ms": int(window),
                    "n_runs": int(len(runs)),
                    "linked_cancels": int(len(links)),
                    "total_cancels": total_cancels,
                    "cancel_link_rate": float(len(links) / total_cancels) if total_cancels else 0.0,
                    "long_run_share": float(len(long_runs) / len(runs)) if len(runs) else 0.0,
                    "long_message_share": float(long_runs["message_count"].sum() / messages) if messages else 0.0,
                    "mean_runs_in_process": float(rip["runs_in_process"].mean()) if len(rip) else 0.0,
                    "mean_runs_in_process_all": float(rip["runs_in_process_all"].mean()) if len(rip) else 0.0,
                }
            )
    return pd.DataFrame(rows)


def _weighted_overlap(runs: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> float:
    if runs.empty:
        return 0.0
    denom = (end - start).total_seconds()
    value = 0.0
    for row in runs.itertuples(index=False):
        a = max(pd.Timestamp(row.start_ts), start)
        b = min(pd.Timestamp(row.end_ts), end)
        if b > a:
            value += (b - a).total_seconds() / denom
    return float(value)
