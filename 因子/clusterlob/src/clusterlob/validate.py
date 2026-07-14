from __future__ import annotations

import numpy as np
import pandas as pd


def adjusted_rand_index(labels_true: pd.Series | np.ndarray, labels_pred: pd.Series | np.ndarray) -> float:
    true = pd.Series(labels_true).reset_index(drop=True)
    pred = pd.Series(labels_pred).reset_index(drop=True)
    mask = true.notna() & pred.notna()
    true = true[mask].astype(str)
    pred = pred[mask].astype(str)
    n = len(true)
    if n < 2:
        return float("nan")
    contingency = pd.crosstab(true, pred).to_numpy(dtype=np.int64)
    sum_comb = sum(_comb2(x) for x in contingency.ravel())
    row_comb = sum(_comb2(x) for x in contingency.sum(axis=1))
    col_comb = sum(_comb2(x) for x in contingency.sum(axis=0))
    total_comb = _comb2(n)
    expected = row_comb * col_comb / total_comb if total_comb else 0.0
    max_index = 0.5 * (row_comb + col_comb)
    denom = max_index - expected
    if denom == 0:
        return 1.0 if sum_comb == expected else 0.0
    return float((sum_comb - expected) / denom)


def cluster_distribution(labels: pd.Series) -> pd.DataFrame:
    counts = labels.dropna().astype(int).value_counts().sort_index()
    total = int(counts.sum())
    out = counts.rename("n").reset_index().rename(columns={"index": "cluster_id"})
    out["share"] = out["n"] / total if total else 0.0
    return out


def membership_entropy(labels: pd.Series) -> float:
    dist = cluster_distribution(labels)
    p = dist["share"].to_numpy(dtype=float)
    p = p[p > 0]
    if len(p) == 0:
        return float("nan")
    return float(-(p * np.log(p)).sum())


def max_affiliation(labels: pd.Series) -> float:
    dist = cluster_distribution(labels)
    if not len(dist):
        return float("nan")
    return float(dist["share"].max())


def stability_metrics_by_group(
    assignments: pd.DataFrame,
    *,
    group_cols: list[str] | tuple[str, ...] = ("split", "code", "date"),
    label_col: str = "cluster_id",
) -> pd.DataFrame:
    if not len(assignments) or label_col not in assignments.columns:
        return pd.DataFrame(columns=[*group_cols, "entropy", "max_affiliation", "n"])
    rows = []
    keys = [c for c in group_cols if c in assignments.columns]
    for key, grp in assignments.groupby(keys, sort=True):
        if not isinstance(key, tuple):
            key = (key,)
        row = dict(zip(keys, key))
        row["entropy"] = membership_entropy(grp[label_col])
        row["max_affiliation"] = max_affiliation(grp[label_col])
        row["n"] = int(grp[label_col].notna().sum())
        rows.append(row)
    return pd.DataFrame(rows)


def profile_stability(centroids_by_key: dict[str, np.ndarray]) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    keys = sorted(centroids_by_key)
    for i, left in enumerate(keys):
        a = np.asarray(centroids_by_key[left], dtype=float)
        for right in keys[i + 1 :]:
            b = np.asarray(centroids_by_key[right], dtype=float)
            d = ((a[:, None, :] - b[None, :, :]) ** 2).sum(axis=2) ** 0.5
            rows.append(
                {
                    "left": left,
                    "right": right,
                    "mean_nearest_centroid_distance": float(np.min(d, axis=1).mean()),
                    "max_nearest_centroid_distance": float(np.min(d, axis=1).max()),
                }
            )
    return pd.DataFrame(rows)


def synthetic_recovery_confusion(assignments: pd.DataFrame, *, truth_col: str = "synthetic_agent", pred_col: str = "cluster_id") -> pd.DataFrame:
    tab = pd.crosstab(assignments[truth_col], assignments[pred_col], normalize="index")
    return tab.reset_index()


def generate_synthetic_child_orders(
    *,
    start: str | pd.Timestamp,
    n: int,
    interval_ms: int,
    side: str = "B",
    qty: int = 100,
    price_tick: int = 0,
    price_offset_ticks: int = 0,
    agent: str = "synthetic_twap",
    prototype: str = "twap",
    jitter_pct: float = 0.0,
    qty_samples: list[int] | np.ndarray | pd.Series | None = None,
    random_state: int = 20260701,
    code: str = "000001",
    date: str = "2024-01-02",
) -> pd.DataFrame:
    start_ts = pd.Timestamp(start)
    rng = np.random.default_rng(random_state)
    prototype = str(prototype).lower()
    offsets = _synthetic_offsets_ms(
        n=int(n),
        interval_ms=int(interval_ms),
        prototype=prototype,
        jitter_pct=float(jitter_pct),
        rng=rng,
    )
    qty_values = _synthetic_qty_values(n=int(n), qty=int(qty), qty_samples=qty_samples, rng=rng)
    rows = []
    for i in range(int(n)):
        rows.append(
            {
                "code": code,
                "date": date,
                "data_time": start_ts + pd.Timedelta(int(offsets[i]), unit="ms"),
                "synthetic_agent": agent,
                "synthetic_prototype": prototype,
                "synthetic_child_idx": i,
                "side": side,
                "qty": int(qty_values[i]),
                "price_tick": int(price_tick),
                "price_offset_ticks": int(price_offset_ticks),
            }
        )
    return pd.DataFrame(rows)


def synthetic_recovery_summary(
    assignments: pd.DataFrame,
    *,
    base_assignments: pd.DataFrame | None = None,
    truth_col: str = "synthetic_agent",
    pred_col: str = "cluster_id",
) -> pd.DataFrame:
    base_rates = _base_cluster_rates(base_assignments, pred_col=pred_col)
    rows = []
    for agent, grp in assignments.dropna(subset=[truth_col, pred_col]).groupby(truth_col, sort=True):
        counts = grp[pred_col].astype(int).value_counts()
        best_cluster = int(counts.idxmax())
        recovery_rate = float(counts.max() / counts.sum())
        base_rate = float(base_rates.get(best_cluster, np.nan))
        lift = float(recovery_rate / base_rate) if np.isfinite(base_rate) and base_rate > 0 else np.nan
        rows.append(
            {
                "synthetic_agent": agent,
                "best_cluster_id": best_cluster,
                "recovery_rate": recovery_rate,
                "base_rate": base_rate,
                "lift": lift,
                "lift_interpretation": interpret_lift(lift),
                "n": int(counts.sum()),
            }
        )
    return pd.DataFrame(rows)


def interpret_lift(lift: float) -> str:
    if not np.isfinite(lift):
        return "unknown"
    if lift > 1.5:
        return "enriched"
    if lift < 0.8:
        return "adverse"
    return "uninformative"


def _comb2(n: int | np.integer) -> int:
    n = int(n)
    return n * (n - 1) // 2


def _synthetic_offsets_ms(
    *,
    n: int,
    interval_ms: int,
    prototype: str,
    jitter_pct: float,
    rng: np.random.Generator,
) -> np.ndarray:
    if n <= 0:
        return np.array([], dtype=np.int64)
    if prototype == "twap":
        intervals = np.full(n, max(interval_ms, 1), dtype=float)
        if jitter_pct > 0 and n > 1:
            jitter = rng.uniform(1.0 - jitter_pct, 1.0 + jitter_pct, size=n)
            intervals *= jitter
        offsets = np.cumsum(intervals) - intervals[0]
    elif prototype == "vwap":
        grid = np.linspace(0.0, 1.0, n)
        weight = 0.55 + 0.45 * np.cos(2.0 * np.pi * (grid - 0.5)) ** 2
        offsets = np.cumsum(1.0 / weight)
        offsets = (offsets - offsets[0]) / (offsets[-1] - offsets[0] + 1e-12) * interval_ms * max(n - 1, 1)
    elif prototype == "pov":
        intervals = rng.gamma(shape=1.5, scale=max(interval_ms, 1) / 1.5, size=n)
        offsets = np.cumsum(intervals) - intervals[0]
    else:
        raise ValueError("prototype must be one of: twap, vwap, pov")
    return np.maximum.accumulate(np.rint(offsets).astype(np.int64))


def _synthetic_qty_values(
    *,
    n: int,
    qty: int,
    qty_samples: list[int] | np.ndarray | pd.Series | None,
    rng: np.random.Generator,
) -> np.ndarray:
    if qty_samples is None:
        return np.full(n, int(qty), dtype=np.int64)
    samples = pd.to_numeric(pd.Series(qty_samples), errors="coerce").dropna()
    samples = samples[samples.gt(0)].astype(int).to_numpy()
    if len(samples) == 0:
        return np.full(n, int(qty), dtype=np.int64)
    return rng.choice(samples, size=n, replace=True).astype(np.int64)


def _base_cluster_rates(base_assignments: pd.DataFrame | None, *, pred_col: str) -> dict[int, float]:
    if base_assignments is None or not len(base_assignments) or pred_col not in base_assignments.columns:
        return {}
    counts = base_assignments[pred_col].dropna().astype(int).value_counts()
    total = int(counts.sum())
    if total == 0:
        return {}
    return {int(cluster_id): float(n / total) for cluster_id, n in counts.items()}
