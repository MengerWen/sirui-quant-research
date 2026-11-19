"""Causal prefixes and independently checked R06 A-batch reductions."""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from math import fsum

import numpy as np
import pandas as pd

from algobench.cancel_phase_factors import build_cancel_phase_event_table
from algobench.cancel_phase_panel import WINDOW, compute_phase_from_lifecycle
from algobench.depth_match_factors import aggregate_depth_match, score_depth_match
from algobench.depth_match_panel import project_depth_match_events
from algobench.depth_match_registry import NAMES
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_lifecycle import build_cancel_phase_lifecycle
from algobench.formal_model328_manifest import content_hash
from algobench.replay_options import CUTOFF_REPLAY, ReplayOptions
from factor_candidates_tplusone_round15 import minute_grid, scalar_cost
from snapshot.events import build_event_stream


KEY = ["channel_no", "seq"]
FIVE_MINUTES = pd.Timedelta(minutes=5)
SZSE_OPTIONS = ReplayOptions(CUTOFF_REPLAY, True)
GROUP_TOLERANCES = {"cph": (0., 2e-12), "dm": (1e-12, 1e-14), "gainmass": (1e-6, 1e-8)}
DM_SELECTED = ("dm01_exact", "dm04_price_cap", "dm07_fresh_match", "dm11_recent")


def rolling_window(cutoff, template=WINDOW):
    start = cutoff - FIVE_MINUTES
    if (start.time(), cutoff.time()) == (template.evidence_start, template.evidence_end_exclusive):
        return template
    return replace(template, evidence_start=start.time(), evidence_end_exclusive=cutoff.time(),
                   spec_hash=content_hash([template.spec_hash, str(start.time()), str(cutoff.time())]))


def select_prefix(events, cutoff, basis):
    if basis not in ("E", "R"):
        raise ValueError("P must bind a verified parameter identity to an R prefix")
    mask = events.ts.lt(cutoff)
    if basis == "R":
        mask &= events.received_ts.lt(cutoff)
    prefix = events.loc[mask].copy()
    payload = [name for name in events if name != "received_ts"]
    # Validate only this visible prefix. A conflicting future receipt cannot rewrite a prior R value.
    prefix = prefix.sort_values("received_ts", kind="stable", na_position="last")
    prefix = prefix.drop_duplicates(payload)
    if prefix.duplicated(KEY).any():
        conflict = prefix.loc[prefix.duplicated(KEY, keep=False), KEY + ["evtype"]].iloc[0]
        raise ValueError(f"conflicting payload at channel={conflict.channel_no}, seq={conflict.seq}, "
                         f"table={conflict.evtype}")
    return prefix.sort_values(KEY, kind="stable").reset_index(drop=True)


def physical_prefix(raw, cutoff, basis):
    """Subset the three source tables before normalizing or resolving retransmissions."""
    frames = []
    for name in ("order", "trade", "cancel"):
        frame = getattr(raw, name)
        mask = pd.to_datetime(frame.data_time).lt(cutoff)
        if basis == "R":
            mask &= pd.to_datetime(frame.received_time).lt(cutoff)
        frames.append(frame.loc[mask].copy())
    return select_prefix(build_event_stream(*frames), cutoff, basis)


def clock_audit(events, cutoff):
    before = events.loc[events.ts.lt(cutoff)]
    results = {}
    for kind in ("order", "trade", "cancel"):
        part = before.loc[before.evtype.eq(kind)]
        receive = part.received_ts
        observed = part.loc[receive.lt(cutoff)]
        last = observed.groupby("channel_no").seq.max()
        results[kind] = dict(
            rows=len(part), missing=int(receive.isna().sum()),
            before_event=int(receive.lt(part.ts).sum()), late=int(receive.ge(cutoff).sum()),
            crosses_minute=int(receive.ge(part.ts.dt.floor("min") + pd.Timedelta(minutes=1)).sum()),
            duplicate_keys=int(part.duplicated(KEY).sum()),
            receive_reversals=int(part.groupby("channel_no").received_ts.diff().lt(pd.Timedelta(0)).sum()),
            last_visible_seq={str(k): int(v) for k, v in last.items()},
            last_visible_received=None if observed.empty else observed.received_ts.max().isoformat(),
        )
    return results


def prefix_identity(prefix):
    return frame_exactness_identity(prefix.reset_index(drop=True))


@lru_cache(maxsize=1)
def heat_matrix():
    frequency = np.arange(1, 51)
    weights = np.exp(-2 * np.pi**2 * (frequency * 20 / 1000)**2)
    weights[:-1] *= 2
    offset = np.arange(100)[:, None] - np.arange(100)[None, :]
    return (np.cos((2 * np.pi / 100) * offset[:, :, None] * frequency) @ weights) / weights.sum()


def cph_oracle(lifecycle, events, cutoff, direction):
    start = cutoff - FIVE_MINUTES
    side = "B" if direction == "buy" else "S"
    submission = {
        (row.channel_no, row.order_id): row.submit_ts for row in lifecycle.itertuples(index=False)
        if start <= row.submit_ts < cutoff and row.side == side and row.count_eligible_pre
        and row.conservation_ok and row.ref_complete and row.observable_for_lifecycle
        and not row.anomaly_reasons
    }
    lags = []
    for row in events.loc[events.etype.eq("cancel")].itertuples(index=False):
        placed = submission.get((row.channel_no, row.order_id))
        if placed is not None and start <= row.ts < cutoff:
            lag = (row.ts - placed).value
            if 1_000_000_000 <= lag < 10_000_000_000:
                lags.append(lag)
    lag_ns = np.asarray(lags, dtype=np.int64)
    if np.any(lag_ns % 10_000_000):
        raise ValueError("cancel age is off the formal 10 ms grid")
    bins = np.bincount((lag_ns // 10_000_000) % 100, minlength=100)
    pairs = bins[:, None] * bins[None, :] - np.diag(bins)
    weights = int(pairs.sum())
    numerator = float(np.sum(pairs * heat_matrix()))
    count = len(submission)
    return lag_ns, count, numerator, (numerator / weights if weights else np.nan,
                                     numerator / count**2 if weights and count else np.nan)


def prepare_szse_lifecycle(prefix, cutoff):
    spec = rolling_window(cutoff)
    canonical = canonicalize_event_block(prefix, window_spec=spec)
    windows = split_event_windows(canonical)
    return build_cancel_phase_lifecycle(windows), canonical.frame


def score_cph(lifecycle, events, reference_lifecycle, reference_events, cutoff, definitions, spec):
    values = {}
    diagnostics = {}
    for side in ("buy", "sell"):
        scored, diag, telemetry = compute_phase_from_lifecycle(lifecycle, events, window_spec=spec, direction=side)
        lag, count, numerator, expected = cph_oracle(reference_lifecycle, reference_events, cutoff, side)
        table = build_cancel_phase_event_table(lifecycle, events, window_spec=spec, direction=side)
        np.testing.assert_array_equal(table.lag_ns, lag)
        np.testing.assert_equal(table.all_order_count, count)
        diagnostics[side] = {**diag, **telemetry, "numerator": numerator}
        for col in definitions:
            if side != col["direction"]:
                continue
            name = col["original_column"]
            index = int(col["denominator"] == "all_orders_squared")
            observed = scored[name]
            unknown = diag.get("unidentified_cancel_origin_orders", 0) or (
                index and diag.get("unidentified_origin_orders", 0))
            np.testing.assert_allclose(observed, np.nan if unknown else expected[index], atol=2e-12, rtol=0)
            values[col["formal_column"]] = (observed, numerator, count**2 if index else diag["event_pair_weight"],
                                            count, 0. if unknown or np.isnan(observed) else abs(observed-expected[index]))
    return values, diagnostics


def dm_scalar_scores(projected, cutoff):
    results = []
    for row in projected.itertuples(index=False):
        if row.A < 0 or not getattr(row, "Q_observable", True):
            results.append([np.nan] * 4)
            continue
        exact = float(row.A == 1 and row.Q == row.D1)
        cap = 0. if not exact or row.B1 == 0 else 1. if row.B1 == 1 else np.nan
        fresh = recent = np.nan
        if getattr(row, "origin_observable", True):
            if not exact:
                fresh = 0.
            elif row.lag_observable:
                fresh = float(row.p1 == row.lag_p1 and row.D1 != row.lag_D1)
            recent = exact * 2 ** ((row.submit_ns - cutoff.value) / 60_000_000_000)
        results.append([exact, cap, fresh, recent])
    return np.asarray(results, dtype=float).reshape(-1, 4)


def score_dm(prefix, reference, cutoff, definitions):
    options = dict(window_start=(cutoff - FIVE_MINUTES).time(), cutoff=cutoff.time())
    projection = project_depth_match_events(prefix, replay_options=SZSE_OPTIONS,
                                            canonical_ordered=True, **options)
    independent = project_depth_match_events(reference, replay_options=SZSE_OPTIONS,
                                             compact=False, **options)
    pd.testing.assert_frame_equal(projection, independent, check_exact=True, check_dtype=False)
    scalar = dm_scalar_scores(independent, cutoff)
    scores, _ = score_depth_match(projection, **options)
    indices = [NAMES.index(name) for name in DM_SELECTED]
    np.testing.assert_allclose(scores[:, indices], scalar, rtol=1e-12, atol=1e-14)
    values, diag = aggregate_depth_match(projection, **options)
    out = {}
    sells = scalar[independent.side.eq(-1)]
    n = len(independent)
    for idx, col in enumerate(definitions):
        name = col["original_column"]
        scores = sells[:, idx]
        expected = fsum(scores[np.isfinite(scores)]) / n if n and (not len(scores) or np.isfinite(scores).any()) else np.nan
        np.testing.assert_allclose(values[name], expected, rtol=1e-12, atol=1e-14)
        difference = abs(values[name]-expected) if np.isfinite(expected) else 0.
        out[col["formal_column"]] = values[name], diag[name+"__numerator"], n, diag[name+"__observable"], difference
    return out, {**projection.attrs, "economic_orders": n, "sell_orders": len(sells)}


class CostDistribution:
    def __init__(self, previous, previous_day, k):
        self.previous = minute_grid(previous, previous_day)
        self.k = float(k)
        volume = self.previous.volume.to_numpy(float)
        amount = self.previous.total_turnover.to_numpy(float)
        positive = volume > 0
        self.valid = (np.isfinite(volume).all() and np.isfinite(amount).all()
                      and (volume >= 0).all() and (amount >= 0).all()
                      and (amount[positive] > 0).all() and positive.any()
                      and np.isfinite(self.k) and self.k > 0)
        if self.valid:
            volume = volume[positive]
            cost = amount[positive] / volume * self.k
            order = np.argsort(cost, kind="stable")
            self.cost = cost[order]
            self.shares = np.r_[0., np.cumsum(volume[order])]
            self.share_over_cost = np.r_[0., np.cumsum(volume[order] / self.cost)]

    def score(self, current, cutoff, *, verify=True):
        endpoint = current.loc[pd.to_datetime(current.timestamp).eq(cutoff)]
        if len(endpoint) > 1:
            raise ValueError("duplicate signed minute endpoint")
        if endpoint.empty or not self.valid:
            return (np.nan, np.nan), (np.nan, np.nan), 0., 0.
        price, volume = (float(endpoint[name].iloc[0]) for name in ("close", "volume"))
        if not (np.isfinite(price) and price > 0 and np.isfinite(volume) and volume > 0):
            return (np.nan, np.nan), (np.nan, np.nan), self.shares[-1], 0.
        index = self.cost.searchsorted(price, side="left")
        denominator = self.shares[-1]
        numerators = max(0., price * self.share_over_cost[index] - self.shares[index]), self.shares[index]
        values = tuple(value / denominator for value in numerators)
        if not verify:
            return values, numerators, denominator, None
        expected = scalar_cost(self.previous, price, self.k)[:2]
        np.testing.assert_allclose(values, expected, rtol=1e-6, atol=1e-8)
        return values, numerators, denominator, max(abs(x-y) for x, y in zip(values, expected, strict=True))
