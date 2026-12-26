"""Anonymous W32 denominator and capital appendix, read only signed day summaries."""

import argparse
import gzip
import json
import math
from pathlib import Path

from research.t0_index_alpha.model.cost_bridge import agree, immutable
from research.t0_index_alpha.model.frozen_rank import oof, require, sha256_file
from research.t0_index_alpha.model.inventory_rank import ROOT as W29

BOARDS = ("00", "30")
COUNTS = ("pool", "eligible", "slots_2", "wasted_2", "kept_2")
FIELDS = (
    *COUNTS,
    "allocated",
    "principal",
    "original_net",
    "missing_date",
    "missing_date_cash",
    "missing_prior",
    "missing_prior_cash",
    "covered_slots",
    "covered_principal",
    "paired_principal",
    "scaled_out",
    "zero",
    "no_pair",
    "missing_outcome",
    "outcome_missing_old",
    "outcome_missing_new",
    "entered",
    "displaced",
)


def amounts(raw, outcome, key, b):
    scope, _, arm, method = key.split("/")
    info = raw["cells"][key + "/" + b]
    n, p = info["n"], info["principal"]
    counts = [
        sum(raw["counts"][f"{scope}/{arm}/{t}"][col] for t in BOARDS if b in ("all", t))
        for col in COUNTS
    ]
    require(
        counts[2] == counts[3] + counts[4]
        and n >= counts[4]
        and (method == "fill" or n == counts[4]),
        "original slots",
    )
    start = [*counts, n, p, info["net"]]
    if not outcome["lag"]:
        return [
            *start,
            n,
            p,
            None,
            None,
            None,
            None,
            None,
            None,
            int(n == 0),
            None,
            None,
            None,
            None,
            None,
            None,
        ]
    v = outcome["lag"][key][b]
    require(n == v[0] == v[1] + v[2] and v[4] == v[5], "slot coverage")
    covered = p - v[6]
    # Compare the gross side of the equal-principal pair with the unscaled
    # covered original. Rotation between boards can change the ranked side.
    require(v[8] <= covered + 1e-7, "same capital")
    total = outcome["lag"][key]["all"]
    return [
        *start,
        0,
        0,
        v[1],
        v[6],
        v[2],
        covered,
        v[8],
        covered - v[8],
        int(n == 0),
        int(total[2] == 0),
        int(total[2] > 0 and not v[7]),
        v[12],
        v[13],
        v[4],
        v[5],
    ]


def appendix(reg, anon, source):
    days = {}
    keys = sorted(anon["lag"]["all"])
    require(len(keys) == 48 and sorted(anon["days"]) == reg["days"], "scope")
    for d in reg["days"]:
        require("2024-07-01" <= d <= "2025-09-30", "date")
        meta = reg["calendar"][d]
        raw = source(d, meta["result_sha256"])
        require(raw["date"] == d and raw["plan"] == meta["plan_sha256"], "identity")
        outcome = anon["days"][d]
        require(
            bool(outcome["lag"]) == (d in anon["groups"]["adjacent"]),
            "archive coverage",
        )
        rows = days[d] = {}
        for k in keys:
            z = rows[k] = {b: amounts(raw, outcome, k, b) for b in ("all", *BOARDS)}
            for i, col in enumerate(FIELDS):
                if (
                    col not in ("zero", "no_pair", "missing_outcome")
                    and z["all"][i] is not None
                ):
                    agree(z["all"][i], z["00"][i] + z["30"][i])
    sums = {}
    for group, dates in anon["groups"].items():
        group_rows = sums[group] = {}
        for k in keys:
            group_rows[k] = {}
            for b in ("all", *BOARDS):
                columns = zip(*(days[d][k][b] for d in dates), strict=True)
                group_rows[k][b] = [
                    math.fsum(x for x in column if x is not None)
                    if any(x is not None for x in column)
                    else None
                    for column in columns
                ]
    return {"fields": FIELDS, "days": days, "sums": sums}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", required=True)
    parser.add_argument("--anonymous", required=True)
    args = parser.parse_args()
    root = Path("/tmp/wangly-t0ia-model-w32")
    packet = root / "anonymous.json.gz"
    require(
        sha256_file(packet) == args.anonymous
        and sha256_file(root / "host/full.json") == args.full,
        "pins",
    )
    data = json.loads(gzip.decompress(packet.read_bytes()))
    require(data["full"] == args.full, "receipt")
    bundle = oof._load(root / "bundle.json", data["bundle"])

    def read(d, pin):
        return oof._load(W29 / "output/days" / (d + ".json"), pin)["data"]

    doc = appendix(bundle["registration"], data, read)
    h = immutable(root / "denominators.json", dict(anonymous=args.anonymous, **doc))
    print(json.dumps({"sha256": h}))


if __name__ == "__main__":
    main()
