"""Validate a complete per-symbol receipt stream before using depth/flow."""

from collections import Counter
from dataclasses import asdict, dataclass
from itertools import pairwise

import numpy as np
import pandas as pd

from research.t0_index_alpha.factor import adapter
from research.t0_index_alpha.ledger import events
from research.t0_index_alpha.ledger.run import digest
from research.t0_index_alpha.model import comparison as model

SPAN = 15_000_000_000
Levels = tuple[tuple[int, int], ...]  # best first, fen and shares


@dataclass(frozen=True)
class Snapshot:
    sequence: int
    event_ns: int
    received_ns: int
    available_ns: int
    turnover_fen: int
    volume: int
    bids: Levels
    asks: Levels
    state_flags: int


@dataclass(frozen=True)
class Window:
    """Source bounds cover the last snapshot at/before D-15s through D, inclusive."""

    date: str
    exchange: str
    code: str
    decision_ns: int
    event_id: str
    board: int
    receipts: tuple[tuple[int, int], ...]  # source sequence and R before filtering
    through_ns: int
    frames: tuple[Snapshot, ...]

    @property
    def key(self):
        return tuple(getattr(self, k) for k in model.KEY[:-1])


def _ladder(levels, sign):
    return (
        len(levels) == 10
        and all(type(n) is int and n > 0 for level in levels for n in level)
        and all(sign * (q[0] - p[0]) > 0 for p, q in pairwise(levels))
    )


def _amount(levels):
    return sum(p * n for p, n in levels)


def _derive(w):
    adapter.dev(w.date)
    t = w.decision_ns
    if not (
        type(t) is int
        and events.window(t)
        and type(w.through_ns) is int
        and w.through_ns == t
        and 2 <= len(w.frames) == len(w.receipts)
        and w.receipts == tuple((f.sequence, f.received_ns) for f in w.frames)
        and w.board in {"XSHE": (2, 3), "XSHG": (0, 1)}.get(w.exchange, ())
        and w.code.startswith(adapter.PREFIXES[w.board])
    ):
        return None
    # Check uniqueness before any filtering. Never select one of several rows at R.
    counts = Counter(r for _, r in w.receipts)
    for i, f in enumerate(w.frames, w.frames[0].sequence):
        e, r, a = f.event_ns, f.received_ns, f.available_ns
        if not (
            type(f.sequence) is int
            and f.sequence == i
            and all(events.clock(v) for v in (e, r, a))
            and 0 < e < r <= a <= t
            and events.window(e) == events.window(t)
            and counts[r] == 1
            and f.state_flags == adapter.abi.FLAG_BOOK_VALID
            and all(type(v) is int and v >= 0 for v in (f.volume, f.turnover_fen))
            and _ladder(f.bids, -1)
            and _ladder(f.asks, 1)
            and f.bids[0][0] < f.asks[0][0]
        ):
            return None
    base, next_frame = w.frames[:2]
    if not (base.received_ns <= t - SPAN < next_frame.received_ns):
        return None
    signed = total = 0
    for prev, cur in pairwise(w.frames):
        dt = cur.turnover_fen - prev.turnover_fen
        dv = cur.volume - prev.volume
        if (
            cur.received_ns <= prev.received_ns
            or min(dt, dv) < 0
            or bool(dt) != bool(dv)
        ):
            return None
        if dv:
            bid, ask = prev.bids[0][0], prev.asks[0][0]
            weight = (2 * dt / dv - bid - ask) / (ask - bid)
            signed += min(1.0, max(-1.0, weight)) * dt
            total += dt
    last = w.frames[-1]
    bids, asks = _amount(last.bids), _amount(last.asks)
    depth = (bids - asks) / (bids + asks)
    d5 = _amount(last.bids[:5]) + _amount(last.asks[:5])
    flow = float(np.float32(signed / (total + 0.5 * d5 + 1_000_000)))
    return {
        "pre_event_ns": last.event_ns,
        "source_received_ns": last.received_ns,
        "feature_available_ns": max(f.available_ns for f in w.frames),
        "depth_bias": depth,
        "signed_flow_15s": flow,
        "x_depth_flow": float(adapter._concordance(depth, flow)),
    }


def depth_frame(windows):
    """Build both directions from the same immutable input. Incomplete events stay diagnostic."""
    rows = []
    for w in windows:
        values = _derive(w)
        for side in ("buy", "sell"):
            rows.append(
                dict(
                    zip(model.KEY, (*w.key, side), strict=True),
                    board=w.board,
                    model_id="depth_flow_v1",
                    window=w,
                    timely_proven=values is not None,
                    **(values or {}),
                )
            )
    frame = pd.DataFrame(rows)
    for c in [*model.CLOCK, "pre_event_ns"]:
        frame[c] = pd.array([r.get(c) for r in rows], dtype="Int64")
    frame["x_depth_flow"] = pd.array(
        [r.get("x_depth_flow") for r in rows], dtype="Float64"
    )
    return frame


def proof_flags(frame):
    flag = frame.get("timely_proven")
    if flag is None or not pd.api.types.is_bool_dtype(flag):
        return pd.Series(False, index=frame.index)
    return flag.fillna(False)


def verified_view(frame):
    """Recompute evidence on ingress, even for frames with an asserted eligibility flag."""
    frame = frame.reset_index(drop=True).copy()
    for c in [*model.CLOCK, "pre_event_ns"]:
        if c not in frame or frame[c].isna().all():
            frame[c] = pd.array([None] * len(frame), dtype="Int64")
        elif not pd.api.types.is_integer_dtype(frame[c]):
            raise ValueError("depth flow requires integer clocks")
    frame["timely_proven"] = proof_flags(frame)
    if "same_r_conflict" in frame:
        frame["timely_proven"] &= frame.same_r_conflict.eq(False).fillna(False)
    for col in model.CLOCK:
        frame[col] = frame[col].astype("Int64").where(frame[col].gt(0))
    frame["timely_proven"] &= model.clock_proven(frame)
    view = adapter.model_view(frame)
    view["pre_event_ns"] = frame.pre_event_ns
    view["window_sha256"] = None
    proofs = {}
    for i in view.index[view.x_depth_flow.notna()]:
        row = frame.loc[i]
        w = row.get("window")
        key = tuple(row[c] for c in model.KEY[:-1])
        if not isinstance(w, Window) or w.key != key or w.board != row.board:
            view.at[i, "x_depth_flow"] = pd.NA
            continue
        if key not in proofs:
            values = _derive(w)
            proofs[key] = (w, values, digest(asdict(w)) if values else None)
        prior, values, source = proofs[key]
        if prior != w:
            raise ValueError("conflicting depth windows")
        if not values or any(
            pd.isna(row.get(k)) or row[k] != v for k, v in values.items()
        ):
            view.at[i, "x_depth_flow"] = pd.NA
        else:
            view.at[i, "window_sha256"] = source
    view.loc[view.window_sha256.isna(), model.CLOCK] = pd.NA
    return view
