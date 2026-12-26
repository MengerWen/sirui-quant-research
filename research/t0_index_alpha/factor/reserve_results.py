"""Reweight signed proxy legs after freezing every budget. No simulated executions."""

from copy import copy
from math import isclose

import numpy as np

from .reserve import ARMS, REASONS, check, prev

H = prev.H
C = prev.CASH.index
MONEY = prev.AMOUNT
ALLOCATION = (
    "requests",
    "demand",
    "original_qty",
    "original_zero",
    "cap",
    "accepted",
    "qty",
    "full",
    "partial",
    "cash_rejected",
    "zero_cap",
    "missing_upper",
    "reduced_orders",
    "lost_qty",
    "increased_orders",
    "added_qty",
    "newly_funded",
    "buy_old",
    "sell_old",
    "gross_fen",
    "open_fee_fen",
    "buy_fen",
    "reserve_fen",
    "used_fen",
    "outside",
    "sweep_out",
    "within",
    "within_qty",
    "entry_bbo_missing",
    "dropped_orders",
    "over_limit_qty",
    "direction_excluded",
)
BRIDGE = (
    "original_n",
    "original_qty",
    "original_net",
    "retained_n",
    "retained_qty",
    "retained_net",
    "lost_qty",
    "lost_net",
    "added_qty",
    "added_net",
    "new_net",
)
UNKNOWN = (
    "missing_entry",
    "missing_exit",
    "missing_both",
    "missing_either",
    "qty_missing_exit",
    "alias",
    "shortened",
    "lunch",
    "missing_exit_fen",
    "missing_entry_qty",
    "missing_either_qty",
)
DURATION = ("used_fen", "buy_cash_fen", "sell_cover_fen", "buy_old", "sell_old")


def pack(source, pre, rows, read_details):
    plans = source["requests"]
    check(len(rows) == len(plans) == len(pre["requests"]), "rows")
    # W17 has amounts only for allocated shares. Recover signed unit terms solely for new placements.
    extra = any(
        not p["q"] and any(a["orders"][i][0] for a in pre["scenarios"])
        for i, p in enumerate(plans)
    )
    details = {}
    if extra:
        data = read_details()
        details = {x["id"]: x for x in data}
        check(
            len(data) == len(details) == len(plans)
            and set(details) == {p["id"] for p in plans},
            "extra keys",
        )
    units = []
    for i, (p, row) in enumerate(zip(plans, rows, strict=True)):
        scope = (
            p["market"],
            p["board"],
            p["side"],
            "am" if p["ns"] < prev.rule.PM else "pm",
        )
        check(
            pre["requests"][i]["id"] == p["id"]
            and prev.DIMS[row[0]] == scope
            and prev.TIMES[row[1]] == p["ns"]
            and row[6] == prev.cash(p)
            and len(row[7]) == len(H),
            "position",
        )
        if details:
            check(prev.atom(p, details[p["id"]]) == row, "parent equality")
        unit = []
        for h, record in zip(H, row[7], strict=True):
            ok, entry, exit_gap, *money = record
            check(
                ok == int(not (entry or exit_gap)) and len(money) == len(MONEY),
                "availability",
            )
            if p["q"]:
                per = [None if v is None else v / p["q"] for v in money]
            elif details:
                z = details[p["id"]]["metrics"][h]
                mid = sum(float(np.float32(p[k] / 100)) for k in ("bid", "ask")) / 2
                per = [
                    None
                    if z.get(k.replace("_yuan", "_bp")) is None
                    else z[k.replace("_yuan", "_bp")] * mid / 10000
                    for k in MONEY
                ]
            else:
                per = [None] * len(MONEY)
            if ok and (p["q"] or details):
                check(
                    isclose(per[1] - sum(per[2:-1]), per[-1], abs_tol=1e-9), "unit cost"
                )
            if not ok:
                check(per[-1] is None, "unknown")
            unit.append(per)
        units.append(unit)
    return {"rows": rows, "unit": units, "extra": extra}


def set_arm(original, units, orders):
    arm = copy(original)
    arm.q = orders[:, 0]
    arm.funded = arm.q > 0
    arm.scope = arm.funded & arm.within
    arm.x = units * arm.q[:, None, None]
    arm.x[~arm.funded] = np.nan
    arm.tick = arm.q * 0.01 * np.where(arm.sell, 1.00009, 0.99941)
    arm.dual = arm.q * 0.019995
    arm.cash = original.cash.copy()
    for k, val in (
        ("qty", arm.q),
        ("buy_old", arm.q * ~arm.sell),
        ("sell_old", arm.q * arm.sell),
        ("gross_fen", orders[:, 4]),
        ("fee_fen", orders[:, 3]),
        ("used_fen", orders[:, 1]),
        ("buy_cash_fen", orders[:, 1] * ~arm.sell),
        ("sell_cover_fen", orders[:, 2]),
        ("sell_increment_fen", orders[:, 1] * arm.sell),
    ):
        arm.cash[:, C(k)] = val
    check(
        np.array_equal(np.isfinite(arm.x[:, :, -1]), arm.ok & arm.funded[:, None]),
        "unit coverage",
    )
    return arm


class Effect:
    def __init__(self, original, units, orders, spec, over):
        self.old = original
        self.arm = set_arm(original, units, orders)
        self.spec = spec
        self.reason = orders[:, 5]
        self.include = self.reason != REASONS.index("outside_direction")
        self.cap = original.q if spec[0] == "q" else original.cash[:, C("requested")]
        self.over = over
        self.kept = np.minimum(self.arm.q, self.old.q)
        self.unit = units[:, :, -1]
        self.left = self.old.q - self.kept
        self.added = self.arm.q - self.kept

    def allocation(self, mask):
        o, t = self.old, self.arm
        a = mask & self.include
        live = a & t.funded

        def reason(k):
            return (a & (self.reason == REASONS.index(k))).sum()

        z = [
            a.sum(),
            o.cash[a, C("demand")].sum(),
            o.q[a].sum(),
            (a & ~o.funded).sum(),
            self.cap[a].sum(),
            live.sum(),
            t.q[a].sum(),
            reason("full"),
            reason("partial"),
            reason("cash_lot"),
            reason("original_zero") + reason("zero_order"),
            reason("missing_upper"),
            (a & (self.left > 0)).sum(),
            self.left[a].sum(),
            (a & (self.added > 0)).sum(),
            self.added[a].sum(),
            (live & ~o.funded).sum(),
        ]
        z.extend(
            t.cash[a, C(k)].sum()
            for k in (
                "buy_old",
                "sell_old",
                "gross_fen",
                "fee_fen",
                "buy_cash_fen",
                "sell_cover_fen",
                "used_fen",
            )
        )
        z.extend(
            (live & (o.limit == prev.LIMITS.index(k))).sum()
            for k in ("outside", "sweep_out", "within")
        )
        z.extend(
            [
                t.q[live & t.within].sum(),
                (live & t.entry[:, 0]).sum(),
                (a & o.funded & ~t.funded).sum(),
                t.q[live & ~t.within].sum(),
                (mask & ~self.include).sum(),
            ]
        )
        check(
            len(z) == len(ALLOCATION)
            and z[0] == sum(z[7:12])
            and z[6] + z[13] == z[2] + z[15],
            "stages",
        )
        return list(map(int, z))

    def bridge(self, j, key):
        o, t = self.old, self.arm
        # Sum only where the unit price is evidenced. Zero here denotes fully displaced quantity.
        allowed = key & (o.funded | t.funded)
        if not allowed.any():
            return [0, 0, None, 0, 0, None, 0, None, 0, None, None]

        def value(q):
            return float(q[allowed] @ self.unit[allowed, j])

        old, kept, lost, added, now = map(
            value, (o.q, self.kept, self.left, self.added, t.q)
        )
        check(
            isclose(old, kept + lost, abs_tol=1e-6)
            and isclose(now, kept + added, abs_tol=1e-6),
            "net bridge",
        )
        return [
            int((allowed & o.funded).sum()),
            int(o.q[allowed].sum()),
            old,
            int((allowed & (self.kept > 0)).sum()),
            int(self.kept[allowed].sum()),
            kept,
            int(self.left[allowed].sum()),
            lost,
            int(self.added[allowed].sum()),
            added,
            now,
        ]

    def exposure(self, j, mask):
        t = self.arm
        a, b = t.entry[:, j], t.exit[:, j]
        return list(
            map(
                int,
                [(mask & k).sum() for k in (a, b, a & b, a | b)]
                + [
                    t.q[mask & b].sum(),
                    (mask & t.alias[:, j]).sum(),
                    (mask & t.cut[:, j]).sum(),
                    (mask & t.lunch[:, j]).sum(),
                    t.cash[mask & b, C("used_fen")].sum(),
                    t.q[mask & a].sum(),
                    t.q[mask & (a | b)].sum(),
                ],
            )
        )

    def minutes_delta(self, mask):
        t = self.arm
        paired = mask & t.ok[:, 3] & t.ok[:, 4]
        m = t.minutes[paired, 4] - t.minutes[paired, 3]
        return [int(t.cash[paired, C(k)] @ m) for k in DURATION]

    def report(self, mask):
        o, t = self.old, self.arm
        a = mask & self.include
        live = a & t.funded
        inside = live & t.within
        fixed = a & o.scope & o.common
        common = fixed & t.funded
        horizons = []
        for j in range(len(H)):
            per = a & t.within & t.ok[:, j]
            horizons.append(
                [
                    self.exposure(j, live),
                    self.exposure(j, inside),
                    t.horizon(j, live),
                    t.horizon(j, inside),
                    t.horizon(j, common),
                    self.bridge(j, per),
                    self.bridge(j, fixed),
                ]
            )
        return [
            self.allocation(mask),
            horizons,
            t.pair(3, 4, inside),
            t.pair(3, 4, common),
            self.minutes_delta(inside),
            self.minutes_delta(common),
        ]

    def summarize(self):
        t = self.arm
        groups = []
        for name, mask in t.axes():
            if name[0] in (
                "all",
                "stratum",
                "board",
                "phase",
                "side",
                "limit",
                "path",
                "liquidity",
            ):
                groups.append([name, self.report(mask)])
        for k, m in (
            ("over", self.over),
            ("rest", ~self.over),
            ("first", t.idx < len(t.days) // 2),
            ("last", t.idx >= len(t.days) // 2),
        ):
            groups.append([[k], self.report(m)])
        daily = []
        for i in range(len(t.days)):
            mask = t.idx == i
            day = self.report(mask)
            check(
                0 <= day[0][ALLOCATION.index("used_fen")] <= self.spec[2], "day budget"
            )
            daily.append(day)
        side_daily = []
        for side in (t.sell, ~t.sell):
            series = []
            for i in range(len(t.days)):
                mask = side & (t.idx == i)
                series.append(
                    [
                        self.allocation(mask),
                        [t.horizon(j, mask & t.scope) for j in range(len(H))],
                    ]
                )
            side_daily.append(series)
        return {"groups": groups, "daily": daily, "side_daily": side_daily}


def schema():
    s = prev.schema()
    return {
        "arms": ARMS,
        "order_fields": ["cap", "direction", "budget_fen", "policy"],
        "side_daily": ["sell", "buy"],
        "side_day": ["allocation", "inside_by_horizon"],
        "allocation": ALLOCATION,
        "bridge": BRIDGE,
        "exposure": UNKNOWN,
        "minutes": DURATION,
        "report": [
            "allocation",
            "horizons",
            "end_minus_60_inside",
            "end_minus_60_common",
            "inside_delta_minutes",
            "common_delta_minutes",
        ],
        "period": [
            "all_gaps",
            "inside_gaps",
            "funded",
            "inside",
            "original_common",
            "inside_bridge",
            "common_bridge",
        ],
        **{
            k: s[k]
            for k in ("horizons", "legs", "h_counts", "pair_counts", "pair", "h")
        },
    }
