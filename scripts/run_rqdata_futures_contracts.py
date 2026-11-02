#!/usr/bin/env python3
"""按分钟全历史 PLAN 第 10 节下载具体期指合约，不进行研究计算。"""
from __future__ import annotations

import argparse
from datetime import timedelta
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback

import pandas as pd
import pyarrow as pa

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO/"因子/algobench/src"))
sys.path.insert(0, str(REPO/"scripts"))

from algobench.anchors.rqdata_futures_contracts import FuturesContracts, immutable_json
from algobench.anchors.rqdata_minute_dataset import RQDataRequests, QuotaWait, normalize_index_future_instruments
from algobench.anchors.rqdata_network import (SocketBudget, load_paced_client,
    assert_download_window, session_rate_applies, DownloadWindowClosed)
from algobench.durable_control import durable_json
from algobench.read_cache import set_read_cache_policy
from fetch_factor_candidates_references import active_rqdata_peers
from result_transfer_contract import publish
from run_rqdata_minute_full_history import (capacity_check, download_time, now, emit,
                                           release_day_memory, memory_snapshot)
from sirui_trading_window import is_trading_day


def discover(root, requests):
    path = root/"discovery.json"
    if path.exists():
        return immutable_json(path)
    raw = requests.request("all_instruments", lambda: requests.client.all_instruments(type="Future"),
        parameters=dict(type="Future", date=None), estimated_rows=30000)
    codes = sorted(code for code in raw.order_book_id.astype(str)
                   if re.fullmatch(r"(?:IF|IH|IC|IM)\d{2}(?:0[1-9]|1[0-2])", code))
    instruments = requests.request("instruments", lambda: requests.client.instruments(codes),
        parameters=dict(codes=codes), estimated_rows=len(codes))
    information = normalize_index_future_instruments(instruments)
    information = {code: item for code, item in information.items()
                   if item["listed_date"] <= "2026-10-30" and item["last_trading_date"] >= "2023-12-01"}
    if not information or any(not item["listed_date"] or item["contract_multiplier"] <= 0
                              for item in information.values()):
        raise ValueError("futures discovery lacks valid contract information")
    dates = requests.request("get_trading_dates", lambda: requests.client.get_trading_dates(
        "2023-12-01", "2026-10-30"), parameters=dict(start="2023-12-01", end="2026-10-30"),
        estimated_rows=720)
    value = dict(information=information, dates=[pd.Timestamp(day).date().isoformat() for day in dates])
    immutable_json(path, value)
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--source-manifest-sha256", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--account-baseline-bytes", type=int, required=True)
    parser.add_argument("--other-pending-bytes", type=int, required=True)
    parser.add_argument("--failure-reserve-bytes", type=int, required=True)
    parser.add_argument("--output-budget-bytes", type=int, default=1024**3)
    parser.add_argument("--download-clock-offset-seconds", type=float, default=0)
    args = parser.parse_args(argv)
    if args.root.parent != Path("/home/wenjie/hdd-store/outputs/sirui/published/rqdata-futures-contracts"):
        parser.error("futures output must use its separate published namespace")
    if not math.isfinite(args.download_clock_offset_seconds) or abs(args.download_clock_offset_seconds) > 300:
        parser.error("download clock correction requires a measured finite offset within five minutes")
    if subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip() != args.revision:
        parser.error("revision differs from executing checkout")
    if (args.root/"_SUCCESS").exists():
        parser.error("published futures root is immutable")
    if args.output_budget_bytes <= 0 or min(args.account_baseline_bytes, args.other_pending_bytes,
                                           args.failure_reserve_bytes) < 0:
        parser.error("invalid capacity envelopes")
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    set_read_cache_policy(drop_cache=True)
    args.control.mkdir(parents=True, exist_ok=True)
    def progress(status, **values):
        durable_json(args.control/"wait.json", dict(status=status, at=now().isoformat(),
            pid=os.getpid(), revision=args.revision, **values))
    progress("preflight")
    capacity_check(args)
    clock = lambda: download_time(args.download_clock_offset_seconds)
    window = lambda: assert_download_window(clock(), is_trading_day=is_trading_day)
    window()
    budget = SocketBudget(window=window, throttle=lambda: session_rate_applies(clock(), is_trading_day=is_trading_day))
    started = now().isoformat()
    try:
        while peers := active_rqdata_peers():
            progress("waiting", reason="RQDataPeer", peers=peers)
            time.sleep(5)
        rq = load_paced_client(budget)
        requests = RQDataRequests(args.root, client=rq, revision=args.revision,
                                  window_check=window, adaptive_quota_estimates=False)
        while True:
            try:
                discovery = discover(args.root, requests)
                dataset = FuturesContracts(args.root, requests=requests, revision=args.revision,
                    source_root=args.source_root, source_manifest_sha256=args.source_manifest_sha256,
                    output_budget_bytes=args.output_budget_bytes, **discovery)
                dataset.daily()
                for number, day in enumerate(dataset.dates, 1):
                    progress("running", date=day, completed_dates=number-1, total_dates=len(dataset.dates))
                    check = dataset.minute_day(day)
                    release_day_memory()
                    emit("futures_day", date=day, completed_dates=number, total_dates=len(dataset.dates),
                         contract_days=len(check["coverage"]), issues=len(check["issues"]), memory=memory_snapshot())
                    if number % 32 == 0:
                        # 总输出包络尚未抵扣，保守检查新增账户量，不重复列举已签收前缀。
                        from cleanup_s3_retired_trials import client
                        account = client("wenjie").account()
                        peak = max(account["size"], args.account_baseline_bytes+args.output_budget_bytes)+args.other_pending_bytes+args.failure_reserve_bytes
                        if peak > int(account["details"]["quota"]["quota"]):
                            raise ValueError("futures rolling capacity admission failed")
                progress("checking", completed_dates=len(dataset.dates))
                result = dataset.finalize(comparison_days=("2024-01-02", "2025-06-30", "2026-10-30"))
                result = publish(args.root, producer="wenjie", producer_host="dataserver-1",
                    git_revision=args.revision, run_id=args.root.name)
                durable_json(args.control/"result.json", result)
                progress("phase_complete", result=result)
                emit("futures_complete", **result)
                return 0
            except (QuotaWait, DownloadWindowClosed) as exc:
                moment = clock()
                until = ((moment+timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
                         if isinstance(exc, QuotaWait) else moment.replace(hour=9, minute=35, second=0, microsecond=0))
                while clock() < until:
                    progress("waiting", reason=type(exc).__name__, until=until.isoformat())
                    time.sleep(min(30, max(0, (until-clock()).total_seconds())))
                capacity_check(args)
    except Exception as exc:
        durable_json(args.control/"failure.json", dict(at=now().isoformat(), revision=args.revision,
            error_type=type(exc).__name__, traceback=traceback.format_tb(exc.__traceback__)))
        emit("futures_failed", error_type=type(exc).__name__)
        return 2
    finally:
        with (args.control/"network.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(started_at=started, ended_at=now().isoformat(),
                revision=args.revision, download_clock_offset_seconds=args.download_clock_offset_seconds,
                **budget.snapshot()))+"\n")


if __name__ == "__main__":
    raise SystemExit(main())
