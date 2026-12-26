"""Signed local join. No market access or training."""

import argparse
import io
import json
import sys
import zipfile
from pathlib import Path
from time import perf_counter

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path[:0] = [str(HERE.parent), str(ROOT)]
from after.launch import encode, git, publish, require, sha

SIGN = "5d495be99320de3415d124f07abe010f067033e511da28308d123e62b0dbbd0a"
SIG = {
    "factor-w18": "fc400ac9cc67751d0b5302467cb634ab12cff120a762a69933142173b783b812",
    "factor-w19": "19d4067fe955c2bc5308d812ed7225bc268124a507ed66c7d92085061ad1076f",
    "join-w20": "4a87837fa5325d99c3ee262bbe82c81823bc9cfef096c893c94f198bc4ac0280",
    "ledger-w8": "bfa13ab06bf9c28bc8744d6a766d0020cb6252624cb6913303a1280e7c62dbc0",
    "ledger-w9": "5a02aa34c70a3206c9f30c770f72858a53708b43149476e5255327362f1d22ba",
    "capacity-w18": "1ee9c4b87f481d3cd6cc816c79d80014b754df9bba925f1cf4ec6a4e5f8c8e5b",
}
PINS = {
    "factor": "24a13d49701e148d0a68de60f0a44596a7312090",
    "ledger": "4e34b251b09293ea5e705cd3180b6405ee27a2f1",
    "capacity": "433c076deaf5b42ae51594a4c9fca7a07482bc89",
    "exec": "b7c0ceddecc4d7ae31f392f02f9ede1fc7718c7c",
}
PILOT = ["2024-08-07", "2025-01-03", "2025-06-04", "2025-09-04"]


def load(path, pin):
    raw = Path(path).read_bytes()
    require(sha(raw) == pin, "signed source")
    return json.loads(raw)


def install(deps):
    expected = {}
    for name, rev in PINS.items():
        with zipfile.ZipFile(
            io.BytesIO(
                git("archive", "--format=zip", rev, "research/t0_index_alpha/" + name)
            )
        ) as z:
            require(z.comment.decode() == rev, "revision")
            for path in z.namelist():
                if path.endswith(".py"):
                    if not (deps / path).exists():
                        z.extract(path, deps)
                    expected[path] = sha(z.read(path))
    require(
        expected
        == {
            x.relative_to(deps).as_posix(): sha(x.read_bytes())
            for x in deps.rglob("*.py")
        },
        "dependency drift",
    )
    sys.path[:0] = [
        str(deps / "research/t0_index_alpha"),
        str(deps),
        str(ROOT / "因子/algobench/src"),
        str(ROOT / "scripts"),
        str(ROOT / "lv2_snapshot_workspace/src"),
    ]
    from research.t0_index_alpha import capacity
    from research.t0_index_alpha.factor import reserve, tail_plan
    from research.t0_index_alpha.ledger import events

    for module in (events, reserve, tail_plan, capacity, tail_plan.prev.hz):
        require(Path(module.__file__).resolve().is_relative_to(deps), "import shadow")
    return expected


def inputs(task, out, files):
    seals = {k: load(task / (k + "-verified.json"), v) for k, v in SIG.items()}
    docs = {k: load(t["source"], t["digest"]) for k, t in seals.items()}
    for name, k in [
        ("factor", "factor-w19"),
        ("ledger", "ledger-w9"),
        ("capacity", "capacity-w18"),
    ]:
        require(seals[k]["revision"] == PINS[name], "release")
    decision = load(
        task / "review/decision-8.json",
        "5cd2c90335a94e705c653981dd40e47496b42bc7f4ddda081e224b377a15cff0",
    )
    ctrl = load(
        task / "review/round-8/controller-check.json",
        decision["proofs"]["controller-check.json"],
    )
    a, b = docs["factor-w18"], docs["factor-w19"]
    for f, h in b["scripts"].items():
        if f in (
            "reserve.py",
            "grid220.py",
            "tail_plan.py",
            "horizons.py",
            "intent_slices.py",
        ):
            require(h in files.values(), "factor module pin")
    t = seals["factor-w18"]
    audit = load(Path(t["source"]).with_name("audit.json"), t["audit"])["body"]
    days = a["calendar"]
    require(
        days == b["calendar"] == audit["days"] == sorted(b["signed_days"])
        and len(days) == 104
        and days[-1] <= "2025-09-30"
        and b["pilot_days"] == PILOT
        and a["signed_days"] == b["parent_days"] == audit["chain"]
        and audit["schema"] == a["schema"],
        "calendar",
    )
    require(
        docs["join-w20"]["clocks"]["exit"]["strict_no_frame"] == 209,
        "execution boundary",
    )
    contract = {
        "protocol": b["protocol"],
        "chain": b["signed_days"],
        "parent": b["parent_days"],
        "days": days,
        "pilot": PILOT,
        "arms": b["order"],
    }
    plan = {
        "signature": SIGN,
        "pins": PINS,
        "inputs": SIG,
        "source": {k: v["digest"] for k, v in seals.items()},
        "audit": t["audit"],
        "controller": decision["proofs"]["controller-check.json"],
        "calendar": days,
        "gate": PILOT,
        "arms": b["order"],
        "lag_ms": 50,
        "endpoint": "session_end",
        "memory": "resident_linear",
        "deps": sha(encode(files)),
        "revision": git("rev-parse", "HEAD").decode().strip(),
        "scripts": {
            f.name: sha(f.read_bytes().replace(b"\r\n", b"\n"))
            for f in HERE.iterdir()
            if f.is_file()
        },
        "binding": publish(out / "binding.json", contract),
    }
    return publish(out / "plan.json", plan), plan, audit, b, ctrl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["stage", "gate", "audit", "resume", "test", "pre"])
    ap.add_argument("--task", type=Path)
    ap.add_argument("--binding", type=Path)
    ap.add_argument("--sha")
    ap.add_argument("--gate-sha")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    out = args.out.resolve()
    out.mkdir(exist_ok=True, parents=True)
    files = install(out / "deps")
    if args.mode == "test":
        import pytest

        raise SystemExit(
            pytest.main(
                [
                    str(HERE / "cases.py"),
                    "-p",
                    "no:cacheprovider",
                    "--import-mode=importlib",
                    "-q",
                    "--tb=short",
                    "--basetemp",
                    str(out / "tests"),
                ]
            )
        )
    if args.mode == "pre":
        from research.t0_index_alpha.join.relay21.adapter import consume

        print(
            consume(
                load(args.binding, args.sha),
                args.sha,
                out,
                args.gate_sha,
                git("rev-parse", "HEAD").decode().strip(),
                sha(encode(files)),
            )
        )
        return
    pin, plan, a, b, ctrl = inputs(args.task, out, files)
    print(args.mode, pin)
    if args.mode == "stage":
        return
    from research.t0_index_alpha.join.relay21 import joint

    start = perf_counter()
    gate = joint.compare(a, b, PILOT)
    gatefile = out / "gate.json"
    if args.mode != "gate":
        require(gatefile.is_file(), "gate required")
    sig = publish(gatefile, {"pin": pin, "days": gate})
    if args.mode == "gate":
        elapsed = perf_counter() - start
        require(elapsed < 15, "gate timeout")
        print("gate seconds", elapsed)
        return
    if args.mode == "resume":
        require((out / "receipt.json").is_file(), "resume")
    result = joint.summarize(a, b, ctrl, gate)
    print(
        publish(
            out / "receipt.json",
            dict(
                assignment=2199,
                revision=plan["revision"],
                plan=pin,
                gate=sig,
                gate_tests="relay21/test_entry.py",
                binding=plan["binding"],
                trial=b["trial"],
                **result,
            ),
        )
    )


if __name__ == "__main__":
    main()
