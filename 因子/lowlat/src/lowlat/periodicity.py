from __future__ import annotations

from math import gcd
from functools import reduce

import numpy as np
import pandas as pd

from .events import standardize_events


def timestamp_resolution_diagnostics(events: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """D0: measure sub-second timestamp granularity before HS1/HS2 claims."""
    ev = standardize_events(events)
    ts = pd.to_datetime(ev["ts"])
    rem_ms = (
        ts.dt.second.astype("int64") * 1000
        + ts.dt.microsecond.astype("int64") // 1000
    ) % 1000
    subsecond = (
        rem_ms.value_counts()
        .rename_axis("rem_ms")
        .reset_index(name="count")
        .sort_values("rem_ms")
        .reset_index(drop=True)
    )
    deltas = ts.diff().dt.total_seconds().mul(1000)
    positive = deltas[(deltas > 0) & np.isfinite(deltas)].round().astype("int64")
    if len(positive):
        sample = positive.head(100000).tolist()
        gcd_ms = int(reduce(gcd, sample)) if sample else 0
        min_nonzero_ms = int(positive.min())
        median_nonzero_ms = float(positive.median())
    else:
        gcd_ms = 0
        min_nonzero_ms = 0
        median_nonzero_ms = 0.0
    delta_hist = (
        positive.clip(upper=1000)
        .value_counts()
        .rename_axis("delta_ms_clipped")
        .reset_index(name="count")
        .sort_values("delta_ms_clipped")
        .reset_index(drop=True)
    )
    summary = pd.DataFrame(
        [
            {
                "events": len(ev),
                "distinct_rem_ms": int(subsecond["rem_ms"].nunique()),
                "min_nonzero_delta_ms": min_nonzero_ms,
                "median_nonzero_delta_ms": median_nonzero_ms,
                "gcd_delta_ms_sample": gcd_ms,
                "inferred_resolution_ms": infer_resolution_ms(rem_ms, positive),
            }
        ]
    )
    subsecond["share"] = subsecond["count"] / max(int(subsecond["count"].sum()), 1)
    subsecond.attrs["summary"] = summary
    return subsecond, delta_hist


def infer_resolution_ms(rem_ms: pd.Series, positive_deltas_ms: pd.Series | None = None) -> int:
    values = sorted(int(v) for v in pd.Series(rem_ms).dropna().unique())
    if len(values) > 1:
        steps = [b - a for a, b in zip(values, values[1:]) if b > a]
        if steps:
            return int(reduce(gcd, steps))
    if positive_deltas_ms is not None and len(positive_deltas_ms):
        vals = [int(v) for v in positive_deltas_ms.head(100000) if int(v) > 0]
        if vals:
            return int(reduce(gcd, vals))
    return 1000


def clock_periodicity(
    events: pd.DataFrame,
    *,
    by: str = "etype",
    resolution_ms: int | None = None,
    n_permutations: int = 500,
    random_state: int = 20260701,
) -> pd.DataFrame:
    """HS1: mod(data_time, 1000ms) histogram by event type and all events."""
    ev = standardize_events(events)
    ts = pd.to_datetime(ev["ts"])
    rem_ms = (
        ts.dt.second.astype("int64") * 1000
        + ts.dt.microsecond.astype("int64") // 1000
    ) % 1000
    if resolution_ms is None:
        resolution_ms = max(1, infer_resolution_ms(rem_ms, ts.diff().dt.total_seconds().mul(1000)))
    bins = np.arange(0, 1000, resolution_ms)
    if len(bins) == 0:
        bins = np.array([0])
    ev = ev.assign(rem_ms=(rem_ms // resolution_ms) * resolution_ms)
    groups = ["all"]
    if by in ev.columns:
        groups.extend(sorted(str(x) for x in ev[by].dropna().unique()))
    rows: list[dict[str, object]] = []
    for group in groups:
        part = ev if group == "all" else ev[ev[by].astype(str) == group]
        counts = part["rem_ms"].value_counts()
        total = int(counts.sum())
        expected = 1.0 / len(bins)
        observed = np.array([int(counts.get(int(b), 0)) for b in bins], dtype=float)
        shares = observed / total if total else observed
        expected_counts = np.full(len(bins), total / len(bins) if len(bins) else 0.0)
        chi_square = float((((observed - expected_counts) ** 2) / np.maximum(expected_counts, 1)).sum())
        p_value = _uniform_permutation_p_value(
            observed,
            n_permutations=n_permutations,
            random_state=random_state + len(rows),
        )
        positive_shares = shares[shares > 0]
        kl = float(np.sum(positive_shares * np.log(positive_shares / expected))) if total else 0.0
        peak_idx = int(np.argmax(shares)) if len(shares) else 0
        peak_ms = int(bins[peak_idx]) if len(bins) else 0
        peak_share = float(shares[peak_idx]) if len(shares) else 0.0
        for b, count, share in zip(bins, observed, shares):
            rows.append(
                {
                    "group": group,
                    "rem_ms": int(b),
                    "count": int(count),
                    "share": float(share),
                    "expected_share": expected,
                    "resolution_ms": int(resolution_ms),
                    "chi_square": chi_square,
                    "uniform_p_value": p_value,
                    "significance_method": f"multinomial_permutation_n={int(n_permutations)}",
                    "kl_divergence": kl,
                    "peak_ms": peak_ms,
                    "peak_share": peak_share,
                    "total": total,
                }
            )
    return pd.DataFrame(rows)


def _uniform_permutation_p_value(
    observed: np.ndarray,
    *,
    n_permutations: int,
    random_state: int,
) -> float:
    total = int(np.asarray(observed).sum())
    bins = int(len(observed))
    if total <= 0 or bins <= 1 or n_permutations <= 0:
        return 1.0
    expected = np.full(bins, total / bins)
    stat = float((((observed - expected) ** 2) / np.maximum(expected, 1)).sum())
    rng = np.random.default_rng(int(random_state))
    probs = np.full(bins, 1.0 / bins)
    draws = rng.multinomial(total, probs, size=int(n_permutations))
    sim_stats = (((draws - expected) ** 2) / np.maximum(expected, 1)).sum(axis=1)
    return float((1 + np.count_nonzero(sim_stats >= stat)) / (int(n_permutations) + 1))
