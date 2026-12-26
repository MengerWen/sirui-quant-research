"""Run the signed grid220 reference and the fixed W22 diagnostic on wenjie."""

import argparse
import inspect
import json
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from time import perf_counter

from . import grid_run as old
from . import horizon_cells as cells
from .grid_run import MARKETS, check, commit, run, sha, source
from .horizon_cells import H, hz

ROOT = Path("/tmp/wenjie-t0ia-factor-w16")
OUT = ROOT / "outputs"
EXEC = "b7c0ceddecc4d7ae31f392f02f9ede1fc7718c7c"
PARENT = "9d422cf764a59f0dec2552e656f302ae181e5d32"
AUDIT = "307a669fb9bf19fb0780817d6dc433999a880661555b6b2aeb7295d44d3a4251"
TRIAL = "a9f26bbec90afdb55e275ab1760cc352f49477ab628be3c98c8d365b7c5aa960"
FROZEN = "042d2f2c73e326e2ee8ad216c4946b1baa6e90cbf7260b979d5189b6d7f56b7d"
GRID = "9850ff319d9f7bcd1a6cd7f10b5db556c1a6054dec41722217287500f72ad7c0"
RECEIPTS = {
    "factor15": "bcc8028dedfdd16f148d7e8287e803347d3c77e648dcf0fa03adf4516a8c83e9",
    "exec22": "60cb7d803173875f910816c97002505115d185b9c831b5a30199279538c9d935",
    "join17": old.CONTROL["join17"],
    "plan": "0f173928260f1977e689fee864e2945825c3ba2434830a2d24005d041729c702",
    "left": "c8865cdb6fa387829c94ccba08df62b9d40eea2763da48a9a56e0e6f85a3c370",
}


def identities():
    versions = {}
    for name, mod in (("execution", hz), ("factor", cells)):
        root = ROOT / name
        check(
            Path(mod.__file__).resolve().is_relative_to(root)
            and not subprocess.check_output(
                ["git", "-C", str(root), "status", "--porcelain"]
            ),
            "version",
        )
        versions[name] = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
        ).strip()
    check(
        versions["execution"] == EXEC and hz.PRODUCER == old.PRODUCER, "execution pin"
    )
    versions.update(old.prev.REVISIONS)
    for mod, pin in (
        (hz, "2350daf179b7bce659de4b3f83407cb64ad4933467063194379c08d91a9748d7"),
        (hz.schema, "c19338408971cbaf4f1f428875da1dc937dc93d7e9bd8fe3b15c68e594a46b5a"),
        (
            hz.key_for,
            "49eb739761f226e801f094beb2fbe894572905669c63b765a2c2e59226904aca",
        ),
        (
            hz.exit_decision_ns_v4,
            "4be17dc75a2f2aa7397ba7a53795f4b7345f293c2c04034f1f17a502aef05321",
        ),
        (
            hz.fingerprint,
            "ce86470d2ca735ea82c9039ef02a466fa39210a3dab55dce1b77086c6fd2ef1a",
        ),
    ):
        f = Path(inspect.getfile(mod))
        check(sha(f.read_bytes()) == pin, "plan code")
        versions[f.name] = pin
    for f in (
        Path(__file__),
        Path(cells.__file__),
        Path(old.__file__),
        Path(old.rule.__file__),
    ):
        check(f.resolve().is_relative_to(ROOT / "factor"), "script")
        versions[f.name] = sha(f.read_bytes())
    return versions


def parents(read, calendar):
    trial = read(old.OUT / "trial_count_ledger.json", TRIAL)
    audit = read(old.OUT / "audit.json", AUDIT)
    days = audit["calendar"]
    mapping = trial["inputs"]["prior"]
    check(
        trial["revision"] == PARENT
        and trial["fingerprint"] == old.accounting.fingerprint(trial["attempt"])
        and trial["inputs"]["calendar"] == hz.CALENDAR
        and audit["trial"] == TRIAL
        and len(days) == 104
        and sorted(mapping) == days == sorted(audit["daily"])
        and set(days) <= set(calendar)
        and audit["unknown_weight_days"] == 204,
        "signed sample",
    )
    docs = {}
    hashes = {}
    n = Counter()
    for d in days:
        daily = read(old.OUT / "daily" / (d + ".json"), audit["daily"][d])
        result = daily["result"]
        hashes[d] = result["frozen_sha"]
        doc = read(old.OUT / "frozen" / (d + ".json"), hashes[d])
        check(
            doc["pins"]
            == daily["pins"]
            == {"day": d, "prior": mapping[d], "trial": TRIAL, "old": audit["old_sha"]}
            and doc["prior"] == mapping[d] < d
            and result["free_fen"] == doc["free_fen"],
            "day bind",
        )
        cells.verify_plans(d, doc)
        for p in doc["plans"]:
            n[p["market"], p["side"]] += 1
            n["fixed"] += int(cells.compatible(p))
        docs[d] = (doc["plans"], result["outcomes"])
    check(
        run.digest(hashes) == FROZEN
        and n["fixed"] == 5128
        and [n[m, s] for m in MARKETS for s in ("buy", "sell")]
        == [906, 3212, 429, 1397],
        "population",
    )
    return trial, audit, docs, hashes


def register(versions, calendar, audit, trial, hashes, objects):
    inputs = trial["inputs"]
    check(
        run.digest([objects[d, m] for d in audit["calendar"] for m in MARKETS])
        == inputs["contracts"],
        "contracts",
    )
    starts = [t for t in hz.GRID if t + 15 * hz.M in hz.GRID]
    check(
        hz.GRID == tuple(old.rule.GRID)
        and run.digest(hz.GRID) == GRID
        and len(starts) == 7
        and H == ("3m", "15m", "30m", "60m", "session_end")
        and all("5m_" not in x.replace("15m_", "") for x in hz.FIELDS)
        and all(hz.timing(t, "5m")[1:] == (5, False, False) for t in old.rule.TIMES),
        "schedule",
    )
    squeeze = [d for d in calendar if "2024-09-24" <= d <= "2024-10-15"]
    check(len(squeeze) == 11 and not set(squeeze).intersection(hashes), "regime")
    return {
        "versions": versions,
        "parent": PARENT,
        "receipts": RECEIPTS,
        "calendar": hz.CALENDAR,
        "registered": TRIAL,
        "reference": AUDIT,
        "prior": inputs["prior"],
        "contracts": inputs["contracts"],
        "frozen": hashes,
        "reference_days": audit["daily"],
        "squeeze_missing": squeeze,
        "grid": hz.GRID,
        "gate": old.GATE,
        "starts": starts,
        "horizons": H,
        "labels": "conditional_post_only",
        "fee_ppm": [90, 590],
        "sweep_yuan": 100000,
        "reference_only": "5m",
        "eligibility": False,
        "ledger": trial["fingerprint"],
        "inherited": trial["inherited"],
        "parent_delta": trial["factor_delta"],
        "factor_delta": 0,
        "main_delta": 0,
        "counted_in_bh": False,
        "p": None,
        "q": None,
    }


def compute(day, plans, objects, reference, seal, calendar, load):
    reports = []
    details = []
    for m in MARKETS:
        proof, cache = objects[day, m]
        panel = {
            "date": day,
            "market": m,
            "identity": cache["tags"]["t0fp_identity"],
            "parquet_sha256": proof["parquet_sha256"],
            "parquet_bytes": cache["key"]["bytes"],
            "input_sha256": cache["tags"]["t0fp_input_sha256"],
            "binary_sha256": proof["binary"],
            "panel_rows": cache["rows"],
        }
        report, rows = cells.inspect_market(
            day,
            m,
            [p for p in plans if p["market"] == m],
            panel,
            reference,
            seal,
            lambda market=m: load(day, market),
            calendar,
        )
        reports.append(report)
        details.extend(rows)
    return {"fixed": reports, "details": details}


def checkpoint(path, pins, read, expected, calculate):
    if expected is not None:
        check(path.is_file(), "missing signed checkpoint")
    if not path.exists():
        commit(path, {"pins": pins, "result": calculate()}, read)
    doc = read(path, expected)
    check(doc["pins"] == pins, "day provenance")
    return doc["result"], sha(path.read_bytes())


def stage(mode, gate_sha=None, previous_sha=None):
    start = perf_counter()
    versions = identities()
    stress, ledger = old.prev.verify_modules()
    check(ledger is run, "ledger")
    read = stress.read
    calendar = sorted(map(str, stress.weights.projection.PREV))
    check(
        len(calendar) == 308
        and sha(("\n".join(calendar) + "\n").encode()) == hz.CALENDAR,
        "calendar",
    )
    trial, audit, docs, hashes = parents(read, calendar)
    days = audit["calendar"]
    four = [days[i] for i in old.GATE]
    objects = old.catalog(read, days, hz.CALENDAR)
    (OUT / "daily").mkdir(parents=True, exist_ok=True)
    record = register(versions, calendar, audit, trial, hashes, objects)
    trial_sha = commit(OUT / "trial_count_ledger.json", record, read)
    expected = {}
    for enabled, name, digest, scope in (
        (mode != "gate", "gate", gate_sha, four),
        (mode == "resume", "audit", previous_sha, days),
    ):
        if enabled:
            check(digest and len(digest) == 64, "signed parent")
            saved = read(OUT / (name + ".json"), digest)
            check(
                saved["trial"] == trial_sha
                and sorted(saved["daily"]) == saved["calendar"] == scope
                and all(saved["daily"][d] == v for d, v in expected.items()),
                "signed stage",
            )
            expected.update(saved["daily"])
    active = four if mode in ("gate", "check") else days
    client = None
    reads = set()

    def load(day, m):
        nonlocal client
        check(
            day in active and (day, m) not in reads and mode in ("gate", "audit"),
            "source scope",
        )
        reads.add((day, m))
        if client is None:
            client = source.LargeObjectNativeS3("wenjie")
            client._ctrl.connection = source._CheckedConnection(
                "127.0.0.1", 9000, timeout=18
            )
        return old.partition(client, day, m, *objects[day, m], payload=True)

    totals = defaultdict(Counter)
    daily = {}
    by_day = {}
    slowest = 0.0
    for day in active:
        tick = perf_counter()
        path = OUT / "daily" / (day + ".json")
        plans, outcomes = docs[day]
        pins = {
            "day": day,
            "trial": trial_sha,
            "frozen": hashes[day],
            "five": audit["daily"][day],
        }

        def calculate(d=day, p=plans, b=pins, ref=outcomes):
            result = compute(d, p, objects, b["five"], b["frozen"], calendar, load)
            list(cells.reference_bounds(result["details"], ref))
            return result

        result, daily[day] = checkpoint(path, pins, read, expected.get(day), calculate)
        rows = result["details"]
        check(
            {r["id"] for r in rows}
            == {cells.intent(p, hashes[day])["id"] for p in plans}
            and len(rows) == len(plans),
            "preserved",
        )
        sums = cells.group(rows, outcomes)
        by_day[day] = sums[("all",), H[0]]
        for key, c in sums.items():
            totals[key].update(c)
        slowest = max(slowest, perf_counter() - tick)
    final = {
        "calendar": active,
        "daily": daily,
        "trial": trial_sha,
        "unknown_weight_days": 204,
        "squeeze_missing": 11,
        "summary": cells.summarize(totals, by_day),
        "days": [
            {"day": d, "n": c["intents"], "gross_fen": c["gross_fen"], "qty": c["qty"]}
            for d, c in by_day.items()
        ],
    }
    label = "gate" if active == four else "audit"
    digest = commit(OUT / (label + ".json"), final, read)
    print(
        json.dumps(
            {
                "stage": mode,
                "days": len(active),
                "sha256": digest,
                "trial": trial_sha,
                "input_reads": len(reads),
                "slowest": slowest,
                "wall": perf_counter() - start,
                "intents": sum(len(docs[d][0]) for d in active),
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
