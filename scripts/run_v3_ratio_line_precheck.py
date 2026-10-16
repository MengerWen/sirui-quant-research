#!/usr/bin/env python3
"""Single-day actual-only V3 ratio-line precheck on the SZSE Open5m window.

Outputs are additive count arrays only: market hit tables over every reference
time variant, high-resolution q/R histograms, a log q-R joint histogram, the exact
quantities that hit each line and one compact row per stock. No order rows, raw
L2 rows, labels or returns are written.
"""
from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[1]
for source in ("scripts", "因子/algobench/src", "因子/lowlat/src", "lv2_snapshot_workspace/src"):
    sys.path.insert(0, str(REPO / source))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from algobench import v3_ratio_lines as v3  # noqa: E402

WINDOW_CONFIG = "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
REFERENCE_CONFIG = "因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml"
PRECHECK_DATES = ("2026-04-01", "2025-04-01")


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _normalize_raw(raw_frames):
    """Drop rows with unusable quantities, as the C3.3 stock builder does."""

    normalized, invalid, first_invalid, first_invalid_time = [], 0, {}, {}
    for data in raw_frames:
        quantities = pd.to_numeric(data.qty, errors="coerce")
        valid = (quantities.notna() & np.isfinite(quantities) & quantities.gt(0)
                 & quantities.lt(2**63) & quantities.eq(np.floor(quantities)))
        invalid += int((~valid).sum())
        for row in data.loc[~valid, ["channel_no", "seq", "data_time"]].itertuples(index=False):
            key = int(row.channel_no)
            if key not in first_invalid or int(row.seq) < first_invalid[key]:
                first_invalid[key] = int(row.seq)
                first_invalid_time[key] = pd.Timestamp(row.data_time).value
        if not valid.all():
            data = data.loc[valid].copy()
        if "price" in data and (not pd.api.types.is_numeric_dtype(data.price) or data.price.isna().any()):
            data = data.assign(price=pd.to_numeric(data.price, errors="coerce").fillna(0))
        normalized.append(data)
    return normalized, invalid, first_invalid, first_invalid_time


def build_stock(raw, day: str, window_spec) -> dict[str, object]:
    from algobench.event_prestate_accel import CompactDepthCheckpoints, build_event_prestate_with_depth_accelerated
    from algobench.event_windows import split_event_windows
    from algobench.prescreen_inputs import _canonical_prescreen_channel_block
    from snapshot.events import build_event_stream

    started, cpu = time.monotonic(), time.thread_time()
    normalized, invalid_qty, first_invalid, first_invalid_time = _normalize_raw((raw.order, raw.trade, raw.cancel))
    events = build_event_stream(*normalized)
    quality: dict[str, object] = {
        "code": raw.code, "raw_events": len(events), "invalid_qty_events": invalid_qty,
        "unknown_side_orders": 0, "unknown_type_orders": 0, "evidence_orders": 0, "channels": 0,
    }
    day_open = pd.Timestamp(f"{day} 09:30:00").value
    parts = []
    if not events.empty:
        if events.duplicated(["code", "channel_no", "seq"]).any():
            raise ValueError(f"{raw.code}: duplicate raw event identity")
        if events.ts.ge(pd.Timestamp(f"{day} 09:35")).any():
            raise ValueError(f"{raw.code}: query returned events at or after 09:35")
    for _, channel in events.groupby("channel_no", sort=False):
        channel = channel.reset_index(drop=True)
        is_order = channel.evtype.eq("order")
        original = channel.loc[is_order, ["seq", "side", "ord_type"]].set_index("seq")
        unknown_side = is_order & ~channel.side.isin(["B", "S"])
        unknown_type = is_order & ~channel.ord_type.isin(["L", "M", "U"])
        invalid_seq = first_invalid.get(int(channel.channel_no.iloc[0]))
        if (unknown_side | unknown_type).any():
            first_unknown = int(channel.loc[unknown_side | unknown_type, "seq"].min())
            invalid_seq = first_unknown if invalid_seq is None else min(invalid_seq, first_unknown)
            # Placeholders only carry the replay; book state from the first unresolved
            # event onward is marked unknown below.
            channel.loc[unknown_side, "side"] = "B"
            channel.loc[unknown_side | unknown_type, "ord_type"] = "M"
        block = _canonical_prescreen_channel_block(channel, window_spec=window_spec, compact=True)
        windows = split_event_windows(block)
        frame = block.frame.loc[block.frame.etype.eq("order") & block.frame.formal_view.eq("evidence")]
        side = frame.seq.map(original.side).astype(str).to_numpy()
        ord_type = frame.seq.map(original.ord_type).astype(str).to_numpy()
        quality["unknown_side_orders"] += int((~np.isin(side, ["B", "S"])).sum())
        quality["unknown_type_orders"] += int((~np.isin(ord_type, ["L", "M", "U"])).sum())
        quality["evidence_orders"] += len(frame)
        quality["channels"] += 1
        if frame.empty:
            continue
        replay = build_event_prestate_with_depth_accelerated(
            windows, top_n=5, event_prestate_columns=(), emitted_event_legs=(),
            include_future=False, checkpoint_top_n=5,
        )
        if replay is None:
            if not channel.loc[is_order, "price_i"].gt(0).any():
                checkpoints = CompactDepthCheckpoints(
                    channel.ts.to_numpy(dtype="datetime64[ns]").astype(np.int64),
                    channel.seq.to_numpy(np.int64), np.full((len(channel), 8), -1, dtype=np.int64))
            else:
                raise ValueError(f"{raw.code}: input does not satisfy the shared replay contract")
        else:
            checkpoints = replay[1]
        checkpoint_ts = np.asarray(checkpoints.ts_ns, dtype=np.int64)
        checkpoint_seq = np.asarray(checkpoints.seq, dtype=np.int64)
        values = np.array(checkpoints.values, dtype=np.int64, copy=True)
        if invalid_seq is not None:
            values[checkpoint_seq >= invalid_seq] = -1
            channel_key = int(channel.channel_no.iloc[0])
            dropped = first_invalid.get(channel_key)
            if dropped is not None and dropped not in checkpoint_seq:
                # A dropped row has no checkpoint; insert an unknown state at its position.
                position = int(np.searchsorted(checkpoint_seq, dropped))
                checkpoint_ts = np.insert(checkpoint_ts, position, first_invalid_time[channel_key])
                checkpoint_seq = np.insert(checkpoint_seq, position, dropped)
                values = np.insert(values, position, np.full(values.shape[1], -1, dtype=np.int64), axis=0)
        ts = frame.ts.to_numpy(dtype="datetime64[ns]").astype(np.int64)
        seq = frame.seq.to_numpy(np.int64)
        buy = side == "B"
        sources = v3.causal_sources(checkpoint_ts, checkpoint_seq, ts, seq, day_open_ns=day_open)
        reference = v3.reference_quantities(values, sources, buy)
        classes = v3.order_classes(
            values, sources[0], buy=buy, ord_type=ord_type,
            price_tick=frame.price_tick.to_numpy(np.int64),
        )
        classes = np.where(np.isin(side, ["B", "S"]) & np.isin(ord_type, ["L", "M", "U"]), classes, 4)
        parts.append((frame.qty.to_numpy(np.int64), buy, classes, reference))
    if parts:
        qty = np.concatenate([part[0] for part in parts])
        buy = np.concatenate([part[1] for part in parts])
        classes = np.concatenate([part[2] for part in parts])
        reference = np.concatenate([part[3] for part in parts], axis=2)
    else:
        qty = np.zeros(0, dtype=np.int64)
        buy = np.zeros(0, dtype=bool)
        classes = np.zeros(0, dtype=np.int64)
        reference = np.zeros((len(v3.TIME_VARIANTS), len(v3.REFERENCES), 0), dtype=np.int64)
    summary = v3.summarize_stock(qty=qty, buy=buy, order_class=classes, reference=reference)
    quality.update(
        orders=len(qty), buy_orders=int(buy.sum()),
        odd_lot_orders=int(np.count_nonzero(qty % v3.LOT)),
        round500_orders=int(np.count_nonzero(qty % 500 == 0)),
        worker_wall_seconds=time.monotonic() - started, worker_cpu_seconds=time.thread_time() - cpu,
    )
    for index, name in enumerate(v3.ORDER_CLASSES):
        quality[f"class_{name}"] = int(summary.class_counts[index])
    for t, time_name in enumerate(v3.TIME_VARIANTS):
        for r, ref_name in enumerate(v3.REFERENCES):
            quality[f"unknown_ref__{time_name}__{ref_name}"] = int(summary.unknown_reference[t, r])
    return {"summary": summary, "quality": quality}


def compute_batch(batch, day: str, window_spec) -> dict[str, object]:
    arrays = v3.empty_market_arrays()
    keys, counts, stocks = [], [], []
    for raw in batch:
        result = build_stock(raw, day, window_spec)
        summary = result["summary"]
        for name in arrays:
            arrays[name] += getattr(summary, name)
        keys.append(summary.hit_qty_keys)
        counts.append(summary.hit_qty_counts)
        stocks.append((raw.code, summary.stock_hits.astype(np.int32), summary.stock_eligible.astype(np.int32),
                       result["quality"]))
    key_values = np.concatenate(keys) if keys else np.zeros(0, dtype=np.int64)
    count_values = np.concatenate(counts) if counts else np.zeros(0, dtype=np.int64)
    if len(key_values):
        unique, inverse = np.unique(key_values, return_inverse=True)
        key_values, count_values = unique, np.bincount(inverse, weights=count_values).astype(np.int64)
    return {"arrays": arrays, "hit_qty_keys": key_values, "hit_qty_counts": count_values, "stocks": stocks}


def _warm() -> int:
    return os.getpid()


def run(args: argparse.Namespace) -> dict[str, object]:
    from algobench.config import load_config
    from algobench.event_prestate_accel import prepare_event_prestate_kernel
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_reference import load_formal_dates
    from algobench.prescreen_inputs import PRESCREEN_QUERY_COLUMNS, _load_day_universe
    from snapshot.query_plan import QueryPlan, iter_raw_day_by_code

    business_started = time.monotonic()
    cpu_started = time.process_time()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    if revision != args.expected_revision:
        raise RuntimeError("checkout revision differs from --expected-revision")
    if subprocess.check_output(["git", "status", "--porcelain=v1"], cwd=REPO, text=True).strip():
        raise RuntimeError("server checkout must be clean")
    if args.date not in PRECHECK_DATES:
        raise ValueError(f"precheck dates are frozen to {PRECHECK_DATES}")
    root = args.output_root.resolve()
    if root.exists() and any(path.name not in {"launcher.sh", "launcher.log", "launcher.pid", "formal.log",
                                                 "guard_manifest.path", "hot_root.txt", "STATUS"}
                             for path in root.iterdir()):
        raise FileExistsError("fresh output root required")
    root.mkdir(parents=True, exist_ok=True)
    progress = args.hot_root.resolve() / "progress.json"
    stages: list[dict[str, object]] = []

    def stage(name: str, began: float, **extra) -> None:
        stages.append({"stage": name, "wall_seconds": time.monotonic() - began,
                       "process_cpu_seconds": time.process_time(), "completed_at_utc": _utc(), **extra})
        _write_json(progress, {"stage": name, "updated_at": _utc(), **extra})

    began = time.monotonic()
    reference = load_config(REPO / REFERENCE_CONFIG)
    if args.date not in load_formal_dates(reference, start_date=args.date, end_date=args.date):
        raise ValueError(f"{args.date} is not an accepted formal trading date")
    codes = _load_day_universe(args.date)
    specs = load_formal_evaluation_specs(REPO / WINDOW_CONFIG)
    window_spec = specs.factor_windows["open5m_v1"]
    universe_hash = hashlib.sha256("\n".join(codes).encode()).hexdigest()
    manifest = {
        "schema_version": "v3-ratio-line-precheck-run-v1", "revision": revision, "date": args.date,
        "market": "mkt_szse", "window": "[09:30:00,09:35:00)", "analysis_mode": "actual_only",
        "universe_count": len(codes), "universe_hash": universe_hash, "workers": args.workers,
        "batch_codes": args.batch_codes, "parser_threads": args.parser_threads,
        "query_entry": "QueryPlan.for_research(order,trade,cancel; data_time_upper_bound=09:35:00)",
        "replay_entry": "build_event_prestate_with_depth_accelerated(top_n=5, checkpoint_top_n=5, include_future=False)",
        "labels_accessed": False, "order_rows_written": False, "started_at": _utc(),
        "axes": v3.axes_contract(),
    }
    _write_json(root / "run_manifest.json", manifest)
    stage("startup_universe", began, universe_count=len(codes))

    began = time.monotonic()
    prepare_event_prestate_kernel()
    stage("kernel_prepare", began)

    plan = QueryPlan.for_research(
        args.date, codes, tables=("order", "trade", "cancel"),
        columns_by_table=PRESCREEN_QUERY_COLUMNS, data_time_upper_bound=f"{args.date} 09:35:00",
    )
    market = v3.empty_market_arrays()
    hit_keys, hit_counts, stock_rows = [], [], []
    telemetry: list[dict[str, object]] = []
    seen: set[str] = set()
    context = multiprocessing.get_context("fork" if os.name != "nt" else "spawn")
    began = time.monotonic()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=context) as pool:
        for future in [pool.submit(_warm) for _ in range(args.workers)]:
            future.result()
        pending: set = set()
        batch: list = []

        def collect(block: bool) -> None:
            if not pending:
                return
            done, _ = wait(pending, timeout=None if block else 0, return_when=FIRST_COMPLETED)
            for future in done:
                pending.remove(future)
                result = future.result()
                for name in market:
                    market[name] += result["arrays"][name]
                hit_keys.append(result["hit_qty_keys"])
                hit_counts.append(result["hit_qty_counts"])
                stock_rows.extend(result["stocks"])
            _write_json(progress, {"stage": "replay", "completed_stocks": len(stock_rows),
                                   "expected_stocks": len(codes), "in_flight": len(pending), "updated_at": _utc()})

        for raw in iter_raw_day_by_code(plan, backend="pyarrow", arrow_threads=args.parser_threads,
                                        telemetry_sink=lambda item: telemetry.append(asdict(item))):
            if raw.code in seen or raw.code not in codes:
                raise ValueError(f"query ownership conflict for {raw.code}")
            seen.add(raw.code)
            batch.append(raw)
            if len(batch) >= args.batch_codes:
                pending.add(pool.submit(compute_batch, tuple(batch), args.date, window_spec))
                batch = []
                collect(False)
                if len(pending) >= 2 * args.workers:
                    collect(True)
        extract_wall = time.monotonic() - began
        if batch:
            pending.add(pool.submit(compute_batch, tuple(batch), args.date, window_spec))
        while pending:
            collect(True)
    stage("query_replay_reduce", began, extract_wall_seconds=extract_wall, stocks=len(stock_rows))
    if len(stock_rows) != len(seen):
        raise ValueError("stock results do not match streamed stocks")

    began = time.monotonic()
    stock_rows.sort(key=lambda row: row[0])
    returned = [row[0] for row in stock_rows]
    missing = sorted(set(codes) - set(returned))
    quality = pd.DataFrame([row[3] for row in stock_rows])
    np.savez_compressed(root / "market_counts.npz", **market)
    np.savez_compressed(
        root / "stock_counts.npz",
        codes=np.array(returned), stock_hits=np.stack([row[1] for row in stock_rows]),
        stock_eligible=np.stack([row[2] for row in stock_rows]),
    )
    keys = np.concatenate(hit_keys) if hit_keys else np.zeros(0, dtype=np.int64)
    counts = np.concatenate(hit_counts) if hit_counts else np.zeros(0, dtype=np.int64)
    if len(keys):
        unique, inverse = np.unique(keys, return_inverse=True)
        keys, counts = unique, np.bincount(inverse, weights=counts).astype(np.int64)
    decoded = v3.decode_hit_qty_keys(keys)
    hit_qty = pd.DataFrame({
        "time_variant": np.array(manifest["axes"]["detail_time_variants"])[decoded["detail"]],
        "reference": np.array(v3.REFERENCES)[decoded["reference"]],
        "alpha": np.array(v3.alpha_labels())[decoded["alpha"]],
        "order_class": np.array(v3.ORDER_CLASSES)[decoded["order_class"]],
        "qty": decoded["qty"], "order_count": counts,
    })
    hit_qty.to_parquet(root / "hit_qty.parquet", index=False)
    quality.to_parquet(root / "stock_quality.parquet", index=False)
    _write_json(root / "query_telemetry.json", telemetry)
    stage("write_outputs", began)

    hits, eligible = market["hits"], market["eligible"]
    consistency = {
        "stock_hits_match_market": bool(np.array_equal(
            np.stack([row[1] for row in stock_rows]).astype(np.int64).sum(axis=0),
            _fold_market_hits(hits))),
        "hit_qty_matches_market": int(counts.sum()) == int(hits[list(v3.DETAIL_TIME_INDEX), ..., 1].sum()),
        # Neighbour targets differ by one lot, so one order meets at most one of them.
        "hits_within_eligible": bool((hits.sum(axis=-1) <= eligible).all()),
        "missing_codes": missing,
    }
    elapsed = time.monotonic() - business_started
    result = {
        "schema_version": "v3-ratio-line-precheck-result-v1", "status": "complete", "revision": revision,
        "date": args.date, "universe_count": len(codes), "returned_stocks": len(stock_rows),
        "evidence_orders": int(quality.evidence_orders.sum()), "classified_orders": int(quality.orders.sum()),
        "business_wall_seconds": elapsed, "parent_cpu_seconds": time.process_time() - cpu_started,
        "worker_cpu_seconds": float(quality.worker_cpu_seconds.sum()),
        "mean_effective_cores": float(quality.worker_cpu_seconds.sum()) / max(elapsed, 1e-9),
        "consistency": consistency, "stages": stages,
    }
    if not (consistency["stock_hits_match_market"] and consistency["hit_qty_matches_market"]
            and consistency["hits_within_eligible"]):
        result["status"] = "failed_consistency"
    _write_json(root / "RESULT.json", result)
    names = ["run_manifest.json", "market_counts.npz", "stock_counts.npz", "hit_qty.parquet",
             "stock_quality.parquet", "query_telemetry.json", "RESULT.json"]
    (root / "SHA256SUMS").write_text("".join(f"{_sha256(root / name)}  {name}\n" for name in names), encoding="utf-8")
    _write_json(progress, {"stage": "complete", "updated_at": _utc()})
    if result["status"] != "complete":
        raise RuntimeError(f"V3 precheck consistency failed: {consistency}")
    return result


def _fold_market_hits(hits: np.ndarray) -> np.ndarray:
    """Collapse market hits to the stock-row layout for the conservation check."""

    folded = np.zeros(v3.STOCK_HIT_SHAPE, dtype=np.int64)
    for detail, t in enumerate(v3.DETAIL_TIME_INDEX):
        by_class = hits[t].sum(axis=4)
        for source_class, target_class in enumerate((0, 0, 1, 2, -1)):
            if target_class >= 0:
                folded[detail, :, :, target_class] += by_class[:, :, source_class]
    return folded


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--date", required=True)
    value.add_argument("--expected-revision", required=True)
    value.add_argument("--output-root", type=Path, required=True)
    value.add_argument("--hot-root", type=Path, required=True)
    value.add_argument("--workers", type=int, default=12)
    value.add_argument("--batch-codes", type=int, default=48)
    value.add_argument("--parser-threads", type=int, default=4)
    return value


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if not 1 <= args.workers <= 16 or args.batch_codes < 1 or not 1 <= args.parser_threads <= 4:
        raise SystemExit("workers must be 1-16, parser threads 1-4 and batch size positive")
    print(json.dumps(run(args), ensure_ascii=False, sort_keys=True, default=str), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
