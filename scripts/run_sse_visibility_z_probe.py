"""在已认证首日输入上单独检验Z；未变化股票日直接复用原面板。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import json
import multiprocessing
from pathlib import Path
import time

import numpy as np
import pandas as pd

from audit_sse_visibility_cached_inputs import zero_fill_ids
from probe_sse_visibility_reuse import (DAY, LEGACY, PARAMETERS, ROOT, compare_row,
    matching_input, matching_resources)
from sse_stage1_common import OLD, cfg, load_raw, sha, write
from algobench.data import events_from_tables
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_f40_execution import f40_execution
from algobench.formal_pair_batch_execution import PairBatchExecution, pair_batch_execution
from algobench.formal_panel import _cached_engine
from algobench.formal_preregister_loader import load_count_proxy_registry
from algobench.historical_baselines import load_hist_baseline_bundle

INPUTS = {}
REFERENCE = None
COLUMNS = ()
CONFIG = None
WINDOW = None
GATE = None


def error_summary(original, changed, *, scale_reference=None):
    """按当日原值截面尺度比较，缺失变化与有限值误差分别计数。"""
    a, b = np.asarray(original, float), np.asarray(changed, float)
    finite_a, finite_b = np.isfinite(a), np.isfinite(b)
    both = finite_a & finite_b
    scale_values = a if scale_reference is None else np.asarray(scale_reference, float)
    absolute = np.abs(scale_values[np.isfinite(scale_values)])
    scale = float(np.median(absolute)) if len(absolute) else 1.0
    scale_rule = "median_abs_finite_original"
    if scale == 0:
        positive = absolute[absolute > 0]
        scale = float(np.median(positive)) if len(positive) else 1.0
        scale_rule = "median_positive_abs_original" if len(positive) else "all_zero_scale_1"
    error = np.abs(b[both]-a[both])/np.maximum(np.abs(a[both]), scale)
    bit_equal = np.zeros(len(a), dtype=bool)
    bit_equal[both] = a[both].view(np.uint64) == b[both].view(np.uint64)
    both_nan = np.isnan(a) & np.isnan(b)
    bit_equal[both_nan] = True
    return dict(scale=scale, scale_rule=scale_rule, observations=len(a), paired_finite=int(both.sum()),
        equal_fraction=float(bit_equal.mean()), missing_changes=int(np.sum(finite_a != finite_b)),
        original_missing_to_finite=int(np.sum(~finite_a & finite_b)),
        finite_to_missing=int(np.sum(finite_a & ~finite_b)),
        median=float(np.median(error)) if len(error) else None,
        p99=float(np.quantile(error, .99)) if len(error) else None,
        maximum=float(error.max()) if len(error) else None,
        maximum_position=int(np.flatnonzero(both)[np.argmax(error)]) if len(error) else None)


def compute_stock(code):
    started = time.perf_counter()
    order, trade, cancel = INPUTS[code]
    zero = zero_fill_ids(order, trade, cancel)
    variants = (("orig", (order, trade, cancel)),
                ("Z", (order.loc[~order.order_id.isin(zero)], trade,
                       cancel.loc[~cancel.order_id.isin(zero)])))
    outputs = {}
    for variant, triple in variants:
        events = events_from_tables(*triple, CONFIG, continuous_only=False, passthrough_vendor_side=True)
        engine = _cached_engine(str(LEGACY / f"orig-{DAY}"),
            str(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"), str(PARAMETERS),
            "evaluation", "sufficient", "stream", "fused", "optimized", WINDOW, False,
            GATE.gate.pair_horizon_seconds, GATE.gate.event_horizon, GATE.gate.quantity_gate_fraction,
            GATE.gate.limit_price_gate_ticks, GATE.gate.response_lookback_seconds, GATE.bundle_sha256)
        baselines = load_hist_baseline_bundle(engine.config.output_root, date=DAY, code=code,
            window_spec=WINDOW, required_kinds=engine.historical_baseline_kinds)
        resources, _ = matching_resources(LEGACY / f"orig-{DAY}", code)
        with f40_execution(resources), pair_batch_execution(PairBatchExecution()):
            result = engine.run_stock_day(events, date=DAY, code=code, historical_baselines=baselines)
        if variant == "orig":
            check = compare_row(result.row, REFERENCE.loc[code], COLUMNS)
            if not check["all_equal"]:
                raise ValueError(f"Original factor bits differ for {code}: {check}")
        outputs[variant] = result.row.iloc[0].loc[list(COLUMNS)].to_dict()
    return dict(code=code, zero_orders=len(zero), values=outputs["Z"],
                original_verified=True, wall_seconds=time.perf_counter()-started)


def checked_stock(code):
    try:
        return compute_stock(code)
    except Exception as error:
        return dict(code=code, error_type=type(error).__name__, error=str(error))


def main():
    global INPUTS, REFERENCE, COLUMNS, CONFIG, WINDOW, GATE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, choices=(4, 8, 16), default=16)
    args = parser.parse_args()
    started = time.perf_counter()
    certification = json.loads(args.input_receipt.read_text())
    if not certification["passed"] or certification["date"] != DAY:
        raise ValueError("完整首日输入身份未通过")
    expected_sha = certification["legacy_manifests"]["orig"]["sha256"]
    result = json.loads((LEGACY / f"orig-{DAY}" / "result.json").read_text())
    reference = result["factor_manifests"][0]["manifest_reference"]
    if reference["sha256"] != expected_sha or sha(reference["path"]) != expected_sha:
        raise ValueError("原始输入清单与认证收据不同")
    document = json.loads(gzip.decompress(Path(reference["path"]).read_bytes()))
    evidence = {r["code"]: r for r in document["stock_day_exactness_evidence"]}
    panel = result["output_files"][0]
    if sha(panel["path"]) != panel["sha256"]:
        raise ValueError("原始面板哈希不符")
    REFERENCE = pd.read_parquet(panel["path"]).set_index("code")
    registry = load_count_proxy_registry(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml")
    COLUMNS = tuple(sorted(registry.formal_factor_ids))
    if len(COLUMNS) != 284 or not set(COLUMNS).issubset(REFERENCE.columns):
        raise ValueError("正式284列覆盖不同")
    codes = [r["code"] for r in certification["records"] if r["counts"]["Z"] > 0]
    read_started = time.perf_counter()
    grouped = {}
    for table in ("order", "trade", "cancel"):
        columns = evidence[codes[0]]["input_tables"][table]["columns"]
        frame = load_raw(OLD / "szse-input", table, columns=columns, codes=set(codes))
        grouped[table] = {str(code): group for code, group in frame.groupby("code", sort=False, observed=True)}
    for code in codes:
        frames = []
        for table in ("order", "trade", "cancel"):
            frame, check = matching_input(grouped[table][code], evidence[code]["input_tables"][table])
            if not check["matched"]:
                raise ValueError(f"Input identity differs: {code}/{table}")
            frames.append(frame)
        INPUTS[code] = tuple(frames)
    read_seconds = time.perf_counter()-read_started
    CONFIG = cfg()
    WINDOW = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    GATE = load_frozen_gate_bundle(PARAMETERS, window_spec=WINDOW)
    compute_started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context("fork")) as pool:
        records = list(pool.map(checked_stock, codes))
    compute_seconds = time.perf_counter()-compute_started
    failures = [r for r in records if "error" in r]
    if failures:
        write(args.output, dict(schema="sse-visibility-Z-only-v1", passed=False, date=DAY,
            records=records, failures=failures, metrics=[], new_queries=0,
            input_receipt=dict(path=str(args.input_receipt), sha256=sha(args.input_receipt)),
            raw_read_seconds=read_seconds, compute_seconds=compute_seconds,
            wall_seconds=time.perf_counter()-started, script_sha256=sha(__file__),
            code_revision=__import__("subprocess").check_output(["git", "rev-parse", "HEAD"], text=True).strip()))
        print(json.dumps(dict(passed=False, failures=failures, completed=len(records)-len(failures))), flush=True)
        return 2
    changed = REFERENCE.loc[:, list(COLUMNS)].copy()
    for record in records:
        changed.loc[record["code"]] = pd.Series(record["values"])
    summaries = []
    for column in COLUMNS:
        summary = error_summary(REFERENCE[column], changed[column])
        position = summary.pop("maximum_position")
        summaries.append(dict(column=column, maximum_code=str(REFERENCE.index[position]) if position is not None else None, **summary))
    output = dict(schema="sse-visibility-Z-only-v1", passed=True, date=DAY, workers=args.workers,
        input_receipt=dict(path=str(args.input_receipt), sha256=sha(args.input_receipt)),
        original_panel=panel, records=records, metrics=summaries, total_panel_rows=len(REFERENCE),
        new_queries=0, computed_stock_days=len(records), reused_stock_days=len(REFERENCE)-len(records),
        raw_read_seconds=read_seconds, compute_seconds=compute_seconds, wall_seconds=time.perf_counter()-started,
        script_sha256=sha(__file__),
        code_revision=__import__("subprocess").check_output(["git", "rev-parse", "HEAD"], text=True).strip())
    write(args.output, output)
    print(json.dumps(dict(stocks=len(REFERENCE), computed=len(records),
        worst=max(summaries, key=lambda r: r["maximum"] or 0), wall_seconds=time.perf_counter()-started)), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
