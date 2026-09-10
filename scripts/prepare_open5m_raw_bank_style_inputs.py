#!/usr/bin/env python3
"""Complete company style caches using verified historical sources and missing dates."""

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import pandas as pd
from algobench.anchors import l1_io
from algobench.formal_raw_bank_startup import file_identity
from algobench.formal_structural_binding import validate_runtime_parameters
from algobench.formal_style_evaluation import load_style_controls
from algobench.ml.artifacts import atomic_write_json
from diagnose_2026q2_attention_regime import _load_l1_bars
from fetch_open5m_window_order_flow import build_sql
from evaluate_open5m_raw_bank import publish_outputs


def cached_table(root, identity, build, hot):
    receipt_path = root / "receipt.json"
    if receipt_path.exists():
        receipt = json.loads(receipt_path.read_text())
        if receipt["identity"] != identity or any(file_identity(root/item["name"])["file_sha256"] != item["sha256"]
                for item in receipt["files"]):
            raise ValueError("style cache recovery identity or content differs")
    else:
        with tempfile.TemporaryDirectory(prefix="raw-bank-style-", dir=hot) as temporary:
            temporary = Path(temporary)
            frame = build(temporary)
            frame.to_parquet(temporary/"data.parquet", index=False)
            receipt = dict(identity=identity, files=publish_outputs(temporary, root), rows=len(frame))
        atomic_write_json(receipt_path, receipt)
    return pd.read_parquet(root/"data.parquet"), dict(receipt=file_identity(receipt_path), **receipt)


def normalize_bars(frame):
    frame = frame.copy()
    frame["date"] = frame.date.astype(str)
    frame["order_book_id"] = frame.order_book_id.astype(str)
    for name in frame.columns.difference(["date", "order_book_id"]):
        frame[name] = pd.to_numeric(frame[name], errors="raise")
    if frame.duplicated(["date", "order_book_id"]).any():
        raise ValueError("style bars contain duplicate stock-days")
    return frame.sort_values(["date", "order_book_id"], kind="stable").reset_index(drop=True)


def merge_bars(retained, fetched):
    retained, fetched = normalize_bars(retained), normalize_bars(fetched)
    overlap = sorted(set(retained.date) & set(fetched.date))
    if overlap:
        left = retained.loc[retained.date.isin(overlap)].reset_index(drop=True)
        right = fetched.loc[fetched.date.isin(overlap)].reset_index(drop=True)
        pd.testing.assert_frame_equal(left, right, check_dtype=False, check_exact=True)
    return normalize_bars(pd.concat([retained.loc[~retained.date.isin(overlap)], fetched], ignore_index=True))


def run(args):
    started = time.monotonic()
    runtime = json.loads(args.runtime_parameters.read_text())
    validate_runtime_parameters(runtime)
    days = list(runtime["kernel_calibration"]["dates"])
    if len(days) != 601:
        raise ValueError("style input preparation requires the 601 formal dates")
    old = json.loads(args.source_result.read_text())["inputs"]
    bars_path, flow_path = Path(old["l1_bars_cache"]), Path(old["order_flow_cache"])
    identity = dict(schema_version="raw-bank-style-inputs-v1", runtime=file_identity(args.runtime_parameters),
        runtime_content_hash=runtime["bundle_content_sha256"], dates=days,
        source_result=file_identity(args.source_result), retained_bars=file_identity(bars_path), retained_flow=file_identity(flow_path),
        bars_query_code=file_identity(ROOT/"scripts/diagnose_2026q2_attention_regime.py"),
        flow_query_code=file_identity(ROOT/"scripts/fetch_open5m_window_order_flow.py"),
        adapter_code=file_identity(Path(__file__)), flow_database="l2", bars_database="l1")
    root, hot = args.output_root.resolve(), args.local_temp_root.resolve()
    root.mkdir(parents=True, exist_ok=True); hot.mkdir(parents=True, exist_ok=True)
    binding = root/"input_identity.json"
    if binding.exists():
        if not args.resume or json.loads(binding.read_text()) != identity:
            raise ValueError("style input resume identity differs")
    elif args.resume or any(root.iterdir()):
        raise ValueError("fresh style inputs require an empty result directory")
    else:
        atomic_write_json(binding, identity)
    start = (date.fromisoformat(days[0])-timedelta(days=30)).isoformat()
    end = (date.fromisoformat(days[0])-timedelta(days=1)).isoformat()
    sql = l1_io.sql_trading_days(start=start, end=end)
    calendar, calendar_receipt = cached_table(root/"preceding_calendar", dict(sql=sql, database="l1"),
        lambda temporary: l1_io.run_l1_query(sql), hot)
    prior = sorted(calendar.date.astype(str).unique())
    if not prior or prior[-1] >= days[0]:
        raise ValueError("company calendar has no preceding trading date")
    required_days = [prior[-1], *days]
    bars = normalize_bars(pd.read_parquet(bars_path))
    bars = bars.loc[bars.date.isin(required_days)].reset_index(drop=True)
    missing_bars = sorted(set(required_days)-set(bars.date))
    bars_receipt = None
    if missing_bars:
        first, last = missing_bars[0], missing_bars[-1]
        fetched, bars_receipt = cached_table(root/"missing_bars", dict(start=first, end=last,
            query_code=identity["bars_query_code"]),
            lambda temporary: _load_l1_bars(start=first, end=last, cache=temporary/"data.parquet"), hot)
        bars = merge_bars(bars, fetched)
    bars = bars.loc[bars.date.isin(required_days)].reset_index(drop=True)
    if sorted(bars.date.unique()) != required_days:
        raise ValueError("style daily bars omit required formal or preceding dates")
    flow = pd.read_parquet(flow_path)
    flow["date"] = flow.date.astype(str)
    flow["code"] = flow.code.astype(str).str.zfill(6)
    flow = flow.loc[flow.date.isin(days)].reset_index(drop=True)
    frames, receipts = [flow], []
    missing_flow = sorted(set(days)-set(flow.date))
    for ordinal, day in enumerate(missing_flow):
        sql = build_sql(day, "09:30:00", "09:35:00")
        def fetch(temporary):
            frame = l1_io.run_l1_query(sql, database="l2", timeout_s=600)
            frame["date"] = day
            frame["code"] = frame.code.astype(str).str.zfill(6)
            for name in ("window_order_messages", "window_limit_orders"):
                frame[name] = pd.to_numeric(frame[name], errors="raise")
            if frame.empty or frame.code.duplicated().any():
                raise ValueError("ordinary-flow query returned empty or duplicate stock coverage")
            return frame
        frame, receipt = cached_table(root/"missing_flow"/day, dict(sql=sql, database="l2"), fetch, hot)
        frames.append(frame); receipts.append(dict(date=day, **receipt))
        atomic_write_json(hot/"progress.json", dict(phase="ordinary_flow", completed=ordinal+1,
            required=len(missing_flow), date=day, elapsed_seconds=time.monotonic()-started))
    flow = pd.concat(frames, ignore_index=True).sort_values(["date", "code"], kind="stable").reset_index(drop=True)
    if flow.duplicated(["date", "code"]).any() or sorted(flow.date.unique()) != days:
        raise ValueError("completed ordinary-flow cache has invalid stock-day coverage")
    with tempfile.TemporaryDirectory(prefix="raw-bank-style-final-", dir=hot) as temporary:
        temporary=Path(temporary)
        bars.to_parquet(temporary/"bars.parquet", index=False)
        flow.to_parquet(temporary/"flow.parquet", index=False)
        controls = load_style_controls(temporary/"bars.parquet", temporary/"flow.parquet", days)
        assert controls.required_style_source_date.dropna().iloc[0] == prior[-1]
        files = publish_outputs(temporary, root/"final")
    result=dict(passed=True,identity=file_identity(binding),preceding_date=prior[-1],calendar=calendar_receipt,
        fetched_bars=bars_receipt, fetched_flow=receipts, reused_bar_dates=len(required_days)-len(missing_bars),
        reused_flow_dates=len(days)-len(missing_flow),date_count=len(days),bar_rows=len(bars),flow_rows=len(flow),
        files=files,final_root=str(root/"final"),elapsed_seconds=time.monotonic()-started)
    atomic_write_json(root/"STYLE_INPUTS_RESULT.json",result)
    return result


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-parameters",type=Path,required=True)
    parser.add_argument("--source-result",type=Path,required=True)
    parser.add_argument("--output-root",type=Path,required=True)
    parser.add_argument("--local-temp-root",type=Path,required=True)
    parser.add_argument("--resume",action="store_true")
    result=run(parser.parse_args())
    print(json.dumps({key:result[key] for key in ("passed","date_count","reused_bar_dates","reused_flow_dates","elapsed_seconds","final_root")}))
