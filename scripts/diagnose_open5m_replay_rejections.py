"""在服务器内存中核对拒绝来源，只保存汇总诊断和不可逆身份。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
import gc
import hashlib
import json
import multiprocessing
from pathlib import Path
import subprocess
import time

import _bootstrap  # noqa: F401
import pandas as pd

from algobench.config import load_config
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_reference import load_formal_universe
from algobench.replay_options import ReplayOptions, validate_replay_plan
from algobench.szse_replay import ChannelClosureEvidence, ReplayPlan
from certify_native_replay_foundation import raw_ledger
from run_open5m_kernel_calibration_szse_history import (
    build_calibration_event_block, build_calibration_query_plan,
)
from snapshot.query_plan import iter_raw_day_by_code


_INPUTS = {}
_CLOSURES = None


def verdict(plan):
    try:
        validate_replay_plan(ReplayOptions.corrected(), plan)
        return {"accepted": True, "error": None}
    except ValueError as exc:
        return {"accepted": False, "error": str(exc)}


def diagnose_source(day, code, source, closures):
    begin, cpu = time.perf_counter(), time.process_time()
    ledger, _ = raw_ledger(source)
    plan = ReplayPlan.from_tables(*source, day=day)
    block = build_calibration_event_block(*source, date=day, code=code, include_preopen_context=True)
    canonical = ReplayPlan.from_events(block.frame)
    if plan.source_identity != canonical.source_identity or plan.classifications != canonical.classifications:
        raise ValueError("规范化改变了回放身份或分类")
    closed = plan.with_channel_closures(closures)
    flags = Counter(row.label for row in plan.classifications.values() if row.uncertain or row.ambiguous)
    terminal = [row for row in plan.classifications.values() if row.terminal_incomplete]
    unclosed = [row for row in closed.classifications.values() if row.terminal_incomplete]
    return {"date": day, "code": code, "input_rows": sum(map(len, source)),
        "source_identity": plan.source_identity, "canonical_identity_equal": True,
        "raw_ledger": ledger, "before": verdict(plan), "with_channel_evidence": verdict(closed),
        "classification_labels": dict(flags), "terminal_before": len(terminal),
        "terminal_after": len(unclosed), "closure_diagnostics": closed.closure_diagnostics,
        "terminal_types": dict(Counter(plan.orders[row.order_id].ord_type for row in terminal)),
        "unclosed_types": dict(Counter(plan.orders[row.order_id].ord_type for row in unclosed)),
        "wall_seconds": time.perf_counter()-begin, "cpu_seconds": time.process_time()-cpu}


def _worker(key):
    day, code = key
    return diagnose_source(day, code, _INPUTS[code], _CLOSURES)


def run(args):
    global _INPUTS, _CLOSURES
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != args.expected_revision or not 1 <= args.workers <= 12:
        raise ValueError("诊断提交或进程数不符合准入")
    resources = observe_scope_resources()
    previous = json.loads(args.rejections.read_text(encoding="utf-8"))
    cfg = load_config(args.config)
    args.output_root.mkdir(parents=True, exist_ok=False)
    result = {"business_revision": revision, "scientific_code": scientific_code_identity(),
        "rejections_file_sha256": hashlib.sha256(args.rejections.read_bytes()).hexdigest(),
        "raw_data_persisted": False, "future_messages_read": False,
        "closure_evidence_scope": "complete point-in-time stock universe before exclusive 09:35 cutoff",
        "scope_resources": resources, "days": []}
    for day in args.date:
        begin = time.perf_counter()
        wanted = next(row for row in previous["days"] if row["date"] == day)
        codes = sorted(load_formal_universe(cfg, (day,)).code.astype(str).str.zfill(6).unique())
        targets = sorted(row["code"] for row in wanted["rejected"])
        if not set(targets) <= set(codes):
            raise ValueError("拒绝清单不属于当日原股票池")
        query = build_calibration_query_plan(day, codes, include_preopen_context=True)
        parts, telemetry = [], []
        def measured(row):
            telemetry.append(asdict(row))
            if len(telemetry) > args.max_sql:
                raise ValueError("诊断查询数超过准入")
        for item in iter_raw_day_by_code(query, arrow_threads=4, telemetry_sink=measured):
            source = (item.order, item.trade, item.cancel)
            parts.append(source)
            if item.code in targets:
                _INPUTS[item.code] = source
        read_seconds = time.perf_counter()-begin
        if set(_INPUTS) != set(targets):
            raise ValueError("拒绝股票日输入不完整")
        tables = tuple(pd.concat([source[i] for source in parts], ignore_index=True) for i in range(3))
        del parts
        _CLOSURES = ChannelClosureEvidence.from_tables(*tables, cutoff=day+" 09:35:00")
        rows = sum(map(len, tables))
        del tables
        gc.collect()
        with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context("fork")) as pool:
            records = list(pool.map(_worker, [(day, code) for code in targets]))
        receipt = {"date": day, "expected_stocks": len(codes), "diagnosed_stocks": len(records),
            "channel_input_rows": rows, "channel_evidence": _CLOSURES.source_diagnostics,
            "read_seconds": read_seconds, "wall_seconds": time.perf_counter()-begin,
            "queries": telemetry, "records": records}
        result["days"].append(receipt)
        (args.output_root/"result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
        print(json.dumps({"date": day, "diagnosed_stocks": len(records),
            "accepted_with_evidence": sum(row["with_channel_evidence"]["accepted"] for row in records),
            "remaining_labels": dict(Counter(label for row in records for label in row["classification_labels"]))}), flush=True)
        _INPUTS, _CLOSURES = {}, None
        gc.collect()
    return 0


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "rejections", "output-root"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--date", action="append", required=True)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--max-sql", type=int, default=160)
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(run(parse_args()))
