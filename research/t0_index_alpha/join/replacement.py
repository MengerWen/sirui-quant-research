"""One pass through four signed days. Board and CSI2000 venue experiments stay separate."""

import math
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from research.t0_index_alpha import capacity as cap
from research.t0_index_alpha.capacity import inventory, prior, valuation
from research.t0_index_alpha.ledger import account, run

from . import agreement_feed as feed
from . import score_accounts as sa
from . import score_feed as sf
from .extension import attribution, compare
from .reconcile import read, require

RULES = ("board", "venue")
NAMES = tuple(f"{rule}_{a}" for rule in RULES for a in "DMT") + ("proxy_D",)
LABEL = dict(
    sa.LABEL,
    experiment="score-v1-board-and-prior-index-venue-v1",
    formal_days=0,
    approval_full=False,
    original_revision="305adb2654cceff868eed57108dac061fd320843",
    original_rule_exact=False,
    original_D=None,
    index_return=None,
    futures_return=None,
    original_gaps=[
        "observed",
        "executable",
        "retirement",
        "factor",
        "historical_capacity",
        "intraday_risk_checks",
        "base_rebalance",
        "equal_weight_base",
        "IM",
        "original_execution",
        "availability",
    ],
    legacy_decision="09:35:00",
    diagnostic_decision="09:35:05",
    exit="11:20:00",
    venue_rule="positive_prior_weight_positive_previous_close_native_or_common_XSHE_ceil_2_5_reserved_no_refill",
    board_rule="score_v1_common_by_board_with_refill",
    cash_cap_pct=3,
    tick_model="one adverse cent per filled share per leg, unchanged fills and recorded fees",
    new_score_trials=0,
)


def members(d, root):
    source = prior.load_for_join(root, d, inventory.TARGETS[d])
    codes = set()
    for stock, weight in source["raw_weights"].items():
        cap._exchange_stock(stock, d)
        if stock[0] == "XSHE" and Decimal(weight) > 0:
            codes.add(stock[1])
    require(codes, "empty membership")
    return codes, {
        "asof": source["asof"].isoformat(),
        "target_sha256": inventory.TARGETS[d],
        "weight_sha256": source["weight_sha256"],
        "positive_xshe": len(codes),
        "codes_sha256": run.digest(sorted(codes)),
    }


def references(src, d):
    ref = valuation.load_reference(
        src.valuation_root, d, src.pins(d.isoformat())["reference"]
    )
    return {
        r["code"]
        for r in ref["rows"]
        if type(r["prev_close_fen"]) is int and r["prev_close_fen"] > 0
    }


def selection(rows, constituents, usable, refs):
    native, coverage = sf.pools(rows)
    common = native["D"] & native["T"]
    eligible = constituents.intersection(usable, refs)
    pools = {
        f"{rule}_{a}": common if rule == "board" else common & eligible
        for rule in RULES
        for a in "DMT"
    }
    pools["proxy_D"] = native["D"] & eligible
    require(all(pools.values()), "unavailable D/T comparison or membership")
    order, stats = sf.order(rows, pools["proxy_D"], "D", "")
    info = {
        "coverage": coverage,
        "native_D": len(native["D"]),
        "common": len(common),
        "off_roster": len(constituents.difference(usable)),
        "no_reference": len(constituents.intersection(usable) - eligible),
        "positive_with_reference": len(eligible),
        "venue_common": len(pools["venue_D"]),
        "proxy_D": stats,
        "proxy_head_lines_sha256": sha256(
            "\n".join(order[: stats["head"]]).encode()
        ).hexdigest(),
        "proxy_top5_lines_sha256": sha256(
            "\n".join(order[: stats["slots"]]).encode()
        ).hexdigest(),
    }
    return pools, info


def ranking(rows, pool, name, quotes):
    scope = ("00", "30") if name.startswith("board_") else ("",)
    if name.endswith("_M"):
        return compare.ranking(rows, pool, "H", quotes, scope=scope)
    return sf.ranking(rows, pool, name[-1], quotes, scope=scope)


def venue_evidence(stats, top):
    require(
        len(top) == stats["slots"] and run.digest(top) == stats["top5_sha256"],
        "top order",
    )
    return {
        "eligible": stats["pool"],
        "head": stats["head"],
        "total": stats["slots"],
        "pool_sha256": stats["pool_sha256"],
        "ranking_sha256": stats["order_sha256"],
        "head_sha256": stats["head_sha256"],
        "top5_sha256": stats["top5_sha256"],
        "order_sha256": sha256("\n".join(top).encode()).hexdigest(),
    }


def collapse(pools, states):
    # A native D sleeve can share an identical continuous path only up to divergence.
    if pools["proxy_D"] == pools["venue_D"] and states["venue_D"] == states["proxy_D"]:
        return {k: v for k, v in pools.items() if k != "proxy_D"}, {
            "proxy_D": "venue_D"
        }
    return pools, {}


def by_leg(acct, start):
    """Integer 1e-7 yuan, dated by opening ticket, including overnight mark changes."""
    cash = Counter()
    ticks = Counter()
    shares = Counter(start["shares"])
    delta = prints = 0
    for sign, state in ((-1, start), (1, acct["state"])):
        for leg, v in state["legs"].items():
            cash[leg] += (
                sign
                * v["remaining_shares"]
                * round(100 * state["marks"][v["code"]])
                * 100000
            )
    for o in acct["orders"]:
        if o["reject"]:
            continue
        leg = o["leg_id"]
        sign = -1 if o["kind"] == "open" else 1
        fills = o["report"]["fills"]
        gross = sum(p["qty"] * p["cents"] for p in fills)
        fees = gross * (9 if sign == -1 else 59)
        require(
            o["side"] == ("buy" if sign == -1 else "sell")
            and o["confirmed_qty"]
            == sum(p["qty"] for p in fills)
            == o["qty"] - o["cancelled"]
            and gross == round(o["gross"] * 100)
            and fees == o["fee_1e7"] == sum(p["fee_1e7"] for p in fills)
            and all(
                p["ack_ns"] >= p["received_ns"] + 50000000
                and sign * (p["cents"] - round(o["limit"] * 100)) >= 0
                for p in fills
            ),
            "print identity",
        )
        prints += len(fills)
        shares[o["code"]] -= sign * o["confirmed_qty"]
        delta += sign * gross * 100000 - fees
        cash[leg] += sign * gross * 100000 - fees
        ticks[o["kind"]] += o["confirmed_qty"]
    require(
        shares == Counter(acct["state"]["shares"])
        and abs(acct["state"]["free"] - start["free"] - delta / 1e7) < 1e-6,
        "stock or cash conservation",
    )
    return cash, dict(ticks), prints


def losses(plan):
    """Observable share constraints. Old/depth are overlapping ceilings, not additive."""
    result = {}
    for tier in ("head", "tail"):
        selected = [r for r in plan["ranking"].values() if r["tier"] == tier]
        known = [r for r in selected if "depth" in r]
        result[tier] = {
            "selected": len(selected),
            "reasons": dict(Counter(r["reject"] for r in selected if r["reject"])),
            "unknown_joint_caps": len(selected) - len(known),
            "depth_above_old_fen": sum(
                max(0, r["depth"] - r["old"]) * r["limit_fen"] for r in known
            ),
            "old_above_depth_fen": sum(
                max(0, r["old"] - r["depth"]) * r["limit_fen"] for r in known
            ),
            "lot_fen": sum(
                (min(r["old"], r["depth"]) - r["maximum"]) * r["limit_fen"]
                for r in known
            ),
            "capacity_above_allocation_fen": sum(
                (r["maximum"] - r.get("planned", 0)) * r["limit_fen"] for r in known
            ),
            "allocated_fen": next((r["tier_budget_fen"] for r in selected), 0),
            "frozen_fen": sum(r.get("frozen_fen", 0) for r in selected),
        }
    return result


def cohort(a, b, left, right):
    # A slot belongs to its opening date even if only the repair trades today.
    result = {}
    for name, keys in (("common", a & b), ("incoming", a - b), ("displaced", b - a)):
        result[name] = {
            "left_1e7": sum(left[k] for k in keys),
            "right_1e7": sum(right[k] for k in keys),
        }
    require(set(left) <= a and set(right) <= b, "missing origin")
    return result


def attribution_day(doc, states, origins):
    accounts = doc["accounts"]
    plans = doc["cuts"][0]["plans"]
    off = accounts["off"]["metrics"]
    summaries = {"off": off}
    ledgers = {"off": Counter()}
    active_keys = {}
    today = {}
    for name in NAMES:
        physical = doc["aliases"].get(name, name)
        a = accounts[physical]
        plan = plans[physical]
        groups = attribution.detail(doc, physical, states[name], origins[name], off)
        ledgers[name], ticks, prints = by_leg(a, states[name])
        require(
            sum(ledgers[name].values())
            == sum(g["pnl_1e7"] for t in groups.values() for g in t.values()),
            "by-leg PnL",
        )

        today[name] = {c for c, r in plan["ranking"].items() if r["tier"] != "outside"}
        for c in today[name]:
            key = f"{off['date']}/{feed.CUTS[0]}/open/XSHE/{c}/buy"
            origins[name][key] = plan["ranking"][c]["tier"]
        active_keys[name] = set(origins[name])
        summaries[name] = dict(
            a["metrics"],
            free=a["state"]["free"],
            groups=groups,
            loss=losses(plan),
            budget=plan["budget"],
            boards=plan["boards"],
            tick_cost_fen=ticks,
            prints=prints,
            increment_after_tick_rmb=sum(ledgers[name].values()) / 1e7
            - sum(ticks.values()) / 100,
            state_sha256=run.digest(a["state"]),
            orders_sha256=run.digest(a["orders"]),
        )
    comparisons = {}

    def difference(x, y):
        key = x + "-" + y
        bridge = sa.bridge(summaries[x], summaries[y])
        exact = sum(ledgers[x].values()) - sum(ledgers[y].values())
        require(abs(bridge["net_rmb"] - exact / 1e7) < 1e-6, "net PnL")
        tick = sum(summaries[x].get("tick_cost_fen", {}).values()) - sum(
            summaries[y].get("tick_cost_fen", {}).values()
        )
        rounded = round(Decimal(exact) / 100000)
        bridge["rounding_fen"] += rounded - bridge["net_fen"]
        bridge["net_fen"] = rounded
        bridge["capital_effect_fen"] = rounded - bridge["return_effect_fen"]
        bridge.update(
            net_1e7=exact,
            tick_diff_fen=tick,
            after_tick_fixed_bp=(exact / 1e7 - tick / 100) / 10000,
        )
        if y != "off":
            a, b = today[x], today[y]
            bridge.update(
                shared=len(a & b),
                incoming=len(a - b),
                displaced=len(b - a),
                attribution=cohort(
                    active_keys[x], active_keys[y], ledgers[x], ledgers[y]
                ),
            )
        comparisons[key] = bridge
        return exact

    for name in NAMES:
        difference(name, "off")
    gap = difference("venue_D", "proxy_D")
    rule_gap = difference("board_D", "venue_D")
    heads = {}
    for rule in RULES:
        d, m, t = (rule + "_" + x for x in "DMT")
        h = compare.head_diff(off["date"], plans[d], plans[m])
        heads[rule] = dict(h, differences=len(h["differences"]))
        selection_gap = gap if rule == "venue" else difference(d, "proxy_D")
        require(
            selection_gap == gap + (rule_gap if rule == "board" else 0), "pool bridge"
        )
        td = difference(t, d)
        require(td == difference(t, m) + difference(m, d), "tail bridge")
        require(difference(t, "proxy_D") == td + selection_gap, "replacement bridge")
        require(
            comparisons[t + "-off"]["net_1e7"]
            == td + comparisons[d + "-off"]["net_1e7"],
            "off bridge",
        )
        comparisons[t + "-original_D"] = None
    return summaries, comparisons, heads


def totals(days):
    result = {}
    for key in days[0]["comparisons"]:
        items = [d["comparisons"][key] for d in days]
        if any(x is None for x in items):
            result[key] = None
            continue
        net = sum(x["net_1e7"] for x in items)
        raw = net / 1e7
        result[key] = dict(
            days=len(items),
            net_1e7=net,
            net_rmb=raw,
            fixed_bp=raw / 10000,
            mean_rmb=raw / len(items),
            mean_fixed_bp=raw / 10000 / len(items),
            after_tick_fixed_bp=math.fsum(x["after_tick_fixed_bp"] for x in items),
            **{
                k: math.fsum(x[k] for x in items)
                for k in (
                    "external_flow_diff_rmb",
                    "return_effect_rmb",
                    "capital_effect_rmb",
                    "return_diff_bp",
                )
            },
        )
    return result


def replay(
    inputs,
    root,
    engine,
    *,
    seal,
    injected=None,
    synthetic_members=None,
    resume_only=False,
):
    src = inputs.market
    api = sf.readers(inputs, injected)
    require((synthetic_members is not None) == src.synthetic, "membership mode")
    require(
        tuple(seal["days"]) == feed.DAYS and seal["synthetic"] is src.synthetic,
        "sealed mode",
    )
    root = Path(root).resolve()
    require(
        not any(
            root.is_relative_to(p.resolve())
            for p in (
                src.valuation_root,
                src.roster_root,
                src.feed_root,
                inputs.usable_root,
                inputs.score_root,
            )
        ),
        "read-only",
    )
    if not resume_only:
        root.mkdir(parents=True, exist_ok=True)
    init, seed = feed.initialize(src)
    states = {name: account.initial(seed) for name in ("off", *NAMES)}
    origins = {name: {} for name in NAMES}
    version = sa.revision(api, engine)
    previous = src.initial_sha256
    chain = run.digest([LABEL, previous, version, seal])
    days = []
    computed = []
    for d in valuation.DECISIONS:
        day = d.isoformat()
        verified = sf.verify(inputs, api, d, init)
        rows, sources = sf.load_scores(inputs, day, verified[1])
        if src.synthetic:
            codes = synthetic_members[day]
            source = {"codes_sha256": run.digest(sorted(codes))}
        else:
            codes, source = members(d, Path(seal["prior_root"]))
        pools, info = selection(rows, codes, verified[1], references(src, d))
        if not src.synthetic:
            require(
                seal["days"][day]["joined"]
                == run.digest(
                    [verified[-1], source, info, sources, inputs.score_pins[day]]
                ),
                "gate source",
            )
        pools, aliases = collapse(pools, states)
        pins = [
            src.pins(day),
            inputs.score_pins[day],
            inputs.usable_pins[day],
            inputs.pair_pins[day],
        ]
        identity = run.digest([chain, day, pins, verified[-1], source, aliases])
        path = root / (day + ".json")
        if not path.exists():
            require(not resume_only, "missing checkpoint")
            accounts, cuts, trace, expected = sa.settle(
                src,
                api,
                engine,
                d,
                states,
                init,
                seed,
                previous,
                verified,
                rows,
                pools,
                ranking,
                reserved={name for name in pools if not name.startswith("board_")},
            )
            if not src.synthetic:
                for key, name in (
                    ("D", "proxy_D"),
                    ("common_D", "venue_D"),
                    ("common_T", "venue_T"),
                ):
                    plan = cuts[0]["plans"][aliases.get(name, name)]
                    orders = plan["ranking"]
                    top = sorted(
                        (c for c, r in orders.items() if r["tier"] != "outside"),
                        key=lambda c: orders[c]["rank"],
                    )
                    require(
                        venue_evidence(plan["boards"][""], top)
                        == seal["days"][day]["frozen"][key],
                        "frozen account ranking",
                    )
            base = accounts["off"]["state"]
            require(
                round(base["nav"] * 100) == expected
                and base["shares"] == seed.shares
                and base["free"] == seed.cash,
                "off control",
            )
            if not src.synthetic:
                require(
                    expected == seal["days"][day]["off_nav_fen"], "external off control"
                )
            doc = dict(
                accounts=accounts,
                cuts=cuts,
                updates=trace,
                aliases=aliases,
                identity=identity,
                origins=origins,
                pins=pins,
                scores=rows,
                sources=sources,
                synthetic=src.synthetic,
                **LABEL,
            )
            summaries, comparisons, heads = attribution_day(doc, states, origins)
            summary = {
                "date": day,
                "aliases": aliases,
                "accounts": summaries,
                "comparisons": comparisons,
                "heads": heads,
                "membership": source,
                "selection": info,
                "off_nav_fen": expected,
            }
            for key, val in comparisons.items():
                if val is not None:
                    val["cumulative_1e7"] = val["net_1e7"] + (
                        days[-1]["comparisons"][key]["cumulative_1e7"] if days else 0
                    )
            doc.update(summary=summary)
            run.publish(path, doc)
            computed.append(day)
        doc = read(path)
        require(
            doc["identity"] == identity
            and doc["summary"]["date"] == day
            and doc["aliases"] == aliases,
            "checkpoint mismatch",
        )
        chain = run.digest(doc)
        previous = src.pins(day)["end"]
        states = {k: doc["accounts"][aliases.get(k, k)]["state"] for k in states}
        origins = doc["origins"]
        days.append(dict(doc["summary"], sha256=chain))
    result = dict(
        LABEL,
        version=version,
        seal_sha256=run.digest(seal),
        synthetic=src.synthetic,
        initial_sha256=src.initial_sha256,
        days=days,
        totals=totals(days),
    )
    out = root / "receipt.json"
    if out.exists() or resume_only:
        require(read(out) == result, "receipt mismatch")
    else:
        run.publish(out, result)
    return result, computed
