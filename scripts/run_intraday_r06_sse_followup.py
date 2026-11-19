"""Finish the Shanghai CPH and refresh cells in the fixed R06 samples."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import _bootstrap
import numpy as np
import pandas as pd

from algobench.durable_control import durable_bytes, durable_json
from algobench.formal_model328_manifest import content_hash
from algobench.formal_runtime_corrected344 import local_parameter_sources
from algobench.formal_sse_inputs import TABLES, stock_event_stream
from algobench.formal_sse_production import build_production_engine, production_window
from algobench.sse_phase import PhaseStatus, reconstruct_eligible
from algobench.sse_public_adapter import build_public_input
from intraday_r06_refresh import assert_refresh_equivalent, selected_refresh
from intraday_r06_rolling_math import clock_audit, prefix_identity, rolling_window, score_cph
from intraday_r06_rolling_run import BASES, Timings, anchor_value, query_stock, validate_checkpoint, write_checkpoint
from intraday_r06_rolling_sources import read_json
from intraday_r06_sse_clock import RollingClocks, raw_at
from probe_intraday_r06_rolling_factors import scope


GIB = 1024**3


def daily_scope(date):
    result = []
    for batch in ("A", "B"):
        plan = scope(batch, None)
        cols = [c for c in plan["columns"]["XSHG"] if c["group"] != "gainmass"]
        result.extend((batch, stock, cols) for stock in plan["stock_days"]
                      if stock["market"] == "XSHG" and stock["date"] == date)
    if not result:
        raise ValueError("date outside the fixed R06 Shanghai scope")
    return result


def public_input(events, cutoff, clock, phase, *, reference=False):
    spec = rolling_window(cutoff, production_window())
    replay = reconstruct_eligible(events, window_spec=spec, status=phase, capture_book_state=True)
    public, _ = build_public_input(events, window_spec=spec, channel_index=clock,
        phase=phase, reconstruction=replay, reuse_certified_source=not reference)
    return public


def inherited_anchor(control, code, column):
    value = control["anchors"][code][column]
    return np.asarray(np.nan if value is None else value, dtype=control["anchor_dtypes"][column])[()]


def heavy_admission():
    account = Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice")
    maximum = int((account / "memory.max").read_text())
    current = int((account / "memory.current").read_text())
    if current + 88 * GIB >= maximum:
        raise ValueError("account lacks working margin for the isolated Shanghai heavy stock")
    return str(Path(os.environ["SIRUI_GUARD_RUNTIME_ROOT"]) / "f40-matching.lock"), dict(
        previous_opening_peak_gib=63.36, account_current=current, account_maximum=maximum,
        match_graph_reserve_gib=48)


def score_point(batch, stock, cols, cutoff, events, physical, clock, phase, engine, timing, lock):
    public = timing.measure("E.public_replay", public_input, events, cutoff, clock, phase)
    reference = timing.measure("E.physical_public_replay", public_input, physical, cutoff, clock, phase,
                               reference=True)
    if not public.events.equals(reference.events) or not public.lifecycle.equals(reference.lifecycle):
        raise ValueError("native public replay changed order or event identity")
    if batch == "A":
        values, detail = timing.measure("E.cph_with_scalar", score_cph, public.lifecycle, public.events,
            reference.lifecycle, reference.events, cutoff, cols, rolling_window(cutoff, production_window()))
        return values, detail
    options = dict(matching_lock=lock, matching_memory_gib=48 if lock else 16)
    scored = timing.measure("E.refresh", selected_refresh, engine, events, cutoff, stock,
                            factor_input=public, **options)
    independent = timing.measure("E.physical_refresh", selected_refresh, engine, physical, cutoff, stock,
                                 factor_input=reference, **options)
    assert_refresh_equivalent(scored, independent)
    if scored is None:
        return {}, {}
    values = {col["formal_column"]: (scored["values"][i], scored["numerators"][i],
              scored["denominator"], scored["observable"][i],
              float(abs(scored["values"][i]-independent["values"][i]))
              if np.isfinite(scored["values"][i]) else None) for i, col in enumerate(cols)}
    return values, {k: v for k, v in scored.items() if k not in {"values", "numerators"}}


def finish_stock(batch, stock, cols, raw, clocks, channel_indices, control, engine, timing, lock):
    date, code = stock["date"], stock["code"]
    native = stock_event_stream(*(getattr(raw, name) for name in TABLES), day=date, cutoff=clocks.cutoffs[-1])
    channel = int(native.channel_no.iat[0])
    phase = PhaseStatus(**control["phase"][code])
    rows, points = [], []
    failure = None
    for label in stock["cutoffs"]:
        cutoff = pd.Timestamp(f"{date} {label}")
        point = dict(cutoff=label, received_clock=clock_audit(native, cutoff))
        scores = {}
        if failure is None:
            try:
                prefix = native.loc[native.ts.lt(cutoff)].reset_index(drop=True)
                bounded = raw_at(raw, cutoff)
                physical = stock_event_stream(*(getattr(bounded, name) for name in TABLES), day=date, cutoff=cutoff)
                if not prefix.equals(physical):
                    raise ValueError("event-time prefix differs from raw-table truncation")
                clock = channel_indices(cutoff, channel)
                point.update(q_equity=clock.identity, native_prefix=prefix_identity(prefix))
                scores, point["factor"] = score_point(batch, stock, cols, cutoff, prefix, physical,
                    clock, phase, engine, timing, lock)
                if label == "09:35":
                    for col in cols:
                        name = col["formal_column"]
                        value = scores.get(name, (np.nan,))[0]
                        expected = inherited_anchor(control, code, name)
                        match = anchor_value(value, expected, "cph") if batch == "A" else np.isclose(
                            np.asarray(value, dtype=expected.dtype), expected, atol=1e-12, rtol=1e-12, equal_nan=True)
                        if not match:
                            raise ValueError(f"signed 09:35 mismatch for {name}: {value!r} vs {expected!r}")
                point["anchor_checked"] = label == "09:35"
            except (ValueError, AssertionError, OSError, RuntimeError) as error:
                failure = f"{label} {type(error).__name__}: {error}"
                print(json.dumps(dict(stage="stop_stock", batch=batch, date=date, code=code, failure=failure)),
                      flush=True)
        point["first_failure"] = failure
        points.append(point)
        for col in cols:
            name = col["formal_column"]
            value, num, den, orders, error = scores.get(name, (None,) * 5)
            for basis, reason in zip(BASES, (failure, "received_clock_and_channel_watermark_unproved",
                "historical_parameter_bundle_unverified" if batch == "B" else
                "received_clock_and_channel_watermark_unproved"), strict=True):
                accepted = basis == "E" and reason is None
                rows.append(dict(date=date, market="XSHG", code=code, cutoff=label, formal_column=name,
                    group=col["group"], basis=basis, status="blocked" if reason else
                    "missing" if pd.isna(value) else "valid", reason=reason, value=value if accepted else None,
                    numerator=num if accepted else None, denominator=den if accepted else None,
                    observable_orders=orders if accepted else None, reference_error=error if accepted else None,
                    anchor_0935=control["anchors"][code][name], formula_match=accepted,
                    market_pit=False, parameter_pit=False, r11_ready=False))
    return rows, dict(points=points, first_failure=failure)


def run(args, revision):
    from functools import lru_cache

    planned = daily_scope(args.date)
    source = read_json(args.signed / f"{args.date}.json", args.signed_sha)
    if source["date"] != args.date or source["opening"].get("trade_side_recovery"):
        raise ValueError("unsupported Shanghai clock source")
    control = args.output
    control.mkdir(parents=True, exist_ok=True)
    identity = dict(revision=revision, signed_sha=args.signed_sha, samples=planned, opening_only=args.opening_only)
    active, frames, receipts = [], [], []
    for batch, stock, cols in planned:
        if args.opening_only:
            stock = {**stock, "cutoffs": ["09:35"]}
        root = control / batch / stock["code"]
        key = dict(run_sha256=content_hash(identity), batch=batch, stock=stock, columns_sha256=content_hash(cols))
        if (root / "checkpoint.json").exists():
            frame, receipt = validate_checkpoint(root, key, stock, cols)
            frames.append(frame)
            receipts.append(dict(stock=stock, reused=True, receipt=receipt))
        else:
            active.append((batch, stock, cols, root, key))
    if active:
        labels = sorted({label for _, stock, _, _, _ in active for label in stock["cutoffs"]})
        cuts = tuple(pd.Timestamp(f"{args.date} {label}") for label in labels)
        inputs, queries, channels = {}, [], set()
        for _, stock, _, _, _ in active:
            code = stock["code"]
            if code not in inputs:
                # Retain the whole fixed stock prefix once for A and the paired B sample.
                item = query_stock({**stock, "cutoffs": labels}, queries)
                if item is None:
                    raise ValueError(f"missing fixed {args.date}/{code} input")
                inputs[code] = item
                channels.update(int(v) for name in TABLES for v in getattr(item, name).channel_no.unique())
        timing = Timings()
        print(json.dumps(dict(stage="clock_begin", date=args.date, cutoffs=len(cuts), channels=sorted(channels))),
              flush=True)
        clocks = timing.measure("E.channel_scan", RollingClocks, args.date, cuts, channels, source["opening"],
                               workers=args.workers)
        clock_at = lru_cache(maxsize=2)(clocks.at)
        durable_json(control / "clock.json", dict(date=args.date, source=source["opening_source"],
            reconstructed_source=clocks.source_sha256, timings=timing.records, background_queries=clocks.queries,
            target_queries=queries, channel_anchors={str(c): v.identity for c, v in clocks.opening.items()}))
        print(json.dumps(dict(stage="clock_verified", date=args.date, source=clocks.source_sha256)), flush=True)
        for item in inputs.values():
            clocks.verify_stock(item, source["opening"])
        engine = lock = None
        resource = {}
        for batch, stock, cols, root, key in active:
            if batch == "B" and engine is None:
                runtime = read_json(args.signed / source["runtime"]["sha256"], source["runtime"]["sha256"])
                native_sources = {d["sha256"]: args.signed / d["sha256"] for d in source["dependencies"].values()}
                with local_parameter_sources(native_sources):
                    engine = build_production_engine(runtime, control)
                if args.date == "2024-10-23":
                    lock, resource = heavy_admission()
            timing = Timings()
            code = stock["code"]
            print(json.dumps(dict(stage="score_begin", batch=batch, date=args.date, code=code)), flush=True)
            rows, audit = finish_stock(batch, stock, cols, inputs[code], clocks, clock_at, source, engine, timing, lock)
            audit.update(sources={k: source[k] for k in ("panel", "phase_source", "opening_source",
                "runtime", "dependencies", "receipt_sha256")}, resource=resource)
            frame, receipt = write_checkpoint(root, key, stock, cols, rows, audit, timing.records)
            frames.append(frame)
            receipts.append(dict(stock=stock, reused=False, receipt=receipt, failure=audit["first_failure"]))
            print(json.dumps(dict(stage="score_complete", batch=batch, date=args.date, code=code,
                                  failure=audit["first_failure"])), flush=True)
    frame = pd.concat(frames, ignore_index=True).sort_values(
        ["date", "code", "group", "cutoff", "formal_column", "basis"]).reset_index(drop=True)
    data = frame.to_parquet(index=False, compression="zstd")
    durable_bytes(control / "values.parquet", data)
    durable_json(control / "manifest.json", dict(**identity, receipts=receipts, queries=bool(active),
        result_sha256=sha256(data).hexdigest()))
    print(frame.groupby(["group", "basis", "status"]).size().to_string(), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--signed", type=Path, required=True)
    parser.add_argument("--signed-sha", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--opening-only", action="store_true")
    args = parser.parse_args()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if head != args.revision or "/guard-" not in Path("/proc/self/cgroup").read_text():
        parser.error("the exact checkout and a server guard scope are required")
    if not 1 <= args.workers <= 12:
        parser.error("use 1 to 12 workers alongside the shared Arrow parser")
    run(args, head)
