"""Signed W17 day chain -> immutable orders -> conditional attribution only."""

import argparse
import json
from pathlib import Path
from time import perf_counter

import numpy as np
from research.t0_index_alpha.join.reconcile import read

from . import intent_attribution as old
from . import reserve
from . import reserve_results as reporting
from .grid_run import commit, run, sha
from .reserve import ARMS, check, freeze, prev

ROOT = Path("/tmp/wenjie-t0ia-factor-w18")
OUT = ROOT / "outputs"
INPUT = "97c3b23726507de82fce7a9e5cb72bd1b86b7d80514a5062808af56841e6cf25"
SIGNATURE = "2a6b0480f90ff869fdb8b64f9c4474890fadea9d2b4474153866b250a578c571"


def register():
    payload = (ROOT / "inputs.json").read_bytes()
    check(sha(payload) == INPUT, "input manifest")
    x = json.loads(payload)
    days = sorted(x["chain"])
    check(
        len(days) == 104
        and days == sorted(x["w16"])
        and all(old.parent.old.dev(d) == d for d in days)
        and x["gate"] == [days[i] for i in old.parent.old.GATE],
        "scope",
    )
    repo = ROOT / "factor"
    rev = old.git(repo)
    stress, ledger = old.parent.old.prev.verify_modules()
    execution = old.parent.ROOT / "execution"
    check(
        stress.read is read and ledger is run and old.git(execution) == old.parent.EXEC,
        "dependencies",
    )
    paths = {prev.hz: execution, prev.hz.schema: old.parent.old.prev.JOIN / "code"}
    scripts = {}
    for mod in (
        old,
        prev,
        old.signed,
        old.parent,
        old.parent.cells,
        old.parent.old,
        old.parent.old.rule,
        prev.hz,
        prev.hz.schema,
    ):
        f = Path(mod.__file__).resolve()
        h = sha(f.read_bytes())
        check(
            f.is_relative_to(paths.get(mod, repo)) and h == x["scripts"][f.name],
            "source",
        )
        scripts[f.name] = h
    for file in (__file__, reserve.__file__, reporting.__file__):
        f = Path(file).resolve()
        check(f.is_relative_to(repo), "import")
        scripts[f.name] = sha(f.read_bytes())
    protocol = commit(
        OUT / "protocol.json",
        {
            "revision": rev,
            "scripts": scripts,
            "input_sha": INPUT,
            "inputs": x,
            "signature": SIGNATURE,
            "inherited_trial": old.signed.TRIAL,
            "parent_protocol": x["protocol"],
            "purpose": "mechanism",
            "main_delta": 0,
            "factor_delta": 0,
            "counted_in_bh": False,
            "order": "chronological then stable signed offset, no release",
            "arms": ARMS,
            "horizons": prev.H,
            "fee_ppm": [90, 590],
            "tick_fen": 1,
            "proxy_sweep_yuan": 100000,
            "order_fields": reserve.FIELDS,
            "reasons": reserve.REASONS,
            "join": "outputs/join/YYYY-MM-DD.json",
            "daily": "outputs/daily/YYYY-MM-DD.json",
            "memory_model": "resident_linear",
            "units": [273, 5944],
            "execution_proven": False,
        },
        read,
    )
    return x, protocol


def prepare(d, x, protocol, expected):
    seal = x["chain"][d][0]
    pins = {"day": d, "protocol": protocol, "parent": seal}

    def allocate():
        source = read(old.OUT / "join" / (d + ".json"), seal)
        return freeze(d, source)

    return old.parent.checkpoint(
        OUT / "join" / (d + ".json"), pins, read, expected, allocate
    )


def consume(d, x, pre):
    origin, day = x["chain"][d]
    doc = read(old.OUT / "daily" / (d + ".json"), day)
    check(
        doc["pins"]
        == {
            "day": d,
            "protocol": x["protocol"],
            "join": origin,
            "details": x["w16"][d],
        },
        "post",
    )

    def details():
        src = read(old.parent.OUT / "daily" / (d + ".json"), x["w16"][d])
        check(
            src["pins"]["day"] == d and src["pins"]["trial"] == old.signed.TRIAL,
            "supplement",
        )
        return src["result"]["details"]

    return reporting.pack(pre, pre, doc["result"], details)


def summarize(days, frozen, results, small):
    o = prev.Evidence(days, {d: results[d]["rows"] for d in days})
    units = np.asarray([v for d in days for v in results[d]["unit"]], dtype=float)
    full = np.zeros(len(days), np.int64)
    np.add.at(full, o.idx, o.cash[:, prev.CASH.index("without_sell_credit_fen")])
    over = full > reserve.BUDGETS[0]
    common = o.scope & o.common
    check(len(o.q) == (273 if small else 5944), "count")
    if not small:
        check(
            common.sum() == 2345
            and over.sum() == 63
            and (common & over[o.idx]).sum() == 1727
            and abs(o.x[common, -1, -1].sum() - 351166.05) < 0.005,
            "W17 reference",
        )
    reports = []
    for i, spec in enumerate(ARMS):
        data = [frozen[d]["scenarios"][i] for d in days]
        orders = np.array(
            [line for day in data for line in day["orders"]], dtype=np.int64
        )
        report = reporting.Effect(o, units, orders, spec, over[o.idx]).summarize()
        report["idle_fen"] = [day["free_fen"] for day in data]
        check(
            all(
                day[0][reporting.ALLOCATION.index("used_fen")] + idle == spec[2]
                for day, idle in zip(report["daily"], report["idle_fen"], strict=True)
            ),
            "day identity",
        )
        reports.append(report)
    return {
        "intents": len(o.q),
        "original_full_fen": full.tolist(),
        "reports": reports,
        "schema": reporting.schema(),
        "supplement_days": sum(results[d]["extra"] for d in days),
    }


def stage(mode, gate_sha=None, previous_sha=None):
    start = perf_counter()
    for name in ("join", "daily"):
        (OUT / name).mkdir(parents=True, exist_ok=True)
    x, protocol = register()
    calendar = sorted(x["chain"])
    expected = {}
    for enabled, name, pin, axis in (
        (mode != "gate", "gate", gate_sha, x["gate"]),
        (mode == "resume", "audit", previous_sha, calendar),
    ):
        if enabled:
            check(pin and len(pin) == 64, "expected seal")
            prior = read(OUT / (name + ".json"), pin)
            check(
                prior["days"] == axis == sorted(prior["chain"])
                and prior["protocol"] == protocol
                and all(prior["chain"][d] == v for d, v in expected.items()),
                "scope",
            )
            expected.update(prior["chain"])
    small = mode in ("gate", "check")
    days = x["gate"] if small else calendar
    frozen, results, chain = {}, {}, {}
    reads = extra = slowest = 0
    for d in days:
        tick = perf_counter()
        prev_day = expected.get(d, [None, None])
        frozen[d], seal = prepare(d, x, protocol, prev_day[0])
        pins = {
            "day": d,
            "protocol": protocol,
            "join": seal,
            "parent": x["chain"][d][1],
        }

        def reduce_one(day=d):
            nonlocal reads, extra
            reads += 1
            data = consume(day, x, frozen[day])
            extra += data["extra"]
            return data

        results[d], daily = old.parent.checkpoint(
            OUT / "daily" / (d + ".json"), pins, read, prev_day[1], reduce_one
        )
        check(
            frozen[d]["day"] == d
            and len(frozen[d]["requests"]) == len(results[d]["rows"]),
            "day",
        )
        chain[d] = [seal, daily]
        slowest = max(slowest, perf_counter() - tick)
    result = summarize(days, frozen, results, small)
    result.update(
        protocol=protocol,
        chain=chain,
        days=days,
        unknown=204,
        squeeze_missing=11,
        market_reads=0,
        realized_net=None,
        unconfirmed_release_fen=0,
    )
    name = "gate" if small else "audit"
    digest = commit(OUT / (name + ".json"), result, read)
    print(
        json.dumps(
            {
                "stage": mode,
                "days": len(days),
                "intents": result["intents"],
                "input_reads": reads,
                "extra_reads": extra,
                "market_reads": 0,
                "trial": protocol,
                "sha256": digest,
                "slowest": slowest,
                "wall": perf_counter() - start,
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("gate", "check", "audit", "resume"))
    parser.add_argument("--gate-sha")
    parser.add_argument("--previous-sha")
    args = parser.parse_args()
    stage(args.mode, args.gate_sha, args.previous_sha)
