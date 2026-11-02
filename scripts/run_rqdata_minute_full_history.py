#!/usr/bin/env python3
"""执行米筐分钟全历史 PLAN 的发现、首日、续取与封存阶段。"""
from __future__ import annotations

import argparse
import ctypes
import gc
from datetime import datetime, timedelta
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "因子/algobench/src"))
sys.path.insert(0, str(REPO / "lv2_snapshot_workspace/src"))

from algobench.anchors.rqdata_fetch import (MINUTE_FIELDS, BatchManifest, _atomic_write_parquet,
    _sha256_file, fetch_index_components, normalize_price_bars)
from algobench.anchors.rqdata_minute_dataset import (MinuteDataset, QuotaWait, RQDataRequests, SignedMinuteSourceClient,
    canonical_hash, daily_a_share_codes)
from algobench.anchors.rqdata_network import (DownloadWindowClosed, SocketBudget,
    assert_download_window, load_paced_client, session_rate_applies)
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.read_cache import release_read_cache, set_read_cache_policy
from algobench.signal_horizon import audit_minute_bars, minute_price_diagnostics
from cleanup_s3_retired_trials import client as storage_client
from result_transfer_contract import publish, verify
from sirui_trading_window import is_trading_day

INDICES = ("000016.XSHG", "000300.XSHG", "000905.XSHG", "000852.XSHG", "399006.XSHE", "000688.XSHG")
FUTURES = ("IF", "IH", "IC", "IM")
PRIOR_RUN = "rq1m-szse-signal-20261029-r01"


def now():
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def download_time(offset_seconds=0):
    return now()+timedelta(seconds=offset_seconds)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def emit(event, **values):
    print(json.dumps(dict(event=event, **{"at": now().isoformat(), **values}), default=str, ensure_ascii=False), flush=True)


def release_day_memory(paths=()):
    """日期间释放循环引用及原生分配器的空闲页，保留同一米筐连接。"""
    gc.collect()
    pa.default_memory_pool().release_unused()
    if sys.platform == "linux":
        trim = getattr(ctypes.CDLL(None), "malloc_trim", None)
        if trim is not None:
            trim(0)
    for path in paths:
        release_read_cache(path)


def memory_snapshot():
    import psutil
    result = dict(pid=os.getpid(), rss_bytes=psutil.Process().memory_info().rss,
                  arrow_live_bytes=pa.total_allocated_bytes())
    if sys.platform == "linux":
        group = Path("/proc/self/cgroup").read_text().strip().split("::")[-1]
        base = Path("/sys/fs/cgroup") / group.lstrip("/")
        result["cgroup_current_bytes"] = int((base / "memory.current").read_text())
        stat = dict(line.split() for line in (base / "memory.stat").read_text().splitlines())
        result["cgroup_stat"] = {k: int(stat[k]) for k in ("anon", "file", "shmem", "kernel", "slab") if k in stat}
    return result


def accepted_day(ds, day, records):
    """完整日须有检查签收，且每份原始分片仍与批次清单哈希相同。"""
    for market in ("XSHE", "XSHG"):
        pool = {c for c in ds.daily_universes[day] if c.endswith("."+market)}
        expected = pool - set(ds.prior_coverage.get(day, []))
        path = ds.root / "checks" / market / day / "summary.json"
        if not path.exists():
            if expected or not pool:
                return False
            check_stock_day(argparse.Namespace(root=ds.root), ds, dict(date=day, market=market))
        check = signed_json(path)
        if check["date"] != day or check["market"] != market:
            raise ValueError("stock check identity differs")
        if check["expected_codes"] != len(expected):
            raise ValueError("stock check universe differs")
        for part in check.get("parts", []):
            record = records.get(part["path"])
            if (record is None or record.status not in {"fetched", "cached"}
                    or record.content_sha256 != part["sha256"] or record.rows != part["rows"]
                    or _sha256_file(part["path"]) != part["sha256"]):
                raise ValueError("signed stock shard differs")
        if expected and not check.get("parts"):
            raise ValueError("stock check lacks signed shards")
    path = ds.root / "checks" / "market" / f"{day}.json"
    if not path.exists() or read_json(path)["date"] != day:
        return False
    for group in ("indices", "futures"):
        path = ds.root / group / f"{day}.parquet"
        record = records.get(str(path))
        if record is None or record.status not in {"fetched", "cached"}:
            return False
        if _sha256_file(path) != record.content_sha256:
            raise ValueError("signed market shard differs")
    return True


def capacity_check(args, *, task_bytes_upper_bound=None):
    objects = storage_client("wenjie")
    account = objects.account()
    quota = int(account["details"]["quota"]["quota"])
    if task_bytes_upper_bound is not None:
        existing = task_bytes_upper_bound
    elif args.root.is_relative_to(Path("/home/wenjie/hdd-store")):
        from _object_read_retry import object_page
        prefix = args.root.relative_to(Path("/home/wenjie/hdd-store")).as_posix()+"/"
        existing, token, seen = 0, None, set()
        for number in range(1280):
            page = object_page(objects, prefix, token=token, control=args.control, attempt="rq1m-capacity")
            if any(not row["key"].startswith(prefix) for row in page["rows"]):
                raise ValueError("capacity inventory escaped dataset prefix")
            existing += sum(row["bytes"] for row in page["rows"])
            if number % 10 == 0:
                emit("capacity_inventory", pages=number+1, bytes=existing)
            if page["complete"]:
                break
            token = page["next_token"]
            if not token or token in seen:
                raise ValueError("capacity inventory did not advance")
            seen.add(token)
        else:
            raise ValueError("capacity inventory exceeded 128000 objects")
    else:
        existing = sum(p.stat().st_size for p in args.root.rglob("*") if p.is_file()) if args.root.exists() else 0
    if not 0 <= existing <= args.output_budget_bytes:
        raise ValueError("minute dataset exceeded its admitted output budget")
    peak = max(account["size"], args.account_baseline_bytes + existing) + (
        args.output_budget_bytes-existing) + args.other_pending_bytes + args.failure_reserve_bytes
    if peak > quota:
        raise ValueError(f"minute capacity admission failed: {peak} > {quota}")
    result = dict(at=now().isoformat(), account=account, baseline_bytes=args.account_baseline_bytes,
        task_bytes=existing, task_bytes_are_upper_bound=task_bytes_upper_bound is not None,
        output_budget_bytes=args.output_budget_bytes,
        other_pending_bytes=args.other_pending_bytes, failure_reserve_bytes=args.failure_reserve_bytes,
        projected_peak_bytes=peak, quota_bytes=quota, passed=True)
    durable_json(args.control / "capacity-latest.json", result)
    return result


def signed_json(path, value=None):
    path = Path(path)
    if value is not None:
        if path.exists():
            if signed_json(path) != value:
                raise ValueError(f"immutable metadata differs: {path.name}")
        else:
            durable_json(path, dict(value=value, sha256=canonical_hash(value)))
    document = read_json(path)
    if canonical_hash(document["value"]) != document["sha256"]:
        raise ValueError(f"metadata checksum differs: {path.name}")
    return document["value"]


def verify_reused_source(root, expected_manifest_sha256):
    if _sha256_file(root/"TRANSFER_MANIFEST.json") != expected_manifest_sha256:
        raise ValueError("minute source publication signature differs")
    result = verify(root, expected_producer="wenjie", expected_host="dataserver-1")
    if result["total_bytes"] > 1.5*1024**3:
        raise ValueError("minute source exceeded its 1.5 GiB handoff budget")
    return result


def discover(args, requests):
    calendar_path = args.root / "calendar.json"
    if calendar_path.exists():
        calendar = signed_json(calendar_path)
    else:
        response = requests.request("get_trading_dates",
            lambda: requests.client.get_trading_dates("2024-01-02", now().date().isoformat()),
            parameters=dict(start="2024-01-02", end=now().date().isoformat()), estimated_rows=800)
        calendar = [pd.Timestamp(day).date().isoformat() for day in response]
        signed_json(calendar_path, calendar)
    cutoff_path = args.root / "cutoff.json"
    if cutoff_path.exists():
        cutoff = signed_json(cutoff_path)["date"]
    else:
        cutoff = None
        for day in reversed(calendar):
            codes = ["000300.XSHG", "399006.XSHE"]
            response = requests.request("get_price", lambda: requests.client.get_price(codes, day, day,
                frequency="1m", fields=list(MINUTE_FIELDS), adjust_type="none", skip_suspended=True),
                parameters=dict(codes=codes, start=day, end=day, frequency="1m", fields=list(MINUTE_FIELDS),
                                adjust_type="none", skip_suspended=True), estimated_rows=480)
            bars = normalize_price_bars(response, frequency="1m")
            counts = bars.groupby("rq_code").size().reindex(codes, fill_value=0)
            emit("cutoff_probe", date=day, counts={code: int(n) for code, n in counts.items()})
            if counts.eq(240).all() and bars.date.eq(day).all():
                cutoff = day
                _atomic_write_parquet(bars, args.root / "cutoff_probe.parquet", compression="zstd")
                signed_json(cutoff_path, dict(date=day, check="both market index minute counts equal 240",
                    codes=codes, timestamp_semantics="minute end, Asia/Shanghai naive"))
                break
        if cutoff is None:
            raise ValueError("no complete trading date found")
    days = [day for day in calendar if day <= cutoff]
    pools = {}
    for day in days:
        path = args.root / "universes" / f"{day}.json"
        if path.exists():
            pools[day] = signed_json(path)
        else:
            raw = requests.request("all_instruments", lambda: requests.client.all_instruments(type="CS", date=day),
                parameters=dict(type="CS", date=day), estimated_rows=6000)
            pools[day] = daily_a_share_codes(raw, day)
            if not pools[day] or not any(c.endswith(".XSHE") for c in pools[day]) or not any(c.endswith(".XSHG") for c in pools[day]):
                raise ValueError(f"daily universe lacks one market: {day}")
            signed_json(path, pools[day])
        emit("universe", date=day, codes=len(pools[day]))
    signed_json(args.root / "discovery.json", dict(cutoff_date=cutoff, dates=days,
        daily_universes_sha256=canonical_hash(pools)))
    return pools


def prior_coverage(root):
    manifest_path = root / "manifest.json"
    manifest = read_json(manifest_path)
    verify(root, expected_producer="wenjie", expected_run_id=PRIOR_RUN)
    if manifest.get("complete") is not True or root.name != PRIOR_RUN:
        raise ValueError("prior minute source is not the expected complete run")
    files = {row["path"]: row for row in manifest["files"]}
    for name in ("dates.json", "codes.json"):
        if _sha256_file(root / name) != files[name]["sha256"]:
            raise ValueError("prior universe identity differs")
    days, codes = read_json(root / "dates.json"), read_json(root / "codes.json")
    if len(days) != 176 or len(codes) != 2901 or any(not code.endswith(".XSHE") for code in codes):
        raise ValueError("prior minute source coverage differs")
    identity = dict(run_id=root.name, manifest_sha256=_sha256_file(manifest_path), path=str(root))
    return {day: codes for day in days}, identity


def dataset(args, requests, pools):
    prior, identity = prior_coverage(args.prior_root)
    return MinuteDataset.from_daily_universes(args.root, client=requests.client, daily_universes=pools,
        prior_coverage=prior, prior_identity=identity, revision=args.revision,
        window_check=requests.window_check, index_codes=INDICES, future_symbols=FUTURES)


def market_day_check(ds, day):
    dominant, info = read_json(ds.root / "dominant_contracts.json"), read_json(ds.root / "contract_information.json")
    counts = {}
    for group in ("indices", "futures"):
        frame = pd.read_parquet(ds.root / group / f"{day}.parquet")
        expected = list(ds.index_codes) if group == "indices" else [dominant[symbol][day] for symbol in ds.future_symbols]
        observed = frame.groupby("rq_code").size().reindex(expected, fill_value=0)
        counts[group] = {code: int(n) for code, n in observed.items()}
    expiry = {symbol: dict(contract=dominant[symbol][day],
        last_trading_date=info[dominant[symbol][day]]["last_trading_date"],
        active=info[dominant[symbol][day]]["listed_date"][:10] <= day <= info[dominant[symbol][day]]["last_trading_date"])
        for symbol in ds.future_symbols}
    return dict(date=day, counts=counts, contracts=expiry,
        passed=all(n == 240 for group in counts.values() for n in group.values()) and all(i["active"] for i in expiry.values()))


def check_stock_day(args, ds, result):
    day, market = result["date"], result["market"]
    expected = sorted(code for code in set(ds.daily_universes[day])-set(ds.prior_coverage.get(day, []))
                      if code.endswith("."+market))
    if not expected:
        check = dict(date=day, market=market, passed=True, expected_codes=0, reused_only=True)
        signed_json(args.root / "checks" / market / day / "summary.json", check)
        return check
    frame = pd.concat([pd.read_parquet(part["path"]) for part in result["parts"]], ignore_index=True)
    audit, anomalies = audit_minute_bars(frame, expected_codes=[c.split(".")[0] for c in expected])
    _, by_clock, _ = minute_price_diagnostics(frame)
    missing = anomalies.code.astype(str).str.zfill(6).tolist()
    suspended = {}
    if missing:
        ids = [code+"."+market for code in missing]
        suspension = ds.request("is_suspended", lambda: ds.client.is_suspended(ids, day, day),
            parameters=dict(codes=ids, start=day, end=day), estimated_rows=len(ids))
        if suspension is not None and len(suspension):
            suspended = {code.split(".")[0]: bool(suspension[code].iloc[0]) for code in ids if code in suspension}
    anomalies["is_suspended"] = anomalies.code.map(suspended)
    unexpected_missing = int(sum(not suspended.get(str(code).zfill(6), False) for code in anomalies.code))
    usable = (audit["passed_units"] and audit["off_grid_bars"] == 0 and audit["overfull_codes"] == 0
              and unexpected_missing / len(expected) <= .05)
    check = dict(date=day, market=market, passed=bool(usable), unexpected_missing=unexpected_missing,
                 **audit, **{k: v for k, v in result.items() if k not in {"date", "market", "rows"}})
    # 空成交日的单位诊断可能为 NaN，JSON 用 null 保留未知状态。
    check = json.loads(json.dumps(check, default=str).replace("NaN", "null"))
    prefix = args.root / "checks" / market / day
    _atomic_write_parquet(anomalies, prefix / "anomalies.parquet", compression="zstd")
    _atomic_write_parquet(by_clock, prefix / "vwap-clock.parquet", compression="zstd")
    signed_json(prefix / "summary.json", check)
    return check


def k3_compare(args, ds):
    results = []
    old_days = sorted(set(ds.dates) & set(ds.prior_coverage))
    for day in [old_days[0], old_days[-1]] if old_days else []:
        codes = ds.prior_coverage[day][:50]
        path = args.root / "checks" / "K3" / f"{day}.json"
        if path.exists():
            results.append(signed_json(path))
            continue
        raw = ds.request("get_price", lambda: ds.client.get_price(codes, day, day, frequency="1m",
            fields=list(MINUTE_FIELDS), adjust_type="none", skip_suspended=True),
            parameters=dict(codes=codes, start=day, end=day, frequency="1m", fields=list(MINUTE_FIELDS),
                            adjust_type="none", skip_suspended=True), estimated_rows=50*240)
        new = normalize_price_bars(raw, frequency="1m").set_index(["rq_code", "timestamp"])
        old = pd.read_parquet(args.prior_root / "stocks" / f"{day}.parquet")
        release_read_cache(args.prior_root / "stocks" / f"{day}.parquet")
        old = old.loc[old.rq_code.isin(codes)].set_index(["rq_code", "timestamp"])
        both = old.index.union(new.index)
        differences = {}
        for field in MINUTE_FIELDS:
            left, right = old[field].reindex(both), new[field].reindex(both)
            different = ~((left == right) | (left.isna() & right.isna()))
            differences[field] = [dict(rq_code=c, timestamp=str(t)) for c, t in both[different]]
        result = dict(date=day, codes=codes, same_keys=old.index.sort_values().equals(new.index.sort_values()), differences=differences)
        signed_json(path, result)
        results.append(result)
    return results


def factor_pool_coverage(args, ds):
    sources = []
    for path in args.factor_pool_catalog:
        publication = ObjectPublication.for_path(path)
        if publication is None:
            catalog, signature = read_json(path), _sha256_file(path)
        else:
            if publication.object_size(path) > 64*1024**2:
                raise ValueError("factor pool catalog exceeds 64 MiB control budget")
            catalog, signature = publication.read_json(path, with_sha256=True)
        sources.append((path, catalog.get("days", {}), signature))
    summary = []
    for day in ds.dates:
        required = set()
        available = []
        for path, days, _ in sources:
            if day in days:
                required.update(str(c).zfill(6) for c in days[day]["requested_codes"])
                available.append(str(path))
        if not available:
            continue
        coverage = pd.read_parquet(ds.root / "coverage" / f"{day}.parquet")
        release_read_cache(ds.root / "coverage" / f"{day}.parquet")
        observed = set(coverage.loc[coverage.status.eq("returned"), "rq_code"].str.split(".").str[0])
        if day in ds.prior_coverage and any(not code.startswith("6") for code in required):
            old = pd.read_parquet(args.prior_root / "stocks" / f"{day}.parquet", columns=["rq_code"])
            release_read_cache(args.prior_root / "stocks" / f"{day}.parquet")
            observed.update(old.rq_code.str.split(".").str[0])
        summary.append(dict(date=day, catalogs=available, required_codes=len(required),
                            missing_codes=sorted(required-observed)))
    result = dict(status="compared" if summary else "no_readable_factor_pool_catalog",
        catalogs=[dict(path=str(p), sha256=signature) for p, _, signature in sources], days=summary,
        unverified_dates=sorted(set(ds.dates)-{r["date"] for r in summary}))
    durable_json(ds.root / "checks" / "K2-factor-pools.json", result)
    return dict(status=result["status"], compared_dates=len(summary),
                missing_stock_days=sum(len(r["missing_codes"]) for r in summary))


def resume_pending_dates(ds, days, records, *, control=None, revision=None):
    pending = []
    for number, day in enumerate(days, 1):
        if not accepted_day(ds, day, records):
            pending.append(day)
        if control is not None:
            durable_json(Path(control)/"wait.json", dict(status="running", phase="download",
                stage="history_verified" if number == len(days) else "history_verification",
                at=now().isoformat(), revision=revision, pid=os.getpid(),
                verified_dates=number, total_dates=len(days), last_date=day,
                accepted_dates=number-len(pending), pending_dates=len(pending)))
        if number % 32 == 0 or number == len(days):
            emit("resume_verification", verified_dates=number, total_dates=len(days), last_date=day,
                 accepted_dates=number-len(pending), pending_dates=len(pending))
    return pending


def run_download(args, requests):
    pools = discover(args, requests)
    ds = dataset(args, requests, pools)
    if args.phase == "discover":
        return dict(cutoff_date=ds.dates[-1], days=len(ds.dates), stock_days=sum(map(len, pools.values())))
    if args.phase == "pilot":
        days = [ds.dates[-1]]
    else:
        pilot = signed_json(args.root / "pilot.json")
        if pilot["dataset_identity_sha256"] != canonical_hash(ds.identity):
            raise ValueError("pilot identity differs")
        if args.output_budget_bytes < pilot["estimated_total_bytes"]:
            raise ValueError("first-day output estimate exceeds admission")
        days = ds.dates
    stopped = set(read_json(args.root / "stopped_markets.json")) if (args.root / "stopped_markets.json").exists() else set()
    records = {r.path: r for r in ds.batches.records}
    if args.phase != "pilot":
        pending = resume_pending_dates(ds, days, records, control=getattr(args, "control", None), revision=args.revision)
        limit = getattr(args, "max_dates", 16)
        days = pending[:limit]
        emit("resume", accepted_dates=len(ds.dates)-len(pending), pending_dates=len(pending), segment_dates=days)
    else:
        pending = days
    checks = []
    initial_capacity = vars(args).pop("_initial_capacity", None)
    task_bytes = (initial_capacity if initial_capacity is not None else capacity_check(args))["task_bytes"]
    for day in days:
        day_paths = []
        capacity_check(args, task_bytes_upper_bound=task_bytes)
        for market in ("XSHE", "XSHG"):
            if market in stopped:
                continue
            result = ds.stock_day(day, market=market)
            day_paths.extend(part["path"] for part in result["parts"])
            task_bytes += sum(part["bytes"] for part in result["parts"] if part["status"] == "fetched")
            summary_path = args.root / "checks" / market / day / "summary.json"
            check = signed_json(summary_path) if summary_path.exists() else check_stock_day(args, ds, result)
            checks.append(check)
            emit("stock_day", **check)
            if not check["passed"]:
                stopped.add(market)
                durable_json(args.root / "stopped_markets.json", sorted(stopped))
        ds.market_minutes(days=[day])
        market_check = market_day_check(ds, day)
        durable_json(args.root / "checks" / "market" / f"{day}.json", market_check)
        # 指数、期指和检查侧车按每个日周期预留 1 MiB，启动/恢复时重新盘点实际文件。
        task_bytes += 1024**2
        capacity_check(args, task_bytes_upper_bound=task_bytes)
        emit("market_day", **market_check)
        release_day_memory([*day_paths, *(ds.root/group/f"{day}.parquet" for group in ("indices", "futures"))])
        memory = dict(date=day, at=now().isoformat(), **memory_snapshot())
        emit("day_memory", **memory)
        if hasattr(args, "control"):
            with (args.control / "memory.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(memory)+"\n")
    if args.phase == "pilot":
        per_code = sum(c["bytes"] for c in checks if "bytes" in c) / max(1, sum(c["expected_codes"] for c in checks))
        pending = sum(len(set(codes)-set(ds.prior_coverage.get(day, []))) for day, codes in pools.items())
        result = dict(dataset_identity_sha256=canonical_hash(ds.identity), checks=checks,
            estimated_total_bytes=int(per_code*pending*1.25+200_000_000),
            estimate_note="stock-day bytes times remaining stock days, 25% variation plus 200 MB metadata/markets",
            stopped_markets=sorted(stopped))
        signed_json(args.root / "pilot.json", result)
        return result
    if len(pending) > len(days):
        return dict(segment_complete=True, processed_dates=days, remaining_dates=len(pending)-len(days))
    k3 = k3_compare(args, ds)
    ds.coverage_index()
    k2 = factor_pool_coverage(args, ds)
    dominant = read_json(ds.root / "dominant_contracts.json")
    rolls = {symbol: [day for previous, day in zip(ds.dates, ds.dates[1:])
                      if dominant[symbol][day] != dominant[symbol][previous]] for symbol in ds.future_symbols}
    result = dict(stopped_markets=sorted(stopped), K1_passed=not stopped, K3=k3,
                  K2=k2, K4_roll_dates=rolls,
                  coverage_index_sha256=_sha256_file(args.root / "coverage_index.json"))
    durable_json(args.root / "checks" / "completion.json", result)
    ds.manifest(complete=not stopped)
    return result


def monthly_components(args, client, window):
    """分钟线封存后，用原连接签收两个指数的完整沪深月末成分。"""
    root = args.components_root
    if not (args.root / "_SUCCESS").exists():
        raise ValueError("minute publication required before index components")
    if (root / "_SUCCESS").exists():
        return verify(root, expected_producer="wenjie", expected_run_id=root.name)
    requests = RQDataRequests(root, client=client, revision=args.revision, window_check=window,
                              adaptive_quota_estimates=False)
    calendar_path = root / "calendar.json"
    if calendar_path.exists():
        calendar = signed_json(calendar_path)
    else:
        raw = requests.request("get_trading_dates", lambda: client.get_trading_dates("2023-12-01", "2023-12-31"),
            parameters=dict(start="2023-12-01", end="2023-12-31"), estimated_rows=31)
        calendar = sorted({pd.Timestamp(d).date().isoformat() for d in raw} | set(signed_json(args.root/"calendar.json")))
        signed_json(calendar_path, calendar)
    months = pd.period_range("2023-12", "2026-10", freq="M").astype(str).tolist()
    dates = [max(d for d in calendar if d[:7] == month) for month in months]
    identity = dict(schema="rqdata-month-end-index-components-v1", dates=dates,
        indexes={"zz500": "000905.XSHG", "zz1000": "000852.XSHG"},
        markets=["XSHE", "XSHG"], minute_run_id=args.root.name,
        minute_transfer_manifest_sha256=_sha256_file(args.root/"TRANSFER_MANIFEST.json"))
    signed_json(root/"identity.json", identity)
    batches = BatchManifest(root/"batch_manifest.jsonl")
    class AuditedIndexClient:
        def index_components(self, code, **kwargs):
            return requests.request("index_components", lambda: client.index_components(code, **kwargs),
                parameters=dict(index=code, **kwargs), estimated_rows=1500)
    fetch_index_components(AuditedIndexClient(), manifest=batches, root=root,
        date_chunks=[(day, day) for day in dates], indexes=identity["indexes"], force=False,
        include_shanghai=True, strict_cache=True, propagate_errors=(QuotaWait, DownloadWindowClosed))
    checks = []
    for record in batches.records:
        if record.status not in {"fetched", "cached"} or _sha256_file(record.path) != record.content_sha256:
            raise ValueError("index components batch failed verification")
        frame = pd.read_parquet(record.path)
        code = frame.index_code.unique().tolist()
        day = frame.date.unique().tolist()
        expected = 500 if code == ["000905.XSHG"] else 1000 if code == ["000852.XSHG"] else 0
        if len(day) != 1 or day[0] not in dates or len(frame) != expected or frame.duplicated(["index_code", "date", "code"]).any():
            raise ValueError("index components month-end membership differs")
        checks.append(dict(index=code[0], date=day[0], rows=len(frame), sha256=record.content_sha256))
    if len(checks) != 70 or len({(c["index"], c["date"]) for c in checks}) != 70:
        raise ValueError("index components month coverage differs")
    signed_json(root/"acceptance.json", dict(passed=True, checks=checks, rows=sum(c["rows"] for c in checks)))
    files = [dict(path=p.relative_to(root).as_posix(), bytes=p.stat().st_size, sha256=_sha256_file(p))
             for p in sorted(root.rglob("*")) if p.is_file() and p.name != "manifest.json"]
    if sum(f["bytes"] for f in files) > 64*1024**2:
        raise ValueError("index components exceeded 64 MiB budget")
    durable_json(root/"manifest.json", dict(**identity, revision=args.revision, complete=True,
        files=files, retention_review="2026-12-31"))
    return publish(root, producer="wenjie", producer_host="dataserver-1", git_revision=args.revision,
                   run_id=root.name)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", choices=("init", "discover", "pilot", "download", "seal"))
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--control", type=Path, required=True)
    p.add_argument("--prior-root", type=Path, required=True)
    p.add_argument("--revision", required=True)
    p.add_argument("--account-baseline-bytes", type=int, required=True)
    p.add_argument("--other-pending-bytes", type=int, required=True)
    p.add_argument("--failure-reserve-bytes", type=int, default=12_000_000_000)
    p.add_argument("--output-budget-bytes", type=int, default=12_000_000_000)
    p.add_argument("--factor-pool-catalog", type=Path, action="append", default=[])
    p.add_argument("--wait-for-quota", action="store_true")
    p.add_argument("--seal-on-complete", action="store_true")
    p.add_argument("--max-dates", type=int, default=16)
    p.add_argument("--components-root", type=Path)
    p.add_argument("--reuse-minute-source", type=Path)
    p.add_argument("--reuse-minute-source-sha256")
    p.add_argument("--download-clock-offset-seconds", type=float, default=0,
                   help="下载时段使用的实测时钟修正秒数，日志保留服务器原始时刻")
    p.add_argument("--task-bytes-upper-bound", type=int,
                   help="仅用于上一完整段正常退出且根目录未再写入的已核对容量上界")
    a = p.parse_args(argv)
    if a.max_dates <= 0:
        p.error("max-dates must be positive")
    if not np.isfinite(a.download_clock_offset_seconds) or abs(a.download_clock_offset_seconds) > 300:
        p.error("download clock correction requires a finite measured offset within five minutes")
    if a.components_root:
        if a.components_root.parent != Path("/home/wenjie/hdd-store/outputs/sirui/published/rqdata-index-components"):
            p.error("components output is outside the published namespace")
        a.other_pending_bytes += 64*1024**2
    if a.reuse_minute_source and (not a.reuse_minute_source.is_relative_to(Path("/home/wenjie/hdd-store/outputs/sirui/published"))
                                  or a.reuse_minute_source == a.root):
        p.error("minute source must be a separate published wenjie dataset")
    if a.reuse_minute_source and not a.reuse_minute_source_sha256:
        p.error("minute source requires its handed-off publication SHA-256")
    if subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip() != a.revision:
        p.error("revision differs from executing checkout")
    if a.root.parent != Path("/home/wenjie/hdd-store/outputs/sirui/published/rqdata-1m") or a.root.name == PRIOR_RUN:
        p.error("output is outside this task's new published run")
    if any(v < 0 for v in (a.account_baseline_bytes, a.other_pending_bytes, a.failure_reserve_bytes)) or a.output_budget_bytes <= 0:
        p.error("capacity values must be nonnegative with positive output budget")
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    set_read_cache_policy(drop_cache=True)
    a.control.mkdir(parents=True, exist_ok=True)
    durable_json(a.control / "wait.json", dict(status="preflight", phase=a.phase,
        at=now().isoformat(), revision=a.revision, pid=os.getpid(),
        download_clock_offset_seconds=a.download_clock_offset_seconds))
    a._initial_capacity = capacity_check(a, task_bytes_upper_bound=a.task_bytes_upper_bound)
    if a.phase == "seal":
        manifest = read_json(a.root / "manifest.json")
        if not manifest["complete"] or manifest["revision"] != a.revision:
            raise ValueError("complete manifest with this revision required")
        result = publish(a.root, producer="wenjie", producer_host="dataserver-1", git_revision=a.revision,
                         run_id=a.root.name)
        emit("sealed", **result)
        return 0
    minute_sealed = (a.root / "_SUCCESS").exists()
    if minute_sealed and not (a.phase == "download" and a.components_root):
        raise ValueError("sealed minute dataset is immutable")
    clock = lambda: download_time(a.download_clock_offset_seconds)
    window = lambda: assert_download_window(clock(), is_trading_day=is_trading_day)
    window()
    budget = SocketBudget(window=window, throttle=lambda: session_rate_applies(clock(), is_trading_day=is_trading_day))
    stamp = now().isoformat()
    try:
        cached_client = None
        if a.reuse_minute_source and not minute_sealed:
            source_contract = verify_reused_source(a.reuse_minute_source, a.reuse_minute_source_sha256)
            cached_client = SignedMinuteSourceClient(None, root=a.reuse_minute_source,
                audit_path=a.root/"source_reuse.jsonl", version=importlib.metadata.version("rqdatac"),
                universes_sha256=_sha256_file(a.root/"daily_universes.json"))
            signed_json(a.root/"reused_source.json", dict(**cached_client.provenance,
                transfer_manifest_sha256=source_contract["manifest_sha256"],
                transfer_run_id=source_contract["run_id"], transfer_git_revision=source_contract["git_revision"]))
        # 复用 1a 的实际连接核对；该模块仅在调用 main 时执行取数。
        from fetch_factor_candidates_references import active_rqdata_peers
        while peers := active_rqdata_peers():
            durable_json(a.control / "wait.json", dict(status="waiting", reason="RQDataPeer",
                at=now().isoformat(), revision=a.revision, pid=os.getpid(), peers=peers))
            time.sleep(5)
        rq = load_paced_client(budget)
        if cached_client is not None:
            cached_client.client, rq = rq, cached_client
        requests = RQDataRequests(a.root, client=rq, revision=a.revision, window_check=window,
                                  adaptive_quota_estimates=False)
        durable_json(a.control / "wait.json", dict(status="running", phase=a.phase,
            at=now().isoformat(), revision=a.revision, pid=os.getpid()))
        if minute_sealed:
            verify(a.root, expected_producer="wenjie", expected_run_id=a.root.name)
            result = read_json(a.root/"checks/completion.json")
        elif a.phase == "init":
            window()
            result = dict(initialized=True, quota=dict(rq.user.get_quota()),
                          rqdatac_version=importlib.metadata.version("rqdatac"), interpreter=sys.executable)
        else:
            while True:
                try:
                    result = run_download(a, requests)
                    break
                except (QuotaWait, DownloadWindowClosed) as exc:
                    if not a.wait_for_quota:
                        raise
                    moment = clock()
                    until = ((moment+timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
                             if isinstance(exc, QuotaWait) else moment.replace(hour=9, minute=35, second=0, microsecond=0))
                    while clock() < until:
                        durable_json(a.control / "wait.json", dict(status="waiting", phase=a.phase,
                            reason=type(exc).__name__, at=now().isoformat(), until=until.isoformat(),
                            revision=a.revision, pid=os.getpid()))
                        time.sleep(min(30, max(0, (until-clock()).total_seconds())))
                    capacity_check(a)
                    durable_json(a.control / "wait.json", dict(status="running", phase=a.phase,
                        at=now().isoformat(), revision=a.revision, pid=os.getpid()))
        if a.seal_on_complete and a.phase == "download" and result.get("K1_passed") and not minute_sealed:
            result["publication"] = publish(a.root, producer="wenjie", producer_host="dataserver-1",
                git_revision=a.revision, run_id=a.root.name)
        if a.components_root and (a.root/"_SUCCESS").exists():
            result["components_publication"] = monthly_components(a, rq, window)
        emit("phase_complete", phase=a.phase, result=result)
        durable_json(a.control / f"{a.phase}-result.json", result)
        durable_json(a.control / "wait.json", dict(status="phase_complete", phase=a.phase,
            at=now().isoformat(), revision=a.revision, pid=os.getpid()))
        return 0
    except (QuotaWait, DownloadWindowClosed) as exc:
        durable_json(a.control / "wait.json", dict(status="waiting", phase=a.phase,
            reason=type(exc).__name__, at=now().isoformat(), revision=a.revision, pid=os.getpid()))
        emit("wait", phase=a.phase, reason=type(exc).__name__)
        return 75
    except Exception as exc:
        failure = dict(phase=a.phase, at=now().isoformat(), error_type=type(exc).__name__,
                       error_module=type(exc).__module__, traceback=traceback.format_tb(exc.__traceback__),
                       revision=a.revision, pid=os.getpid())
        durable_json(a.control / "failure.json", failure)
        emit("failed", phase=a.phase, error_type=type(exc).__name__)
        return 2
    finally:
        receipt = dict(phase=a.phase, started_at=stamp, ended_at=now().isoformat(), revision=a.revision,
                       download_clock_offset_seconds=a.download_clock_offset_seconds, **budget.snapshot())
        with (a.control / "network.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(receipt)+"\n")


if __name__ == "__main__":
    raise SystemExit(main())
