"""用有界股票样本核对旧降级实验的输入与数值复用条件；不提供查询入口。"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

import numpy as np
import pandas as pd

from sse_stage1_common import OLD, load_raw, sha, write
from algobench.config import load_config
from algobench.data import events_from_tables
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_f40_execution import F40Execution, f40_execution
from algobench.formal_panel import _cached_engine
from algobench.formal_pair_batch_execution import PairBatchExecution, pair_batch_execution
from algobench.historical_baselines import load_hist_baseline_bundle

DAY = "2026-06-30"
LEGACY = Path("/home/wenjie/hdd-store/outputs/sirui/old-factor-sse-visibility-20261007")
PARAMETERS = Path("/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json")


class MatchingReferences(dict):
    """已有重股票引用不匹配时明确失败，避免转入昂贵的隐式重算。"""
    def get(self, key, default=None):
        if self and key not in self:
            raise ValueError(f"F40 matching input identity differs: requested={key}, expected={list(self)}")
        return super().get(key, default)


def matching_input(frame, expected):
    """只接受能逐位复现旧输入身份的列类型、行序和文本表示。"""
    selected = frame.loc[:, expected["columns"]].sort_values("seq", kind="stable").reset_index(drop=True)
    for column, dtype in expected["dtypes"].items():
        selected[column] = selected[column].astype(dtype)
    text_columns = [c for c in ("side", "ord_type") if c in selected]
    attempts = []
    for representation in ("text", "ascii_bytes"):
        candidate = selected.copy()
        if representation == "ascii_bytes":
            for column in text_columns:
                candidate[column] = candidate[column].map(lambda v: v.encode("ascii") if isinstance(v, str) else v)
        identity = frame_exactness_identity(candidate)
        attempts.append(dict(representation=representation, identity=identity))
        if identity == expected:
            return candidate, dict(matched=True, representation=representation, identity=identity)
    return None, dict(matched=False, expected=expected, attempts=attempts)


def compare_row(row, reference, columns):
    """分别比较有限值位模式和缺失状态，不用相关系数替代误差。"""
    if isinstance(row, pd.DataFrame):
        if len(row) != 1:
            raise ValueError("单股票日结果必须只有一行")
        row = row.iloc[0]
    a = reference.loc[list(columns)].to_numpy(dtype=float)
    b = np.asarray([row[c] for c in columns], dtype=float)
    finite_a, finite_b = np.isfinite(a), np.isfinite(b)
    both = finite_a & finite_b
    equal = np.zeros(len(a), dtype=bool)
    equal[both] = a[both].view(np.uint64) == b[both].view(np.uint64)
    equal[~finite_a & ~finite_b] = np.isnan(a[~finite_a & ~finite_b]) & np.isnan(b[~finite_a & ~finite_b])
    return dict(all_equal=bool(equal.all()), mismatched_columns=[c for c, ok in zip(columns, equal) if not ok],
                missing_changes=int(np.sum(finite_a != finite_b)),
                max_absolute_error=float(np.max(np.abs(a[both]-b[both]))) if both.any() else None)


def matching_resources(root, code):
    """按已签收引用只读复用匹配边，实际消费时还会校验完整输入身份。"""
    stock = f"{DAY}/{code}"
    name = hashlib.sha256(stock.encode()).hexdigest()
    reference = root / "f40_references" / name[:2] / f"{name}.json"
    entries, receipt = MatchingReferences(), None
    if reference.exists():
        value = json.loads(reference.read_text())
        if value["schema_version"] != "f40-exact-matching-edges-v1" or value["stock"] != stock:
            raise ValueError("F40 引用身份不符")
        if sha(value["receipt"]) != value["receipt_sha256"]:
            raise ValueError("F40 匹配签收哈希不符")
        entries[value["key"]] = value["receipt"]
        receipt = dict(reference=str(reference), reference_sha256=sha(reference), **value)
    return F40Execution(stock=stock, cache_entries=entries), receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codes", nargs="+", default=["000001", "000725", "300750"])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= len(args.codes) <= 3 or len(args.codes) != len(set(args.codes)):
        parser.error("本入口只允许一至三个不同股票")
    started = time.perf_counter()
    cfg = load_config(ROOT / "因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml")
    specs = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    gate = load_frozen_gate_bundle(PARAMETERS, window_spec=window)
    source = ROOT / "reports/2026-10/2026-10-07-old-factor-sse-visibility-evidence/sse_visibility_mask.py"
    spec = importlib.util.spec_from_file_location("legacy_visibility_mask", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    panels, evidence, receipts = {}, {}, {}
    for variant in ("orig", "masked"):
        root = LEGACY / f"{variant}-{DAY}"
        result = json.loads((root / "result.json").read_text())
        item = result["output_files"][0]
        if sha(item["path"]) != item["sha256"]:
            raise ValueError("旧面板哈希不符")
        panels[variant] = pd.read_parquet(item["path"]).set_index("code")
        manifest = result["factor_manifests"][0]["manifest_reference"]
        if sha(manifest["path"]) != manifest["sha256"]:
            raise ValueError("旧运行清单哈希不符")
        raw = Path(manifest["path"]).read_bytes()
        document = json.loads(gzip.decompress(raw))
        evidence[variant] = {r["code"]: r for r in document["stock_day_exactness_evidence"]}
        receipts[variant] = dict(panel_sha256=item["sha256"], manifest_sha256=manifest["sha256"],
                                 business_revision=result["business_revision"], fingerprint=document["fingerprint"])
    read_start = time.perf_counter()
    columns = evidence["orig"][args.codes[0]]["input_tables"]
    tables = {t: load_raw(OLD / "szse-input", t, columns=columns[t]["columns"], codes=set(args.codes))
              for t in ("order", "trade", "cancel")}
    read_seconds = time.perf_counter()-read_start
    records = []
    for code in args.codes:
        record = dict(code=code, input={}, variants={})
        frames = {}
        for table, frame in tables.items():
            expected = evidence["orig"][code]["input_tables"][table]
            frames[table], record["input"][table] = matching_input(frame.loc[frame.code.eq(code)], expected)
        if all(r["matched"] for r in record["input"].values()):
            for variant in ("orig", "masked"):
                begin = time.perf_counter()
                order, trade, cancel = (frames[t] for t in ("order", "trade", "cancel"))
                stats = None
                if variant == "masked":
                    order, trade, cancel, stats = module.mask_tables(order, trade, cancel)
                events = events_from_tables(order, trade, cancel, cfg, continuous_only=False, passthrough_vendor_side=True)
                event_identity = frame_exactness_identity(events)
                event_equal = event_identity == evidence[variant][code]["factor_events"]
                row_comparison = None
                if event_equal:
                    engine = _cached_engine(str(LEGACY / f"{variant}-{DAY}"),
                        str(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"), str(PARAMETERS),
                        "evaluation", "sufficient", "stream", "fused", "optimized", window, False,
                        gate.gate.pair_horizon_seconds, gate.gate.event_horizon, gate.gate.quantity_gate_fraction,
                        gate.gate.limit_price_gate_ticks, gate.gate.response_lookback_seconds, gate.bundle_sha256)
                    baselines = load_hist_baseline_bundle(engine.config.output_root, date=DAY, code=code,
                        window_spec=window, required_kinds=engine.historical_baseline_kinds)
                    resources, f40_receipt = matching_resources(LEGACY / f"{variant}-{DAY}", code)
                    with f40_execution(resources), pair_batch_execution(PairBatchExecution()):
                        result = engine.run_stock_day(events, date=DAY, code=code, historical_baselines=baselines)
                    reference = panels[variant].loc[code]
                    numeric = [c for c in panels[variant].columns if c in result.row
                               and pd.api.types.is_numeric_dtype(panels[variant][c])]
                    row_comparison = compare_row(result.row, reference, numeric)
                record["variants"][variant] = dict(event_identity_equal=event_equal, event_identity=event_identity,
                    expected_event_identity=evidence[variant][code]["factor_events"], row_comparison=row_comparison,
                    matching_reference=f40_receipt if event_equal else None,
                    mask_stats=stats, wall_seconds=time.perf_counter()-begin)
                print(json.dumps(dict(code=code, variant=variant, event_identity_equal=event_equal,
                    row_comparison=row_comparison, wall_seconds=time.perf_counter()-begin)), flush=True)
        records.append(record)
    ok = all(all(v["matched"] for v in r["input"].values()) and len(r["variants"]) == 2
             and all(v["event_identity_equal"] and v["row_comparison"]["all_equal"] for v in r["variants"].values())
             for r in records)
    write(args.output, dict(schema="sse-visibility-reuse-probe-v1", passed=ok, date=DAY, records=records,
        legacy=receipts, new_queries=0, raw_read_seconds=read_seconds, wall_seconds=time.perf_counter()-started,
        mask_sha256=sha(source), script_sha256=sha(__file__)))
    print(json.dumps(dict(passed=ok, records=len(records), output=str(args.output))), flush=True)
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
