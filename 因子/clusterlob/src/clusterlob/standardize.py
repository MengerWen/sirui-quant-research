from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .features import FEATURE_COLUMNS


@dataclass(frozen=True)
class StandardizeStats:
    degenerate_std: dict[str, int]
    insufficient_rows: int
    transform: str = "log1p"
    transform_cols: tuple[str, ...] = tuple(FEATURE_COLUMNS)


def rolling_zscore(
    df: pd.DataFrame,
    *,
    feature_cols: list[str] | tuple[str, ...] = FEATURE_COLUMNS,
    window: int = 100,
    min_window: int = 100,
    include_current: bool = True,
    group_cols: list[str] | tuple[str, ...] = ("code", "date"),
    transform: str = "log1p",
    transform_cols: list[str] | tuple[str, ...] = FEATURE_COLUMNS,
) -> tuple[pd.DataFrame, StandardizeStats]:
    transform = str(transform).lower()
    if transform not in {"log1p", "none"}:
        raise ValueError("transform must be 'log1p' or 'none'")
    transform_set = set(transform_cols)
    if not len(df):
        out = df.copy()
        for col in feature_cols:
            out[f"z_{col}"] = pd.Series(dtype="float64")
        out["insufficient_window"] = pd.Series(dtype="bool")
        return out, StandardizeStats({col: 0 for col in feature_cols}, 0, transform, tuple(transform_cols))

    sort_cols = [c for c in [*group_cols, "data_time", "channel_no", "seq"] if c in df.columns]
    out = df.sort_values(sort_cols, kind="mergesort").copy()
    degenerate = {col: 0 for col in feature_cols}
    insufficient = pd.Series(False, index=out.index)

    grouped = out.groupby(list(group_cols), sort=False) if group_cols else [(None, out)]
    for _, grp in grouped:
        idx = grp.index
        for col in feature_cols:
            raw = pd.to_numeric(grp[col], errors="coerce").astype(float)
            s = _transform_feature(raw, col=col, transform=transform, transform_set=transform_set)
            source = s if include_current else s.shift(1)
            roll = source.rolling(window=window, min_periods=min_window)
            mean = roll.mean()
            std = roll.std(ddof=0)
            z = (s - mean) / std
            bad_std = std.eq(0) & mean.notna()
            degenerate[col] += int(bad_std.sum())
            z = z.mask(bad_std, 0.0)
            out.loc[idx, f"z_{col}"] = z.to_numpy()
            insufficient.loc[idx] = insufficient.loc[idx] | mean.isna().to_numpy()

    out["insufficient_window"] = insufficient
    z_cols = [f"z_{col}" for col in feature_cols]
    out["eligible_for_cluster"] = (~out["insufficient_window"]) & np.isfinite(out[z_cols]).all(axis=1)
    return out, StandardizeStats(
        degenerate_std=degenerate,
        insufficient_rows=int(insufficient.sum()),
        transform=transform,
        transform_cols=tuple(transform_cols),
    )


def z_feature_matrix(df: pd.DataFrame, *, feature_cols: list[str] | tuple[str, ...] = FEATURE_COLUMNS) -> np.ndarray:
    z_cols = [f"z_{col}" for col in feature_cols]
    if "eligible_for_cluster" in df.columns:
        data = df.loc[df["eligible_for_cluster"], z_cols]
    else:
        data = df[z_cols]
    return data.to_numpy(dtype=float)


def _transform_feature(s: pd.Series, *, col: str, transform: str, transform_set: set[str]) -> pd.Series:
    if transform == "none" or col not in transform_set:
        return s
    if transform == "log1p":
        finite = s[np.isfinite(s)]
        if finite.lt(0).any():
            raise ValueError(f"log1p transform requires non-negative feature values: {col}")
        return np.log1p(s)
    raise ValueError(f"unknown transform={transform!r}")
