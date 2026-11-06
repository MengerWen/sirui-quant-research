"""Acquire batch 4c day reductions by snapshot identity and stop before factors."""
from __future__ import annotations

import argparse
import hashlib
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import pandas as pd
import pyarrow as pa

from algobench.artifact_io import sha256
from cleanup_s3_retired_trials import client
import factor_candidates_batch4 as math4
import factor_candidates_batch4_identity_source as mixed
import factor_candidates_batch4_sources as sources
import run_factor_candidates_batch4 as batch4
from snapshot.account_sql import account_sql_limit

ROOT = batch4.ROOT / "batch4c/fc-batch4c-20261106-r01/source-identities-r01"
MARKETS = ("sse", "szse")
CAP = 43_200
OUTPUT_LIMIT = 3 << 30
MIB = 1 << 20
_BATCH_CONTEXT = None
# The capture decoder preserves successful reductions from the signed runs.
# Other decoder changes require a new checkpoint identity.
_CAPTURE_ENGINE = "430a286c69c90d969873819782cae68fb22f25f43728f3c9eb1b4c0884cb292d"
_BOUNDED_ENGINE = "e33b96f6377229ea21d485a4458416c3b4584194b2f492345f094479c71dc869"
_BOUNDED_REVISION = "320e1a73ebd633ad6397062a5018eeb6b4dcb5ef"
_INITIAL_ENGINE = "a54b26bfbc10456433253fb37d516042ba74d2f5654af304b5f4530e07242570"
_INITIAL_REVISION = "bc5551f4b7772f904f0d4fbf3687c2c85da783a9"
_CAPTURE_MODULE = "factor_candidates_batch4_sources.py"


def checkpoint_engines():
    engine = {Path(module.__file__).name: sha256(Path(module.__file__))
              for module in (sources, mixed, math4)}
    signed = engine.copy()
    if engine[_CAPTURE_MODULE] == _CAPTURE_ENGINE:
        signed[_CAPTURE_MODULE] = _INITIAL_ENGINE
    return signed, engine


def compatible_engine(receipt, engine):
    signed = receipt.get("reducer_engine_sha256")
    if signed == engine:
        return True
    if engine[_CAPTURE_MODULE] != _CAPTURE_ENGINE:
        return False
    if receipt["code_sha"] == _INITIAL_REVISION:
        return signed is None
    return (receipt["code_sha"] == _BOUNDED_REVISION
            and signed == {**engine, _CAPTURE_MODULE: _BOUNDED_ENGINE})


def signed_population(inputs, hot):
    pieces, consumed = [], []
    for row in inputs.inventory:
        if row["kind"] == "signed_pool_input":
            with TemporaryDirectory(prefix="monthly-", dir=hot) as name:
                f = Path(name) / "month.parquet"
                sources.stage(row, f)
                pieces.append(pd.read_parquet(f, columns=["date", "code", "listed_date", "de_listed_date"]))
            consumed.append(row)
    if len(consumed) != 39:
        raise ValueError("signed source-only PIT intake requires 39 verified months")
    _, public = inputs.reference_inputs()
    days = [d for d in public if sources.WARMUP_FIRST <= d <= sources.LAST]
    pool = sources.signed_pool(pd.concat(pieces, ignore_index=True), days)
    return days, {key:tuple(sorted(group.code)) for key, group in pool.groupby(["date","market"])}, consumed


def source_task(key):
    population, base, supplements = _BATCH_CONTEXT
    day, market = key
    tables, stats = mixed.acquire_market_day(day, market, population[key], base, supplements)
    print(json.dumps(dict(stage="market_day", date=day, market=market,
                          status=stats["status"], queries=stats["query_count"],
                          rows=stats["read_rows"], seconds=round(stats["wall_seconds"], 3),
                          unknown=stats["unknown"])), flush=True)
    return tables, stats


def market_jobs(days):
    return [(day, market) for day in days for market in MARKETS]


def publish_batch(store, label, identity, keys, revision, *, engine=None):
    """Read back an immutable batch on resume. Source files never overwrite."""
    control = f"receipts/{label}.json"
    existing = store.get(control)
    if existing is not None:
        if existing["identity"] != identity or existing["keys"] != [list(key) for key in keys]:
            raise ValueError(f"source checkpoint identity differs: {label}")
        if engine is not None and not compatible_engine(existing, engine):
            raise ValueError(f"source checkpoint reducer differs: {label}")
        for row in existing["files"]:
            store.read_frame(row)
        print(json.dumps(dict(stage="source_checkpoint_reused", label=label,
                              market_days=len(keys), code_sha=existing["code_sha"])), flush=True)
        return existing
    started = time.perf_counter()
    files, singles, daily = [], [], []
    for tables, proof in batch4.map_jobs(source_task, keys, min(2, account_sql_limit())):
        daily.append(proof)
        if proof["status"] == "single":
            singles.extend(tables.values())
        elif proof["status"] == "mixed":
            for name, frame in tables.items():
                tag = hashlib.sha256(name.encode()).hexdigest()[:20]
                relative = f"days/{proof['date']}/{proof['market']}/{tag}.parquet"
                files.append(dict(store.frame(relative, frame), date=proof["date"],
                                  market=proof["market"], source_identity=name))
    if singles:
        frame = pd.concat(singles, ignore_index=True)
        if frame.duplicated(mixed.KEY_FIELDS).any():
            raise ValueError(f"duplicate source-only single market-day key in {label}")
        files.append(store.frame(f"single/{label}.parquet", frame))
    if [(p["date"], p["market"]) for p in daily] != keys:
        raise ValueError(f"checkpoint coverage differs: {label}")
    receipt = dict(identity=identity, code_sha=revision, keys=[list(key) for key in keys],
                   files=files, market_days=daily, seconds=time.perf_counter()-started)
    if engine is not None:
        receipt["reducer_engine_sha256"] = engine
    store.json(control, receipt)
    print(json.dumps(dict(stage="source_checkpoint", label=label, market_days=len(daily),
                          seconds=round(receipt["seconds"], 3),
                          daily_bytes=sum(row["bytes"] for row in files))), flush=True)
    return receipt


def check_capacity(store, objects, identity, args, receipts):
    native = objects.account()
    actual = int(native["size"])
    quota = int(native["details"]["quota"]["quota"])
    prefix = store.root.relative_to("/home/wenjie/hdd-store").as_posix() + "/"
    sizes, token = {}, None
    while True:
        page = objects.page(prefix, token=token, limit=1000)
        for row in page["rows"]:
            key = row["key"]
            if key in sizes or not key.startswith(prefix):
                raise ValueError("source-only native inventory repeated a key or escaped the prefix")
            sizes[key] = int(row["bytes"])
        if page["complete"]:
            break
        if page["next_token"] in (None, token):
            raise ValueError("source-only native listing cursor did not advance")
        token = page["next_token"]
    state = store.get("capacity.json")
    initial = max(args.s3_base_floor_bytes, actual) if state is None else state["base_bytes"]
    expected = dict(identity=identity, base_bytes=initial, floor=args.s3_base_floor_bytes,
                    quota=quota, source_only_bytes=OUTPUT_LIMIT)
    if state is not None and state != expected:
        raise ValueError("source-only capacity basis differs")
    verified = {}
    for receipt in receipts:
        for row in receipt["files"]:
            key = prefix + Path(row["path"]).relative_to(store.root).as_posix()
            if key in verified or sizes.get(key) != row["bytes"]:
                raise ValueError(f"source-only checkpoint object missing, duplicate or changed: {key}")
            verified[key] = row["bytes"]
    covered, retained = sum(verified.values()), sum(sizes.values())
    if covered > OUTPUT_LIMIT or retained > OUTPUT_LIMIT + (512 << 20):
        raise ValueError("source-only results exceeded their byte envelope")
    peak = max(actual, initial + retained) + OUTPUT_LIMIT - covered + args.other_s3_bytes + (512 << 20) + (2 << 30)
    if peak > quota:
        raise ValueError(f"source-only S3 peak {peak} exceeds quota {quota}")
    if state is None:
        store.json("capacity.json", expected)
    return dict(current=actual, quota=quota, conservative_base=initial, retained=retained,
                covered=covered, peak=peak, other_pending_bytes=args.other_s3_bytes)


def speed_gate(trial, days, startup):
    rows = trial["market_days"]
    strata = {(m, warm): [r["wall_seconds"] for r in rows
                          if r["market"] == m and (r["date"] < sources.FORMAL_FIRST) == warm]
              for m in MARKETS for warm in (True, False)}
    warm_days = sum(d < sources.FORMAL_FIRST for d in days)
    formal_days = len(days)-warm_days
    serial_sample = sum(r["wall_seconds"] for r in rows)
    if not serial_sample or any(not v for v in strata.values()):
        raise ValueError("speed gate lacks observed timing for all market/window strata")
    # Observed batch completion includes two SQL lanes, scheduling and publication.
    completion_factor = max(.5, trial["seconds"]/serial_sample)
    source_estimate = completion_factor * sum(sum(v)/len(v) * (warm_days if warm else formal_days)
                                               for (_,warm),v in strata.items())
    conservative = completion_factor * sum(max(v) * (warm_days if warm else formal_days)
                                            for (_,warm),v in strata.items())
    # An allowance for post-acquisition Parquet reads and comparisons. It budgets
    # every market-day as mixed until the complete source inventory is known.
    comparison_allowance = len(days) * len(MARKETS)
    return dict(passed=startup+conservative+comparison_allowance <= CAP, cap_seconds=CAP,
                source_dates=len(days), market_days=len(days)*len(MARKETS), trial_market_days=len(rows),
                trial_seconds=trial["seconds"], trial_serial_seconds=serial_sample,
                startup_seconds=startup, effective_completion_factor=completion_factor,
                estimated_source_seconds=source_estimate, conservative_source_seconds=conservative,
                comparison_allowance_seconds=comparison_allowance,
                conservative_total_seconds=startup+conservative+comparison_allowance)


def compare_mixed(store, market_days, files):
    indexed = {}
    for r in files:
        if "source_identity" in r:
            indexed.setdefault((r["date"], r["market"]), {})[r["source_identity"]] = r
    comparisons = []
    for record in market_days:
        if record["status"] != "mixed":
            continue
        day, market = record["date"], record["market"]
        items = indexed[day, market]
        if set(items) != {r["identity"] for r in record["identities"]}:
            raise ValueError(f"mixed identities not separately published: {day}/{market}")
        frames = {name:store.read_frame(r) for name,r in items.items()}
        for left,right in combinations(sorted(frames), 2):
            a, b = frames[left], frames[right]
            for name, frame in ((left,a),(right,b)):
                if set(frame.source_identity) != {name} or set(frame.date) != {day} or set(frame.market) != {market}:
                    raise ValueError(f"mixed file identity differs: {day}/{market}/{name}")
            comparisons.append(dict(date=day, market=market, left=left, right=right,
                                    **mixed.compare_tables(a, b)))
    return comparisons


def summarize(receipts, *, gate, capacity, start, wall):
    rows = [r for b in receipts for r in b["market_days"]]
    files = [r for b in receipts for r in b["files"]]
    counts = Counter(r["status"] for r in rows)
    revisions = Counter()
    for receipt in receipts:
        revisions[receipt["code_sha"]] += len(receipt["market_days"])
    return dict(status="source_only_complete" if gate["passed"] else "speed_gate_stopped",
                account="wenjie", started=start, ended=batch4.moment(),
                wall_seconds=time.perf_counter()-wall, gate=gate, capacity=capacity,
                market_day_counts=dict(counts), market_days=rows,
                mixed_days=[r for r in rows if r["status"]=="mixed"],
                skipped_days=[r for r in rows if r["status"]=="skipped_unknown_clock"],
                files=files, primitive_bytes=sum(r["bytes"] for r in files),
                source_cpu_seconds=sum(r["cpu_seconds"] for r in rows),
                query_count=sum(r["query_count"] for r in rows),
                read_rows=sum(r["read_rows"] for r in rows),
                bytes_read=sum(r["bytes_read"] for r in rows),
                max_page_rows=max(r["max_page_rows"] for r in rows),
                source_checkpoint_seconds=sum(b["seconds"] for b in receipts),
                market_days_by_revision=dict(revisions),
                selected_sources=None, factor_run=None)


def run(args):
    global _BATCH_CONTEXT
    start, wall = batch4.moment(), time.perf_counter()
    admit = batch4.admission(args)
    if admit["sql_slots"] < 2:
        raise ValueError("two registered shared SQL slots are required for this gate")
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    args.hot.mkdir(parents=True, exist_ok=True)
    store = batch4.Store(args.root, args.hot)
    _, registry = batch4.registrations("4c")
    base = sources.clock_document()
    supplements, supplement_sha = mixed.supplemental_clocks(base)
    inputs = sources.Inputs(args.hot)
    days, population, consumed = signed_population(inputs, args.hot)
    keys = market_jobs(days)
    if len(days) != 764 or set(population) != set(keys):
        raise ValueError("source-only scope differs from the 764-day, two-market frozen pool")
    signed_engine, engine = checkpoint_engines()
    identity = dict(schema="factor-candidates-batch4c-identity-source-v1",
        registries=registry, clock_sha256=sources.CLOCK_SHA, supplement_sha256=supplement_sha,
        transfer_receipt_sha256=sources.TRANSFER_RECEIPT_SHA,
        day_reduction_sha256=signed_engine)
    existing = store.get("source-only-summary.json")
    if existing is not None:
        if existing["identity"] != identity:
            raise ValueError("completed source-only result identity differs")
        for row in existing["files"]:
            store.read_frame(row)
        print(json.dumps(dict(stage=existing["status"], reused=True, queries=existing["query_count"])), flush=True)
        return
    objects = client("wenjie")
    capacity = check_capacity(store, objects, identity, args, [])
    store.json(f"admission-{args.revision[:12]}.json", dict(
        **admit, capacity=capacity, source_only=True, verified_months=consumed,
        reducer_engine_sha256=engine), mutable=True)
    _BATCH_CONTEXT = population, base, supplements
    sizes = {d:sum(len(population[d,m]) for m in MARKETS) for d in days}
    chosen, _ = batch4.source_schedule(days, sizes)
    trial_days = sorted(set(chosen) | {d for d,_ in supplements})
    remaining = [day for day in days if day not in trial_days]
    startup = time.perf_counter()-wall
    trial = publish_batch(store, "trial", identity, market_jobs(trial_days), args.revision, engine=engine)
    gate = store.get("speed-gate.json")
    if gate is None:
        gate = dict(identity=identity, **speed_gate(trial, days, startup))
        store.json("speed-gate.json", gate)
    elif gate["identity"] != identity:
        raise ValueError("source-only speed gate identity changed")
    print(json.dumps(dict(stage="speed_gate", passed=gate["passed"], trial_seconds=gate["trial_seconds"],
                          projected_seconds=gate["conservative_total_seconds"])), flush=True)
    receipts = [trial]
    if gate["passed"]:
        for offset in range(0,len(remaining),8):
            batch4.guard_resources(args.workers)
            if offset % 64 == 0:
                if batch4.system_free() < batch4.SYSTEM_FREE_RESERVE_BYTES + 64*MIB:
                    raise ValueError("source-only system disk reserve no longer available")
                capacity = check_capacity(store, objects, identity, args, receipts)
            receipts.append(publish_batch(store, f"batch-{offset//8:03d}", identity,
                                          market_jobs(remaining[offset:offset+8]), args.revision,
                                          engine=engine))
            if sum(row["bytes"] for b in receipts for row in b["files"]) > OUTPUT_LIMIT:
                raise ValueError("source-only day reductions exceed 3 GiB")
    capacity = check_capacity(store, objects, identity, args, receipts)
    result = summarize(receipts, gate=gate, capacity=capacity, start=start, wall=wall)
    if gate["passed"]:
        observed = [(r["date"],r["market"]) for r in result["market_days"]]
        if len(observed) != len(keys) or set(observed) != set(keys):
            raise ValueError("source-only inventory is not complete")
        compare_started = time.perf_counter()
        result["mixed_comparisons"] = compare_mixed(store,result["market_days"],result["files"])
        result["comparison_seconds"] = time.perf_counter()-compare_started
    result.update(identity=identity, code_sha=args.revision, formal_days=683, warmup_days=81,
                  reducer_engine_sha256=engine,
                  planned_source_days=764, ended=batch4.moment(), wall_seconds=time.perf_counter()-wall)
    receipt = store.json("source-only-summary.json", result)
    print(json.dumps(dict(stage=result["status"], receipt=receipt, markets=result["market_day_counts"],
                          queries=result["query_count"], primitive_bytes=result["primitive_bytes"])), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--hot", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--other-s3-bytes", type=int, required=True)
    parser.add_argument("--s3-base-floor-bytes", type=int, required=True)
    args = parser.parse_args()
    args.workers = 3
    if (args.root != ROOT or args.hot.parent != Path("/tmp") or not args.hot.name.startswith("wenjie-fc-round20-")
            or min(args.other_s3_bytes,args.s3_base_floor_bytes) < 0):
        parser.error("invalid source-only path or storage limits")
    run(args)


if __name__ == "__main__":
    main()
