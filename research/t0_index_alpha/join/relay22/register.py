"""Prepare anonymous control pins locally. Business objects stay on wenjie."""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from relay21.launch import PILOT, PINS, SIG, git, load, publish, require, sha

SIGS = {k: SIG[k] for k in ("factor-w19", "factor-w18", "ledger-w8", "ledger-w9")}
SIGS.update(
    {
        "factor-w17": "de5d0505cf2ab33d2cc62d90605c923b781ef929fa21cbe6281b88fcc1d937a1",
        "factor-w15": "bcc8028dedfdd16f148d7e8287e803347d3c77e648dcf0fa03adf4516a8c83e9",
        "exec-w25": "339298ab74789ab90b4ca6c14059f2230d3f257256c5ee8d6b5f4dd6f283010b",
        "join-w21": "3870bc8e85b426faee22eb42476ad6a09a075fde9c67303ce45399094f51b6ed",
    }
)
EXEC = "18234c63abcc6a1ea798b835cfb7bc8ccb6108c1"
PRE = "1370291a78214fe474e59ef85da3a32ba664486d"


def register(task, out):
    out.mkdir(exist_ok=True, parents=True)
    seals = {k: load(task / (k + "-verified.json"), s) for k, s in SIGS.items()}
    docs = {k: load(v["source"], v["digest"]) for k, v in seals.items()}
    w, e, f = docs["join-w21"], docs["exec-w25"], docs["factor-w18"]
    b = load(Path(seals["join-w21"]["source"]).with_name("binding.json"), w["binding"])
    require(
        w["revision"] == PRE
        and seals["exec-w25"]["revision"] == EXEC
        and seals["factor-w19"]["revision"] == PINS["factor"]
        and w["binding"]
        == "d7cad7f5156f04b61830bce204db94448570a4c4637cdf45f3bea439aa5bec40"
        and b["chain"] == docs["factor-w19"]["signed_days"]
        and b["parent"] == f["signed_days"]
        and b["pilot"] == PILOT == sorted(e["daily_hashes"])
        and b["days"]
        == sorted(w["daily"])
        == sorted(seals["factor-w15"]["frozen_day_hashes"])
        and b["days"][-1] <= "2025-09-30"
        and len(b["days"]) == 104,
        "bindings",
    )
    require(
        git(
            "diff",
            "--name-only",
            PRE,
            "--",
            "research/t0_index_alpha/join/relay21",
            "research/t0_index_alpha/join/after",
            "research/t0_index_alpha/join/reconcile.py",
        )
        == b"",
        "W21",
    )
    ref = {
        day: {
            budget: {
                k: v
                for k, v in x.items()
                if k in ("sell_delta", "buy_contribution", "relief", "sell_scenario")
            }
            | {
                a: {k: v for k, v in x[a].items() if k != "costs"}
                for a in ("buy", "solo", "both")
            }
            for budget, x in by.items()
        }
        for day, by in w["daily"].items()
    }
    return publish(
        out / "plan.json",
        {
            "assignment": 2207,
            "signature": "4a97c7b5edee4280b5d6145920b5589bea7f6fc5d17ba5fe8e36174703235b41",
            "seals": SIGS,
            "versions": {k: v["revision"] for k, v in seals.items()},
            "sources": {k: v["digest"] for k, v in seals.items()},
            "deps": PINS,
            "exec25": EXEC,
            "scope": "independent conditional days",
            "fee_ppm": [90, 590],
            "ack_ms": 50,
            "trial_delta": 0,
            "endpoints": ["60m", "session_end"],
            "modes": ["base", "strict"],
            "memory": "resident_linear",
            "root": "/tmp/wenjie-t0ia-",
            "binding": publish(out / "binding.json", b),
            "calendar": b["days"],
            "reference": publish(out / "reference.json", ref),
            "w15": seals["factor-w15"]["frozen_day_hashes"],
            "w17": f["parent_days"],
            "w18": f["protocol"],
            "w25_plan": e["plan"],
            "w25_days": e["daily_hashes"],
            "w25_summary": e["summary_sha256"],
            "gate": PILOT,
            "reuse": {
                k: sha((HERE.parent / k).read_bytes().replace(b"\r\n", b"\n"))
                for k in (
                    "relay21/launch.py",
                    "relay21/adapter.py",
                    "after/launch.py",
                    "reconcile.py",
                )
            },
        },
    )


if __name__ == "__main__":
    print(register(*[Path(x).resolve() for x in sys.argv[1:]]))
