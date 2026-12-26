"""Anonymous margins from signed diagnostics only, with no access to the market reader."""

import argparse
import json
import subprocess
from collections import Counter, defaultdict
from itertools import product
from math import isclose
from pathlib import Path
from time import perf_counter

from research.t0_index_alpha.join.reconcile import read

from . import grid_horizons as job
from .grid_run import check, commit, run, sha
from .horizon_cells import (
    BOARDS,
    CELLS,
    LIMITS,
    H,
    bounds,
)

BASE = "14b3cd77ede7b2a901bec019528e8e63be4423b9"
FULL = "106670f28a7630e333570ce6c0126b4946a4d50856041d9a02cad3a3a78ed663"
GATE = "e8c80f56cd82c202d29f2f8b5c2eb4d0a0d56f701fe3c72209d7b4eb533d5a12"
TRIAL = "8c0dcb115a1f562dc9fdf3dd287e6d82edf8b47ba809d8911f7f73bf6beba09f"
ROOT = job.ROOT / "rollup"
SIDES = ("buy", "sell")
PHASE = ("am", "pm")
DIMS = tuple((*mb, s, p) for mb, s, p in product(BOARDS, SIDES, PHASE))
BASE_FIELDS = (
    "intents",
    "qty",
    "gross_fen",
    "cash_fen",
    "reserve_fen",
    "no_budget",
    "reduced",
    "funded",
    "limit_inside_funded",
    "missing_entry_bbo",
    "missing_exit_bbo",
    "proxy_pairs",
    "nominal_pairs",
    "inside_paired",
    "inside_exit_gap",
    "entry_no_exit_qty",
    "paired_qty",
)
OVERLAP = (
    "missing_both",
    "entry_only_gap",
    "exit_only_gap",
    "missing_union",
    "outside_exit_gap",
    "sweep_out_exit_gap",
    "within_exit_gap",
    "funded_outside",
    "funded_sweep_out",
    "common",
    "common_funded",
    "common_inside",
    "common_qty",
    "common_inside_qty",
    "inside_min5",
    "inside_max5",
    "common_inside_min5",
    "common_inside_max5",
)
FIELDS = BASE_FIELDS + OVERLAP
MONEY = (
    "next_mid_yuan",
    "entry_spread_yuan",
    "entry_impact_yuan",
    "entry_fee_yuan",
    "exit_spread_yuan",
    "exit_impact_yuan",
    "exit_fee_yuan",
    "proxy_net_yuan",
)


def split(rows, ref):
    cells = defaultdict(Counter)
    groups = defaultdict(Counter)
    for x in rows:
        dims = tuple(x["dims"])
        label, cell = x["limit"], x["cell"]
        check(dims in DIMS and label in LIMITS and cell in CELLS, "closed vocabulary")
        common = all(x["metrics"][h].get("proxy_pairs", 0) for h in H)
        for h in H:
            c = Counter(x["metrics"][h])
            a, b = c["missing_entry_bbo"], c["missing_exit_bbo"]
            check(a in (0, 1) and b in (0, 1) and c["entry_ok"] == 1, "quote margins")
            z = Counter({k: c[k] for k in BASE_FIELDS})
            z.update(
                missing_both=a * b,
                entry_only_gap=a * (1 - b),
                exit_only_gap=b * (1 - a),
                missing_union=max(a, b),
                outside_exit_gap=c["outside_missing_exit"],
                sweep_out_exit_gap=c["sweep_out_missing_exit"],
                within_exit_gap=c["within_missing_exit"],
                funded_outside=c["outside_funded"],
                funded_sweep_out=c["sweep_out_funded"],
                common=int(common),
                common_funded=int(common) * c["funded"],
                common_inside=int(common) * c["inside_paired"],
                common_qty=int(common) * c["qty"],
                common_inside_qty=int(common) * c["inside_paired"] * c["qty"],
            )
            if c["nominal_pairs"]:
                check(
                    isclose(
                        c[MONEY[0]] - sum(c[k] for k in MONEY[1:-1]),
                        c[MONEY[-1]],
                        abs_tol=1e-7,
                    ),
                    "nominal cost",
                )
                for k in MONEY:
                    z[k] = c[k]
                    if common:
                        z["common_" + k] = c[k]
            groups[dims, h].update(z)
            cells[cell, h].update(z)
    for (dims, h), z in groups.items():
        m, board, s, phase = dims
        parent = ref[f"{m}/{s}/{phase}/{board}"]
        n = parent["first"]
        check(n == z["intents"] and parent["entry_missing"] == 0, "reference margin")
        for subset, stem in (
            ("inside_paired", "inside"),
            ("common_inside", "common_inside"),
        ):
            lo, hi = bounds(n, parent.get("proxy_n", 0), z[subset])
            z[stem + "_min5"] = lo
            z[stem + "_max5"] = hi
    return groups, cells


def pack(c, fields):
    out = [c[k] for k in fields] + [
        c.get(prefix + k) for prefix in ("", "common_") for k in MONEY
    ]
    check(all(v is None or type(v) in (int, float) for v in out), "numeric output")
    return out


def append_days(groups, cells, day, by_day, totals):
    # Dense calendar, including board-session cells without an application.
    by_day.append([day, [[pack(groups[dims, h], FIELDS) for h in H] for dims in DIMS]])
    for (dims, h), v in groups.items():
        for axis in [
            ("all",),
            ("side", dims[2]),
            ("market", dims[0], dims[2]),
            ("session", *dims),
        ]:
            totals[axis, h].update(v)
    for key, v in cells.items():
        cell, h = key
        totals[("liquidity", cell), h].update(v)


def stage(mode, expected=None):
    start = perf_counter()
    root = Path(__file__).resolve().parents[3]
    rev = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()
    check(
        not subprocess.check_output(["git", "-C", str(root), "status", "--porcelain"]),
        "dirty",
    )
    trial = read(job.OUT / "trial_count_ledger.json", TRIAL)
    check(
        trial["versions"]["factor"] == BASE
        and run.digest(trial["frozen"]) == job.FROZEN
        and all(
            sha(Path(mod.__file__).read_bytes())
            == trial["versions"][Path(mod.__file__).name]
            for mod in (job, job.cells, job.old, job.old.rule)
        ),
        "reader source",
    )
    name = "gate" if mode in ("gate", "check") else "audit"
    pin = GATE if name == "gate" else FULL
    audit = read(job.OUT / (name + ".json"), pin)
    check(
        audit["trial"] == TRIAL and sorted(audit["daily"]) == audit["calendar"], "input"
    )
    ROOT.mkdir(exist_ok=True)
    header = {
        "source": rev,
        "script": sha(Path(__file__).read_bytes()),
        "source_commit": BASE,
        "audit": FULL,
        "gate": GATE,
        "trial": TRIAL,
        "factor_delta": 0,
        "main_delta": 0,
        "fields": FIELDS,
        "amounts": MONEY,
        "horizons": H,
        "dims": DIMS,
        "calendar": sorted(trial["frozen"]),
    }
    protocol = commit(ROOT / "protocol.json", header, read)
    outputs = []
    totals = defaultdict(Counter)
    slow = 0
    nonempty = 0
    for day in audit["calendar"]:
        t = perf_counter()
        source = read(job.OUT / "daily" / (day + ".json"), audit["daily"][day])
        check(
            source["pins"]
            == {
                "day": day,
                "trial": TRIAL,
                "frozen": trial["frozen"][day],
                "five": trial["reference_days"][day],
            },
            "daily binding",
        )
        rows = source["result"]["details"]
        nonempty += len({r["dims"][0] for r in rows})
        ref = read(
            job.old.OUT / "daily" / (day + ".json"), trial["reference_days"][day]
        )
        groups, cells = split(rows, ref["result"]["outcomes"])
        append_days(groups, cells, day, outputs, totals)
        slow = max(slow, perf_counter() - t)
    summary = audit["summary"]
    for row in summary["rows"]:
        axis, h = tuple(row["slice"]), row["h"]
        if (axis, h) not in totals:
            continue
        c = totals[axis, h]
        check(
            all(
                c[k] == v
                for k, v in zip(summary["count_fields"], row["counts"], strict=True)
                if k in BASE_FIELDS
            ),
            "signed counts",
        )
        check(
            all(
                c.get(k) == v or (v is not None and isclose(c[k], v, abs_tol=1e-6))
                for k, v in zip(summary["amount_fields"], row["amounts"], strict=True)
                if k in MONEY
            ),
            "signed money",
        )
    count = totals[("all",), H[0]]["intents"]
    result = {
        "protocol": protocol,
        "parent": pin,
        "days": outputs,
        "intent_count": count,
        "nonempty_market_days": nonempty,
        "market_reads": 0,
        "groups": [
            [list(axis), h, pack(v, FIELDS if axis[0] != "liquidity" else FIELDS[:-4])]
            for (axis, h), v in sorted(totals.items())
        ],
    }
    path = ROOT / (name + ".json")
    if mode in ("check", "resume"):
        check(
            expected and path.is_file() and sha(path.read_bytes()) == expected, "repeat"
        )
    digest = commit(path, result, read)
    print(
        json.dumps(
            {
                "stage": mode,
                "days": len(outputs),
                "intents": count,
                "input_reads": 0,
                "trial": protocol,
                "sha256": digest,
                "slowest": slow,
                "wall": perf_counter() - start,
            }
        )
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("gate", "check", "audit", "resume"))
    p.add_argument("--expected")
    args = p.parse_args()
    stage(args.mode, args.expected)
