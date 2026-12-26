"""Authenticated post-processing only. No market or five-minute label reader."""

import argparse
import json
import subprocess
from math import isclose
from pathlib import Path
from time import perf_counter

from research.t0_index_alpha.join.reconcile import read

from . import horizon_rollup as signed
from . import intent_slices as slices
from .grid_run import check, commit, run, sha

parent = signed.job
ROOT = Path("/tmp/wenjie-t0ia-factor-w17")
OUT = ROOT / "outputs"
SIGNATURE = "4480f9629dc2229da0e4d19da3f5007fe834ced1f888087e71665936d8d4da4e"
PINS = {
    "factor-w16": "5a4f18d3a136fced21bac9951ccf55c6d64d675e9eeca2e0f5ae7944080efc98",
    "factor-w15": parent.RECEIPTS["factor15"],
    "exec-w22": parent.RECEIPTS["exec22"],
    "join-w17": parent.RECEIPTS["join17"],
    "ledger-w8": "bfa13ab06bf9c28bc8744d6a766d0020cb6252624cb6913303a1280e7c62dbc0",
}


def git(root):
    check(
        not subprocess.check_output(["git", "-C", str(root), "status", "--porcelain"]),
        "source",
    )
    return subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()


def provenance(trial):
    repo = ROOT / "factor"
    stress, ledger = parent.old.prev.verify_modules()
    check(ledger is run and stress.read is read, "dependencies")
    rev = git(repo)
    execution = parent.ROOT / "execution"
    check(
        git(execution) == parent.EXEC
        and Path(parent.hz.__file__).resolve().is_relative_to(execution),
        "exec",
    )
    scripts = {}
    for f in [
        Path(__file__),
        *(
            Path(mod.__file__)
            for mod in (
                slices,
                signed,
                parent,
                parent.cells,
                parent.old,
                parent.old.rule,
                parent.hz,
                parent.hz.schema,
            )
        ),
    ]:
        if f.name not in ("horizons.py", "panel_v2_schema.py"):
            check(f.resolve().is_relative_to(repo), "factor import")
        h = sha(f.read_bytes())
        if f.name in trial["versions"]:
            check(h == trial["versions"][f.name], "source contract")
        scripts[f.name] = h
    check(
        scripts["horizon_rollup.py"]
        == "64f069d3e31a0ed13ebf6b3c959c800c7507a2dbcb20a30f7ff53d3f6ddfe432",
        "rollup",
    )
    return rev, scripts


def register():
    audit = read(parent.OUT / "audit.json", signed.FULL)
    trial = read(parent.OUT / "trial_count_ledger.json", signed.TRIAL)
    days = audit["calendar"]
    check(
        audit["trial"] == signed.TRIAL
        and trial["versions"]["factor"] == signed.BASE
        and run.digest(trial["frozen"]) == parent.FROZEN
        and trial["reference"] == parent.AUDIT
        and len(days) == 104
        and days
        == sorted(trial["frozen"])
        == sorted(audit["daily"])
        == sorted(trial["prior"])
        and all(parent.old.dev(d) == d and trial["prior"][d] < d for d in days),
        "development",
    )
    check(
        len(slices.RECOVERY) == 7
        and len(slices.PAIRS) == 10
        and len(trial["squeeze_missing"]) == 11,
        "periods",
    )
    rev, scripts = provenance(trial)
    record = {
        "signature": SIGNATURE,
        "receipts": PINS,
        "revision": rev,
        "scripts": scripts,
        "dependencies": trial["versions"],
        "inputs": signed.FULL,
        "parent_trial": signed.TRIAL,
        "frozen": trial["frozen"],
        "daily": audit["daily"],
        "calendar": days,
        "gate": [days[i] for i in parent.old.GATE],
        "prior": trial["prior"],
        "horizons": slices.H,
        "fee_ppm": [90, 590],
        "tick_fen": 1,
        "sweep_yuan": 100000,
        "recovery": slices.RECOVERY,
        "main_delta": 0,
        "factor_delta": 0,
        "counted_in_bh": False,
        "historical_trial": trial["ledger"],
        "inherited": trial["inherited"],
        "market_reads": 0,
        "memory_model": "resident_linear",
        "sample_units": [273, 5944],
        "purpose": "mechanism",
    }
    protocol = commit(OUT / "protocol.json", record, read)
    return audit, trial, record, protocol


def prepare(day, trial, protocol, expected):
    seal = trial["frozen"][day]
    path = OUT / "join" / (day + ".json")
    if not path.exists():
        check(expected is None, "signed freeze missing")
        doc = read(parent.old.OUT / "frozen" / (day + ".json"), seal)
        check(
            doc["pins"]["day"] == day
            and doc["pins"]["trial"] == trial["registered"]
            and doc["prior"] == trial["prior"][day],
            "parent day",
        )
        payload = slices.freeze(day, doc, seal)
        commit(path, payload, read)
    data = read(path, expected)
    check(
        data["day"] == day and data["parent"] == seal and not data["live"] and protocol,
        "frozen",
    )
    return data, sha(path.read_bytes())


def consume(day, trial, record, frozen):
    source = read(parent.OUT / "daily" / (day + ".json"), record["daily"][day])
    check(
        source["pins"]
        == {
            "day": day,
            "trial": signed.TRIAL,
            "frozen": trial["frozen"][day],
            "five": trial["reference_days"][day],
        },
        "details",
    )
    return slices.join_day(frozen, source["result"]["details"])


def verify(evidence, summary, full=True):
    rows = {
        (tuple(r["slice"]), r["h"]): dict(
            zip(
                summary["count_fields"] + summary["amount_fields"],
                r["counts"] + r["amounts"],
                strict=True,
            )
        )
        for r in summary["rows"]
    }
    for axis, mask in evidence.axes():
        if axis[0] not in ("all", "path", "side", "stratum", "liquidity", "clock"):
            continue
        key = ("session", *axis[1:]) if axis[0] == "stratum" else tuple(axis)
        for j, h in enumerate(slices.H):
            c = rows.get((key, h))
            if not mask.any():
                check(not c or not c["intents"], "empty")
                continue
            paired = mask & evidence.ok[:, j] & evidence.funded
            inside = mask & evidence.scope
            check(
                c
                and c["intents"] == mask.sum()
                and c["qty"] == evidence.q[mask].sum()
                and c["nominal_pairs"] == paired.sum()
                and c["limit_inside_funded"] == inside.sum()
                and c["inside_paired"] == (paired & inside).sum()
                and c["inside_exit_gap"] == (inside & evidence.exit[:, j]).sum(),
                "counts",
            )
            if paired.any():
                for k, amount in zip(
                    slices.MONEY, evidence.x[paired, j, 1:].sum(axis=0), strict=True
                ):
                    check(isclose(c[k], amount, abs_tol=1e-6), "amounts")
    if not full:
        return None
    common = evidence.scope & evidence.common
    check(
        len(evidence.q) == 5944
        and evidence.direct.sum() == 5128
        and common.sum() == 2345
        and evidence.scope.sum() == 2612
        and (evidence.funded & evidence.common).sum() == 5406
        and isclose(float(evidence.x[common, -1, -1].sum()), 351166.05, abs_tol=0.005),
        "control",
    )
    check(
        [
            int(
                (
                    evidence.common
                    & evidence.funded
                    & (evidence.limit == slices.LIMITS.index(k))
                ).sum()
            )
            for k in ("outside", "sweep_out", "within")
        ]
        == [2367, 694, 2345],
        "limit",
    )
    return [
        {
            k: rows[("all",), h][k]
            for k in (
                "five_pairs_all",
                "five_exit_missing_all",
                "five_overlap_min",
                "five_overlap_max",
                "five_inside_min",
                "five_inside_max",
                "five_common_min",
                "five_common_max",
            )
        }
        for h in slices.H
    ]


def stage(mode, gate_sha=None, previous_sha=None):
    start = perf_counter()
    for name in ("join", "daily"):
        (OUT / name).mkdir(parents=True, exist_ok=True)
    audit, trial, record, protocol = register()
    expected = {}
    for enabled, name, pin, axis in (
        (mode != "gate", "gate", gate_sha, "gate"),
        (mode == "resume", "audit", previous_sha, "calendar"),
    ):
        if not enabled:
            continue
        check(pin and len(pin) == 64, "expected receipt")
        doc = read(OUT / (name + ".json"), pin)
        check(
            doc["protocol"] == protocol
            and doc["days"] == record[axis] == sorted(doc["chain"])
            and all(doc["chain"][d] == v for d, v in expected.items()),
            "stage",
        )
        expected.update(doc["chain"])
    small = mode in ("gate", "check")
    days = record["gate" if small else "calendar"]
    chain = {}
    items = {}
    slow = 0
    reads = 0
    for day in days:
        tick = perf_counter()
        prev = expected.get(day, [None, None])
        frozen, seal = prepare(day, trial, protocol, prev[0])
        pins = {
            "day": day,
            "protocol": protocol,
            "join": seal,
            "details": record["daily"][day],
        }
        path = OUT / "daily" / (day + ".json")

        def reduce_one(d=day, f=frozen):
            nonlocal reads
            reads += 1
            return consume(d, trial, record, f)

        rows, receipt = parent.checkpoint(path, pins, read, prev[1], reduce_one)
        check(len(rows) == len(frozen["requests"]), "checkpoint")
        items[day] = rows
        chain[day] = [seal, receipt]
        slow = max(slow, perf_counter() - tick)
    signed_axis = read(parent.OUT / "gate.json", signed.GATE) if small else audit
    check(
        signed_axis["calendar"] == days
        and all(signed_axis["daily"][d] == record["daily"][d] for d in days),
        "gate days",
    )
    evidence = slices.Evidence(days, items)
    if small:
        check(len(evidence.q) == 273, "gate count")
    reference = verify(evidence, signed_axis["summary"], not small)
    result = evidence.summary()
    result.update(
        protocol=protocol,
        chain=chain,
        days=days,
        schema=slices.schema(),
        five_reference=reference,
        unknown=204,
        squeeze_missing=11,
        market_reads=0,
    )
    name = "gate" if small else "audit"
    digest = commit(OUT / (name + ".json"), result, read)
    print(
        json.dumps(
            {
                "stage": mode,
                "days": len(days),
                "intents": len(evidence.q),
                "input_reads": reads,
                "market_reads": 0,
                "trial": protocol,
                "sha256": digest,
                "slowest": slow,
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
