"""Audit sealed aggregate claims and the emitted development intent population."""

import argparse
import json
import subprocess
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
from itertools import product
from pathlib import Path

ROOT = Path("/tmp/wenjie-t0ia-factor-w14")
PROBE = Path("/tmp/audit-probe-t0-index-alpha-20261226-r6")
EXEC = Path("/tmp/wenjie-t0ia-exec-w15")
JOIN = Path("/tmp/wenjie-t0ia-join-w17")
OLD = Path("/tmp/wenjie-t0ia-join-w15")
REVISIONS = {
    "capacity": "55b8ce2739e333fd2820f07877f98047f14b30f0",
    "ledger": "60559528348eac4616c9d89c1d15ef3dfa596e02",
    "code": "4e3ce11cc879919762f9009cc6c8b2a767452817",
}
PINS = {
    "gate.json": "b489f09aeb51f2d887780f929a6ab6919f28d3762239a9fa0584c9a26442d1f5",
    "wenjie_idio_wakeup_ex0930.json": "a5b5daf2a4fe1f9431e23c704c9ce2e9efc4b58c7056d02aa5eef4b8bbeb5b1e",
    "wenjie_strict_causal_v4.json": "6137a92ae3a9970185fdd7033896b4334a86c33e76aac7350746887c13525d39",
    "wenjie_empirical.json": "4e706e40b343875e7dad7044ec5103b098fa4d268cd7129bd7950cedcd5cfa53",
    "availability.json": "a1fdbcec2c850ca87c6c17bab675e315a76102abeef04518d4be0d1d0b2e0556",
    "daily.json": "47a95f7bfaf6fe44e85c5b145cb329383335e83d59f2b79eb5d1050c35a47691",
    "summary.json": "83481c83036ffb73492b40e62a33ff80b096c4ee8680b8ea068944b6cdec5df2",
    "audit.json": "b8856151dc1a09eddaa2c230f88dcbe56d7b1c898c12266adc181da2a04708b0",
}
REVIEW = "3c469edb033056ee52e47c39f48039adba40a9beb0d9f5b28929d1475deec8b6"
MARKETS = ("XSHE", "XSHG")
SOURCES = ("range", "dictionary", "seed", "sdk")
DROP = "2024-09-30"
SIDES = ("buy", "sell")
PHASES = ("morning", "pre_lunch", "afternoon")
GROUPS = tuple("/".join(k) for k in product(PHASES, MARKETS, SIDES))


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def pct(value):
    """Hundredths of a bp, exact on the published two-decimal grid."""
    raw = Decimal(str(value)) * 100
    check(raw == int(raw), "precision")
    return int(raw)


def possibilities(x):
    """Inclusive rounding bounds. Do not assume a rule for half ties."""
    n = x["n_days"]

    def counts(k):
        center = pct(x[k + "_per_day"]) * n
        return range(max(0, (center - 5 * n + 99) // 100), (center + 5 * n) // 100 + 1)

    b, s, m = (
        pct(x[k])
        for k in ("buy_mid_gross_bp", "sell_mid_gross_bp", "mid_gross_bp_trade")
    )
    cases = []
    for i, j in product(counts("buy"), counts("sell")):
        if i + j in counts("stocks") and i + j > 0:
            # Each reported mean can move half a unit in either direction.
            compatible = abs(i * b + j * s - (i + j) * m) <= i + j
            cases.append(
                {"buy": i, "sell": j, "total": i + j, "pooled_compatible": compatible}
            )
    return cases


def claims(doc, digest):
    normalized, out = {}, {}
    for n, key in ((20, "all_20d"), (19, "ex_0930_19d")):
        row = doc[key]
        check(row["n_days"] == n, "sample")
        target = dict(row)
        if n == 20:
            target.pop("acct_maker1leg_median_bp_day")
        for m, value in target.pop("by_mkt_maker1leg_net_bp_trade").items():
            target[m.lower() + "_maker1leg_net_bp_trade"] = value
        normalized[key if n == 20 else "ex_2024_09_30_19d"] = target
        taker = pct(row["taker_full_sweep_net_bp_trade"])
        out[key] = {
            "reported_only": row,
            "possible_counts_if_calendar_means": possibilities(row),
            "implied_total_drag_bp": (pct(row["mid_gross_bp_trade"]) - taker) / 100,
            "hypothetical_one_leg_credit_bp": (
                pct(row["maker1leg_full_sweep_net_bp_trade"]) - taker
            )
            / 100,
        }
    check(digest(normalized) == REVIEW, "reviewed aggregate")
    pairs = product(*(v["possible_counts_if_calendar_means"] for v in out.values()))
    out["omitted_day_if_nested_pooled"] = sorted(
        {
            (a["buy"] - b["buy"], a["sell"] - b["sell"], a["total"] - b["total"])
            for a, b in pairs
            if a["pooled_compatible"] and b["pooled_compatible"]
        }
    )
    return out


def neighbor(days, calendar):
    check(len(days) == len(set(days)) == 20 and DROP in days, "neighbor size")
    check(
        days == sorted(days)
        and all(
            d in calendar and date.fromisoformat(d).isoformat() == d <= "2025-09-30"
            for d in days
        ),
        "neighbor calendar",
    )
    return [d for d in days if d != DROP]


def panel_metadata(read, calendar):
    meta = read(EXEC / "availability.json", PINS["availability.json"])
    check(
        meta["availability_only"]
        and meta["daily_sha256"] == PINS["daily.json"]
        and meta["calendar"]["sha256"] == calendar,
        "panel reference",
    )
    records = read(EXEC / "daily.json", PINS["daily.json"])
    x = read(PROBE / "wenjie_empirical.json", PINS["wenjie_empirical.json"])
    tags = x["part_c_snap_v4_tags"]
    key, market = tags["t0fp_date"], tags["t0fp_market"]
    check(
        key == "2024-07-01"
        and market == "XSHE"
        and tags["t0fp_panel_schema"] == "snap_v4_448b"
        and tags["t0fp_binary_sha256"] == records[market][key]["binary"]
        and tags["t0fp_identity"] == meta["ledger_refs"][market]["identity"],
        "observed tag",
    )
    return records, meta["ledger_refs"]


def fee_check(side, gross, upper):
    """W16 request sensitivity only. No sale proceeds without a sale."""
    buy = side == "buy"
    check(side in SIDES and 0 < gross <= upper, "request")
    opening = (gross * (9 if buy else 59) + 99999) // 100000
    closing = ((gross * 59 if buy else upper * 9) + 99999) // 100000
    reserve = 0 if buy else upper + closing
    return {
        "open_fee_fen": opening,
        "close_fee_scenario_fen": closing,
        "sell_cover_fen": reserve,
        "gross_fen": gross,
        "cash_need_fen": gross + opening if buy else reserve - gross + opening,
    }


def verify_modules():
    dirs = {}
    for name, pin in REVISIONS.items():
        repo = (JOIN if name == "code" else OLD) / name

        def git(*args, cwd=repo):
            return subprocess.check_output(
                ["git", "-C", str(cwd), *args], text=True
            ).strip()

        check(
            git("rev-parse", "HEAD") == pin and not git("status", "--porcelain"),
            "source",
        )
        dirs[name] = repo
    from research.t0_index_alpha.join.relay_stress import __main__ as stress
    from research.t0_index_alpha.ledger import run

    from research.t0_index_alpha import capacity

    for name, module in zip(("capacity", "ledger", "code"), (capacity, run, stress)):
        check(Path(module.__file__).resolve().is_relative_to(dirs[name]), "module path")
    return stress, run


def old_day(day, rows, tables, signed, pressure, demand):
    firsts, flow = pressure.split(rows)
    check(flow == signed["signals"], "W17 split")
    detail = {g: dict(c) for g, c in flow.items()}
    times, stocks, by_board = defaultdict(set), defaultdict(set), defaultdict(Counter)
    for r in rows:
        phase = demand.window(r.ns)
        if phase == "outside":
            continue
        key = f"{phase}/{r.exchange}/{r.side}"
        times[key].add(r.ns)
        stocks[key].add(r.code)
        try:
            pair = demand.cap._exchange_stock((r.exchange, r.code), day)
        except ValueError:
            by_board[key]["invalid"] += 1
            continue
        by_board[key][demand.cap._board(pair)] += 1
        for version, table in tables.items():
            if demand.status(table, pair) == "positive":
                k = version + "_positive_raw"
                detail[key][k] = detail[key].get(k, 0) + 1
    for key, c in detail.items():
        c.update(stock_days=len(stocks[key]), distinct_time_days=len(times[key]))
        for b, count in by_board[key].items():
            c["raw_board_" + b] = count
    for phase, first in zip(PHASES, firsts, strict=True):
        for r in first:
            key = f"{phase}/{r.exchange}/{r.side}"
            c = detail[key]
            for k, flag in [
                ("claimed_1s", r.available == r.ns - 10**9),
                ("later_exit_field", r.exit_ns > r.ns),
            ]:
                c[k] = c.get(k, 0) + int(flag)
    versions = {}
    for name, table in tables.items():
        _, orders, coverage = pressure.prepare(day, firsts, table)
        check(coverage == signed["sources"][name]["coverage"], "version coverage")
        sensitivity = defaultdict(Counter)
        for batch in orders:
            for order in batch:
                t, q = order.terms, order.qty
                amount = fee_check(t.side, q * t.limit_fen, q * t.upper_fen)
                check(
                    demand.funds(t, q)
                    == (
                        amount["cash_need_fen"],
                        amount["sell_cover_fen"],
                        amount["open_fee_fen"] + amount["close_fee_scenario_fen"],
                    ),
                    "funding",
                )
                g = f"{PHASES[order.phase]}/{t.stock[0]}/{t.side}"
                sensitivity[g].update(amount)
        versions[name] = {
            "available": table is not None,
            "coverage": coverage,
            "independent_requests_only": dict(sensitivity),
        }
    return {"counts": detail, "versions": versions}


def summarize(days, records, metadata):
    flow = {
        g: Counter(raw=0, first=0, zero_raw_days=0, zero_first_days=0) for g in GROUPS
    }
    versions, panels = {}, {}
    for day in days:
        for g, dst in flow.items():
            c = records[day]["counts"].get(g, {})
            dst.update(c)
            dst["zero_raw_days"] += not c.get("raw")
            dst["zero_first_days"] += not c.get("first")
    for v in SOURCES:
        available, cov, costs = [], defaultdict(Counter), defaultdict(Counter)
        for day in days:
            record = records[day]["versions"][v]
            if record["available"]:
                available.append(day)
            for key, val in record["coverage"].items():
                cov[key].update(val)
            for key, val in record["independent_requests_only"].items():
                costs[key].update(val)
        versions[v] = {
            "days": available,
            "coverage": dict(cov),
            "independent_requests_only": dict(costs),
        }
    for m in MARKETS:
        metrics = [metadata[m][d]["metrics"] for d in days]
        panels[m] = {
            k: sum(row[k] for row in metrics)
            for k in (
                "panel_rows",
                "next_snap_found_count",
                "source_receive_time",
                "source_time_basis",
                "all40",
                "decision_at_ns",
                "max_feature_available_at_ns",
            )
        }
    return {
        "calendar": days,
        "emitted": flow,
        "versions": versions,
        "exec_metadata_only": panels,
    }


def gate_context(summary, gate):
    check(
        summary["pins"] == dict(gate["pins"], gate_sha=PINS["gate.json"]), "gate chain"
    )
    return gate["pins"]


def bind_days(stress, run, summary):
    prior = stress.weights.projection.PREV
    check(len(prior) == 308 and max(prior) <= date(2025, 9, 30), "development")
    old, signed = stress.history()
    pins = gate_context(
        summary, stress.read(JOIN / "results" / "gate.json", PINS["gate.json"])
    )
    check(
        pins["revisions"] == REVISIONS
        and pins["weight_pins"]
        == run.digest(
            [stress.weights.RANGES, stress.weights.SDK, stress.weights.COUNTS]
        )
        and pins["calendar"] == stress.weights.CALENDAR
        and summary["result"]["original_days_sha"] == signed["days_sha"],
        "anchor",
    )
    results = {}
    for day, previous in prior.items():
        key = str(day)
        check(previous < day, "prior")
        record = stress.read(JOIN / "results" / "daily" / f"{key}.json")
        check(
            record["pins"]
            == {
                "pins": pins,
                "date": key,
                "prior": str(previous),
                "original_sha": run.digest(old[key]),
            },
            "W17 day",
        )
        results[key] = record["result"]
    check(run.digest(results) == summary["result"]["days_sha"], "W17 history")
    return results


def stage(mode):
    stress, run = verify_modules()
    from research.t0_index_alpha.join.relay_stress import pressure

    read = stress.read
    root = ROOT / "evidence"
    root.mkdir(exist_ok=True)
    identity = {
        "source": sha256(Path(__file__).read_bytes()).hexdigest(),
        "inputs": PINS,
        "revisions": REVISIONS,
        "review": REVIEW,
    }
    if mode != "gate":
        check(read(root / "gate.json")["identity"] == identity, "gate revision")
    if mode == "resume":
        check((root / "audit.json").is_file(), "audit absent")
    read(JOIN / "results" / "audit.json", PINS["audit.json"])
    summary = read(JOIN / "results" / "summary.json", PINS["summary.json"])
    signed = bind_days(stress, run, summary)
    a, b, c = [
        read(PROBE / k, PINS[k])
        for k in (
            "wenjie_idio_wakeup_ex0930.json",
            "wenjie_strict_causal_v4.json",
            "wenjie_empirical.json",
        )
    ]
    check(
        "days" not in a["all_20d"] and "days" not in a["ex_0930_19d"],
        "reassess calendar",
    )
    reported = claims(a, run.digest)
    vector = b["days"]
    reduced = neighbor(vector, signed)
    meta, refs = panel_metadata(read, stress.weights.CALENDAR)
    tables, coverage = stress.weights.archive()
    check(
        coverage == summary["result"]["coverage"] and set(tables) == set(SOURCES),
        "archive",
    )
    bundles = {}

    def inspect(market, bundle):
        bundles[market] = stress.bundle_flow(market, bundle)

    ideas = stress.sealed.collect(inspect)
    check(
        bundles == summary["result"]["bundles"] and set(ideas) == set(signed), "folds"
    )
    gate = vector[:3]
    selected = gate if mode == "gate" else vector
    records = {}
    for day in selected:
        when = date.fromisoformat(day)
        prior = str(stress.weights.projection.PREV[when])
        row = old_day(
            when,
            ideas[day],
            {k: v.get(prior) for k, v in tables.items()},
            signed[day],
            pressure,
            stress.demand,
        )
        path = root / f"{day}.json"
        if mode == "resume" or (mode == "audit" and day in gate):
            check(path.is_file(), "missing checkpoint")
        pins = dict(identity, date=day, prior=prior, expected=run.digest(row))
        stored = stress.checkpoint(path, pins, lambda row=row: row)
        check(stored == row, "day replay")
        records[day] = stored
    full = defaultdict(Counter)
    for record in signed.values():
        for g, counts in record["signals"].items():
            full[g].update(counts)
    for doc in bundles.values():
        for key, counts in doc["by_segment"].items():
            check(full[key]["raw"] == counts.get("index", 0), "population")
    result = {
        "identity": identity,
        "w17_all_emitted": bundles,
        "w17_index_308": dict(full),
        "w17_versions": coverage,
        "probe_arithmetic": reported,
        "formal_days": 0,
        "only_observed_sample_tag": c["part_c_snap_v4_tags"],
        "catalog": refs,
        "input_panel_reads": 0,
        "trading_eligible": False,
        "new_trials": 0,
        "probe_replay": "blocked_missing_producer_and_input_binding",
        "unidentified": [
            "date_vector",
            "pool",
            "residual",
            "trigger_and_tie_order",
            "spread_operator",
            "original_denominator",
            "future_selection",
            "entry_clock",
            "exit_horizon",
            "exit_missing",
            "unclosed",
            "taker_fees",
            "maker_queue",
            "buyback_reserve",
            "paired_intersection",
        ],
        "conditional_neighbor_only": summarize(selected, records, meta),
        "daily_sha256": run.digest(records),
    }
    if mode != "gate":
        first = read(root / "gate.json")
        check(
            first["daily_sha256"] == run.digest({d: records[d] for d in gate}),
            "gate reuse",
        )
        result["conditional_neighbor_ex0930_only"] = summarize(reduced, records, meta)
    path = root / ("gate.json" if mode == "gate" else "audit.json")
    if not path.exists():
        run.publish(path, result)
    check(run.digest(read(path)) == run.digest(result), "result replay")
    print(
        json.dumps(
            {
                "mode": mode,
                "sha256": sha256(path.read_bytes()).hexdigest(),
                "days": len(records),
                "probe_replay": result["probe_replay"],
            }
        )
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("gate", "audit", "resume"))
    stage(cli.parse_args().mode)
