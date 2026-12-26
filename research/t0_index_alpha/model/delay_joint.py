"""Verify the signed 99-day joint comparison from anonymous amounts alone."""

import argparse
import gzip
import json
from hashlib import sha256
from pathlib import Path
from statistics import mean

from .cost_bridge import immutable
from .delay_targets import registration
from .shards import require


def split_head(original, covered, ranked):
    return {
        "rankhead": ranked - original,
        "pure_head": ranked - covered,
        "elig_head": covered - original,
    }


def reconcile(task, local):
    reg = registration()
    (joint,) = task.glob("*-joint35.json")

    def get(p, pin):
        raw = p.read_bytes()
        require(sha256(raw).hexdigest() == pin, "source hash")
        return json.loads(gzip.decompress(raw) if p.suffix == ".gz" else raw)

    comparison = get(joint, reg["joint"])
    require(
        sha256(joint.with_suffix(".py").read_bytes()).hexdigest()
        == comparison["script"]
        == reg["joint_script"],
        "script",
    )
    lock = get(task / "model-w32-verified.json", reg["upstream"]["model-w32"])
    path = local / "w32"
    signed = get(path / "model-w32-receipt.json", lock["digest"])
    d, c = [
        get(path / n, signed["artifacts"][n])
        for n in ("anonymous.json.gz", "denominators.json")
    ]
    refs = get(local / "w31/bundle.json", signed["bundle_sha256"])["reference"]
    rows = comparison["rows"]
    days = d["groups"]["adjacent"]
    require(
        len(rows) == 24 and len(days) == 99 and set(days) <= set(reg["calendar"][117:]),
        "joint scope",
    )
    check = {}
    for key in rows:
        vals = []
        for day in days:
            amounts = []
            for mode in ["market2", "fill"]:
                k = key + "/" + mode
                a = dict(
                    zip(d["lag_fields"], d["days"][day]["lag"][k]["all"], strict=True)
                )
                b = dict(zip(c["fields"], c["days"][day][k]["all"], strict=True))
                require(
                    a["comparable"] == 1
                    and b["missing_outcome"] == 0
                    and abs(a["principal_old"] - a["principal_new"]) < 1e-6,
                    "pair",
                )
                amounts.extend(
                    [
                        (b["principal"], b["original_net"]),
                        (a["principal_old"], a["gross"]),
                        (a["principal_new"], a["ranked"]),
                    ]
                )
            p = min(x for x, y in amounts)
            require(p > 0, "empty allocation")
            u, v1, z, f, v2, n = [p * y / x for x, y in amounts]
            delta = split_head(u, v1, z)
            delta.update(
                fill=f - u,
                rank=n - v2,
                eligibility=v2 - f,
                joint=n - u,
                same_filter=n - v1,
                vs_rankhead=n - z,
                cash=p,
            )
            for arm in ("D", "B"):
                old = refs[day][key.rsplit("/", 1)[0] + "/" + arm]
                q = min(old["principal"], p)
                delta["vs_" + arm] = (
                    q / p * n - q / old["principal"] * old["original"][-1]
                )
            vals.append(delta)
        totals = {t: mean(x[t] for x in vals) for t in vals[0]}
        for t in rows[key]:
            require(abs(totals[t] - rows[key][t]["mean"]) < 1e-6, "joint mean")
        check[key] = totals
    return {"joint": reg["joint"], "days": len(days), "means": check, "formal_days": 0}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", required=True, type=Path)
    parser.add_argument("--local", required=True, type=Path)
    args = parser.parse_args()
    print(immutable(args.local / "w33/joint.json", reconcile(args.task, args.local)))


if __name__ == "__main__":
    main()
