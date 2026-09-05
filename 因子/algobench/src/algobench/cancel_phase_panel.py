"""Standalone stock-day cancellation phase computation and diagnostics."""
from __future__ import annotations

from datetime import time as clock_time
import time
import numpy as np
import pandas as pd

from .cancel_phase_factors import build_cancel_phase_event_table, compute_cancel_phase_bank
from .cancel_phase_registry import cancel_phase_columns, cancel_phase_registry_hash
from .event_windows import canonicalize_event_block, split_event_windows
from .formal_evaluation_specs import FactorWindowSpec
from .formal_lifecycle import build_cancel_phase_lifecycle


WINDOW = FactorWindowSpec(
    window_id="open5m_v1", market="SZSE", output_token="win_0930_0935",
    evidence_start=clock_time(9, 30), evidence_end_exclusive=clock_time(9, 35),
    preopen_context="include", spec_hash=cancel_phase_registry_hash(),
)


def compute_phase_from_lifecycle(lifecycle, canonical_events, *, window_spec=WINDOW):
    """Compute all columns once from the same lifecycle used by the formal engine."""
    started = time.perf_counter()
    table = build_cancel_phase_event_table(lifecycle, canonical_events, window_spec=window_spec)
    extracted = time.perf_counter()
    values = compute_cancel_phase_bank(
        lag_ns=table.lag_ns, order_index=table.order_index,
        all_order_count=table.all_order_count,
    )
    computed = time.perf_counter()
    n = len(table.lag_ns)
    counts = np.bincount(table.order_index)
    diagnostics = {
        "cancel_events": n, "eligible_orders": table.all_order_count,
        "cancel_orders": len(counts), "event_pair_weight": n * (n - 1),
        "cross_order_pair_weight": int(n * n - counts @ counts),
        "n_eff": float(n * n / (counts @ counts)) if n else 0.0,
    }
    for period in (500, 1000):
        cycles = table.cycle_indices(period)
        _, cycle_counts = np.unique(cycles, return_counts=True)
        diagnostics.update({
            f"nonempty_phase_bins_{period}ms": len(np.unique(table.phase_bins(period))),
            f"nonempty_cycles_{period}ms": len(cycle_counts),
            f"cross_cycle_pair_weight_{period}ms": int(n * n - cycle_counts @ cycle_counts),
        })
    telemetry = {"phase_event_table_extraction": extracted - started,
                 "shared_24_factor_computation": computed - extracted}
    return dict(zip(cancel_phase_columns(), map(float, values), strict=True)), diagnostics, telemetry


def compute_cancel_phase_stock_day(events: pd.DataFrame, *, day: str, code: str):
    started = time.perf_counter()
    if not events.empty:
        timestamps = pd.to_datetime(events["ts"], errors="raise")
        if timestamps.isna().any() or not timestamps.dt.strftime("%Y-%m-%d").eq(day).all():
            raise ValueError("phase input must contain exactly the requested date")
        if not events["code"].astype(str).eq(code).all():
            raise ValueError("phase input must contain exactly the requested stock")
        # No factor builder receives future events, including lifecycle context.
        events = events.loc[timestamps.lt(pd.Timestamp(day + " 09:35:00"))].copy()
        events["ts"] = timestamps.loc[events.index].astype("datetime64[ns]")
    canonical = canonicalize_event_block(events, window_spec=WINDOW)
    windows = split_event_windows(canonical)
    canonicalized = time.perf_counter()
    lifecycle = build_cancel_phase_lifecycle(windows)
    built = time.perf_counter()
    values, diagnostics, telemetry = compute_phase_from_lifecycle(lifecycle, canonical.frame)
    telemetry.update(event_canonicalization_window_filter=canonicalized - started,
                     lifecycle_construction=built - canonicalized,
                     stock_business_wall_seconds=time.perf_counter() - started)
    return {"date": day, "code": code, **values}, {"date": day, "code": code, **diagnostics}, telemetry
