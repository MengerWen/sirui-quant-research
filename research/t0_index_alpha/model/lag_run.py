"""Local W31 registration, synthetic gate and signed anonymous daily reconciliation."""

import argparse
import json
import math
import sys
import time
from pathlib import Path

from . import cost_bridge as cb
from . import lag_cost as lc
from .frozen_rank import fingerprint, require

inv = lc.inv
OUT = cb.LOCAL / "w31"
PINS = {
    "19": "65097cadde84fb89f1bb77fbdc98a199dc612e2212b310bf929f6a5178e3de7f",
    "20": "dfeb53f7577ca845223c02bbad3c0c744d46869c2512c2009597246a364cc0a8",
    "23": "47e03470858667bf7aa460feff46fb99083145065af132a6e53821c9740d2a30",
    "24": "6ac952f9b0658b6794eb9faf9246c23d1d7960793e058a1996707bd2eaf437a3",
    "29": "b45431e27c99177107a57040a1fa85993e532e6b272b755c1a32d77307bd521c",
    "30": "fe44e16d741b51c16fff69bb381205e50a382d75da83070086077674f0243298",
}
LEFT = "f34f65541773c38c36b6f2fc6ef25ee18a51cb55dc241221be4bb540c4d13773"
FILES = ("lag_run", "lag_cost", "lag_host", "test_lag_cost", "net_rank", "run_folds")
RESULT = "model-w31-receipt.json"


def signed():
    docs, pins, sizes = {}, {}, {}
    for n, pin in PINS.items():
        stem = f"model-w{n}"
        verified = (cb.RT / (stem + "-verified.json")).read_bytes()
        require(cb.digest(verified) == pin, "controller hash")
        binding = json.loads(verified.decode("utf-8-sig"))
        path = (cb.LOCAL if n == "19" else cb.LOCAL / f"w{n}") / (
            stem + "-receipt.json"
        )
        require(
            Path(binding["source"]).resolve() == path == path.resolve(), "signed path"
        )
        raw = path.read_bytes()
        pins[n] = cb.digest(raw)
        sizes[n] = len(raw)
        require(pins[n] == binding["digest"].lower(), "receipt hash")
        doc = docs[n] = json.loads(raw)
        require(
            doc["wave"] == int(n)
            and doc["revision"] == binding["revision"]
            and doc["work"] == cb.WORK,
            "signed revision",
        )
    for n in PINS.keys() - {"30"}:
        require(docs["30"]["upstream_sha256"][n] == pins[n], "W30 provenance")
    return docs, pins, sizes


def code_pins(old):
    pins = {}
    for name in sorted(set(FILES) | set(old)):
        path = cb.HERE / (name + ".py")
        pins[name] = cb.digest(path.read_bytes().replace(b"\r\n", b"\n"))
        if name in old and name != "net_rank":
            require(pins[name] == old[name], "loaded dependency")
        mod = sys.modules.get(__package__ + "." + name)
        if mod:
            require(Path(mod.__file__).resolve() == path, "module location")
    return pins


def shared_pins():
    return {
        name: cb.digest(
            Path(sys.modules[name].__file__).read_bytes().replace(b"\r\n", b"\n")
        )
        for name in (
            "research.t0_modular.contracts",
            "research.t0_wave3_joint_oof.orchestrator",
            "algobench.ml.artifacts",
        )
    }


def registration(docs, pins, sizes):
    w = docs["29"]
    s = w["summary"]
    axis = s["calendar"]
    days = s["days"]
    objects = docs["23"]["summary"]
    require(
        len(axis) == 308
        and sorted(axis) == sorted(docs["19"]["daily"])
        and len(days) == 109
        and days
        == sorted(s["plans"])
        == sorted(s["results"])
        == sorted(objects["daily"])
        == sorted(docs["24"]["summary"]["daily"])
        and s["lock"] == w["proof_hashes"]["output/lock.json"] == lc.net_rank.W29_LOCK
        and objects["objects"] == inv.OBJECTS
        and set(cb.GATE) <= set(days),
        "scope",
    )
    require(
        all(
            axis[d]["plan_sha256"] == s["plans"][d]
            and axis[d]["result_sha256"] == s["results"][d]
            for d in days
        ),
        "daily digests",
    )
    require(inv.f.shards.DECISION == lc.D and not docs["19"]["clock_proven"], "clock")
    revision = cb.git("rev-parse", "HEAD").decode().strip()
    scripts = code_pins(docs["30"]["script_sha256"])
    shared = shared_pins()
    for name, h in shared.items():
        path = (
            Path(sys.modules[name].__file__)
            .resolve()
            .relative_to(cb.HERE.parents[2])
            .as_posix()
        )
        for n in ("19", "29"):
            require(
                cb.digest(cb.git("show", docs[n]["revision"] + ":" + path)) == h,
                "original shared version",
            )
    for name in scripts:
        spec = ":research/t0_index_alpha/model/" + name + ".py"
        require(
            cb.digest(cb.git("show", revision + spec)) == scripts[name],
            "dirty dependency",
        )
    for name in (
        "oof",
        "shards",
        "comparison",
        "run_folds",
        "frozen_rank",
        "inventory_rank",
    ):
        wave = {"frozen_rank": "20", "inventory_rank": "29"}.get(name, "19")
        spec = ":research/t0_index_alpha/model/" + name + ".py"
        require(
            cb.digest(cb.git("show", docs[wave]["revision"] + spec)) == scripts[name],
            "timing and ranking source",
        )
    for name in ("net_rank", "cost_bridge"):
        spec = ":research/t0_index_alpha/model/" + name + ".py"
        require(
            cb.digest(cb.git("show", docs["30"]["revision"] + spec))
            == docs["30"]["script_sha256"][name],
            "W30 baseline",
        )
    return {
        "work": cb.WORK,
        "wave": 31,
        "left_signature": LEFT,
        "version": lc.VERSION,
        "revision": revision,
        "script_sha256": scripts,
        "shared_sha256": shared,
        "run_limits": {
            "workers": 1,
            "threads": 1,
            "memory_scaling": "streaming_bounded",
            "row_limit": None,
        },
        "consumer": "lag_host.read_orders(root, full_sha256, day), nominal yuan, diagnostic only",
        "contracts": PINS,
        "upstream_sha256": pins,
        "revisions": {n: v["revision"] for n, v in docs.items()},
        "bytes": sizes,
        "w30_core": docs["30"]["script_sha256"]["net_rank"],
        "params": w["params"],
        "calendar": axis,
        "days": days,
        "gate": cb.GATE,
        "lock": s["lock"],
        "fields": lc.FIELDS,
        "decision_ns": lc.D,
        "lag_trial": "strict-prior-session-cost-1",
        "cost": "lag entry_drag + exit_drag + buy_fee + sell_fee in bp; exclude prior no_long",
        "ranking": "W30 covered slots by board, diagnostic six new arms, min principal, no skip",
        "attribution": "W29 daily market2 vs fill eight arms, one ratio per day, both boards",
        "timing": "independent timing feasibility only, no imputed receipt or completion",
        "reuse": [
            "W29 results.cells",
            "W24 own vectors",
            "cash_windows.cache",
            "frozen_rank.scores",
            "net_rank.ranked_orders/paired",
            "inventory_rank.values",
            "cost_bridge.immutable",
        ],
        "outputs": [RESULT, "bundle.json", "host/intent", "host/day", "host/full.json"],
    }


def case(day, prior):
    plan, scores, proof = cb.synthetic(day, prior)
    quotes = {
        c: (
            0.0,
            10.0 if c.endswith("01") else 1.0,
            2.0,
            0.9,
            5.9,
            -18.8 if c.endswith("01") else -9.8,
        )
        for c in proof["quotes"]
    }
    costs = lc.lagged(day, {day: {"prior": prior, "lag": True}}, prior, quotes, set())
    frozen = lc.freeze(plan, dict.fromkeys(inv.f.NEW, scores["values"]), costs)
    priced = lc.price(frozen, quotes, set())
    require(
        len(priced) == 48 and all(row["net"] is not None for row in priced.values()),
        "probe",
    )
    return plan, frozen, priced


def probe(reg):
    from .lag_host import synthetic_cost

    ids = []
    for d in reg["gate"]:
        plan, frozen, priced = case(d, reg["calendar"][d]["prior"])
        ids.append(fingerprint([synthetic_cost(plan), frozen, priced]))
    return {
        "registration": fingerprint(reg),
        "dates": reg["gate"],
        "synthetic": ids,
        "attribution_cases": len(ids) * 32,
        "ranking_cases": len(ids) * 48,
    }


def references(docs, reg, cal):
    daily = {}
    for d in reg["days"]:
        rows = daily[d] = {}
        for sc in inv.e.SCOPES:
            book = docs["24"]["summary"]["daily"][d]["books"][sc + "/head"]
            for code, arm in inv.w.ARMS.items():
                for budget in inv.CASH:
                    p, vec, shift = cb.retained(book, code, budget)
                    rows[f"{sc}/{budget}/{arm}"] = {
                        "principal": p,
                        "original": vec,
                        "shift": shift,
                    }
    cuts = {}
    targets = docs["30"]["summary"]["per_observed_day_yuan"]
    for key in daily[reg["days"][0]]:
        by_group = cuts[key] = {}
        for g in ("all", "first154", "last154"):
            days = [d for d in reg["days"] if g == "all" or cal[d]["period"] == g]
            row = targets[key][g]
            values = by_group[g] = {}
            for j, k in enumerate(lc.FIELDS):
                pairs = [(daily[d][key]["shift"][j], d) for d in days]
                values[k] = lc.stats(pairs)
                cb.agree(values[k]["mean"], row["equal"]["retained_shift"][k])
                cb.agree(
                    math.fsum(daily[d][key]["original"][j] for d in days) / len(days),
                    row["before"][k],
                )
    return daily, cuts


def singletons(s, cal, daily):
    """Cuts with a single covered date reveal exact net and fees, never separate spreads."""
    out = {}
    for group, n in s["available"].items():
        if n != 1:
            continue
        eligible = [
            d
            for i, d in enumerate(sorted(cal))
            if cal[d]["has_weight"] and group in inv.cuts(d, i, cal[d]["source"])
        ]
        require(len(eligible) == 1, "singleton group")
        day = eligible[0]
        cut = {
            k: dict(zip(s["cut_fields"], v, strict=True))
            for k, v in zip(s["cut_order"], s["cuts"][group], strict=True)
        }
        found = out.setdefault(day, {"groups": [], "rows": {}})
        found["groups"].append(group)
        for k, z in cut.items():
            if not k.endswith("/fill/all"):
                continue
            prefix = k.removesuffix("/fill/all")
            a = cut[prefix + "/market2/all"]
            p, q = a["principal"], z["principal"]
            require(
                z["days"] == a["days"] == z["priced"] == a["priced"] == 1
                and 0 < p <= q + inv.EPS,
                "singleton coverage",
            )
            factor = min(1.0, p / q)
            amounts = {}
            for name, principal, net in (
                ("shift", (factor - 1) * p, (factor - 1) * a["net_per_day"]),
                (
                    "added",
                    (q - p) * factor,
                    factor * (z["net_per_day"] - a["net_per_day"]),
                ),
                ("equal", 0, z["origin_matched_mean"]),
            ):
                buy, sell = cb.fees(principal, net)
                amounts[name] = {
                    "net": net,
                    "buy_fee": buy,
                    "sell_fee": sell,
                    "after_spread": net + buy + sell,
                }
            cb.agree(
                amounts["equal"]["net"],
                amounts["added"]["net"] + amounts["shift"]["net"],
            )
            if prefix in daily[day]:
                cb.agree(daily[day][prefix]["shift"][-1], amounts["shift"]["net"])
            require(
                found["rows"].setdefault(prefix, amounts) == amounts, "overlapping cuts"
            )
    return out


def local(mode):
    docs, pins, sizes = signed()
    reg = registration(docs, pins, sizes)
    require(OUT.resolve() == OUT, "path")
    rid = cb.immutable(OUT / "registration.json", reg, mode != "register")
    if mode == "register":
        return rid
    gate = probe(reg)
    require(gate == probe(reg), "repeatability")
    gid = cb.immutable(OUT / "gate.json", gate, mode != "gate")
    if mode == "gate":
        return gid
    cal = lc.calendar(reg["calendar"], set(reg["days"]))
    counts = lc.coverage(cal)
    require(
        [counts[k]["days"] for k in ("range", "weighted", "calendar")]
        == [104, 109, 308],
        "denominators",
    )
    daily, cuts = references(docs, reg, cal)
    control = docs["30"]["summary"]["per_observed_day_yuan"]
    targets = {
        k: {g: v[g]["equal"]["net"] for g in ("all", "00", "30", "first154", "last154")}
        for k, v in control.items()
    }
    bundle = {"registration": reg, "reference": daily, "targets": targets}
    bid = cb.immutable(OUT / "bundle.json", bundle, mode == "verify")
    result = {
        "work": cb.WORK,
        "wave": 31,
        "revision": reg["revision"],
        "left_signature": LEFT,
        "contracts": PINS,
        "upstream_sha256": pins,
        "script_sha256": reg["script_sha256"],
        "registration": rid,
        "gate": gid,
        "probe": gate,
        "bundle_sha256": bid,
        "coverage": counts,
        "calendar": cal,
        "reference": daily,
        "reference_stats": cuts,
        "fields": lc.FIELDS,
        "singleton_days": singletons(docs["29"]["summary"], cal, daily),
        "squeeze": docs["30"]["summary"]["coverage"][inv.x.SQUEEZE],
        "clock": {
            "same_tick": lc.clock(
                unlock_ns=lc.D,
                received_ns=lc.D,
                feature_ns=lc.D,
                prediction_ns=lc.D,
                cost_ready_ns=lc.D,
                rank_ns=lc.D,
            ),
            "one_ns_delay": lc.clock(
                unlock_ns=lc.D,
                received_ns=lc.D,
                feature_ns=lc.D,
                prediction_ns=lc.D + 1,
                cost_ready_ns=lc.D,
                rank_ns=lc.D + 1,
            ),
            "decision_ns": lc.D,
            "unlock_ns": lc.D,
            "guaranteed_slack_ns": 0,
            "source_ready": None,
            "prediction_done": None,
            "cost_ready": None,
            "ranking_done": None,
            "strict_admission": False,
        },
        "status": "local_only",
        "lag_realized": None,
        "account_net": None,
        "gaps": [
            "W29 daily cells retained on host; local hashes do not identify scaled tail",
            "date pairs do not prove same-stock costs or availability at D",
            "new decision requires new execution evidence",
        ],
    }
    return cb.immutable(OUT / RESULT, result, mode == "verify")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["register", "gate", "run", "verify"])
    start = time.perf_counter()
    phase = parser.parse_args().phase
    try:
        sha = local(phase)
    except Exception as err:  # noqa: BLE001 - anonymous failures only
        trace = err.__traceback__
        lines = []
        while trace:
            if trace.tb_frame.f_code.co_filename == __file__:
                lines.append(trace.tb_lineno)
            trace = trace.tb_next
        print(json.dumps({"blocked": phase, "lines": lines}))
        sys.exit(1)
    print(
        json.dumps(
            {
                "phase": phase,
                "sha256": sha,
                "seconds": round(time.perf_counter() - start, 4),
            }
        )
    )


if __name__ == "__main__":
    main()
