"""Signed four-session gate and bounded audit of the remaining independent sessions."""

import io
import sys
import zipfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from register import EXEC, PRE, SIGS
from relay21.launch import PILOT, encode, git, install, load, publish, require, sha

PLAN = "66bf490bb3a10c34ada039abfa3b9cce3a8f468182a7902f91c3f5b767885461"
GATE = "bc547cbdde527c4e4afbe9e72dbc2aab235c309f3f26abb164207c3dacd692b4"
PREALL = "91345ccc4d17e2732f2eb725065432a1627f710d11dc9e69bf7d628096ae3022"


def setup(out):
    files = install(out / "deps")
    import audit

    root = out / "w25"
    with zipfile.ZipFile(
        io.BytesIO(git("archive", "--format=zip", EXEC, "research/t0_index_alpha/exec"))
    ) as z:
        require(z.comment.decode() == EXEC, "exec version")
        for name in z.namelist():
            if name.endswith(".py"):
                if not (root / name).exists():
                    z.extract(name, root)
                files["w25/" + name] = sha(z.read(name))
    require(
        {
            "w25/" + p.relative_to(root).as_posix(): sha(p.read_bytes())
            for p in root.rglob("*.py")
        }
        == {k: v for k, v in files.items() if k.startswith("w25/")},
        "exec files",
    )
    sys.path.insert(0, str(root / "research/t0_index_alpha"))
    from importlib import import_module

    import pilot

    for module in (
        "exec.tail_book",
        "exec.tail_manifest",
        "exec.relay_probe",
        "exec.close_audit",
    ):
        require(
            Path(import_module(module).__file__).resolve().is_relative_to(root),
            "exec origin",
        )
    return audit, pilot, sha(encode(files))


def run(out, mode, gate=None):
    base = out
    plan = load(out / "plan.json", PLAN)
    b = load(out / "binding.json", plan["binding"])
    pre = load(out / "pre/pre.json", PREALL)
    first = load(out / "pre/pre-gate.json", GATE)
    require(
        plan["seals"] == SIGS
        and plan["calendar"] == b["days"] == sorted(pre["daily"])
        and plan["gate"] == b["pilot"] == PILOT == sorted(first["daily"])
        and pre["identity"] == first["identity"]
        and first["identity"]["revision"] == PRE
        and all(pre["daily"][d] == v for d, v in first["daily"].items()),
        "calendar",
    )
    out = base / git("rev-parse", "HEAD").decode().strip()
    out.mkdir(exist_ok=True)
    audit, pilot, deps = setup(out)
    for name, pin in plan["reuse"].items():
        require(sha((HERE.parent / name).read_bytes()) == pin, "code")
    rev = git("rev-parse", "HEAD").decode().strip()
    identity = {
        "plan": PLAN,
        "revision": rev,
        "pre": PREALL,
        "gate_pre": GATE,
        "deps": deps,
        "scripts": {x.name: sha(x.read_bytes()) for x in HERE.iterdir() if x.is_file()},
    }
    runpin = publish(out / "run.json", identity)
    for s in ("private", "signed", "frozen"):
        (out / s).mkdir(exist_ok=True)
    days = PILOT if mode == "gate" else b["days"]
    seals = {}
    if mode != "gate":
        head = load(out / "gate.json", gate)
        require(head["identity"] == runpin and sorted(head["chain"]) == PILOT, "gate")
        seals.update(head["chain"])
    ref = None
    for d in days:
        if d in seals:
            continue
        doc = audit.freeze(plan, b, d, pre["daily"][d])
        resolved = pilot.align(plan, d, doc) if d in PILOT else None
        frozen = publish(
            out / "frozen" / (d + ".json"),
            {
                "identity": runpin,
                "day": d,
                "orders": sha(encode(doc["orders"])),
                "pilot": resolved[0] if resolved else None,
            },
        )
        post = audit.outcome(plan, b, d)
        if ref is None:
            ref = load(base / "reference.json", plan["reference"])
        stats, gaps = audit.classify(doc["orders"], post, ref[d])
        detail = {"frozen": frozen, "gaps": gaps, "paths": {}}
        sample = {}
        if resolved:
            for name, events, values in pilot.verified(plan, d, *resolved):
                arms, traces = zip(
                    *(pilot.contrast(doc["orders"], events, i) for i in range(4)),
                    strict=True,
                )
                detail["paths"][name] = {"events": events, "traces": traces}
                sample[name] = {"stats": values, "arms": arms}
        inner = publish(out / "private" / (d + ".json"), detail)
        seals[d] = publish(
            out / "signed" / (d + ".json"),
            dict(
                day=d,
                identity=runpin,
                private=inner,
                frozen=frozen,
                pilot=sample,
                **stats,
            ),
        )
    daily = {}
    for d in days:
        x = load(out / "signed" / (d + ".json"), seals[d])
        require(
            x["identity"] == runpin
            and x["day"] == d
            and load(out / "private" / (d + ".json"), x["private"])["frozen"]
            == x["frozen"]
            and load(out / "frozen" / (d + ".json"), x["frozen"])["day"] == d,
            "day seal",
        )
        daily[d] = x
    n = sum(x["n"] for x in daily.values())
    require(n == (273 if mode == "gate" else 5944), "coverage")
    signed = load(pilot.OUT / "summary.json", plan["w25_summary"])
    totals = {}
    for name, target in signed["totals"].items():
        rows = [daily[d]["pilot"][name] for d in PILOT]
        z = Counter()
        for x in rows:
            z.update(x["stats"])
        require(
            dict(z) == target["all"] | {"quote_absent": z["quote_absent"]}
            and z["orders"] == 25,
            "W25 amounts",
        )
        arms = []
        for i in range(4):
            counts = Counter()
            ab = {k: Counter() for k in ("isolated", "cancel", "relay")}
            for x in rows:
                a = x["arms"][i]
                counts.update(a["counts"])
                for k, v in ab.items():
                    v.update(a["arms"][k])
            arms.append({"counts": counts, "arms": ab})
        totals[name] = {"arms": arms, "stats": z}
    report = {
        "identity": runpin,
        "revision": rev,
        "days": len(days),
        "requests": n,
        "chain": seals,
        "buy_gap_union": sum(x["gap_union"] for x in daily.values()),
        "buy_gap_shared": sum(x["gap_shared"] for x in daily.values()),
        "pressure": audit.totals(daily),
        "pilot": totals,
        "actual_change": None,
        "confirmed_credit": None,
        "realized": None,
        "terminal": None,
        "full_days": 0,
        "queries": 0,
        "trial_delta": 0,
        "trading_eligible": False,
        "scenario": "conditional only, alternative horizons, no actual or inferred lower band",
    }
    if mode != "gate":
        report["gate"] = gate
        for k, pair in zip(audit.BUDGET, [(23, 61499), (21, 56399)], strict=True):
            a = report["pressure"][k]["all"]
            require((a["buy_gap"], a["buy_unknown_qty"]) == pair, "gap population")
    return publish(out / ("gate.json" if mode == "gate" else "receipt.json"), report)


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "test":
        import pytest

        setup(Path(sys.argv[2]).resolve())
        raise SystemExit(
            pytest.main(
                [str(HERE / "cases.py"), "-q", "-p", "no:cacheprovider", "--tb=short"]
            )
        )
    require(mode in ("gate", "audit", "resume"), "mode")
    root = Path("/tmp/wenjie-t0ia-join-w22")
    if mode == "resume":
        load(
            root / git("rev-parse", "HEAD").decode().strip() / "receipt.json",
            sys.argv[3],
        )
    print(
        run(
            root,
            "audit" if mode == "resume" else mode,
            None if mode == "gate" else sys.argv[2],
        )
    )
