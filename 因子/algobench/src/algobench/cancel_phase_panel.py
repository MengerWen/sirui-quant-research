"""Standalone stock-day cancellation phase computation and diagnostics."""
from __future__ import annotations

from datetime import time as clock_time
import time
import numpy as np
import pandas as pd

from .cancel_phase_factors import build_cancel_phase_event_table, compute_cancel_phase_bank
from .cancel_phase_registry import cancel_phase_columns, cancel_phase_registry_hash
from .event_windows import CanonicalEventBlock, canonicalize_event_block, split_event_windows
from .formal_evaluation_specs import FactorWindowSpec
from .formal_lifecycle import build_cancel_phase_lifecycle
from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions


WINDOW = FactorWindowSpec(
    window_id="open5m_v1", market="SZSE", output_token="win_0930_0935",
    evidence_start=clock_time(9, 30), evidence_end_exclusive=clock_time(9, 35),
    preopen_context="include", spec_hash=cancel_phase_registry_hash(),
)


def compute_phase_from_lifecycle(lifecycle, canonical_events, *, window_spec=WINDOW, direction="total", reducer=None):
    """Compute all columns once from the same lifecycle used by the formal engine."""
    started = time.perf_counter()
    table = build_cancel_phase_event_table(lifecycle, canonical_events, window_spec=window_spec, direction=direction)
    extracted = time.perf_counter()
    if reducer is None:
        values = compute_cancel_phase_bank(lag_ns=table.lag_ns, order_index=table.order_index,
                                           all_order_count=table.all_order_count)
        diagnostics = None
    else:
        values, diagnostics = reducer(table)
    unknown_origins = lifecycle.attrs.get("sse_unidentified_origins", [])
    unknown_cancels = lifecycle.attrs.get("sse_unidentified_cancel_origins", [])
    if direction != "total":
        sides = lifecycle.attrs.get("sse_order_sides", {})
        selected_side = "B" if direction == "buy" else "S"
        unknown_origins = [oid for oid in unknown_origins if sides[oid] == selected_side]
        unknown_cancels = [oid for oid in unknown_cancels if sides[oid] == selected_side]
    if unknown_cancels or unknown_origins:
        values = values.copy()
    if unknown_cancels:
        values[:] = np.nan
    elif unknown_origins:
        from .cancel_phase_registry import expand_cancel_phase_specs
        for i, spec in enumerate(expand_cancel_phase_specs()):
            if spec.family_id.startswith("cph04_"):
                values[i] = np.nan
    computed = time.perf_counter()
    if diagnostics is None:
        diagnostics = _cancel_phase_counts(table)
    if "sse_reconstruction" in lifecycle.attrs:
        diagnostics.update(sse_reconstruction=lifecycle.attrs["sse_reconstruction"],
                           unidentified_origin_orders=len(unknown_origins),
                           unidentified_cancel_origin_orders=len(unknown_cancels),
                           all_columns_identified=not bool(unknown_origins or unknown_cancels),
                           finite_columns=int(np.isfinite(values).sum()))
    telemetry = {"phase_event_table_extraction": extracted - started,
                 "shared_24_factor_computation": computed - extracted}
    return dict(zip(cancel_phase_columns(), map(float, values), strict=True)), diagnostics, telemetry


def _cancel_phase_counts(table):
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
    return diagnostics


def compute_cancel_phase_stock_day(events: pd.DataFrame, *, day: str, code: str,
                                   replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS):
    return compute_cancel_phase_directions_stock_day(events, day=day, code=code,
        directions=("total",), replay_options=replay_options)["total"]


def compute_cancel_phase_directions_stock_day(events: pd.DataFrame, *, day: str, code: str,
                                             directions=("buy", "sell"), submission_evidence=None,
                                             replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS):
    """Compute each direction from one canonical event block and lifecycle."""
    if not isinstance(replay_options, ReplayOptions):
        raise TypeError("replay_options must be ReplayOptions")
    if not directions or len(set(directions)) != len(directions) or any(
        side not in ("total", "buy", "sell") for side in directions
    ):
        raise ValueError("phase directions must be unique total/buy/sell values")
    started = time.perf_counter()
    if not events.empty:
        timestamps = pd.to_datetime(events["ts"], errors="raise")
        midnight = pd.Timestamp(day)
        if timestamps.isna().any() or not (timestamps.ge(midnight) & timestamps.lt(midnight + pd.Timedelta(days=1))).all():
            raise ValueError("phase input must contain exactly the requested date")
        if not events["code"].astype(str).eq(code).all():
            raise ValueError("phase input must contain exactly the requested stock")
        # No factor builder receives future events, including lifecycle context.
        before_cutoff = timestamps.lt(pd.Timestamp(day + " 09:35:00"))
        events = events.loc[before_cutoff].copy()
        events["ts"] = timestamps.loc[before_cutoff].astype("datetime64[ns]").to_numpy()
    canonical = canonicalize_phase_events(events, day=day)
    windows = split_event_windows(canonical)
    canonicalized = time.perf_counter()
    from .sse_reconstruction import is_sse_frame, reconstruct_sse_orders, phase_lifecycle
    replay_options = replay_options.resolve(is_sse=is_sse_frame(canonical.frame))
    if is_sse_frame(canonical.frame):
        if replay_options.fix_a:
            raise ValueError("SZSE replay options require native SZSE events")
        reconstructed = reconstruct_sse_orders(canonical.frame, window_spec=windows.window_spec,
                                               submissions=submission_evidence, replay_options=replay_options)
        lifecycle = phase_lifecycle(reconstructed, require_identified=False)
        factor_events = reconstructed.events
    else:
        lifecycle = build_cancel_phase_lifecycle(windows)
        factor_events = canonical.frame
    built = time.perf_counter()
    results = {}
    for direction in directions:
        values, diagnostics, telemetry = compute_phase_from_lifecycle(lifecycle, factor_events, direction=direction)
        diagnostics["lifecycle_clean_integer_reduction"] = bool(lifecycle.attrs.get("phase_clean_integer_reduction", False))
        if replay_options.enabled:
            diagnostics["replay_options"] = replay_options.metadata()
        telemetry.update(event_canonicalization_window_filter=canonicalized - started,
                         lifecycle_construction=built - canonicalized,
                         stock_business_wall_seconds=time.perf_counter() - started)
        results[direction] = ({"date": day, "code": code, **values},
                              {"date": day, "code": code, **diagnostics}, telemetry)
    return results


def canonicalize_phase_events(events, *, day):
    """Reuse already typed and ordered source fields; normalize other inputs."""
    integers = ("channel_no", "seq", "qty", "price_tick", "order_id", "bid_id", "ask_id")
    required = (*integers, "etype", "side", "ord_type", "code", "ts")
    if events.empty or any(c not in events for c in required) or any(events[c].dtype != np.dtype("int64") for c in integers):
        return canonicalize_event_block(events, window_spec=WINDOW)
    if (any(c.startswith("vendor_") for c in events.columns)
            or not (events["side"].isna() | events["side"].isin(("B", "S", "N", ""))).all()
            or not (events["ord_type"].isna() | events["ord_type"].isin(("L", "M", "U", ""))).all()
            or not events["etype"].isin(("order", "trade", "cancel")).all()
            or events["channel_no"].nunique() != 1
            or not events["seq"].is_monotonic_increasing):
        return canonicalize_event_block(events, window_spec=WINDOW)
    frame = events.reset_index(drop=True).copy(deep=False)
    frame["side"] = frame["side"].fillna("")
    frame["ord_type"] = frame["ord_type"].fillna("")
    evidence = frame["ts"].ge(pd.Timestamp(day + " 09:30:00")).to_numpy()
    frame["formal_view"] = np.where(evidence, "evidence", "context")
    frame["event_pos"] = np.arange(len(frame), dtype=np.int64)
    return CanonicalEventBlock(frame, np.flatnonzero(~evidence), np.flatnonzero(evidence),
                               np.empty(0, dtype=np.int64), window_spec=WINDOW)
