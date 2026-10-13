"""Audit native order numbers independently of the message sequence."""
from __future__ import annotations

import numpy as np
import pandas as pd

KEY = ["channel_no", "code", "order_id"]


def first_appearances(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """First published BizIndex of every referenced identity, including both legs."""
    pieces = []
    for name, frame in tables.items():
        columns = ("bid_id", "ask_id") if name == "trade" else ("order_id",)
        for column in columns:
            if column not in frame:
                continue
            part = frame[["channel_no", "code", "seq", "data_time", column]].copy()
            part = part.rename(columns={column: "order_id"})
            for field in ("channel_no", "seq", "order_id"):
                value = pd.to_numeric(part[field], errors="raise")
                if value.isna().any() or not value.eq(value.astype("int64")).all():
                    raise ValueError(f"invalid integer {field}")
                part[field] = value.astype("int64")
            part = part.loc[part.order_id.gt(0)]
            part["code"] = part.code.astype(str).str.split(".").str[0]
            part["data_time"] = pd.to_datetime(part.data_time, errors="raise")
            pieces.append(part.sort_values("seq", kind="stable").drop_duplicates(KEY))
    if not pieces:
        raise ValueError("no order identity fields")
    result = pd.concat(pieces, ignore_index=True)
    return result.sort_values("seq", kind="stable").drop_duplicates(KEY).reset_index(drop=True)


def collision_summary(first: pd.DataFrame) -> dict:
    """Observed uniqueness only; a finite window cannot certify all future IDs."""
    return {
        "identities": len(first),
        "numbers_reused_across_channels_or_securities": int(
            first.groupby("order_id", observed=True).size().gt(1).sum()),
        "channel_numbers_reused_across_securities": int(
            first.groupby(["channel_no", "order_id"], observed=True).size().gt(1).sum()),
        "security_numbers_reused_across_channels": int(
            first.groupby(["code", "order_id"], observed=True).size().gt(1).sum()),
        "securities_on_multiple_channels": int(
            first.groupby("code", observed=True).channel_no.nunique().gt(1).sum()),
    }


def audit_scope(first: pd.DataFrame, scope: tuple[str, ...]) -> tuple[pd.DataFrame, pd.DataFrame]:
    summaries, gaps = [], []
    grouped = first.groupby(list(scope), sort=True, observed=True) if scope else [((), first)]
    for group, frame in grouped:
        values = group if isinstance(group, tuple) else (group,)
        identity = dict(zip(scope, values))
        ordered = frame.sort_values(["seq", "order_id"], kind="stable")
        # Same-message references have no independently observed arrival order.
        seq_groups = ordered.groupby("seq", sort=True).order_id.agg(["min", "max"])
        prior_max = seq_groups["max"].cummax().shift(1)
        reversals = int(seq_groups["min"].lt(prior_max).sum())
        numbers = ordered.drop_duplicates("order_id").sort_values("order_id", kind="stable")
        ids = numbers.order_id.to_numpy(np.int64)
        lengths = np.diff(ids) - 1
        locations = np.flatnonzero(lengths > 0)
        length_values, counts = np.unique(lengths[locations], return_counts=True)
        summaries.append(dict(**identity, identities=len(frame), unique_numbers=len(ids),
                              min_id=int(ids[0]), max_id=int(ids[-1]),
                              repeated_numbers=len(frame)-len(ids), arrival_reversals=reversals,
                              monotone_by_first_bizindex=reversals == 0,
                              missing_numbers=int(lengths[locations].sum()), gap_segments=len(locations),
                              gap_max=int(lengths[locations].max()) if len(locations) else 0,
                              gap_length_distribution={str(int(k)): int(v) for k, v in zip(length_values, counts)}))
        if len(locations):
            left = numbers.iloc[locations].reset_index(drop=True)
            right = numbers.iloc[locations+1].reset_index(drop=True)
            part = pd.DataFrame(dict(lower=ids[locations]+1, upper=ids[locations+1]-1,
                                     length=lengths[locations], left_seq=left.seq, right_seq=right.seq,
                                     left_time=left.data_time, right_time=right.data_time,
                                     left_prefix=left.code.str[:3], right_prefix=right.code.str[:3]))
            for field, value in identity.items():
                part[field] = value
            gaps.append(part)
    return pd.DataFrame(summaries), pd.concat(gaps, ignore_index=True) if gaps else pd.DataFrame()


def gap_summary(gaps: pd.DataFrame) -> dict:
    if gaps.empty:
        return dict(segments=0, missing_numbers=0, lengths={}, time_bands=[], prefix_pairs=[])
    frame = gaps.copy()
    frame["time_band"] = np.where(frame.right_time.lt(frame.right_time.dt.normalize()+pd.Timedelta(hours=9, minutes=30)),
                                  "preopen", frame.right_time.dt.floor("30s").dt.strftime("%H:%M:%S"))
    lengths = frame.groupby("length", sort=True).size()
    return dict(segments=len(frame), missing_numbers=int(frame.length.sum()),
                lengths={str(int(k)): int(v) for k, v in lengths.items()},
                time_bands=frame.groupby("time_band").agg(segments=("length", "size"),
                    missing_numbers=("length", "sum")).reset_index().to_dict("records"),
                prefix_pairs=frame.groupby(["left_prefix", "right_prefix"]).agg(
                    segments=("length", "size"), missing_numbers=("length", "sum")).reset_index().to_dict("records"))
