"""Consume signed batch 4c day reductions using the registered source choices."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd

from algobench.artifact_io import sha256
import factor_candidates_batch4 as math4
import factor_candidates_batch4_identity_source as mixed
import factor_candidates_batch4_sources as sources

SOURCE_ROOT = Path("/home/wenjie/hdd-store/outputs/sirui/factor-candidates/batch4c/"
                   "fc-batch4c-20261106-r01/source-identities-r01")
SUMMARY_SHA = "845f1617dd3186798474634a7ff8502decf5f217a7ef7102e25ca14629a46915"
SELECTION = sources.REPO / "PLAN/factor_candidates_batch4c_source_selection_v1.json"
MIXED_DAYS = ("2026-10-14", "2026-10-15", "2026-10-16")


def primitive_store(args, store, runner):
    previous = getattr(args, "reuse_primitives_from", None)
    if previous is None:
        return store
    cache = runner.Store(previous, args.hot)
    receipt = cache.get("COMPLETE.json")
    if (receipt is None or receipt["identity"]["source_summary_sha256"] != SUMMARY_SHA
            or receipt["identity"]["selection_sha256"] != sha256(SELECTION)
            or receipt["identity"]["supplement_sha256"] != sha256(mixed.SUPPLEMENT)
            or receipt["identity"]["transfer_receipt_sha256"] != sources.TRANSFER_RECEIPT_SHA
            or receipt["identity"]["registries"] != runner.registrations("4c")[1]):
        raise ValueError("primitive continuation receipt does not match the frozen inputs")
    return cache


def selection_document():
    doc = json.loads(SELECTION.read_bytes())
    if (doc["schema"] != "factor-candidates-batch4c-source-selection-v1"
            or doc["r15_sha256"] != sources.CLOCK_SHA
            or doc["decision"] != "用户 2026-11-07 确认"):
        raise ValueError("unsigned batch 4c source selection")
    entries = {(row["date"], row["market"]): row for row in doc["entries"]}
    if len(entries) != 3 or set(entries) != {(d, "sse") for d in MIXED_DAYS}:
        raise ValueError("source selection must cover exactly the three authorized Shanghai days")
    for row in entries.values():
        if row["selected_rows"] <= row["unselected_rows"]:
            raise ValueError("selected source does not have the larger frozen-window row count")
    return entries


def select_frame(frame, choices):
    """Filter identities before dropping source keys; never merge their observations."""
    selected = pd.Series(True, index=frame.index)
    for (day, market), row in choices.items():
        affected = frame.date.eq(day) & frame.market.eq(market)
        identity = row["source_time_basis"] + "|" + row["run_id"]
        selected &= ~affected | frame.source_identity.eq(identity)
    return frame.loc[selected, [*math4.KEYS, *math4.PRIMITIVES]].copy()


def validate_inventory(summary, choices, days):
    rows = summary["market_days"]
    expected = {(d, m) for d in days for m in ("sse", "szse")}
    if (summary["status"] != "source_only_complete" or len(rows) != len(expected)
            or {(r["date"], r["market"]) for r in rows} != expected
            or not summary["gate"]["passed"]):
        raise ValueError("signed source-only market-day coverage or speed gate differs")
    for row in rows:
        key = row["date"], row["market"]
        if row["status"] != "single" and key not in choices:
            raise ValueError(f"unregistered mixed or skipped market-day: {key}")
        if key in choices:
            chosen = choices[key]
            expected_counts = {chosen["source_time_basis"] + "|" + chosen["run_id"]: chosen["selected_rows"],
                               chosen["unselected_identity"]: chosen["unselected_rows"]}
            if {r["identity"]: r["rows"] for r in row["identities"]} != expected_counts:
                raise ValueError(f"source selection inventory changed: {key}")


def materialize(args, store, identity, pool, days, runner):
    started = time.perf_counter()
    cache = primitive_store(args, store, runner)
    choices = selection_document()
    original = runner.Store(SOURCE_ROOT, args.hot)
    summary, digest = original.publisher.read_json(SOURCE_ROOT / "source-only-summary.json", with_sha256=True)
    if digest != SUMMARY_SHA:
        raise ValueError("signed source-only summary changed")
    validate_inventory(summary, choices, days)
    frames, consumed = [], []
    for row in summary["files"]:
        frame = original.read_frame(row)
        frames.append(select_frame(frame, choices))
        consumed.append(row)
    clocks = sources.clock_document()
    supplements, supplement_sha = mixed.supplemental_clocks(clocks)
    repair_key = ("2026-10-14", "sse")
    target = choices[repair_key]["source_time_basis"] + "|" + choices[repair_key]["run_id"]
    if target not in supplements.get(repair_key, {}):
        raise ValueError("the selected October 14 clock lacks its five-sample supplement")
    repair_identity = dict(summary_sha256=digest, selection_sha256=sha256(SELECTION),
                           supplement_sha256=supplement_sha)
    repair = cache.get("source-repair/receipt.json")
    if repair is None:
        if cache is not store:
            raise ValueError("the selected primitive continuation lacks its signed source repair")
        codes = sorted(pool.loc[pool.date.eq(repair_key[0]) & pool.market.eq(repair_key[1]), "code"])
        tables, stats = mixed.acquire_market_day(*repair_key, codes, clocks, supplements)
        counts = {r["identity"]: r["rows"] for r in stats["identities"]}
        chosen = choices[repair_key]
        if (stats["status"] != "mixed" or counts != {
                target: chosen["selected_rows"], chosen["unselected_identity"]: chosen["unselected_rows"]}):
            raise ValueError("October 14 source inventory changed during the clock-qualified repair")
        files = []
        for source_identity, table in tables.items():
            tag = hashlib.sha256(source_identity.encode()).hexdigest()[:20]
            files.append(dict(store.frame(f"source-repair/{tag}.parquet", table), source_identity=source_identity))
        repair = dict(identity=repair_identity, files=files, stats=stats, code_sha=args.revision)
        store.json("source-repair/receipt.json", repair)
    if repair["identity"] != repair_identity:
        raise ValueError("clock-qualified source repair identity changed")
    for row in repair["files"]:
        frames.append(select_frame(cache.read_frame(row), choices))
    raw = pd.concat(frames, ignore_index=True)
    if raw.duplicated(math4.KEYS).any() or set(raw.date) != set(days):
        raise ValueError("selected source reductions contain duplicate keys or lack a source day")
    source_proof = dict(summary_path=str(SOURCE_ROOT / "source-only-summary.json"), summary_sha256=digest,
        selection_sha256=sha256(SELECTION), supplement_sha256=supplement_sha,
        original_files=consumed, original_primitive_bytes=summary["primitive_bytes"], repair=repair,
        historical_query_count=summary["query_count"], historical_read_rows=summary["read_rows"],
        historical_bytes_read=summary["bytes_read"], historical_speed_gate=summary["gate"],
        primitive_continuation_root=str(cache.root),
        restore_seconds=time.perf_counter()-started)
    print(json.dumps(dict(stage="selected_sources_restored", files=len(consumed), rows=len(raw),
                          seconds=source_proof["restore_seconds"], repair=repair["stats"])), flush=True)
    return raw, source_proof


def audit_sources(args, store, raw, sampled, runner):
    """Replay ten independent single-stock prefixes against immutable daily primitives."""
    cache = primitive_store(args, store, runner)
    existing = cache.get("source-prefixes.json")
    identity = dict(summary_sha256=SUMMARY_SHA, selection_sha256=sha256(SELECTION))
    if existing is not None:
        if existing["identity"] != identity:
            raise ValueError("source prefix identity changed")
        return {(r["date"], r["code"]): r for r in existing["audits"]}, existing["queries"]
    if cache is not store:
        raise ValueError("the primitive continuation lacks its signed source prefixes")
    clocks = sources.clock_document()
    audits, queries = [], []
    for day, code in sampled.items():
        results = []
        def inspect(at, frames, reduced):
            results.append(runner._raw_snapshot_audit(at, frames, reduced, code))
        replay, stats = sources.snapshot_day(day, [code], clocks, reducer=inspect)
        current = raw.loc[raw.date.eq(day) & raw.code.eq(code)]
        if len(replay) != 1 or len(current) != 1 or len(results) != 1:
            raise ValueError(f"source prefix stock coverage differs: {day}/{code}")
        match = all(verify_value(current.iloc[0][c], replay.iloc[0][c]) for c in math4.PRIMITIVES)
        audit = results[0]
        audit.update(date=day, prefix=bool(audit["prefix"] and match), cached_primitive_equal=match)
        audits.append(audit)
        queries.append({k:stats[k] for k in ("date", "query_count", "read_rows", "bytes_read", "wall_seconds")})
    store.json("source-prefixes.json", dict(identity=identity, audits=audits, queries=queries))
    return {(r["date"], r["code"]): r for r in audits}, queries


def minute_reductions(args, store, days, runner):
    cache = primitive_store(args, store, runner)
    parts, audits, files = [], {}, {}
    started = time.perf_counter()
    for offset in range(0, len(days), 32):
        runner.guard_resources(args.workers)
        label = f"minutes/{offset//32:03d}"
        batch = days[offset:offset+32]
        receipt = cache.get(label + ".json")
        if receipt is None:
            if cache is not store:
                raise ValueError("the primitive continuation lacks a signed minute batch")
            chunks, checks, consumed = [], {}, {}
            for day, (part, audit, inputs) in zip(batch, runner.map_jobs(runner.minute_job, batch, args.workers)):
                chunks.append(part)
                if audit is not None:
                    checks[day] = audit
                consumed.update({r["path"]: r for r in inputs})
            frame = pd.concat(chunks, ignore_index=True)
            receipt = dict(days=batch, file=store.frame(label + ".parquet", frame),
                           audits=checks, files=list(consumed.values()))
            store.json(label + ".json", receipt)
        if receipt["days"] != batch:
            raise ValueError("signed minute checkpoint calendar changed")
        parts.append(cache.read_frame(receipt["file"]))
        audits.update(receipt["audits"])
        files.update({r["path"]: r for r in receipt["files"]})
        print(json.dumps(dict(stage="minute_endpoints", completed_days=offset+len(batch),
                              seconds=time.perf_counter()-started)), flush=True)
    return parts, audits, list(files.values())


def verify_value(left, right):
    if isinstance(left, str) or isinstance(right, str):
        return left == right
    return bool(pd.isna(right)) if pd.isna(left) else bool(pd.notna(right) and np.isclose(left, right, rtol=1e-8, atol=1e-8))


def compute_gate(args, store, work, days, pre_seconds, runner, *, source_gate):
    existing = store.get("selected-compute-gate.json")
    identity = dict(summary_sha256=SUMMARY_SHA, selection_sha256=sha256(SELECTION),
                    history_engine_sha256=sha256(Path(math4.__file__)))
    if existing is not None:
        if existing["identity"] != identity:
            raise ValueError("compute gate identity changed")
        return existing
    preview_days = days[:100]
    preview = work.loc[work.date.isin(preview_days)].copy()
    times = {}
    for workers in sorted({1, min(4, args.workers), min(8, args.workers), args.workers}):
        start, cpu_start = time.perf_counter(), time.process_time()
        values, worker_cpu = runner._stock_calculate(preview, preview_days, workers)
        wall = time.perf_counter()-start
        parent_cpu = time.process_time()-cpu_start
        total_cpu = parent_cpu + (worker_cpu if workers > 1 else 0.)
        times[workers] = dict(wall_seconds=wall, worker_cpu_seconds=worker_cpu,
                              parent_cpu_seconds=parent_cpu, average_cores=total_cpu/wall,
                              rows=len(preview), rows_per_second=len(preview)/wall)
        actual = values[[*math4.KEYS, *math4.VALUE_COLUMNS]].sort_values(math4.KEYS).reset_index(drop=True)
        if workers == 1:
            baseline = actual
        else:
            pd.testing.assert_frame_equal(baseline, actual, check_exact=True)
        print(json.dumps(dict(stage="compute_trial", workers=workers, **times[workers])), flush=True)
    source_projection = source_gate["conservative_total_seconds"]
    projected = source_projection + pre_seconds + times[args.workers]["wall_seconds"] * len(work)/len(preview) * 2 + 600
    result = dict(identity=identity, compute_comparison=times, trial_rows=len(preview),
                  projected_total_seconds=projected, inherited_source_seconds=source_projection, cap_seconds=43_200,
                  passed=projected < 43_200, publication_and_acceptance_reserve_seconds=600)
    store.json("selected-compute-gate.json", result)
    return result
