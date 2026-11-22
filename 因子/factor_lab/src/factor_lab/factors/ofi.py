from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Factor, register


@register("OFI_L1")
class OFIBestLevel(Factor):
    needs_snapshots = True
    needs_raw_events = False

    def compute(self, snap: pd.DataFrame, *, delta_s: int, W_s: int, ctx: object) -> pd.DataFrame:
        rows: list[pd.DataFrame] = []
        from ..native_ofi import compute_group, native_kernel
        kernel = native_kernel()
        for (_, _), grp in snap.groupby(["code", "date"], sort=True):
            if kernel is None:
                g = _with_ofi_increment(grp)
                g["raw_factor"] = _rolling_same_segment_sum(g, W_s=W_s)
            else:
                g = compute_group(grp, W_s, kernel)
            sample = _sample_delta_grid(g, delta_s=delta_s)
            rows.append(sample)
        if not rows:
            return pd.DataFrame(columns=["code", "date", "dt", "segment_id", "raw_factor"])
        out = pd.concat(rows, ignore_index=True)
        out["factor_name"] = self.name
        out["delta_s"] = int(delta_s)
        out["W_s"] = int(W_s)
        keep = [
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
        return out[keep].sort_values(["dt", "code"], kind="mergesort").reset_index(drop=True)


def _with_ofi_increment(grp: pd.DataFrame) -> pd.DataFrame:
    g = grp.sort_values("dt", kind="mergesort").copy()
    prev_dt = g["dt"].shift(1)
    dt_ms = (g["dt"] - prev_dt).dt.total_seconds() * 1000.0
    same_100ms_segment = dt_ms.between(50, 150, inclusive="both")
    segment_id = (~same_100ms_segment.fillna(False)).cumsum()
    g["segment_id"] = segment_id.astype(int)

    pb = g["b1"].astype(float)
    qb = g["b1_v"].astype(float)
    pa = g["a1"].astype(float)
    qa = g["a1_v"].astype(float)
    prev_pb = pb.shift(1)
    prev_qb = qb.shift(1)
    prev_pa = pa.shift(1)
    prev_qa = qa.shift(1)

    d_b = np.select(
        [pb > prev_pb, pb.eq(prev_pb), pb < prev_pb],
        [qb, qb - prev_qb, -prev_qb],
        default=np.nan,
    )
    d_a = np.select(
        [pa < prev_pa, pa.eq(prev_pa), pa > prev_pa],
        [qa, qa - prev_qa, -prev_qa],
        default=np.nan,
    )
    e_n = d_b - d_a
    e_n = pd.Series(e_n, index=g.index, dtype="float64")
    e_n.loc[~same_100ms_segment.fillna(False)] = np.nan
    g["ofi_e"] = e_n
    return g


def _rolling_same_segment_sum(g: pd.DataFrame, *, W_s: int) -> pd.Series:
    pieces: list[pd.Series] = []
    for _, seg in g.groupby("segment_id", sort=False):
        s = seg.set_index("dt")["ofi_e"].rolling(f"{int(W_s)}s", closed="right", min_periods=1).sum()
        pieces.append(pd.Series(s.to_numpy(), index=seg.index))
    return pd.concat(pieces).sort_index()


def _sample_delta_grid(g: pd.DataFrame, *, delta_s: int) -> pd.DataFrame:
    ns = g["dt"].astype("int64")
    keep = (ns % (int(delta_s) * 1_000_000_000)) == 0
    return g[keep].copy()
