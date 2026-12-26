"""Paired diagnostics from the signed W16 numeric projections only."""

from functools import lru_cache
from itertools import combinations
from math import isclose
from statistics import median

import numpy as np

from . import horizon_cells as base
from .grid_run import check, rule
from .horizon_cells import hz
from .horizon_rollup import CELLS, DIMS, LIMITS, MONEY, H

PAIRS = tuple(combinations(range(len(H)), 2))
TIMES = rule.TIMES
AMOUNT = ("decision_mid_yuan", *MONEY)
CASH = (
    "intents",
    "demand",
    "requested",
    "qty",
    "unallocated",
    "partial",
    "zero",
    "buy_old",
    "sell_old",
    "gross_fen",
    "fee_fen",
    "buy_cash_fen",
    "sell_cover_fen",
    "sell_increment_fen",
    "used_fen",
    "without_sell_credit_fen",
    "unfunded_need_fen",
    "missing_upper",
)
FIELDS = (
    "n",
    "qty",
    "paired",
    "paired_qty",
    "exit_gap",
    "entry_only",
    "both_gap",
    "exit_only",
    "unknown_qty",
    "shortened",
    "alias",
    "lunch",
    "mid_observed",
    "entry_missing",
    "exit_only_q",
    "entry_only_q",
)
P_FIELDS = (
    "n",
    "both",
    "left_only",
    "right_only",
    "neither",
    "same_end",
    "cut",
    "lunch",
    "earlier_end",
    "both_qty",
    "left_only_qty",
    "right_only_qty",
    "neither_qty",
    "distinct",
    "regular",
)
RECOVERY = tuple(t for t in hz.GRID if t + 15 * hz.M in hz.GRID)
FOUR = ("decay_rise", "decay_flat_or_down", "sustain_rise", "sustain_flat_or_down")


@lru_cache(maxsize=100)
def schedule(t, h):
    end, minutes, lunch, cut = hz.timing(t, h)
    return end, minutes, lunch, cut, base.time_flags(t, h)["alias"]


def cash(p):
    sell = p["side"] == "sell"
    q = p["q"]
    extra = rule.cash(p, p["requested"])["cash_need_fen"] - p["cash_need_fen"]
    check(extra >= 0 and q <= p["requested"] <= p["demand"], "unallocated")
    return [
        1,
        p["demand"],
        p["requested"],
        q,
        p["demand"] - q,
        int(0 < q < p["requested"]),
        int(not q),
        0 if sell else q,
        q if sell else 0,
        p["gross_fen"],
        p["open_fee_fen"],
        0 if sell else p["cash_need_fen"],
        p["sell_cover_fen"],
        p["cash_need_fen"] if sell else 0,
        p["cash_need_fen"],
        p["sell_cover_fen"] if sell else p["cash_need_fen"],
        extra,
        int(p["unpriced"]),
    ]


def freeze(day, doc, seal):
    base.verify_plans(day, doc)
    plans = doc["plans"]
    frozen = []
    for p in plans:
        check(rule.cap._lot((p["market"], p["code"]), p["q"]) == p["q"], "lot")
        check(p["requested"] == (0 if p["unpriced"] else p["demand"]), "request")
        fields = (
            "market",
            "code",
            "board",
            "side",
            "ns",
            "available",
            "resid",
            "bid",
            "ask",
            "upper",
            "demand",
            "requested",
            "q",
            "gross_fen",
            "open_fee_fen",
            "cash_need_fen",
            "sell_cover_fen",
            "unpriced",
        )
        item = {k: p[k] for k in fields}
        item["id"] = base.intent(p, seal)["id"]
        frozen.append(item)
    check([p["ns"] for p in plans] == sorted(p["ns"] for p in plans), "chronology")
    return {
        "day": day,
        "parent": seal,
        "requests": frozen,
        "free_fen": doc["free_fen"],
        "confirmed_stock": None,
        "confirmed_credit": None,
        "live": False,
    }


def atom(p, x):
    m, b, s, t = p["market"], p["board"], p["side"], p["ns"]
    dims = m, b, s, "am" if t < rule.PM else "pm"
    label, cell = x["limit"], x["cell"]
    check(
        tuple(x["dims"]) == dims
        and t == x["ns"]
        and label in LIMITS
        and x["clock"] in base.CLOCKS
        and base.compatible(p) == x["direct"]
        and x["id"] == p["id"],
        "binding",
    )
    check(
        cell in CELLS
        and (cell == "control") == (s == "buy")
        and (s == "buy" or (cell == "off_grid") == (t not in RECOVERY)),
        "recovery",
    )
    check(set(x["metrics"]) == set(H), "horizon contract")
    costs = []
    for h in H:
        z = x["metrics"][h]
        _, minutes, lunch, cut, alias = schedule(t, h)
        check(
            z["qty"] == p["q"]
            and z["gross_fen"] == p["gross_fen"]
            and z["cash_fen"] == p["cash_need_fen"]
            and z["reserve_fen"] == p["sell_cover_fen"]
            and (z["minutes_sum"], z["lunch"], z["shortened"], z["alias"])
            == (minutes, lunch, cut, alias)
            and z["entry_ok"] == 1
            and z.get(label) == 1,
            "signed metrics",
        )
        a, bad = z["missing_entry_bbo"], z["missing_exit_bbo"]
        pair = z.get("proxy_pairs", 0)
        check(
            a in (0, 1)
            and bad in (0, 1)
            and pair == int(not (a or bad))
            and z["exit_gap"] == bad
            and z["inside_paired"] == int(label == "within" and p["q"] and pair)
            and z["nominal_pairs"] == int(p["q"] and pair),
            "missingness",
        )
        money = [z.get(k) for k in MONEY]
        if p["q"] and pair:
            check(
                isclose(money[0] - sum(money[1:-1]), money[-1], abs_tol=1e-7),
                "leg identity",
            )
        else:
            check(all(v is None for v in money), "unknown value")
        costs.append([pair, a, bad, z.get("decision_mid_yuan"), *money])
    return [
        DIMS.index(dims),
        TIMES.index(t),
        int(x["direct"]),
        LIMITS.index(label),
        CELLS.index(cell),
        base.CLOCKS.index(x["clock"]),
        cash(p),
        costs,
    ]


def join_day(frozen, rows):
    by_id = {r["id"]: r for r in rows}
    plans = frozen["requests"]
    check(
        len(by_id) == len(rows) == len(plans)
        and set(by_id) == {p["id"] for p in plans},
        "join coverage",
    )
    packed = [atom(p, by_id[p["id"]]) for p in plans]
    check(sum(x[6][14] for x in packed) + frozen["free_fen"] == rule.BUDGET, "day cash")
    return packed


def value_sum(x, mask):
    # Null is an observation state. Zero is a measured number.
    return float(x[mask].sum()) if mask.any() else None


def legs(x, mask):
    if not mask.any():
        return None
    vals = x[mask]
    check(np.isfinite(vals[:, 1:]).all(), "amount")
    out = vals.sum(axis=0).tolist()
    # No substitution of a next-quote value for a missing decision quote.
    if not np.isfinite(out[0]):
        out[0] = None
    return out


def series(days, idx, mask, q, net, tick):
    n = len(days)
    counts = np.bincount(idx[mask], minlength=n)
    vals = np.bincount(idx[mask], weights=net[mask], minlength=n)
    qty = np.bincount(idx[mask], weights=q[mask], minlength=n)
    sensitivity = np.bincount(idx[mask], weights=tick[mask], minlength=n)
    data = [
        [int(a), int(b), float(v) if a else None, float(v - t) if a else None]
        for a, b, v, t in zip(counts, qty, vals, sensitivity, strict=True)
    ]

    def stats(which):
        a = vals[which & (counts > 0)]
        result = [int(which.sum()), len(a), int(counts[which].sum())]
        if not len(a):
            return result + [None] * 9
        total = float(a.sum())
        absolute = float(abs(a).sum())
        return result + [
            total,
            float(median(a)),
            float(a.max()),
            total - float(a.max()) if len(a) > 1 else None,
            float(abs(a).max() / absolute) if absolute else None,
            float(np.square(a / absolute).sum()) if absolute else None,
            int((a > 0).sum()),
            float(sensitivity[which].sum()),
            total - float(sensitivity[which].sum()),
        ]

    months = np.asarray([d[:7] for d in days])
    first = np.arange(n) < n // 2
    return [
        data,
        stats(np.ones(n, bool)),
        stats(first),
        stats(~first),
        [stats(months == m) for m in sorted(set(months))],
    ]


class Evidence:
    def __init__(self, days, items):
        self.days = days
        rows = [row for d in days for row in items[d]]
        self.idx = np.repeat(np.arange(len(days)), [len(items[d]) for d in days])
        self.dim, self.slot, self.direct, self.limit, self.cell, self.clock = (
            np.array([r[:6] for r in rows], dtype=int).reshape(-1, 6).T
        )
        self.cash = np.array([r[6] for r in rows], dtype=np.int64).reshape(
            -1, len(CASH)
        )
        self.q = self.cash[:, 3]
        self.funded = self.q > 0
        self.within = self.limit == LIMITS.index("within")
        self.scope = self.within & self.funded
        self.sell = np.isin(self.dim, [i for i, d in enumerate(DIMS) if d[2] == "sell"])
        self.tick = self.q * 0.01 * np.where(self.sell, 1.00009, 0.99941)
        self.dual = self.q * 0.01 * (2 + 0.00009 - 0.00059)
        v = np.asarray([r[7] for r in rows], dtype=float).reshape(
            -1, len(H), 3 + len(AMOUNT)
        )
        self.ok, self.entry, self.exit = (v[:, :, k].astype(bool) for k in range(3))
        self.common = self.ok.all(axis=1)
        self.x = v[:, :, 3:]
        times = np.asarray(
            [[schedule(t, h) for h in H] for t in TIMES], dtype=np.int64
        )[self.slot]
        self.end = times[:, :, 0]
        self.minutes = times[:, :, 1]
        self.lunch, self.cut, self.alias = (
            times[:, :, k].astype(bool) for k in (2, 3, 4)
        )
        check(
            np.isfinite(self.x[:, :, -1]).tolist()
            == (self.ok & self.funded[:, None]).tolist(),
            "net presence",
        )

    def horizon(self, j, mask):
        q = self.q
        a, b, ok = self.entry[:, j], self.exit[:, j], self.ok[:, j]
        both = mask & ok
        paid = both & self.funded
        x = self.x[:, j]
        counts = [
            mask.sum(),
            q[mask].sum(),
            both.sum(),
            q[both].sum(),
            (mask & b).sum(),
            (mask & a & ~b).sum(),
            (mask & a & b).sum(),
            (mask & ~a & b).sum(),
            q[mask & ~ok].sum(),
            (mask & self.cut[:, j]).sum(),
            (mask & self.alias[:, j]).sum(),
            (mask & self.lunch[:, j]).sum(),
            (paid & np.isfinite(x[:, 0])).sum(),
            (mask & a).sum(),
            q[mask & ~a & b].sum(),
            q[mask & a & ~b].sum(),
        ]
        return [
            list(map(int, counts)),
            legs(x, paid),
            value_sum(x[:, -1] - self.tick, paid),
            value_sum(x[:, -1] - self.dual, paid),
            [
                int(self.cash[mask, CASH.index(field)] @ self.minutes[mask, j])
                for field in (
                    "used_fen",
                    "buy_cash_fen",
                    "sell_cover_fen",
                    "buy_old",
                    "sell_old",
                )
            ],
        ]

    def pair(self, i, j, mask):
        l, r = self.ok[:, i], self.ok[:, j]
        both = mask & l & r
        left = mask & l & ~r
        right = mask & r & ~l
        none = mask & ~l & ~r
        same = self.end[:, i] == self.end[:, j]
        cut = self.cut[:, i] | self.cut[:, j]
        lunch = self.lunch[:, i] | self.lunch[:, j]
        distinct = both & ~same
        regular = distinct & ~cut & ~lunch
        q = self.q
        x, y = self.x[:, i], self.x[:, j]
        delta = y - x
        counts = [
            mask.sum(),
            both.sum(),
            left.sum(),
            right.sum(),
            none.sum(),
            (both & same).sum(),
            (both & cut).sum(),
            (both & lunch).sum(),
            (both & (self.end[:, j] < self.end[:, i])).sum(),
            q[both].sum(),
            q[left].sum(),
            q[right].sum(),
            q[none].sum(),
            distinct.sum(),
            regular.sum(),
        ]
        return [
            list(map(int, counts)),
            legs(x, both),
            legs(y, both),
            legs(delta, both),
            legs(x, left),
            legs(y, right),
            value_sum(delta[:, -1], distinct),
            value_sum(delta[:, -1], regular),
            value_sum(delta[:, -1] - self.tick, distinct),
            value_sum(delta[:, -1], both & same),
            value_sum(delta[:, -1], both & cut),
            value_sum(delta[:, -1], both & lunch),
        ]

    def report(self, mask):
        check(not (mask & ~self.funded).any(), "funded scope")
        return [
            [self.horizon(j, mask) for j in range(len(H))],
            [self.pair(i, j, mask) for i, j in PAIRS],
        ]

    def time_series(self, mask):
        def measure(key, net, tick):
            return series(self.days, self.idx, key, self.q, net, tick)

        by_h = [
            measure(mask & self.ok[:, j], self.x[:, j, -1], self.tick)
            for j in range(len(H))
        ]
        by_pair = [
            measure(
                mask & self.ok[:, i] & self.ok[:, j],
                self.x[:, j, -1] - self.x[:, i, -1],
                self.tick * (self.end[:, i] != self.end[:, j]),
            )
            for i, j in PAIRS
        ]
        return by_h, by_pair

    def axes(self):
        yield ["all"], np.ones(len(self.q), bool)
        for s, key in ((self.sell, "sell"), (~self.sell, "buy")):
            yield ["side", key], s
        for i, dim in enumerate(DIMS):
            yield ["stratum", *dim], self.dim == i
        for k in range(4):
            board = DIMS[4 * k][:2]
            yield ["board", *board], self.dim // 4 == k
        for i, p in enumerate(("am", "pm")):
            yield ["phase", p], self.dim % 2 == i
        for i, k in enumerate(("compatible", "fixed")):
            yield ["path", k], self.direct == i
        for i, k in enumerate(CELLS):
            yield ["liquidity", k], self.cell == i
        for i, k in enumerate(base.CLOCKS):
            yield ["clock", k], self.clock == i
        for i, t in enumerate(TIMES):
            yield ["slot", int(t)], self.slot == i
        for i, k in enumerate(LIMITS):
            yield ["limit", k], self.limit == i

    def cash_table(self, mask):
        def sums(g):
            return self.cash[g].sum(axis=0).tolist()

        return [
            sums(mask),
            sums(mask & self.common & self.funded),
            [sums(mask & (self.limit == i)) for i in range(len(LIMITS))],
            [
                sums(mask & (self.limit == i) & self.common & self.funded)
                for i in range(len(LIMITS))
            ],
            [sums(mask & ~ok) for ok in self.ok.T],
            [sums(mask & ~ok & self.scope) for ok in self.ok.T],
        ]

    def curves(self):
        mat = np.zeros((len(self.days), len(TIMES), len(CASH)), np.int64)
        np.add.at(mat, (self.idx, self.slot), self.cash)
        running = mat.cumsum(axis=1)
        used = running[:, :, 14]
        gross = running[:, :, 15]
        check((used <= rule.BUDGET).all() and (used >= 0).all(), "cash curve")
        return {
            "batches": mat.tolist(),
            "max_used_fen": int(used.max()),
            "max_no_credit_fen": int(gross.max()),
            "without_credit_over_days": int((gross[:, -1] > rule.BUDGET).sum()),
            "unallocated_days": int((running[:, -1, 4] > 0).sum()),
            "max_without_credit_gap_fen": int(max(0, gross.max() - rule.BUDGET)),
            "no_release": True,
            "settled_stock": None,
            "confirmed_credit": None,
        }

    def mixed(self):
        universe = self.dim == DIMS.index(("XSHG", "main", "sell", "pm"))

        def one(mask, left):
            def count(key):
                return np.bincount(self.idx[key], minlength=len(self.days))

            a, b = count(mask & left), count(mask & ~left)
            both = (a > 0) & (b > 0)
            return [
                int(mask.sum()),
                int(((a + b) > 0).sum()),
                int(both.sum()),
                int((a + b)[both].sum()),
                int(a[both].sum()),
                int(b[both].sum()),
                int((a[b == 0]).sum()),
                int((b[a == 0]).sum()),
            ]

        return {
            "all": one(universe, self.within),
            "funded": one(universe & self.funded, self.within),
            "allocated_inside_vs_rest": one(universe, self.scope),
            "common": one(universe & self.funded & self.common, self.within),
        }

    def summary(self):
        groups = []
        series_out = []
        for name, mask in self.axes():
            paid = mask & self.funded
            inner = mask & self.scope
            common = inner & self.common
            groups.append(
                [
                    name,
                    self.cash_table(mask),
                    self.report(paid),
                    self.report(inner),
                    self.report(common),
                    self.report(paid & self.common),
                ]
            )
            if name[0] in ("all", "side", "path"):
                series_out.append(
                    [name, self.time_series(inner), self.time_series(common)]
                )
        recovery = []
        for t in RECOVERY:
            mask = (self.slot == TIMES.index(t)) & self.sell
            recovery.append(
                [
                    int(t),
                    int(t + 15 * hz.M),
                    int(mask.sum()),
                    [int((mask & (self.cell == i)).sum()) for i in range(len(CELLS))],
                    [
                        int((mask & (self.cell == i) & self.scope & self.common).sum())
                        for i in range(len(CELLS))
                    ],
                    [int(np.sign(schedule(t, h)[0] - (t + 15 * hz.M))) for h in H],
                ]
            )
        return {
            "groups": groups,
            "time_series": series_out,
            "recovery": recovery,
            "mixed": self.mixed(),
            "months": sorted({d[:7] for d in self.days}),
            "cash_curve": self.curves(),
            "unknown_execution": len(self.q),
            "terminal_value": None,
            "actual_unclosed": None,
            "account_net": None,
            "relative_index": None,
            "daily_total_net_bp": None,
        }


def schema():
    return {
        "horizons": H,
        "pairs": PAIRS,
        "legs": AMOUNT,
        "cells": CELLS,
        "limits": LIMITS,
        "cash": CASH,
        "slots_ns": TIMES,
        "h_counts": FIELDS,
        "pair_counts": P_FIELDS,
        "group": [
            "axis",
            "cash",
            "funded",
            "within_funded",
            "common_within_funded",
            "common_funded",
        ],
        "cash_groups": [
            "all",
            "common_funded",
            "per_limit",
            "common_funded_per_limit",
            "gap_by_h",
            "within_funded_gap_by_h",
        ],
        "h": [
            "counts",
            "amounts",
            "one_tick_exit",
            "one_tick_each_leg",
            "planned_minutes",
        ],
        "planned_minutes": [
            "used_fen",
            "buy_cash_fen",
            "sell_cover_fen",
            "buy_old",
            "sell_old",
        ],
        "pair": [
            "counts",
            "left",
            "right",
            "right_minus_left",
            "only_left",
            "only_right",
            "distinct_delta",
            "regular_delta",
            "distinct_adverse_tick",
            "same_end_delta",
            "cut_delta",
            "lunch_delta",
        ],
        "time_series": ["axis", "within_funded", "common_within_funded"],
        "report": ["by_horizon", "by_pair"],
        "trend": ["daily", "full", "first_half", "second_half", "months"],
        "day": ["observations", "shares", "net_or_delta", "one_tick_exit"],
        "stats": [
            "days",
            "observed_days",
            "n",
            "sum",
            "median",
            "max",
            "sum_ex_max",
            "max_abs_share",
            "abs_hhi",
            "positive_days",
            "tick_cost",
            "one_tick_exit",
        ],
        "mixed": [
            "intents",
            "days",
            "mixed_days",
            "mixed_n",
            "mixed_inside",
            "mixed_other",
            "pure_inside",
            "pure_other",
        ],
        "recovery": [
            "start_ns",
            "post_ns",
            "sell",
            "cells",
            "common_within_cells",
            "exit_vs_post",
        ],
    }
