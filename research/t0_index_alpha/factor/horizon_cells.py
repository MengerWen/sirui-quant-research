"""Post-freeze measurements on one signed market-day, without refitting or reallocation."""

from collections import Counter, defaultdict
from math import isclose, isfinite

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from research.t0_index_alpha.exec import horizons as hz

from . import grid220 as rule
from .r6_shock import check

BOARDS = {
    ("XSHG", "main"): 0,
    ("XSHG", "star"): 1,
    ("XSHE", "main"): 2,
    ("XSHE", "chinext"): 3,
}
COSTS = (
    "entry_spread",
    "exit_spread",
    "entry_impact",
    "exit_impact",
    "entry_fee",
    "exit_fee",
)
TERMS = ("next_mid", *COSTS, "proxy_net")
LIMITS = ("no_quote", "outside", "no_sweep", "sweep_out", "within")
CELLS = (
    "control",
    "off_grid",
    "missing",
    "invalid",
    "nonpositive_base",
    "decay_rise",
    "decay_flat_or_down",
    "sustain_rise",
    "sustain_flat_or_down",
)
CLOCKS = ("missing", "invalid", "early", "possible", "late")
H = hz.TARGETS


def verify_plans(day, doc):
    plans = doc["plans"]
    seen = set()
    free = rule.BUDGET
    for p in plans:
        stock = p["market"], p["code"]
        rule.cap._exchange_stock(stock, rule.date.fromisoformat(day))
        check(stock not in seen and rule.cap._board(stock) == p["board"], "stock")
        seen.add(stock)
        check(
            p["ns"] in rule.TIMES
            and 0 < p["available"] <= p["ns"]
            and p["ask"] > p["bid"] > 0
            and isfinite(p["resid"])
            and (
                (p["side"] == "sell" and p["resid"] >= 220)
                or (p["side"] == "buy" and p["resid"] <= -220)
            ),
            "frozen rule",
        )
        q = p["q"]
        check(
            type(q) is int
            and 0 <= q <= p["requested"] <= p["demand"]
            and all(p[k] == v for k, v in rule.cash(p, q).items()),
            "allocation",
        )
        free -= p["cash_need_fen"]
    check(free == doc["free_fen"] and free >= 0, "budget")


def intent(p, seal):
    return {
        "id": hz.fingerprint([seal, p["market"], p["row"]]),
        "code": p["code"],
        "decision_at_ns": p["ns"],
        "side": p["side"],
        "shock": p["side"] == "sell",
    }


def compatible(p):
    try:
        b = hz.board(p["code"], p["market"])
    except ValueError:
        return False
    check(b == BOARDS[p["market"], p["board"]], "board agreement")
    return True


def project(raw, plans):
    # Projection of the same immutable bytes for sizes and intersections.
    board = {p["code"]: BOARDS[p["market"], p["board"]] for p in plans}
    keys = {(p["code"], p["ns"]) for p in plans}
    wanted = keys | {(c, t + 15 * hz.M) for c, t in keys if t + 15 * hz.M in hz.GRID}
    codes = pa.array(sorted(board), type=pa.string())
    times = pa.array(sorted({t for _, t in wanted}), type=pa.int64())
    rows = {}
    f = pq.ParquetFile(pa.BufferReader(raw))
    check(set(hz.FIELDS) <= set(f.schema_arrow.names), "projection")
    for batch in f.iter_batches(batch_size=8192, columns=hz.FIELDS, use_threads=False):
        mask = pc.and_(
            pc.equal(batch["trigger_kind"], 0),
            pc.is_in(batch["decision_at_ns"], value_set=times),
        )
        mask = pc.and_(
            mask, pc.is_in(pc.cast(batch["code"], pa.string()), value_set=codes)
        )
        for r in batch.filter(mask).to_pylist():
            c, t = r["code"], r["decision_at_ns"]
            if (c, t) not in wanted:
                continue
            check(
                (c, t) not in rows
                and r["slot_id"] == hz.GRID.index(t)
                and board[c] == r["market_board"]
                and r["max_feature_available_at_ns"] <= t,
                "grid match",
            )
            rows[c, t] = r
    for p in plans:
        r = rows[p["code"], p["ns"]]
        check(
            rule.price(r["pre_bid1"]) == p["bid"]
            and rule.price(r["pre_ask1"]) == p["ask"]
            and r["max_feature_available_at_ns"] == p["available"],
            "frozen match",
        )
    return rows


def entry(p, r):
    buy = p["side"] == "buy"
    sign = 1 if buy else -1
    limit = p["ask"] if buy else p["bid"]
    price = r["entry_next_snap_ask1" if buy else "entry_next_snap_bid1"]
    extra = r["entry_" + p["side"] + "_sweep_extra_bp"]
    quote = price is not None and price > 0 and isfinite(price)
    sweep = extra is not None and isfinite(extra) and extra >= 0
    valid = bool(
        quote
        and sweep
        and not (r["state_flags"] & (32 if buy else 64))
        and hz._clock(r, p["ns"]) != "invalid"
    )
    outside = bool(quote and sign * (price - limit / 100) > 1e-5)
    if not quote:
        label = "no_quote"
    elif outside:
        label = "outside"
    elif not sweep or rule.price(price) is None:
        label = "no_sweep"
    elif sign * (rule.price(price) - limit) + rule.price(price) * extra / 10000 > 0:
        label = "sweep_out"
    else:
        label = "within"
    return label, valid


def time_flags(t, h):
    end, minutes, lunch, cut = hz.timing(t, h)
    aliases = [k for k in hz.H if k != h and hz.timing(t, k)[0] == end]
    return {
        "minutes_sum": minutes,
        "lunch": int(lunch),
        "shortened": int(cut),
        "alias": int(bool(aliases)),
        "alias_five": int("5m" in aliases),
    }


def measure(p, r, h, label, ok, base):
    c = Counter(base)
    c.update(time_flags(p["ns"], h))
    c.update(
        intents=1, entry_ok=int(ok), outside_verified=int(ok and label == "outside")
    )
    x = "exit_" + h + "_next_"
    buy = p["side"] == "buy"
    sweep = r[x + ("sell" if buy else "buy") + "_sweep_extra_bp"]
    miss = bool(
        c["missing_exit_bbo"]
        or c["exit_lock_or_invalid"]
        or sweep is None
        or not isfinite(sweep)
        or sweep < 0
    )
    q = p["q"]
    funded = q > 0
    pair = bool(c["proxy_pairs"])
    check(not pair or (ok and not miss), "proxy evidence")
    c.update(
        funded=int(funded),
        unfunded=int(not funded),
        qty=q,
        gross_fen=p["gross_fen"],
        cash_fen=p["cash_need_fen"],
        reserve_fen=p["sell_cover_fen"],
        no_budget=int(p["requested"] > 0 and not funded),
        reduced=int(q < p["requested"]),
        no_upper=int(p["unpriced"]),
        zero_demand=int(not p["demand"]),
        exit_gap=int(miss),
        entry_no_exit=int(ok and miss),
        entry_no_exit_qty=q * int(ok and miss),
        unmatched_qty=q * int(not pair),
        missing_pair=int(not pair),
        limit_inside_funded=int(label == "within" and funded and ok),
        inside_exit_gap=int(label == "within" and funded and ok and miss),
        inside_paired=int(label == "within" and funded and pair),
        nominal_pairs=int(funded and pair),
    )
    c[label] += 1
    c[label + "_funded"] += int(funded)
    c[label + "_missing_exit"] += int(miss)
    c[label + "_proxy"] += int(pair)
    mid = hz._mid(r, "pre_")
    if c["decision_pairs"] and funded:
        c["decision_mid_yuan"] = q * mid * c["decision_mid_bp"] / 10000
        c["decision_funded"] = 1
    if pair:
        check(
            isclose(
                c["next_mid_bp"] - sum(c[k + "_bp"] for k in COSTS),
                c["proxy_net_bp"],
                rel_tol=1e-10,
                abs_tol=1e-7,
            ),
            "cost identity",
        )
        if c["decision_pairs"]:
            c["both_mid_pairs"] = 1
            c["paired_decision_mid_bp"] = c["decision_mid_bp"]
            c["paired_net_bp"] = c["proxy_net_bp"]
        if funded:
            c["paired_qty"] = q
            c["paired_gross_fen"] = p["gross_fen"]
            for k in TERMS:
                c[k + "_yuan"] = q * mid * c[k + "_bp"] / 10000
            if label == "within":
                c["inside_net_yuan"] = c["proxy_net_yuan"]
    return c


def inspect_market(day, m, plans, panel, reference, seal, load, calendar):
    pairs = [(p, intent(p, seal), compatible(p)) for p in plans]
    fixed = [i for _, i, direct in pairs if direct]
    spec = {
        "day": day,
        "market": m,
        "producer": hz.PRODUCER,
        "panel": panel,
        "five_reference": reference,
        "intents": fixed,
    }
    raw = None

    def read(key, date):
        nonlocal raw
        check(
            raw is None and date == day and key == hz.key_for(day, m, "snap-v4"),
            "single read",
        )
        raw = load()
        return raw, {"sha256": panel["parquet_sha256"]}

    report = hz.reduce_day(day, m, spec, hz.fingerprint(spec), read, calendar=calendar)
    if plans and raw is None:
        read(hz.key_for(day, m, "snap-v4"), day)
    rows = project(raw, plans) if plans else {}
    details = []
    groups = defaultdict(Counter)
    for p, i, direct in pairs:
        t = p["ns"]
        row = rows[p["code"], t]
        clock = hz._clock(row, t)
        cell = hz._liquidity(i, row, rows)
        check(cell in CELLS and clock in CLOCKS, "attribution")
        label, ok = entry(p, row)
        dims = (m, p["board"], p["side"], "am" if t < rule.PM else "pm")
        values = {}
        for h in H:
            base = Counter()
            hz._cost(base, row, p["side"], h)
            if direct:
                b = hz.schema.BOARD_CODES_V2[hz.board(p["code"], m)]
                k = "/".join([m, b, p["side"], str(t), clock, cell, h])
                groups[k].update(base)
            values[h] = dict(measure(p, row, h, label, ok, base))
        details.append(
            {
                "id": i["id"],
                "dims": dims,
                "ns": t,
                "direct": direct,
                "clock": clock,
                "cell": cell,
                "limit": label,
                "metrics": values,
            }
        )
    check(groups.keys() == report["groups"].keys(), "group coverage")
    for key, base in groups.items():
        target = report["groups"][key]
        check(all(target[k] == v for k, v in base.items()), "W22 reconciliation")
    return report, details


# Only closed enumerations and numeric totals may leave the machine.
COUNT_FIELDS = (
    "intents",
    "funded",
    "unfunded",
    "no_budget",
    "reduced",
    "no_upper",
    "zero_demand",
    "qty",
    "gross_fen",
    "cash_fen",
    "reserve_fen",
    "minutes_sum",
    "lunch",
    "shortened",
    "alias",
    "alias_five",
    "entry_ok",
    "outside_verified",
    "exit_gap",
    "entry_no_exit",
    "entry_no_exit_qty",
    "missing_pair",
    "unmatched_qty",
    "limit_inside_funded",
    "inside_exit_gap",
    "inside_paired",
    "nominal_pairs",
    "paired_qty",
    "paired_gross_fen",
    "missing_decision_mid",
    "missing_exit_mid",
    "decision_pairs",
    "decision_funded",
    "missing_entry_bbo",
    "missing_exit_bbo",
    "entry_lock_or_invalid",
    "exit_lock_or_invalid",
    "depth_observed",
    "thin_entry",
    "no_depth",
    "bad_sweep",
    "proxy_pairs",
    "both_mid_pairs",
    "five_entry_all",
    "five_pairs_all",
    "five_exit_missing_all",
    "five_overlap_min",
    "five_overlap_max",
    "five_inside_min",
    "five_inside_max",
    "five_funded_min",
    "five_funded_max",
    "five_common_min",
    "five_common_max",
) + tuple(k + s for k in LIMITS for s in ("", "_funded", "_missing_exit", "_proxy"))
MEASURES = (
    "decision_mid_bp",
    "decision_mid_yuan",
    "paired_decision_mid_bp",
    "paired_net_bp",
    "inside_net_yuan",
    "entry_depth_rmb",
) + tuple(k + unit for k in TERMS for unit in ("_bp", "_yuan"))


def bounds(entries, paired, n):
    check(0 <= n <= entries and 0 <= paired <= entries, "reference population")
    return max(0, paired + n - entries), min(n, paired)


def reference_bounds(details, outcomes):
    """Only signed W15 margins are known, in each original stratum."""
    cells = defaultdict(list)
    for row in details:
        m, b, side, phase = row["dims"]
        cells[f"{m}/{side}/{phase}/{b}"].append(row)
    check(set(cells) == set(outcomes), "five scope")
    for k, rows in cells.items():
        ref = outcomes[k]
        entries = len(rows) - ref["entry_missing"]
        n = ref.get("proxy_n", 0)
        check(
            len(rows) == ref["first"]
            and n + ref["entry_ok_no_exit"] == entries
            and sum(x["metrics"][H[0]]["entry_ok"] for x in rows) == entries
            and sum(x["metrics"][H[0]]["outside_verified"] for x in rows)
            == ref.get("entry_opposite_outside_frozen_limit", 0),
            "entry reconciliation",
        )
        for h in H:
            items = [x["metrics"][h] for x in rows]
            subsets = {
                "overlap": sum(y.get("proxy_pairs", 0) for y in items),
                "inside": sum(y["inside_paired"] for y in items),
                "funded": sum(y["nominal_pairs"] for y in items),
                "common": sum(
                    all(x["metrics"][t].get("proxy_pairs") for t in H) for x in rows
                ),
            }
            result = Counter(
                five_entry_all=entries,
                five_pairs_all=n,
                five_exit_missing_all=ref["exit_missing"],
            )
            for key, size in subsets.items():
                lo, hi = bounds(entries, n, size)
                result[f"five_{key}_min"] = lo
                result[f"five_{key}_max"] = hi
            yield rows[0]["dims"], h, result


def group(rows, outcomes):
    sums = defaultdict(Counter)
    for x in rows:
        m, b, s, phase = x["dims"]
        check(
            (m, b) in BOARDS
            and s in ("buy", "sell")
            and phase in ("am", "pm")
            and x["cell"] in CELLS
            and x["clock"] in CLOCKS
            and x["limit"] in LIMITS
            and x["ns"] in rule.TIMES
            and type(x["direct"]) is bool,
            "closed dimensions",
        )
        common = all(x["metrics"][h].get("proxy_pairs") for h in H)
        for h in H:
            c = x["metrics"][h]
            groups = [
                ("all",),
                ("side", s),
                ("session", m, b, s, phase),
                ("market", m, s),
                ("path", "fixed" if x["direct"] else "compatible"),
                ("clock", x["clock"]),
                ("limit", s, x["limit"], str(c["funded"])),
                ("liquidity", x["cell"]),
                ("start", str(x["ns"]), x["cell"]),
            ]
            if common:
                groups.extend(
                    [("common",), ("common_side", s), ("common_liquidity", x["cell"])]
                )
            for key in groups:
                sums[key, h].update(c)
    for dims, h, bounds_ in reference_bounds(rows, outcomes):
        m, b, s, phase = dims
        for key in [
            ("all",),
            ("side", s),
            ("session", m, b, s, phase),
            ("market", m, s),
        ]:
            sums[key, h].update(bounds_)
    return sums


def summarize(totals, by_day):
    concentrations = []
    for k in ("intents", "gross_fen"):
        values = [c[k] for c in by_day.values()]
        n = sum(values)
        concentrations.append(
            {
                "field": k,
                "maximum": max(values),
                "total": n,
                "max_share": max(values) / n if n else None,
                "hhi": sum(v * v for v in values) / n**2 if n else None,
            }
        )
    rows = []
    for (key, h), c in sorted(totals.items()):
        check(
            set(c) <= set(COUNT_FIELDS + MEASURES)
            and sum(c[k] for k in LIMITS) == c["intents"]
            and c["proxy_pairs"] + c["missing_pair"] == c["intents"],
            "metric inventory",
        )
        rows.append(
            {
                "slice": list(key),
                "h": h,
                "counts": [c[k] for k in COUNT_FIELDS],
                "amounts": [c.get(k) for k in MEASURES],
            }
        )
    return {
        "count_fields": COUNT_FIELDS,
        "amount_fields": MEASURES,
        "rows": rows,
        "concentrations": concentrations,
        "zero_days": sum(not x["intents"] for x in by_day.values()),
        "strict_fills": None,
        "actual_unclosed": None,
        "terminal_value": None,
        "account_net": None,
        "eligible": False,
    }
