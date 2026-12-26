"""Signed local preflight, simulated gate and independent downstream replay."""

import argparse
import sys
from datetime import date
from pathlib import Path

from . import gap_archive as ga
from . import gap_days as gd
from . import stage_priors as sp
from .lineage import require
from .projection import document, sha

W20 = "e2450282b71e71a6b68cef408856fdcf4825e0771444980a86870b95e87a65d8"
DISPATCH = "3eb89f04c7a8255bfd4c24c6afb61b9fd811ab4c94ee2788c4a77912a8b06ca7"
BASE = "a15424634f511672acf2e5fef90bdb3a518eb6a0"
CONSUMERS = {
    "weights": "dde82684042fb438685fcfba7baa7f643017382a14abfbd5a714ff1854f26fbe",
    "exposure": "79b4e9a5f4a937cdcece232c1404e1515b99bef76c9eb7d1fb3d5ea41f5c0c62",
    "lag_cost": "4deb778d36bd6ac380b4f170ec0b30577c8069713a536ccc98d2abe579acfb34",
}


def script(path):
    return sha(Path(path).read_bytes().replace(b"\r\n", b"\n"))


def freeze(task, output):
    packet = document(task / "successor42.json", DISPATCH)
    (job,) = [j for j in packet["shift_left"] if j["key"] == "capacity"]
    contract = job["contract"]
    require(
        job["signature"] == sp.SIGNATURE
        and job["revision"] == "w21"
        and contract["access"] == "local"
        and contract["probe"]["sample_sha256"] == sp.PLAN
        and contract["inputs"] | contract["deps"] == gd.PINS | {"capacity-w20": W20},
        "dispatch",
    )
    signed = document(task / "capacity-w20-verified.json", W20)
    remote = document(Path(signed["source"]), signed["digest"])
    require(
        remote["head"] == signed["revision"] == BASE
        and remote["plan_sha256"] == sp.PLAN
        and remote["requests"] == 0
        and signed["left_signature"] == gd.SIGNATURE,
        "W20",
    )
    old = Path(signed["source"]).parent / "local"
    plan = document(old / "plan.json", sp.PLAN)
    local = document(old / "audit.json", remote["local_sha256"])
    checked, meta = gd.local(task)
    require(
        checked == plan
        and local["plan_sha256"] == sp.PLAN
        and local["versions"] == meta["versions"],
        "parents",
    )
    require(gd.publish(output, "plan.json", plan) == sp.PLAN, "sample")
    return plan, meta["versions"]


def registration(plan):
    from research.t0_index_alpha.join.relay_days import weights
    from research.t0_index_alpha.model import exposure, lag_cost

    consumers = {
        m.__name__.split(".")[-1]: script(m.__file__)
        for m in (weights, exposure, lag_cost)
    }
    require(consumers == CONSUMERS and "rqdatac" not in sys.modules, "dependencies")
    sources = plan["daily_sources"]
    axes = {
        k: [d for d, v in sources.items() if k in v["versions"]]
        for k in ("range", "dictionary", "seed", "sdk")
    }
    axes.update(
        model=plan["model"],
        union=[d for d, v in sources.items() if v["versions"]],
        squeeze=plan["squeeze"],
        squeeze_missing=plan["squeeze_gaps"],
    )
    require(
        [
            len(axes[k])
            for k in ("range", "model", "union", "squeeze", "squeeze_missing")
        ]
        == [104, 109, 114, 11, 7],
        "coverage",
    )
    return {
        "dispatch": DISPATCH,
        "signature": sp.SIGNATURE,
        "sample": sp.PLAN,
        "parent": W20,
        "base": BASE,
        "consumers": consumers,
        "scripts": {
            n: script(Path(__file__).with_name(n))
            for n in ("stage_priors.py", "stage_check.py", "__init__.py")
        },
        "sources": {
            k: {"days": len(v), "sha256": gd.fingerprint(v)} for k, v in axes.items()
        },
        "limits": plan["conditional"],
        "mock_only": True,
        "execution_authorized": False,
    }


def consume(plan, root, report):
    from research.t0_index_alpha.join.relay_days import weights
    from research.t0_index_alpha.model import exposure

    checks = {}
    for row in report["pages"]:
        day = date.fromisoformat(row["day"])
        p = row["prior"]
        meta, table = ga.load_for_join(plan, root, day, row["pin"], synthetic=True)
        data = document(
            root / gd.ds.INDEX / p / f"weights.{row['pin']}.json", row["pin"]
        )
        require(
            table == weights.table(p, data["data"], row["rows"])
            and meta["prior"] == p
            and meta["received"] is None,
            "join",
        )
        model = ga.for_model(table)
        code = "300114" if p < "2025-02-17" else "302132"
        states = []
        for c in (code, "000001", "000002"):
            state, val = ga.lookup(table, ("XSHE", c))
            require(
                exposure.state(c, model) == (state, None if val is None else str(val)),
                "model",
            )
            states.append(state)
        require(
            states == ["positive", "zero", "no_row"]
            and ga.lookup(table, ("XSHG", "600001")) == ("null", None)
            and ("BJSE", "920001") in table
            and exposure.state(code, None) == ("no_day", None),
            "states",
        )
        checks[str(day)] = [meta["sha256"], states]
    return gd.fingerprint(checks)


def verification(root, reg, result, gate_sha):
    plan = document(root / "plan.json", sp.PLAN)
    digest = consume(plan, root / "synthetic", result)
    return {
        "registration": gd.fingerprint(reg),
        "report": gd.fingerprint(result),
        "gate": gate_sha,
        "downstream": digest,
        "mock_days": len(result["pages"]),
        "real_requests": 0,
        "formal_days": 0,
        "real_missing": 194,
        "sources": reg["sources"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("freeze", "gate", "rest", "inspect"))
    parser.add_argument("--task", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gate-sha")
    args = parser.parse_args()
    root = args.output.absolute()
    require(root == root.resolve(), "output redirect")
    if args.phase == "freeze":
        require(args.task and not args.gate_sha, "freeze inputs")
        plan, versions = freeze(args.task, root)
        gd.publish(root, "versions.json", versions)
        print(gd.publish(root, "registration.json", registration(plan)))
        return
    plan = document(root / "plan.json", sp.PLAN)
    if args.phase == "inspect":
        require(
            plan == gd.make_plan(plan["model"])
            and plan["execution_authorized"] is False,
            "plan",
        )
        print(
            gd.ds.encode(
                {
                    "plan": sp.PLAN,
                    "phase": "read_only",
                    "execution_authorized": False,
                    "required_account": "wenjie",
                    "configuration_checked": False,
                    "required": [
                        "separate grant and lease",
                        "regular owner-only 0600",
                        "SDK and connection pins",
                        "bounded lazy initialization",
                        "outside protected window",
                        "cache and request markers",
                        "current quota and daily limit",
                        "independent review before continuation",
                    ],
                    "quota": None,
                    "requests": 0,
                    "pages": len(plan["ordered"]),
                    "gate_priors": [plan["axis"][d] for d in plan["gate"]],
                }
            ).decode()
        )
        return
    reg = registration(plan)
    reg_pin = gd.fingerprint(reg)
    document(root / "registration.json", reg_pin)
    permit = sp.MockPermit(args.phase, args.gate_sha)
    client = sp.MockClient()
    if args.phase == "rest":
        first = document(root / "gate.json", args.gate_sha)
        require(
            len(first["pages"]) == 4
            and [p["day"] for p in first["pages"]] == plan["gate"]
            and all(p["prior"] == plan["axis"][p["day"]] for p in first["pages"]),
            "gate scope",
        )
        expected = verification(root, reg, first, None)
        document(root / "gate-verified.json", gd.fingerprint(expected))
    result = sp.simulate(plan, root, permit, client)
    require(
        len(client.calls) * 2 == client.quota_checks and "rqdatac" not in sys.modules,
        "calls",
    )
    proof = verification(root, reg, result, args.gate_sha)
    print(
        gd.publish(root, args.phase + "-verified.json", proof),
        "new_mock_calls",
        len(client.calls),
    )


if __name__ == "__main__":
    main()
