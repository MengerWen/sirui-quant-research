from __future__ import annotations

import numpy as np
import pandas as pd

from ..paths import ensure_reuse_paths


def latency_evidence(
    events: pd.DataFrame,
    flags: pd.DataFrame,
    lifecycle: pd.DataFrame | None = None,
    links: pd.DataFrame | None = None,
    *,
    human_reaction_ms: int = 200,
) -> pd.DataFrame:
    if flags.empty:
        return pd.DataFrame()
    flagged = set(flags.loc[flags.filter(like="flag_").fillna(False).any(axis=1), "order_id"].astype(int))
    rows_raw: list[dict[str, object]] = []
    if lifecycle is not None and not lifecycle.empty:
        life = lifecycle.copy()
        has_cancel = pd.to_datetime(life["cancel_ts"], errors="coerce").notna()
        delta = (pd.to_datetime(life.loc[has_cancel, "cancel_ts"]) - pd.to_datetime(life.loc[has_cancel, "submit_ts"])).dt.total_seconds() * 1000
        for oid, value in zip(life.loc[has_cancel, "order_id"].astype(int), delta):
            if np.isfinite(value):
                rows_raw.append({"order_id": int(oid), "delta_ms": float(value), "source": "submit_cancel"})
    if links is not None and not links.empty and {"from_order_id", "lag_ms"}.issubset(links.columns):
        for row in links.itertuples(index=False):
            value = float(row.lag_ms)
            if np.isfinite(value):
                rows_raw.append({"order_id": int(row.from_order_id), "delta_ms": value, "source": "cancel_repost"})
    if not rows_raw and not events.empty:
        ev = events.sort_values("event_pos").copy()
        ev["delta_ms"] = pd.to_datetime(ev["ts"]).diff().dt.total_seconds().mul(1000)
        for row in ev[ev["order_id"].astype(int).isin(flagged | set(flags["order_id"].astype(int)))].itertuples(index=False):
            value = float(row.delta_ms)
            if np.isfinite(value):
                rows_raw.append({"order_id": int(row.order_id), "delta_ms": value, "source": "fallback_event_delta"})
    if not rows_raw:
        return pd.DataFrame()
    ev = pd.DataFrame(rows_raw)
    ev["is_flagged_msg"] = ev["order_id"].astype(int).isin(flagged)
    rows = []
    for label, part in [("flagged", ev[ev["is_flagged_msg"]]), ("unflagged", ev[~ev["is_flagged_msg"]])]:
        valid = part["delta_ms"][(part["delta_ms"] >= 0) & np.isfinite(part["delta_ms"])]
        rows.append(
            {
                "group": label,
                "events": int(len(part)),
                "zero_ms_share": float(valid.eq(0).mean()) if len(valid) else 0.0,
                "sub200_share": float(valid.lt(human_reaction_ms).mean()) if len(valid) else 0.0,
                "median_delta_ms": float(valid.median()) if len(valid) else 0.0,
            }
        )
    out = pd.DataFrame(rows)
    flag_share = float(out.loc[out["group"] == "flagged", "sub200_share"].iloc[0]) if len(out) else 0.0
    unflag_share = float(out.loc[out["group"] == "unflagged", "sub200_share"].iloc[0]) if len(out) else 0.0
    out["phys_sub200_lift"] = flag_share / max(unflag_share, 1e-12)
    return out


def clock_periodicity(events: pd.DataFrame, *, n_permutations: int = 100) -> pd.DataFrame:
    ensure_reuse_paths()
    from lowlat.periodicity import clock_periodicity as _clock_periodicity

    return _clock_periodicity(events, n_permutations=n_permutations)
