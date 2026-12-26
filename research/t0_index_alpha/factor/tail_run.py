"""Static evidence plan and conditional risk only. No market readers."""

import argparse
import json
from pathlib import Path
from time import perf_counter

from . import reserve_run as parent
from . import tail_plan as plan
from . import tail_risk as risk
from .reserve_run import check, commit, old, read, run, sha

ROOT = Path("/tmp/wenjie-t0ia-factor-w19")
OUT = ROOT / "outputs"
INPUT = "cf36bc8064cd6f967b9dc42f7e359bf6b2fa811a690ae3697644d689e89a979f"
SIGNATURE = "7d030a527e0d4b2665730f76af04c28989aba93b33163199db92945707319706"


def register():
    data = (ROOT / "inputs.json").read_bytes()
    check(sha(data) == INPUT, "manifest")
    x = json.loads(data)
    days = sorted(x["chain"])
    check(
        len(days) == 104
        and days == sorted(x["parent"]) == sorted(x["w16"])
        and x["gate"] == [days[i] for i in old.parent.old.GATE]
        and all(old.parent.old.dev(d) == d for d in days),
        "development",
    )
    stress, ledger = old.parent.old.prev.verify_modules()
    repo = ROOT / "factor"
    rev = old.git(repo)
    execution = old.parent.ROOT / "execution"
    check(
        old.git(execution) == old.parent.EXEC and stress.read is read and ledger is run,
        "deps",
    )
    hz = plan.prev.hz
    dirs = {hz: execution, hz.schema: old.parent.old.prev.JOIN / "code"}
    scripts = {}
    for mod in (
        parent,
        parent.reserve,
        parent.reporting,
        old,
        plan.prev,
        old.signed,
        old.parent,
        old.parent.cells,
        old.parent.old,
        old.parent.old.rule,
        hz,
        hz.schema,
    ):
        f = Path(mod.__file__).resolve()
        check(
            f.is_relative_to(dirs.get(mod, repo))
            and sha(f.read_bytes()) == x["scripts"][f.name],
            "source",
        )
        scripts[f.name] = x["scripts"][f.name]
    for path in (__file__, plan.__file__, risk.__file__):
        f = Path(path).resolve()
        check(f.is_relative_to(repo), "import")
        scripts[f.name] = sha(f.read_bytes())
    for name, pin in plan.GATEWAY.items():
        f = execution / "research" / "t0_index_alpha" / "exec" / name
        check(sha(f.read_bytes()) == pin, "gateway")
        scripts[name] = pin
    protocol = commit(
        OUT / "protocol.json",
        {
            "signature": SIGNATURE,
            "input_sha": INPUT,
            "inputs": x,
            "revision": rev,
            "scripts": scripts,
            "parent_trial": old.signed.TRIAL,
            "main_delta": 0,
            "factor_delta": 0,
            "counted_in_bh": False,
            "purpose": "mechanism",
            "arms": [plan.ARMS[i] for i in plan.INDEX],
            "endpoints": [plan.prev.H[j] for j in plan.H],
            "price_stress": "upper plus buy fee less limit proceeds net of sell fee, original shares",
            "fee_ppm": [90, 590],
            "sweep_yuan": 100000,
            "tick_fen": 1,
            "memory_model": "resident_linear",
            "units": [273, 5944],
            "plan": plan.CONTRACT,
            "plan_fields": [*plan.PLAN_FIELDS, "xshe_pages", "xshg_pages"],
            "sets": ["seller", "buyer", "primary", "pilot"],
            "pilot": "first funded primary per gate day, board and session",
            "upstream": "W18 frozen applications, W18 signed numeric attribution, W16 on incomplete pairs only",
            "downstream": [
                "join: outputs/join/YYYY-MM-DD.json",
                "exec: body.result.plans",
                "research: outputs/daily/YYYY-MM-DD.json",
            ],
        },
        read,
    )
    return x, protocol


def prepare(d, x, protocol, expected):
    parent_sha = x["chain"][d][0]
    pins = {"day": d, "protocol": protocol, "parent": parent_sha}

    def calculate():
        doc = read(parent.OUT / "join" / (d + ".json"), parent_sha)
        check(
            doc["pins"]
            == {"day": d, "protocol": x["protocol"], "parent": x["parent"][d][0]},
            "pre binding",
        )
        return plan.prepare(d, doc["result"], d in x["gate"])

    return old.parent.checkpoint(
        OUT / "join" / (d + ".json"), pins, read, expected, calculate
    )


def consume(d, x, frozen):
    prior, post = x["chain"][d]
    doc = read(parent.OUT / "daily" / (d + ".json"), post)
    check(
        doc["pins"]
        == {
            "day": d,
            "join": prior,
            "protocol": x["protocol"],
            "parent": x["parent"][d][1],
        },
        "post binding",
    )

    def details():
        source = read(old.parent.OUT / "daily" / (d + ".json"), x["w16"][d])
        check(
            source["pins"]["day"] == d and source["pins"]["trial"] == old.signed.TRIAL,
            "detail",
        )
        return source["result"]["details"]

    return risk.pack(frozen, doc["result"], details)


def stage(mode, gate_sha=None, previous_sha=None):
    start = perf_counter()
    for name in ("join", "daily"):
        (OUT / name).mkdir(exist_ok=True, parents=True)
    x, protocol = register()
    calendar = sorted(x["chain"])
    expected = {}
    for active, name, digest, dates in (
        (mode != "gate", "gate", gate_sha, x["gate"]),
        (mode == "resume", "audit", previous_sha, calendar),
    ):
        if active:
            check(digest and len(digest) == 64, "pin")
            signed = read(OUT / (name + ".json"), digest)
            check(
                signed["days"] == dates == sorted(signed["chain"])
                and signed["protocol"] == protocol
                and all(signed["chain"][d] == v for d, v in expected.items()),
                "scope",
            )
            expected.update(signed["chain"])
    small = mode in ("gate", "check")
    days = x["gate"] if small else calendar
    frozen, results, chain = {}, {}, {}
    reads = extra = slowest = 0
    # Freeze every signed page plan before evaluating even the first day.
    for d in days:
        tick = perf_counter()
        frozen[d], seal = prepare(d, x, protocol, expected.get(d, [None])[0])
        chain[d] = [seal]
        slowest = max(slowest, perf_counter() - tick)
    for d in days:
        tick = perf_counter()
        pins = {
            "day": d,
            "protocol": protocol,
            "join": chain[d][0],
            "parent": x["chain"][d][1],
        }

        def calculate(day=d):
            nonlocal reads, extra
            reads += 1
            payload = consume(day, x, frozen[day])
            extra += payload["extra"]
            return payload

        results[d], post = old.parent.checkpoint(
            OUT / "daily" / (d + ".json"),
            pins,
            read,
            expected.get(d, [None, None])[1],
            calculate,
        )
        chain[d].append(post)
        slowest = max(slowest, perf_counter() - tick)
    result = risk.summarize(days, frozen, results, small)
    result.update(
        protocol=protocol,
        chain=chain,
        days=days,
        unknown=204,
        squeeze_missing=11,
        market_reads=0,
        queries=0,
        realized_net=None,
        eligible=False,
    )
    digest = commit(OUT / ("gate.json" if small else "audit.json"), result, read)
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
