"""Single-sided BBO responses reduced after the response transformation."""

from dataclasses import dataclass
import time

import numpy as np
import pandas as pd

try:
    from numba import njit
except ImportError:
    njit = None

from .formal_structural_calibration import _ragged_window_pairs, global_positive_matching


@dataclass(frozen=True)
class BboMatchingResult:
    matches: pd.DataFrame
    best_positive: np.ndarray
    telemetry: dict


def _number(frame, name):
    return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def _ns(values):
    return pd.to_datetime(values, errors="coerce").to_numpy(dtype="datetime64[ns]").astype(np.int64)


def _product_counts_impl(values, offsets, groups, kernels, penalty):
    positive = rejected = 0
    for i in range(len(groups)):
        kernel = kernels[i]
        if not np.isfinite(kernel) or kernel <= 0:
            continue
        start, stop = offsets[groups[i]], offsets[groups[i] + 1]
        low, high = start, stop
        while low < high:
            mid = (low + high) // 2
            if kernel * values[mid] <= 0.0:
                low = mid + 1
            else:
                high = mid
        first_positive = low
        positive += stop - first_positive
        low, high = first_positive, stop
        while low < high:
            mid = (low + high) // 2
            if kernel * values[mid] <= penalty:
                low = mid + 1
            else:
                high = mid
        rejected += low - first_positive
    return positive, rejected


_product_counts = njit(cache=True)(_product_counts_impl) if njit else _product_counts_impl


def _edge_winner_positions_impl(side, event, replacement, score, event_ts, event_seq,
                                action_ts, action_seq, cancel):
    winners = {}
    for i in range(len(event)):
        key = (int(side[i]), int(event[i]), int(replacement[i]))
        if key not in winners:
            winners[key] = i
            continue
        previous = winners[key]
        if (
            -score[i], event_ts[i], event_seq[i], action_ts[i], action_seq[i], cancel[i]
        ) < (
            -score[previous], event_ts[previous], event_seq[previous],
            action_ts[previous], action_seq[previous], cancel[previous]
        ):
            winners[key] = i
    result = np.empty(len(winners), dtype=np.int64)
    for i, value in enumerate(winners.values()):
        result[i] = value
    return result


_edge_winner_positions = njit(cache=True)(_edge_winner_positions_impl) if njit else _edge_winner_positions_impl


def _group_amplitudes(values, group, count):
    positive = np.isfinite(values) & (values > 0)
    group, values = group[positive], values[positive]
    order = np.lexsort((values, group))
    values, group = values[order], group[order]
    offsets = np.r_[0, np.cumsum(np.bincount(group, minlength=count))].astype(np.int64)
    maximum = np.zeros(count)
    present = offsets[1:] > offsets[:-1]
    maximum[present] = values[offsets[1:][present] - 1]
    return values, offsets, maximum


class BboResponseInputs:
    """Common event axis and per-batch order projections for own/opp responses."""

    def __init__(self, artifacts):
        self.orders = artifacts.lifecycle.set_index("order_id", drop=False)
        self.order_projection = {
            "submit_seq": _number(self.orders, "submit_seq"),
            "submit_ts": _ns(self.orders["submit_ts"]),
            "terminal_ts": _ns(self.orders["terminal_ts"]),
            "terminal_seq": _number(self.orders, "terminal_seq") if "terminal_seq" in self.orders else np.full(len(self.orders), np.nan),
            "old_price": _number(self.orders, "submit_price_tick"),
            "is_limit": self.orders["ord_type"].astype(str).to_numpy() == "L",
        }
        rows = artifacts.event_prestate.sort_values(["event_pos", "seq"], kind="stable").drop_duplicates(["channel_no", "seq"])
        before, after = rows.iloc[:-1], rows.iloc[1:]
        bid, ask = _number(before, "best_bid_tick_pre"), _number(before, "best_ask_tick_pre")
        next_bid, next_ask = _number(after, "best_bid_tick_pre"), _number(after, "best_ask_tick_pre")
        db, da = next_bid - bid, next_ask - ask
        known = np.isfinite(bid + ask + next_bid + next_ask) & (bid > 0) & (ask > bid) & (next_bid > 0) & (next_ask > next_bid)
        single = known & ((db != 0) ^ (da != 0))
        self.ts = _ns(before["ts"])[single]
        self.seq = _number(before, "seq")[single].astype(np.int64)
        self.seq_monotonic = bool(np.all(self.seq[1:] >= self.seq[:-1]))
        self.bid, self.ask = bid[single], ask[single]
        self.bid_changed = db[single] != 0
        self.changed_axes = {flag: np.flatnonzero(self.bid_changed == flag) for flag in (False, True)}
        self.delta = np.where(self.bid_changed, db[single], da[single])
        self.strength = -np.expm1(-np.abs(self.delta) / (self.ask - self.bid))
        self.event_count = len(before)
        self._cached_batch = None
        self._cached_profile = None
        self._cached_projection = None
        self._cached_support = None

    def clear_batch(self):
        self._cached_batch = None
        self._cached_profile = None
        self._cached_projection = None
        self._cached_support = None

    def prepare_support(self, prepared):
        if self._cached_support is not None:
            return self._cached_support
        positions = prepared["positions"]
        old = prepared["old_id"][positions]
        keys = (old, prepared["buy"], prepared["action_ts"], prepared["action_seq"])
        order = np.lexsort(keys[::-1])
        changed = np.ones(len(order), dtype=bool)
        if len(order) > 1:
            changed[1:] = np.logical_or.reduce([key[order[1:]] != key[order[:-1]] for key in keys])
        representatives = order[changed]
        group = np.empty(len(order), dtype=np.int64)
        group[order] = np.cumsum(changed) - 1
        score = prepared["scores"][positions]
        amplitudes = tuple(_group_amplitudes(np.clip(score * prepared[name], 0, 1), group, len(representatives))
            for name in ("aggressive", "retreat"))
        self._cached_support = representatives, amplitudes
        return self._cached_support

    def prepare_pairs(self, arrays, params):
        profile = (params.c_price, params.c_quantity_reduction)
        if arrays is self._cached_batch and profile == self._cached_profile:
            return self._cached_projection
        a = arrays.array
        scores = np.asarray(a("edge_score"), dtype=float)
        old_id, new_id = np.asarray(a("cancel_order_id"), dtype=np.int64), np.asarray(a("replacement_order_id"), dtype=np.int64)
        locations = self.orders.index.get_indexer(old_id)
        valid = (locations >= 0) & np.isfinite(scores) & (scores > 0)
        if not valid.any():
            return
        positions = np.flatnonzero(valid)
        selected = locations[positions]
        submit_seq, submit_ts, terminal_ts, terminal_seq, old_price, is_limit = (
            self.order_projection[name][selected]
            for name in ("submit_seq", "submit_ts", "terminal_ts", "terminal_seq", "old_price", "is_limit")
        )
        buy = np.asarray(a("side"))[positions] == "B"
        cancel_ts, new_ts = _ns(a("cancel_ts"))[positions], _ns(a("replacement_submit_ts"))[positions]
        cancel_seq = np.asarray(a("cancel_seq"), dtype=np.int64)[positions]
        new_seq = np.asarray(a("replacement_submit_seq"), dtype=np.int64)[positions]
        action_ts, action_seq = np.minimum(cancel_ts, new_ts), np.minimum(cancel_seq, new_seq)
        directed = np.asarray(a("directed_price_change_ticks"), dtype=float)[positions]
        aggressive = -np.expm1(-np.maximum(directed, 0) / params.c_price)
        from .formal_response_engine import response_retreat_profile_array
        retreat = response_retreat_profile_array(directed_price_change=directed,
            cancel_remaining_before=np.asarray(a("cancel_remaining_before"))[positions],
            replacement_submit_qty=np.asarray(a("replacement_submit_qty"))[positions],
            c_price=params.c_price, c_quantity_reduction=params.c_quantity_reduction)
        starts = np.searchsorted(self.ts, action_ts - 3_110_000_000, side="left")
        stops = np.searchsorted(self.ts, action_ts, side="right")
        # A response can only explain an event during the old order's lifetime.
        starts = np.maximum(starts, np.searchsorted(self.ts, submit_ts, side="right"))
        stops = np.minimum(stops, np.searchsorted(self.ts, terminal_ts, side="right"))
        if self.seq_monotonic:
            starts = np.maximum(starts, np.searchsorted(self.seq, submit_seq, side="right"))
            stops = np.minimum(stops, np.searchsorted(self.seq, action_seq, side="left"))
            terminal_stop = np.searchsorted(self.seq, np.where(np.isfinite(terminal_seq), terminal_seq, np.inf), side="right")
            stops = np.minimum(stops, terminal_stop)
        stops = np.maximum(starts, stops)
        projection = {name: value for name, value in locals().items() if name in ('scores', 'old_id', 'new_id', 'positions', 'submit_seq', 'submit_ts', 'terminal_ts', 'terminal_seq', 'old_price', 'is_limit', 'buy', 'cancel_ts', 'new_ts', 'cancel_seq', 'new_seq', 'action_ts', 'action_seq', 'directed', 'aggressive', 'retreat', 'starts', 'stops')}
        self._cached_batch, self._cached_profile, self._cached_projection = arrays, profile, projection
        self._cached_support = None
        return projection

    def support_windows(self, prepared, viable, *, own):
        """Enumerate the exact BBO side sub-axis, retaining original event IDs."""
        for buy in (True, False):
            groups = np.flatnonzero(viable & (prepared["buy"] == buy))
            axis = self.changed_axes[buy == own]
            if not len(groups) or not len(axis):
                continue
            starts = np.searchsorted(axis, prepared["starts"][groups], side="left")
            stops = np.searchsorted(axis, prepared["stops"][groups], side="left")
            for group, event in _ragged_window_pairs(starts, stops):
                yield groups[group], axis[event]


class BboResponseCollector:
    """Consume every eligible residual/no-price pair before local-best pruning.

    Calibration retains one maximum per real event and response side. Scoring
    retains event/replacement edges above the common frozen penalty; neither
    mode retains the raw pair stream.
    """

    def __init__(self, artifacts, params, *, support_only=False, inputs=None):
        self.params = params
        self.support_only = support_only
        self.own = params.registered_logic == "best_quote_response_own_bbo"
        if params.registered_logic not in {"best_quote_response_own_bbo", "best_quote_response_opposite_bbo"}:
            raise ValueError("unknown BBO response specification")
        self.penalty = float(params.lambda42)
        self.inputs = inputs if inputs is not None else BboResponseInputs(artifacts)
        self._owns_inputs = inputs is None
        for name in ("orders", "ts", "seq", "seq_monotonic", "bid", "ask", "bid_changed", "delta", "strength", "event_count"):
            setattr(self, name, getattr(self.inputs, name))
        self.best = np.zeros((2, len(self.ts)))
        self.edges = pd.DataFrame()
        self._edge_runs = []
        self.positive_count = 0
        self.rejected_count = 0
        self.elapsed = 0.0

    def consume(self, arrays):
        started = time.perf_counter()
        if not len(self.ts) or arrays.num_rows == 0:
            return
        prepared = self.inputs.prepare_pairs(arrays, self.params)
        if prepared is None:
            return
        if self.support_only:
            self._consume_support(prepared)
            if self._owns_inputs:
                self.inputs.clear_batch()
            self.elapsed += time.perf_counter() - started
            return
        scores, old_id, new_id, positions, submit_seq, submit_ts, terminal_ts, terminal_seq, old_price, is_limit, buy, cancel_ts, new_ts, cancel_seq, new_seq, action_ts, action_seq, directed, aggressive, retreat, starts, stops = (prepared[name] for name in ('scores', 'old_id', 'new_id', 'positions', 'submit_seq', 'submit_ts', 'terminal_ts', 'terminal_seq', 'old_price', 'is_limit', 'buy', 'cancel_ts', 'new_ts', 'cancel_seq', 'new_seq', 'action_ts', 'action_seq', 'directed', 'aggressive', 'retreat', 'starts', 'stops'))
        pieces = []
        for edge, event in _ragged_window_pairs(starts, stops):
            is_own = self.bid_changed[event] == buy[edge]
            passive = np.where(buy[edge], old_price[edge] < self.ask[event], old_price[edge] > self.bid[event])
            eligible = (is_own == self.own) & is_limit[edge] & passive & (old_price[edge] > 0)
            eligible &= (submit_seq[edge] < self.seq[event]) & (self.seq[event] < action_seq[edge])
            eligible &= (submit_ts[edge] < self.ts[event]) & (self.ts[event] <= terminal_ts[edge])
            eligible &= (~np.isfinite(terminal_seq[edge])) | (self.seq[event] <= terminal_seq[edge])
            eligible &= (submit_ts[edge] != np.iinfo(np.int64).min)
            edge, event = edge[eligible], event[eligible]
            sign = np.where(buy[edge], 1, -1)
            chase = sign * self.delta[event] > 0
            profile = np.where(chase, aggressive[edge], retreat[edge])
            wall = (action_ts[edge] - self.ts[event]) / 1e9
            gap = np.maximum(action_seq[edge] - self.seq[event] - 1, 0)
            kernel = np.exp(-.5 * (wall / self.params.theta_wall_seconds) ** self.params.p
                            -.5 * (gap / self.params.theta_events) ** self.params.p)
            response = self.strength[event] * kernel * np.clip(scores[positions[edge]] * profile, 0, 1)
            positive = np.isfinite(response) & (response > 0)
            self.positive_count += int(positive.sum())
            self.rejected_count += int((positive & (response <= self.penalty)).sum())
            np.maximum.at(self.best, ((~buy[edge[positive]]).astype(int), event[positive]), response[positive])
            if self.support_only:
                continue
            keep = positive & (response > self.penalty)
            edge, event, response = edge[keep], event[keep], response[keep]
            if not len(response):
                continue
            src = positions[edge]
            pieces.append(pd.DataFrame({"event_id": event, "side": np.where(buy[edge], "B", "S"),
                "episode_end_ts": self.ts[event], "episode_end_seq": self.seq[event],
                "action_ts": action_ts[edge], "action_seq": action_seq[edge],
                "cancel_order_id": old_id[src], "replacement_order_id": new_id[src],
                "replacement_submit_ts": new_ts[edge], "replacement_submit_seq": new_seq[edge], "edge_score": response}))
        if pieces:
            self._append_edges(self._compact(pd.concat(pieces, ignore_index=True), ordered=False))
        if self._owns_inputs:
            self.inputs.clear_batch()
        self.elapsed += time.perf_counter() - started

    def _consume_support(self, prepared):
        # 同一旧单与动作锚具有相同的资格及时间核；仅响应幅度随新单变化。
        # 核非负，逐事件最大值可先对幅度取最大值，乘法顺序保持不变。
        representatives, amplitudes = self.inputs.prepare_support(prepared)
        p = {name: prepared[name][representatives] for name in (
            "submit_seq", "submit_ts", "terminal_ts", "terminal_seq", "old_price", "is_limit",
            "buy", "action_ts", "action_seq", "starts", "stops")}
        viable = p["is_limit"] & (p["old_price"] > 0) & (p["submit_ts"] != np.iinfo(np.int64).min)
        viable &= (amplitudes[0][2] > 0) | (amplitudes[1][2] > 0)
        for edge, event in self.inputs.support_windows(p, viable, own=self.own):
            eligible = ((self.bid_changed[event] == p["buy"][edge]) == self.own)
            eligible &= np.where(p["buy"][edge], p["old_price"][edge] < self.ask[event], p["old_price"][edge] > self.bid[event])
            eligible &= (p["submit_seq"][edge] < self.seq[event]) & (self.seq[event] < p["action_seq"][edge])
            eligible &= (p["submit_ts"][edge] < self.ts[event]) & (self.ts[event] <= p["terminal_ts"][edge])
            eligible &= (~np.isfinite(p["terminal_seq"][edge])) | (self.seq[event] <= p["terminal_seq"][edge])
            edge, event = edge[eligible], event[eligible]
            chase = np.where(p["buy"][edge], 1, -1) * self.delta[event] > 0
            wall = (p["action_ts"][edge] - self.ts[event]) / 1e9
            gap = np.maximum(p["action_seq"][edge] - self.seq[event] - 1, 0)
            kernel = np.exp(-.5 * (wall / self.params.theta_wall_seconds) ** self.params.p
                            -.5 * (gap / self.params.theta_events) ** self.params.p)
            weighted = self.strength[event] * kernel
            response = weighted * np.where(chase, amplitudes[0][2][edge], amplitudes[1][2][edge])
            positive = np.isfinite(response) & (response > 0)
            np.maximum.at(self.best, ((~p["buy"][edge[positive]]).astype(int), event[positive]), response[positive])
            for wanted, (values, offsets, _) in zip((True, False), amplitudes):
                use = chase == wanted
                positive_count, rejected_count = _product_counts(values, offsets, edge[use], weighted[use], self.penalty)
                self.positive_count += int(positive_count)
                self.rejected_count += int(rejected_count)

    def _append_edges(self, run):
        """Merge equal-generation runs so old edges are not sorted every batch."""
        level = 0
        while level < len(self._edge_runs) and self._edge_runs[level] is not None:
            run = self._compact(pd.concat([self._edge_runs[level], run], ignore_index=True), ordered=False)
            self._edge_runs[level] = None
            level += 1
        if level == len(self._edge_runs):
            self._edge_runs.append(run)
        else:
            self._edge_runs[level] = run

    @staticmethod
    def _compact(frame, *, ordered=True):
        if frame.empty:
            return frame.reset_index(drop=True)
        side = frame["side"].to_numpy()
        if not np.isin(side, ("B", "S")).all():
            raise ValueError("BBO matching edges require a known buy or sell side")
        side_code = (side == "S").astype(np.int8)
        event = frame["event_id"].to_numpy(dtype=np.int64)
        replacement = frame["replacement_order_id"].to_numpy(dtype=np.int64)
        priority = (replacement, frame["cancel_order_id"].to_numpy(dtype=np.int64),
            frame["action_seq"].to_numpy(dtype=np.int64), frame["action_ts"].to_numpy(dtype=np.int64),
            frame["episode_end_seq"].to_numpy(dtype=np.int64), frame["episode_end_ts"].to_numpy(dtype=np.int64),
            -frame["edge_score"].to_numpy(dtype=np.float64))
        # Hash reduction keeps one contractual winner per graph edge. Complete
        # ties retain their first source row; only the winners need sorting.
        winners = _edge_winner_positions(side_code, event, replacement, -priority[-1],
            priority[-2], priority[-3], priority[-4], priority[-5], priority[-6])
        if ordered:
            winners = winners[np.lexsort((winners, *(values[winners] for values in priority)))]
        return frame.iloc[winners].reset_index(drop=True)

    def finish(self):
        started = time.perf_counter()
        runs = [run for run in self._edge_runs if run is not None]
        if runs:
            self.edges = self._compact(pd.concat(runs, ignore_index=True))
            self._edge_runs.clear()
            del runs
        matches = []
        for _, frame in self.edges.groupby("side", sort=True) if not self.edges.empty else ():
            frame = frame.sort_values(["episode_end_ts", "episode_end_seq", "action_ts", "action_seq", "cancel_order_id", "replacement_order_id"], kind="stable").copy()
            # Node ranks inherit the contractual event/action ordering.
            frame["_left"] = pd.factorize(frame.event_id, sort=False)[0]
            actions = frame.sort_values(["action_ts", "action_seq", "cancel_order_id", "replacement_order_id"], kind="stable").drop_duplicates("replacement_order_id")
            frame["_right"] = pd.Index(actions.replacement_order_id).get_indexer(frame.replacement_order_id)
            matches.append(global_positive_matching(frame, left="_left", right="_right", value="edge_score", penalty=self.penalty).drop(columns=["_left", "_right"]))
        result = pd.concat(matches, ignore_index=True) if matches else self.edges.iloc[:0].copy()
        return BboMatchingResult(result, self.best[self.best > 0], {
            "single_side_bbo_events": len(self.ts), "observable_transition_candidates": self.event_count,
            "positive_response_candidates": self.positive_count, "penalty_rejected_candidates": self.rejected_count,
            "matching_graph_edges": len(self.edges), "matched_edges": len(result),
            "response_seconds": self.elapsed, "matching_seconds": time.perf_counter() - started})

    def retained_bytes(self):
        return self.best.nbytes + int(self.edges.memory_usage(index=True, deep=True).sum()) + sum(int(run.memory_usage(index=True, deep=True).sum()) for run in self._edge_runs if run is not None)
