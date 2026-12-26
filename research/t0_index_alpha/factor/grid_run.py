"""Wenjie only. Pre-registered fixed-grid diagnostic on signed single-day objects."""

import argparse
import gzip
import json
import subprocess
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import pyarrow as pa
import pyarrow.parquet as pq
from research.t0_index_alpha.ledger import run

from research.t0_eval_fixture.execution import dev

from . import accounting
from . import grid220 as rule
from . import r6_shock as prev
from . import run_adapter as source
from .r6_shock import MARKETS, check

ROOT = Path("/tmp/wenjie-t0ia-factor-w15")
OUT = ROOT / "outputs"
PRODUCER = "15bdae1729e7143a29bcc5bd1da2a320aa09467f"
PUBLICATION = {"XSHE": PRODUCER, "XSHG": "4128698f0aa3bab93f0981f58d7d8c852e2762eb"}
GATE = (0, 34, 69, 103)
CONTROL = {
    "wave_spec": "d3d4ef5ff5d241420b4d50ca8ca1c59c0af75dc5996a1bd229aef04ff1aa441d",
    "decision6": "7657e651e207972dec94b8d053efd890fa5f4b93ba9bb643dea2d9fbcea83578",
    "factor14": "1a3330d21dc2d3fec684b7b21bb690dd31e528a7c3f0513c46ceb26a179d34d6",
    "join16": "b928c55905b9d50afb3ed5ab0f5d3f3dceecda9d78f89b00f25c4ea6552ed9bb",
    "join17": "d5a1ed3d591d35282d6b59dcf389a4356e49e102b13838f6347267d144e4d238",
    "exec15": "c839369cfd282b2b64341660a74674905e524eefdac771a5328b9c999237cc22",
}


def sha(raw):
    return sha256(raw).hexdigest()


def revisions():
    root = ROOT / "factor"
    check(
        Path(__file__).resolve().is_relative_to(root)
        and Path(source.__file__).resolve().is_relative_to(root),
        "factor source",
    )
    check(
        not subprocess.check_output(["git", "-C", str(root), "status", "--porcelain"]),
        "dirty",
    )
    return subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()


def register(rev, manifest):
    attempt = {
        "source_sha": run.digest([rev, prev.REVISIONS, PRODUCER]),
        "sample": run.digest(manifest),
        "feature": rule.NAME,
        "label": "h1_mid_and_two_sweep_legs",
        "model": "fixed",
        "basket": "prior_positive_range",
        "parameters": {
            "times_ns": rule.TIMES,
            "trigger": 0,
            "median": "exchange",
            "spread_bp": [0, 18],
            "residual_bp": [-220, 220],
            "first": "stock_day",
            "hold_ns": 300 * rule.NS,
            "budget": rule.BUDGET,
            "notional_yuan": 97000000,
            "fee_ppm": [90, 590],
            "gate": GATE,
        },
        "execution": "snap_v4_448b/15s_60s/100k/diagnosis_only",
        "attempt_id": rule.NAME,
    }
    return {
        "controller": CONTROL,
        "revision": rev,
        "inputs": manifest,
        "attempt": attempt,
        "fingerprint": accounting.fingerprint(attempt),
        "lane": "factor",
        "inherited": accounting.INHERITED,
        "main_delta": 0,
        "factor_delta": 1,
        "counted_in_bh": False,
        "p": None,
        "q": None,
        "prior_pending_preserved": True,
    }


def commit(path, obj, read):
    if not path.exists():
        run.publish(path, obj)
    check(read(path) == json.loads(run.encode(obj)), "changed checkpoint")
    return sha(path.read_bytes())


def ranges(w):
    records = w.metadata(
        w.ZERO / "probe-r01.json",
        "6781fa3e2d021e407c469796edad505faa54f8a5f2114a272e19023725589ca0",
        "4e57a4b1c50ea3bf301bca5e39a1b068e76391b8",
    )
    previous = {str(p): str(d) for d, p in w.projection.PREV.items()}
    by_day = {}
    for tag, (lo, hi, n, xz, payload) in w.RANGES.items():
        scope = sorted(p for p in previous if lo <= p <= hi)
        check(
            len(scope) == n
            and scope[0] == lo
            and scope[-1] == hi
            and hi <= "2025-09-30",
            "interval",
        )
        name = "zero-" + tag
        (record,) = [r for r in records if r.get("check") == name]
        rows = w.unpack(
            w.ZERO / f"rq-{name}.json.xz",
            record,
            n * 2000,
            (xz, payload),
            "index_weights_ex",
        )
        grouped = defaultdict(list)
        for row in rows["data"]:
            grouped[row["date"][:10]].append(row)
        check(sorted(grouped) == scope, "weight dates")
        for p in scope:
            d = dev(previous[p])
            check(p < d and d not in by_day, "prior mapping")
            by_day[d] = (p, w.table(p, grouped[p], 2000))
    check(len(by_day) == 104 and len(w.RANGES) == 5, "coverage")
    return by_day


def catalog(read, days, calendar):
    root = prev.EXEC
    meta = read(root / "availability.json", prev.PINS["availability.json"])
    check(
        meta["calendar"]["sha256"] == calendar
        and meta["daily_sha256"] == prev.PINS["daily.json"],
        "axis",
    )
    daily = read(root / "daily.json", prev.PINS["daily.json"])
    contract = {}
    for m in MARKETS:
        ref = meta["ledger_refs"][m]
        archive = Path("/tmp/wenjie-t0fp-w4-p1-data/route1_full")
        export = read(
            archive / "export" / f"{m.lower()}_snap_v4_ledger.json", ref["reference"]
        )
        check(
            str(archive) == meta["receipt_root"]
            and export["max_date"] == "2025-09-30"
            and export["market"] == m
            and export["date_count"] == 425
            and all(export[k] == v for k, v in ref.items() if k != "reference"),
            "export",
        )
        ledger = read(root / f"{m}_ledger.json", ref["ledger_sha256"])
        prefix = source.PREFIX[m][0]
        check(
            ledger["git_sha"] == PUBLICATION[m]
            and ref["git_revision"] == PRODUCER
            and ledger["sealed"]
            and ledger["prefix"] == ref["prefix"] == prefix
            and ledger["bucket"] == "wenjie"
            and ledger["keys_sha256"] == ref["keys_sha256"],
            "producer",
        )
        blob = (root / f"{m}_keys.jsonl.gz").read_bytes()
        check(sha(blob) == ref["keys_sha256"], "keys")
        wanted = {prefix + dev(d) + ".parquet" for d in days}
        keys = {}
        for line in gzip.decompress(blob).splitlines():
            item = json.loads(line)
            key = item["key"]
            if key in wanted:
                check(key not in keys, "duplicate")
                keys[key] = item
        check(set(keys) == wanted, "missing object")
        for d in days:
            proof = daily[m][d]
            cache = read(root / "footers" / f"{m}_{d}.json", proof["cache_sha256"])
            tags = cache["tags"]
            receipt = read(
                archive / f"{m.lower()}_snap_v4_day_receipts" / f"{d}.json",
                proof["receipt_sha256"],
            )
            check(
                receipt["date"] == d
                and receipt["market"] == m
                and receipt["identity"] == ref["identity"]
                and receipt["parquet_sha256"] == proof["parquet_sha256"]
                and receipt["panel_rows"] == cache["rows"]
                and receipt["input_sha256"] == tags["t0fp_input_sha256"]
                and receipt["binary_sha256"] == proof["binary"]
                and receipt["parquet_bytes"] == cache["key"]["bytes"]
                and receipt["column_count"] == 112,
                "day receipt",
            )
            check(
                cache["day"] == tags["t0fp_date"] == d
                and cache["market"] == tags["t0fp_market"] == m
                and cache["key"] == keys[prefix + d + ".parquet"]
                and cache["schema_sha"] == proof["schema"]
                and cache["key"]["bytes"] == proof["metrics"]["panel_bytes"]
                and tags["t0fp_panel_schema"] == "snap_v4_448b"
                and tags["t0fp_binary_sha256"] == proof["binary"]
                and tags["t0fp_identity"] == ref["identity"]
                and cache["rows"] == proof["metrics"]["panel_rows"],
                "footer receipt",
            )
            contract[d, m] = (proof, cache)
    return contract


def partition(store, day, m, proof, cache, *, payload=False):
    head = cache["key"]
    check(
        m in MARKETS
        and head["key"] == source.PREFIX[m][0] + dev(day) + ".parquet"
        and cache["day"] == day
        and cache["market"] == m,
        "partition",
    )
    end = head["bytes"]
    offset = end - cache["footer_bytes"]
    check(4 < offset < end - 8 and cache["footer_bytes"] < 8 * 1024**2, "range")
    tail = source.read_range(store, head, offset, end)
    check(
        sha(tail) == cache["footer_sha"]
        and tail[-4:] == b"PAR1"
        and int.from_bytes(tail[-8:-4], "little") == len(tail) - 8,
        "footer digest",
    )
    meta = pq.read_metadata(pa.BufferReader(b"PAR1" + tail))
    tags = {
        k.decode(): v.decode()
        for k, v in meta.metadata.items()
        if k.startswith(b"t0fp_")
    }
    names = meta.schema.names
    check(
        tags == cache["tags"]
        and meta.num_rows == cache["rows"]
        and meta.num_row_groups == cache["rg"] > 0
        and len(set(names)) == len(names)
        and set(rule.PRE + rule.POST + ["date"]) <= set(names),
        "schema",
    )
    for i in range(meta.num_row_groups):
        stats = meta.row_group(i).column(names.index("date")).statistics
        check(
            stats and stats.null_count == 0 and stats.min == stats.max == day,
            "mixed group",
        )
    raw = source.read_range(store, head, 0, offset) + tail
    check(sha(raw) == proof["parquet_sha256"], "payload")
    return raw if payload else pq.ParquetFile(pa.BufferReader(raw))


def project_old(stress, days, summary):
    bundles = {}

    def inspect(m, doc):
        bundles[m] = stress.bundle_flow(m, doc)

    ideas = stress.sealed.collect(inspect)
    check(bundles == summary["result"]["bundles"], "W17 population")
    return {
        d: {
            m: sorted({(r.code, r.ns, r.side) for r in ideas[d] if r.exchange == m})
            for m in MARKETS
        }
        for d in days
    }


def one(day, by_day, objects, old, store, read, pins):
    prior, table = by_day[day]
    frozen = []
    audit = {}
    files = {}
    for m in MARKETS:
        pf = partition(store, day, m, *objects[day, m])
        files[m] = pf
        data = pf.read(columns=rule.PRE, use_threads=False).to_pandas(use_threads=False)
        plans, audit[m] = rule.freeze(data, m, day, table, old[day][m])
        frozen.extend(plans)
    left = rule.allocate(frozen)
    seal = commit(
        OUT / "frozen" / f"{day}.json",
        {"pins": pins, "prior": prior, "plans": frozen, "free_fen": left},
        read,
    )

    def post(m, positions):
        return (
            files[m]
            .read(columns=rule.POST, use_threads=False)
            .take(pa.array(positions))
            .to_pylist()
        )

    labels = rule.settle(frozen, post)
    return {
        "frozen_sha": seal,
        "free_fen": left,
        "signals": audit,
        "outcomes": labels,
        "missing_actual_stock": True,
        "strict_fills": None,
        "actual_unclosed": None,
    }


def aggregate(results):
    counts = defaultdict(Counter)
    overlap = defaultdict(Counter)
    legs = defaultdict(Counter)
    slots = {m: defaultdict(Counter) for m in MARKETS}
    for item in results.values():
        for m, doc in item["signals"].items():
            counts[m].update(doc["counts"])
            for g, c in doc["w17"].items():
                overlap[m + "/" + g].update(c)
            for k, c in doc["slots"].items():
                slots[m][k].update(c)
        for key, c in item["outcomes"].items():
            m, s, phase, _board = key.split("/")
            for g in (key, f"{m}/{s}/{phase}", f"{m}/{s}"):
                legs[g].update(c)
    for m in MARKETS:
        for side in ("buy", "sell"):
            key = f"{m}/{side}"
            legs[key]["zero_first_days"] = sum(
                not any(g.startswith(key + "/") for g in d["outcomes"])
                for d in results.values()
            )
        check(
            sum(legs[m + "/" + s]["first"] for s in ("buy", "sell"))
            == counts[m]["first"],
            "first",
        )
    return {
        "days": len(results),
        "counts": counts,
        "by_slot": slots,
        "w17": overlap,
        "legs": legs,
        "zero_first_days": sum(not d["outcomes"] for d in results.values()),
        "zero_allocated_days": sum(
            d["free_fen"] == rule.BUDGET for d in results.values()
        ),
        "formal_days": 0,
        "new_minus_off": None,
        "new_minus_old": None,
        "relative_index": None,
        "strict_fills": None,
        "actual_unclosed": None,
        "trade_eligible": False,
    }


def day_result(path, pins, read, calculate, required):
    if not path.exists():
        check(not required, "missing signed day")
        commit(path, {"pins": pins, "result": calculate()}, read)
    saved = read(path)
    check(saved["pins"] == pins, "day identity")
    key = pins["day"]
    frozen = OUT / "frozen" / f"{key}.json"
    doc = read(frozen, saved["result"]["frozen_sha"])
    check(
        doc["pins"] == pins
        and doc["free_fen"] == saved["result"]["free_fen"]
        and len(doc["plans"])
        == sum(c["first"] for c in saved["result"]["outcomes"].values()),
        "freeze",
    )
    return saved["result"]


def stage(mode, gate_sha=None, previous_sha=None):
    start = perf_counter()
    rev = revisions()
    stress, ledger_run = prev.verify_modules()
    check(ledger_run is run, "ledger binding")
    read = stress.read
    for directory in (OUT / "frozen", OUT / "daily"):
        directory.mkdir(exist_ok=True, parents=True)
    summary = read(prev.JOIN / "results" / "summary.json", prev.PINS["summary.json"])
    prev.bind_days(stress, run, summary)
    by_day = ranges(stress.weights)
    days = sorted(by_day)
    four = [days[i] for i in GATE]
    objects = catalog(read, days, stress.weights.CALENDAR)
    manifest = {
        "calendar": stress.weights.CALENDAR,
        "prior": {d: by_day[d][0] for d in days},
        "ranges": stress.weights.RANGES,
        "producer": PRODUCER,
        "publication": PUBLICATION,
        "sources": prev.PINS,
        "contracts": run.digest([objects[d, m] for d in days for m in MARKETS]),
    }
    ledger = register(rev, manifest)
    trial = commit(OUT / "trial_count_ledger.json", ledger, read)
    gate = None
    if mode != "gate":
        check(gate_sha and len(gate_sha) == 64, "gate pin")
        gate = read(OUT / "gate.json", gate_sha)
        check(gate["trial"] == trial and gate["calendar"] == four, "gate settings")
    cache = OUT / "old.json"
    if not cache.exists():
        check(mode == "gate", "missing projection")
        commit(
            cache, {"trial": trial, "rows": project_old(stress, days, summary)}, read
        )
    index = read(cache, gate["old_sha"] if gate else None)
    check(index["trial"] == trial and sorted(index["rows"]) == days, "old keys")
    old_sha = sha(cache.read_bytes())
    active = four if mode in ("gate", "check") else days
    expected = {}
    if gate:
        expected.update(gate["daily"])
    if mode == "resume":
        check(previous_sha and len(previous_sha) == 64, "result pin")
        previous = read(OUT / "audit.json", previous_sha)
        check(previous["trial"] == trial and previous["calendar"] == days, "result")
        expected.update(previous["daily"])
    store = None
    results = {}
    daily = {}
    timings = {}
    for day in active:
        mark = perf_counter()
        path = OUT / "daily" / f"{day}.json"
        pins = {"day": day, "prior": by_day[day][0], "trial": trial, "old": old_sha}
        if day in expected:
            check(
                path.is_file() and sha(path.read_bytes()) == expected[day],
                "changed signed day",
            )
        if not path.exists() and store is None:
            store = source.LargeObjectNativeS3("wenjie")
            store._ctrl.connection = source._CheckedConnection(
                "127.0.0.1", 9000, timeout=18
            )

        def compute(d=day, p=pins, client=store):
            return one(d, by_day, objects, index["rows"], client, read, p)

        results[day] = day_result(path, pins, read, compute, day in expected)
        daily[day] = sha(path.read_bytes())
        timings[day] = round(perf_counter() - mark, 5)
    final = {
        "trial": trial,
        "old_sha": old_sha,
        "calendar": active,
        "daily": daily,
        "unknown_weight_days": 204,
        "summary": aggregate(results),
    }
    name = "gate" if active == four else "audit"
    result_sha = commit(OUT / (name + ".json"), final, read)
    print(
        json.dumps(
            {
                "stage": mode,
                "days": len(active),
                "sha256": result_sha,
                "trial": trial,
                "input_reads": 0 if store is None else "uncommitted_days_only",
                "day_seconds": sum(timings.values()),
                "slowest": max(timings.values()),
                "wall": perf_counter() - start,
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["gate", "check", "audit", "resume"])
    parser.add_argument("--gate-sha")
    parser.add_argument("--previous-sha")
    args = parser.parse_args()
    stage(args.mode, args.gate_sha, args.previous_sha)
