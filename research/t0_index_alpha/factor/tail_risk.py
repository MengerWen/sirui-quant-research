"""Day-band sensitivity under hypothetical fills, separated from confirmed cash."""

from math import isclose

import numpy as np

from .tail_plan import INDEX, H, check, prev, rule

LEGS = prev.AMOUNT
FLAGS = ("bad_sweep", "exit_lock_or_invalid", "entry_lock_or_invalid")
FIELDS = (
    "funded",
    "shares",
    "sell_fen",
    "sell_fee_fen",
    "cover_fen",
    "pressure_fen",
    "paired",
    "paired_shares",
    "gap",
    "gap_shares",
    "gap_sell_fen",
    "gap_cover_fen",
    "gap_pressure_fen",
    "entry_only",
    "exit_gap",
    "both_gap",
    "bad_sweep",
    "exit_lock_or_invalid",
    "entry_lock_or_invalid",
    "cut",
    "alias",
    "lunch",
    "same_end",
    "common",
    "additional",
    "other_only",
    "both",
    "decision_pairs",
    "matched_mid",
    "decision_yuan",
    "decision_on_matched",
    "next_on_matched",
    "mid_shift",
    *LEGS[1:],
    "both_delta_end_minus_60",
    "common_net",
    "additional_net",
    "one_tick_each",
    "one_tick_with_gap_pressure",
    "net_minus_pressure",
    "needed_loss_per_share",
    "needed_loss_on_gross_bp",
    "pressure_fraction",
    "minimum_gap_keys",
    "gap_loss_one_cent_fen",
    "earlier_session_end",
    "exit_only_gap",
    "unknown_terminal_qty",
    "entry_pair_gap",
    "both_qty",
    "both_60",
    "both_end",
    "gap_decision_n",
    "gap_decision_yuan",
    "both_cut",
    "both_lunch",
    "both_same",
    "largest_gap_pressure_fen",
    "net_without_best_key",
    "net_without_largest_gap_pressure",
)
POS = FIELDS.index
STAGES = (
    "all",
    "within",
    "outside",
    "sweep_out",
    "within_common",
    "within_added",
    "within_gap",
    "within_exit_gap",
    "within_entry_only",
    "within_both",
    "within_same",
    "within_lunch",
    "within_distinct",
    "within_other_only",
)
DIFF = (
    "both_funded",
    "sell_only",
    "dual_only",
    "both_different",
    "both_min_qty",
    "sell_excess_qty",
    "dual_excess_qty",
    "sell_excess_cover_fen",
    "dual_excess_cover_fen",
    "paired_both_qty",
    "sell_extra_net",
    "dual_extra_net",
    "common_min_net",
    "sell_minus_dual",
    "sell_excess_gap_qty",
    "dual_excess_gap_qty",
)


def pack(pre, source, read_details):
    rows = source["rows"]
    orders = pre["orders"]
    check(len(orders) == len(rows) == len(source["unit"]), "length")
    need = any(
        x["pre"]["side"] == "sell"
        and any(a[0] for a in x["arms"])
        and any(not row[7][j][0] for j in H)
        for x, row in zip(orders, rows, strict=True)
    )
    details = {}
    if need:
        raw = read_details()
        details = {x["id"]: x for x in raw}
        check(
            len(details) == len(raw) == len(rows)
            and set(details) == {x["pre"]["id"] for x in orders},
            "ids",
        )
    out = []
    for x, row, unit in zip(orders, rows, source["unit"], strict=True):
        p = x["pre"]
        if p["side"] != "sell":
            continue
        check(
            prev.TIMES[row[1]] == p["ns"]
            and row[6] == prev.cash(p)
            and prev.DIMS[row[0]]
            == (p["market"], p["board"], "sell", "am" if p["ns"] < rule.PM else "pm"),
            "position",
        )
        flags = []
        if details and any(a[0] for a in x["arms"]):
            detail = details[p["id"]]
            check(prev.atom(p, detail) == row, "evidence")
        for j in H:
            pair, entry, exit_gap, *money = row[7][j]
            check(pair == int(not (entry or exit_gap)), "gap")
            if p["q"]:
                for v, k in zip(unit[j], money, strict=True):
                    check(
                        (v is None and k is None)
                        or (
                            v is not None
                            and k is not None
                            and isclose(v * p["q"], k, abs_tol=1e-7)
                        ),
                        "units",
                    )
            fl = [0] * len(FLAGS)
            if not pair and any(a[0] for a in x["arms"]):
                z = details[p["id"]]["metrics"][prev.H[j]]
                fl = [z.get(k, 0) for k in FLAGS]
                check(all(k in (0, 1) for k in fl), "flags")
            flags.append(fl)
        out.append(
            [
                row[0],
                row[1],
                row[3],
                row[5],
                all(v[0] for v in row[7]),
                [row[7][j][:3] for j in H],
                [unit[j] for j in H],
                flags,
                x["arms"],
            ]
        )
    return {"rows": out, "extra": need}


class Frame:
    def __init__(self, days, post):
        rows = [x for d in days for x in post[d]["rows"]]
        self.idx = np.repeat(np.arange(len(days)), [len(post[d]["rows"]) for d in days])
        self.dim, self.slot, self.limit, self.clock, self.common = np.asarray(
            [x[:5] for x in rows], int
        ).T
        self.common = self.common.astype(bool)
        self.ok, self.enter, self.exit = np.asarray(
            [x[5] for x in rows], bool
        ).transpose(2, 0, 1)
        self.unit = np.asarray([x[6] for x in rows], float)
        self.flags = np.asarray([x[7] for x in rows], int)
        self.arms = np.asarray([x[8] for x in rows], np.int64)
        self.within = self.limit == prev.LIMITS.index("within")
        self.both = self.ok.all(axis=1)
        self.end, _, self.lunch, self.cut, self.alias = np.array(
            [[prev.schedule(t, prev.H[h]) for h in H] for t in prev.TIMES], np.int64
        )[self.slot].transpose(2, 0, 1)
        self.same = self.end[:, 0] == self.end[:, 1]
        self.early = self.end[:, 1] < self.end[:, 0]
        self.days = days
        check(not (self.early & ~self.lunch[:, 0].astype(bool)).any(), "lunch logic")

    def groups(self):
        yield "total", self.idx >= 0
        for n, k in enumerate(prev.DIMS):
            if k[2] != "sell":
                continue
            yield "/".join(k), self.dim == n
        for b in range(4):
            yield "/".join(prev.DIMS[b * 4][:2]), self.dim // 4 == b
        for n, k in enumerate(("am", "pm")):
            yield k, self.dim % 2 == n
        for k in ("XSHE", "XSHG"):
            yield (
                k,
                np.isin(self.dim, [i for i, d in enumerate(prev.DIMS) if d[0] == k]),
            )
        for n, k in enumerate(prev.base.CLOCKS):
            yield "entry_clock_" + k, self.clock == n
        yield "first", self.idx < len(self.days) // 2
        yield "last", self.idx >= len(self.days) // 2
        for n in range(len(self.days)):
            yield "daily", self.idx == n

    def stages(self, j):
        w = self.within
        return [
            self.idx >= 0,
            w,
            self.limit == prev.LIMITS.index("outside"),
            self.limit == prev.LIMITS.index("sweep_out"),
            w & self.common,
            w & self.ok[:, j] & ~self.common,
            w & ~self.ok[:, j],
            w & self.exit[:, j],
            w & self.enter[:, j] & ~self.exit[:, j],
            w & self.both,
            w & self.same,
            w & self.early,
            w & ~self.same,
            w & ~self.ok[:, j] & self.ok[:, 1 - j],
        ]

    def matrix(self, i, j):
        q, used, cover, fee, gross, _ = self.arms[:, i].T
        risk = cover + fee - gross
        funded = q > 0
        ok = self.ok[:, j] & funded
        both = self.both & funded
        gap = ~self.ok[:, j] & funded
        unit = self.unit[:, j]
        x = unit * q[:, None]
        priced = np.isfinite(x[:, 0]) & funded
        matched = priced & ok
        select = lambda arr, mask: np.where(mask, arr, 0)
        check(
            (used == cover).all()
            and (risk >= 0).all()
            and (np.isfinite(x[ok, 1:])).all(),
            "risk terms",
        )
        extra = ok & ~self.common
        net = select(x[:, -1], ok)
        net60 = select(self.unit[:, 0, -1] * q, both)
        end = select(self.unit[:, 1, -1] * q, both)
        m = [
            funded,
            q,
            gross,
            fee,
            cover,
            risk,
            ok,
            q * ok,
            gap,
            q * gap,
            gross * gap,
            cover * gap,
            risk * gap,
            gap & ~self.exit[:, j],
            gap & self.exit[:, j],
            gap & self.enter[:, j] & self.exit[:, j],
            *(v * gap for v in self.flags[:, j].T),
            self.cut[:, j],
            self.alias[:, j],
            self.lunch[:, j],
            self.same,
            self.common,
            extra,
            ~self.ok[:, j] & self.ok[:, 1 - j],
            both,
            priced,
            matched,
            select(x[:, 0], priced),
            select(x[:, 0], matched),
            select(x[:, 1], matched),
            select(x[:, 1] - x[:, 0], matched),
            *(select(v, ok) for v in x[:, 1:].T),
            end - net60,
            net * self.common,
            net * extra,
            net - q * ok * 0.019995,
            net - q * ok * 0.019995 - gap * risk / 100,
            net - gap * risk / 100,
            *(np.zeros(len(q)) for _ in range(4)),
            q * gap,
            self.early,
            gap & ~self.enter[:, j] & self.exit[:, j],
            q * gap,
            gap & self.enter[:, j],
            q * both,
            net60,
            end,
            gap & priced,
            select(x[:, 0], gap & priced),
            both * self.cut[:, 0],
            both * self.lunch[:, 0],
            both * self.same,
            *(np.zeros(len(q)) for _ in range(3)),
        ]
        check(len(m) == len(FIELDS), "shape")
        return np.asarray(m, dtype=float).T, funded

    def displacement(self, i, j, mask):
        a, b = self.arms[:, i], self.arms[:, i + 2]
        q, r = a[:, 0], b[:, 0]
        l, u = q > 0, r > 0
        low = np.minimum(q, r)
        higher = q - low
        other = r - low
        ok = mask & self.ok[:, j] & (l | u)
        net = self.unit[ok, j, -1]
        cover = a[:, 2] - b[:, 2]
        cols = [
            l & u,
            l & ~u,
            u & ~l,
            l & u & (q != r),
            low,
            higher,
            other,
            np.maximum(0, cover),
            np.maximum(0, -cover),
        ]
        data = [int(z[mask].sum()) for z in cols] + [int(low[ok].sum())]
        data.extend(
            float(t[ok] @ net) if ok.any() else None
            for t in (higher, other, low, q - r)
        )
        return [
            *data,
            int(higher[mask & ~self.ok[:, j]].sum()),
            int(other[mask & ~self.ok[:, j]].sum()),
        ]


def compress(rows):
    out = rows.sum(axis=0).tolist()
    for i, k in enumerate(FIELDS):
        if i < POS("decision_yuan") or k in (
            "gap_loss_one_cent_fen",
            "earlier_session_end",
            "exit_only_gap",
            "unknown_terminal_qty",
            "entry_pair_gap",
            "both_qty",
            "gap_decision_n",
            "both_cut",
            "both_lunch",
            "both_same",
        ):
            out[i] = int(out[i])

    def clear(name):
        out[POS(name)] = None

    for name in (
        "needed_loss_per_share",
        "needed_loss_on_gross_bp",
        "pressure_fraction",
        "minimum_gap_keys",
    ):
        clear(name)
    if not out[POS("decision_pairs")]:
        clear("decision_yuan")
    if not out[POS("gap_decision_n")]:
        clear("gap_decision_yuan")
    if not out[POS("matched_mid")]:
        for k in ("decision_on_matched", "next_on_matched", "mid_shift"):
            clear(k)
    if not out[POS("common")]:
        clear("common_net")
    if not out[POS("additional")]:
        clear("additional_net")
    if not out[POS("both")]:
        for k in ("both_delta_end_minus_60", "both_60", "both_end"):
            clear(k)
    if not out[POS("paired")]:
        for k in (
            *LEGS[1:],
            "one_tick_each",
            "one_tick_with_gap_pressure",
            "net_minus_pressure",
        ):
            clear(k)
    else:
        target = out[POS("proxy_net_yuan")]
        check(
            isclose(
                out[POS("next_mid_yuan")] - sum(out[POS(k)] for k in LEGS[2:-1]),
                target,
                abs_tol=1e-6,
            ),
            "net",
        )
        if out[POS("gap_shares")] and target > 0:
            out[POS("needed_loss_per_share")] = target / out[POS("gap_shares")]
            out[POS("needed_loss_on_gross_bp")] = (
                target * 1e6 / out[POS("gap_sell_fen")]
            )
            possible = out[POS("gap_pressure_fen")]
            if possible:
                out[POS("pressure_fraction")] = target * 100 / possible
                if target * 100 <= possible:
                    out[POS("minimum_gap_keys")] = (
                        int(
                            np.searchsorted(
                                np.cumsum(
                                    np.sort(rows[:, POS("gap_pressure_fen")])[::-1]
                                ),
                                target * 100,
                            )
                        )
                        + 1
                    )
    check(
        out[0] == out[6] + out[8]
        and out[1] == out[7] + out[9]
        and out[8] == out[13] + out[14],
        "gaps",
    )
    worst = int(rows[:, POS("gap_pressure_fen")].max()) if out[8] else None
    out[POS("largest_gap_pressure_fen")] = worst
    out[POS("net_without_best_key")] = (
        float(
            out[POS("proxy_net_yuan")]
            - rows[rows[:, 6] > 0, POS("proxy_net_yuan")].max()
        )
        if out[6] > 1
        else None
    )
    out[POS("net_without_largest_gap_pressure")] = (
        out[POS("net_minus_pressure")] + worst / 100 if out[6] and worst else None
    )
    return out


def summarize(days, pre, results, small):
    f = Frame(days, results)
    groups = list(f.groups())
    rows = []
    for i in range(4):
        periods = []
        for j in range(2):
            mat, funded = f.matrix(i, j)
            stages = f.stages(j)
            slices = [compress(mat[funded & mask]) for mask in stages]
            axes = []
            for name, mask in groups:
                sub = mat[mask & funded]
                inner = mat[mask & funded & f.within]
                axes.append(
                    [
                        int(mask.sum()),
                        compress(sub),
                        compress(inner),
                        *[compress(mat[mask & funded & stages[k]]) for k in (2, 3, 5)],
                    ]
                )
            periods.append({"slices": slices, "groups": axes})
        rows.append(periods)
    diff = []
    for i in (0, 1):
        diff.append([[f.displacement(i, j, m) for m in f.stages(j)] for j in range(2)])
    # The market-specific gate is a static subset of the full plan, selected before reading W18 post.
    plans = []
    for d in days:
        p = pre[d]["plans"]
        counts = []
        for label in ("seller", "buyer", "primary", "pilot"):
            b = p[label]["budget"]
            markets = [
                sum(z["market"] == venue for z in p[label]["pages"])
                for venue in ("XSHE", "XSHG")
            ]
            check(sum(markets) == b[5], "pages")
            counts.append(b + markets)
        plans.append(counts)
    slots = []
    for i, t in enumerate(prev.TIMES):
        a, b = (prev.schedule(t, prev.H[h]) for h in H)
        slots.append(
            [
                int(t),
                int(a[0]),
                int(b[0]),
                int(a[2]),
                int(a[3]),
                int(a[0] == b[0]),
                *[int((f.slot == i).sum())]
                + [
                    int(((f.slot == i) & (f.arms[:, k, 0] > 0)).sum()) for k in range(4)
                ],
            ]
        )
    n = sum(len(pre[d]["orders"]) for d in days)
    check(n == (273 if small else 5944), "calendar")
    if not small:
        all_s, inside = rows[0][1]["slices"][:2]
        check(
            len(f.idx) == 4609
            and all_s[0] == 4072
            and inside[0] == 1723
            and inside[6] == 1557
            and inside[8] == 166
            and inside[9] == 711647
            and inside[POS("common")] == 1517
            and abs(inside[POS("proxy_net_yuan")] - 398038.13) < 0.005,
            "reference",
        )
    return {
        "intents": n,
        "seller_intents": len(f.idx),
        "results": rows,
        "axis_fields": [
            "intent_count",
            "all",
            "within",
            "outside",
            "sweep_out",
            "within_added",
        ],
        "slots": slots,
        "plans": plans,
        "group_names": [k for k, _ in groups],
        "components": FIELDS,
        "stages": STAGES,
        "diff": diff,
        "diff_fields": DIFF,
        "arms": INDEX,
        "endpoints": [prev.H[j] for j in H],
        "extra_days": sum(results[d]["extra"] for d in days),
    }
