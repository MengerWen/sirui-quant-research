"""信号周期研究的可恢复取数、完整性检查与离线测量入口。"""
from __future__ import annotations

from datetime import datetime
import json
import math
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .anchors.rqdata_fetch import MINUTE_FIELDS, _load_rqdata_client, _sha256_file, normalize_price_bars
from .anchors.rqdata_minute_dataset import MinuteDataset, assert_download_window, quota_remaining, QuotaWait
from .durable_control import durable_json
from .formal_sse_calibration_records import cleaned
from .signal_horizon import (EXIT_TIMES, GROUP_TIMES, audit_minute_bars, build_exit_prices,
                             eligible_panel, evaluate_day, grouped_day, opening_market_quotes, opening_stock_features,
                             prior_market_turnover_ratio, stock_daily_features, summarize_daily, terciles)

SIGNAL_SHA = "5011c1cad00b4eeb3f5cfac5157d043ff444bc80c19d3fec66cf875f170961ab"


def read_signal(path: Path, *, expected_sha: str = SIGNAL_SHA) -> pd.DataFrame:
    if _sha256_file(path) != expected_sha:
        raise ValueError("signal SHA-256 mismatch")
    panel = pd.read_parquet(path)
    panel["date"] = pd.to_datetime(panel["date"]).dt.strftime("%Y-%m-%d")
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    eligible_panel(panel)
    return panel


def download(*, signal: Path, root: Path, revision: str, phase: str,
             is_trading_day, cache_files: tuple[Path, ...] = (), stock_batch_size: int = 256) -> dict:
    panel = read_signal(signal)

    def window():
        assert_download_window(datetime.now(ZoneInfo("Asia/Shanghai")), is_trading_day=is_trading_day)
    window()
    client = _load_rqdata_client()
    dataset = MinuteDataset(root, client=client, panel=panel, signal_sha256=SIGNAL_SHA,
                            revision=revision, window_check=window)
    if not 1 <= stock_batch_size <= 4096:
        raise ValueError("stock_batch_size must be between 1 and 4096")
    dataset.stock_batch_size = stock_batch_size
    try:
        if phase == "pilot":
            sample = dataset.stock_day(dataset.dates[0])
            durable_json(root / "pilot.json", sample)
        else:
            if not (root / "pilot.json").exists():
                raise ValueError("first-day pilot and capacity review required before full download")
            for day in dataset.dates:
                dataset.stock_day(day)
            dataset.references(cache_files=cache_files)
            dataset.market_minutes()
    finally:
        manifest = dataset.manifest(complete=False)
    if phase != "pilot":
        manifest = dataset.manifest(complete=True)
    return manifest


def verify_dataset(root: Path) -> dict:
    manifest = json.loads((root / "manifest.json").read_text())
    for item in manifest["files"]:
        path = root / item["path"]
        if not path.is_file() or path.stat().st_size != item["bytes"] or _sha256_file(path) != item["sha256"]:
            raise ValueError(f"dataset content mismatch: {item['path']}")
    return manifest


def probe_minute_source(*, signal: Path, root: Path, output: Path, is_trading_day) -> dict:
    """独立单股请求，与原分片逐字段比较；只用于 K1 来源核对。"""
    assert_download_window(datetime.now(ZoneInfo("Asia/Shanghai")), is_trading_day=is_trading_day)
    panel = read_signal(signal)
    day, code = sorted(panel["date"].unique())[0], sorted(panel["code"].unique())[0]
    rq_code = code + ".XSHE"
    client = _load_rqdata_client()
    before = dict(client.user.get_quota())
    if quota_remaining(before) < 65536:
        raise QuotaWait("insufficient quota for one-stock minute source check")
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    raw = client.get_price([rq_code], day, day, frequency="1m", fields=list(MINUTE_FIELDS),
                           adjust_type="none", skip_suspended=True)
    after = dict(client.user.get_quota())
    current = normalize_price_bars(raw, frequency="1m")
    stored = pd.read_parquet(root / "stocks" / f"{day}.parquet")
    stored = stored.loc[stored["rq_code"].eq(rq_code)].sort_values("timestamp")
    current = current.sort_values("timestamp")
    same_keys = current["timestamp"].tolist() == stored["timestamp"].tolist()
    equal = {field: bool(same_keys and np.array_equal(current[field].to_numpy(), stored[field].to_numpy(), equal_nan=True))
             for field in MINUTE_FIELDS}
    audit, _ = audit_minute_bars(current, expected_codes=[code])
    sample = current.loc[current["timestamp"].dt.strftime("%H:%M").eq("11:19")].copy()
    sample["vwap"] = sample["total_turnover"] / sample["volume"]
    sample["timestamp"] = sample["timestamp"].astype(str)
    result = cleaned(dict(code=rq_code, date=day, started_at=stamp,
        ended_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        parameters=dict(codes=[rq_code], frequency="1m", fields=list(MINUTE_FIELDS), adjust_type="none", skip_suspended=True),
        before=before, after=after, quota_bytes_delta=int(after["bytes_used"]) - int(before["bytes_used"]),
        same_keys=same_keys, equal_fields=equal, all_fields_equal=all(equal.values()),
        fresh_response_audit=audit, sample=sample.to_dict("records")))
    durable_json(output / "k1-source-probe.json", result)
    return result


def check_k1(*, signal: Path, root: Path, output: Path) -> dict:
    panel = read_signal(signal)
    manifest = verify_dataset(root)
    if not manifest["complete"]:
        raise ValueError("full dataset is incomplete")
    codes = [x.split(".")[0] for x in json.loads((root / "codes.json").read_text())]
    suspension = pd.concat([pd.read_parquet(p) for p in sorted((root / "reference/suspension_reference").glob("*.parquet"))], ignore_index=True)
    suspension["code"] = suspension["rq_code"].str.split(".").str[0]
    summary, anomalies = [], []
    for day in sorted(panel["date"].unique()):
        bars = pd.read_parquet(root / "stocks" / f"{day}.parquet")
        record, absent = audit_minute_bars(bars, expected_codes=codes)
        absent = absent.merge(suspension.loc[suspension["date"].eq(day), ["code", "is_suspended"]],
                              on="code", how="left", validate="one_to_one")
        record["declared_suspended_codes"] = int(suspension.loc[suspension["date"].eq(day), "is_suspended"].fillna(False).sum())
        subset = eligible_panel(panel.loc[panel["date"].eq(day)])
        observed = bars.assign(code=bars["rq_code"].str.split(".").str[0]).groupby("code").size()
        record["eligible_full_bar_coverage"] = float(observed.reindex(subset["code"], fill_value=0).eq(240).mean())
        prices = build_exit_prices(bars, codes=subset["code"], exits=("09:45",))
        record["eligible_entry_coverage"] = float(prices["entry_price"].gt(0).mean())
        summary.append(dict(date=day, **record))
        anomalies.append(absent.assign(date=day))
    output.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(summary).to_csv(output / "k1-daily.csv", index=False)
    pd.concat(anomalies, ignore_index=True).to_parquet(output / "k1-stock-anomalies.parquet", index=False, compression="zstd")
    result = dict(passed=all(x["passed_units"] and x["off_grid_bars"] == 0 and x["overfull_codes"] == 0 and
                             x["eligible_entry_coverage"] >= .95 and x["eligible_full_bar_coverage"] >= .95 for x in summary),
                  days=len(summary), rows=sum(x["rows"] for x in summary),
                  out_of_price_range_bars=sum(x["out_of_price_range_bars"] for x in summary),
                  min_eligible_entry_coverage=min(x["eligible_entry_coverage"] for x in summary),
                  manifest_sha256=_sha256_file(root / "manifest.json"))
    durable_json(output / "k1.json", result)
    return result


def _market_state(root: Path, day: str, dominant: dict, contracts: dict) -> dict:
    indices = opening_market_quotes(pd.read_parquet(root / "indices" / f"{day}.parquet")).set_index("code")
    futures = opening_market_quotes(pd.read_parquet(root / "futures" / f"{day}.parquet")).set_index("code")
    indices = indices.reindex(["000905", "000852"])
    futures = futures.reindex([dominant[symbol][day] for symbol in ("IC", "IM")])
    values = {}
    for symbol, index in (("IC", "000905"), ("IM", "000852")):
        contract = dominant[symbol][day]
        days = (pd.Timestamp(contracts[contract]["last_trading_date"]) - pd.Timestamp(day)).days
        if days <= 0:
            values[f"M3_{symbol}"] = math.nan
        else:
            values[f"M3_{symbol}"] = (futures.loc[contract, "opening_last"] / indices.loc[index, "opening_last"] - 1) * 365 / days
    contract = dominant["IM"][day]
    values["M5"] = (futures.loc[contract, "opening_last"] / futures.loc[contract, "opening_first"] - 1 -
                    (indices.loc["000852", "opening_last"] / indices.loc["000852", "opening_first"] - 1))
    return values


def _label_baseline(frame: pd.DataFrame) -> dict:
    work = eligible_panel(frame).sort_values(["score", "code"], ascending=[False, True])
    k = math.ceil(.2 * len(work))
    long = work.iloc[:k].loc[lambda x: ~x["no_long"], "raw_return"]
    short = work.iloc[-k:].loc[lambda x: ~x["no_short"], "raw_return"]
    return dict(date=work["date"].iloc[0], L=float(long.mean()), S=-float(short.mean()),
                A=float((long.mean() - short.mean()) / 2),
                missing_long=int(long.isna().sum()), missing_short=int(short.isna().sum()))


def _independent_check(panel: pd.DataFrame, bars: pd.DataFrame) -> dict:
    """独立逐股循环，直接读取供应商结束时间戳，独立排序和均值。"""
    price = {}
    for rq_code, block in bars.groupby("rq_code", sort=False):
        block = block.sort_values("timestamp")
        timestamps = pd.to_datetime(block["timestamp"])
        day = timestamps.iloc[0].normalize()
        p0 = block.loc[timestamps.eq(day + pd.Timedelta(hours=9, minutes=36))]
        p1 = block.loc[timestamps.eq(day + pd.Timedelta(hours=10, minutes=6))]
        if p0.empty or not (np.isfinite(p0["volume"].iloc[0]) and p0["volume"].iloc[0] > 0 and
                           np.isfinite(p0["total_turnover"].iloc[0]) and p0["total_turnover"].iloc[0] > 0):
            continue
        entry = float(p0["total_turnover"].iloc[0] / p0["volume"].iloc[0])
        if not p1.empty and (np.isfinite(p1["volume"].iloc[0]) and p1["volume"].iloc[0] > 0 and
                            np.isfinite(p1["total_turnover"].iloc[0]) and p1["total_turnover"].iloc[0] > 0):
            exit_price = float(p1["total_turnover"].iloc[0] / p1["volume"].iloc[0])
        else:
            previous = block.loc[timestamps.lt(day + pd.Timedelta(hours=10, minutes=6)) &
                                 np.isfinite(block["volume"]) & block["volume"].gt(0) &
                                 np.isfinite(block["total_turnover"]) & block["total_turnover"].gt(0) &
                                 np.isfinite(block["close"]) & block["close"].gt(0)]
            exit_price = float(previous["close"].iloc[-1])
        price[rq_code.split(".")[0]] = exit_price / entry - 1
    rows = []
    for row in panel.to_dict("records"):
        code = str(row["code"]).zfill(6)
        if row["rank_base"] and row["entry_valid"] and code in price:
            rows.append((float(row["score"]), code, bool(row["no_long"]), bool(row["no_short"]), price[code]))
    rows.sort(key=lambda row: (-row[0], row[1]))
    k = math.ceil(.2 * len(rows))
    long = [row[4] for row in rows[:k] if not row[2]]
    short = [row[4] for row in rows[-k:] if not row[3]]
    l, s = sum(long) / len(long), -sum(short) / len(short)
    return dict(L=l, S=s, A=(l + s) / 2)


def analyze(*, signal: Path, root: Path, output: Path, revision: str,
            opening_amount_available: bool = True) -> dict:
    started, cpu = time.perf_counter(), time.process_time()
    started_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    if not json.loads((output / "k1.json").read_text())["passed"]:
        raise ValueError("K1 is not passed")
    manifest = verify_dataset(root)
    panel = read_signal(signal)
    reference = pd.concat([pd.read_parquet(p) for p in sorted((root / "reference/price_reference").glob("*.parquet"))])
    caps = pd.concat([pd.read_parquet(p) for p in sorted((root / "reference/circulating_market_cap").glob("*.parquet"))])
    calendar = json.loads((root / "reference_calendar.json").read_text())
    features = stock_daily_features(reference, caps, calendar)
    feature_days = {day: part for day, part in features.groupby("date", sort=False)}
    turnover = reference.assign(code=reference["rq_code"].str.split(".").str[0]).pivot(
        index="date", columns="code", values="total_turnover").reindex(calendar)
    index = pd.read_parquet(root / "reference/index_daily.parquet").sort_values("date")
    index["M2"] = (index["close"] / index["prev_close"] - 1).shift(1).rolling(20, min_periods=20).std(ddof=1)
    m2 = index.set_index("date")["M2"]
    dominant = json.loads((root / "dominant_contracts.json").read_text())
    contracts = json.loads((root / "contract_information.json").read_text())
    daily, groups, states, diagnostics, comparisons, baseline, k3 = [], [], [], [], [], [], []
    days = sorted(panel["date"].unique())
    check_days = {days[0], days[len(days) // 2], days[-1]}
    phase_seconds = {"verify_and_reference": time.perf_counter() - started,
                     "minute_read": 0., "price_build": 0., "price_write": 0., "metrics": 0.}
    (output / "exit_prices").mkdir(parents=True, exist_ok=True)
    for day, scores in panel.groupby("date", sort=True):
        stamp = time.perf_counter()
        bars = pd.read_parquet(root / "stocks" / f"{day}.parquet")
        read_done = time.perf_counter()
        prices = build_exit_prices(bars, codes=scores["code"])
        build_done = time.perf_counter()
        prices.to_parquet(output / "exit_prices" / f"{day}.parquet", index=False, compression="zstd")
        write_done = time.perf_counter()
        measured, diagnostic, priced = evaluate_day(scores, prices)
        daily.append(measured)
        opening = opening_stock_features(bars, alignment="end")
        if not opening_amount_available:
            opening["opening_turnover"] = np.nan
        feature = feature_days[day].merge(opening, on="code", how="left", validate="one_to_one")
        grouped, state, group_diagnostic = grouped_day(scores, prices, feature)
        state["M7"] = prior_market_turnover_ratio(turnover, trade_date=day, codes=priced["code"])
        groups.append(grouped)
        states.append(dict(date=day, M2=float(m2.loc[day]), **state, **_market_state(root, day, dominant, contracts)))
        diagnostics.append(dict(date=day, **{**diagnostic, **group_diagnostic},
                                wall_seconds=time.perf_counter() - stamp))
        baseline.append(_label_baseline(scores))
        for alignment in ("end", "start"):
            alternative = prices if alignment == "end" else build_exit_prices(bars, codes=scores["code"], alignment="start", exits=("09:45",))
            comparison, _, _ = evaluate_day(scores, alternative, quantiles=(.2,), exits=("09:45",))
            join = eligible_panel(scores).merge(alternative, on=["date", "code"], how="left", validate="one_to_one")
            join["minute_return"] = join["price_09:45"] / join["entry_price"] - 1
            comparisons.append(join[["date", "code", "raw_return", "minute_return"]].assign(alignment=alignment))
            baseline[-1][f"{alignment}_A"] = float(comparison["A"].iloc[0])
        if day in check_days:
            independent = _independent_check(scores, bars)
            vector = measured.loc[measured["exit"].eq("10:05") & measured["q"].eq(.2)].iloc[0]
            errors = {key: abs(independent[key] - vector[key]) / max(abs(independent[key]), 1e-300) for key in ("L", "S", "A")}
            k3.append(dict(date=day, independent=independent, vector={k: float(vector[k]) for k in independent},
                           relative_errors=errors, passed=all(x <= 1e-12 for x in errors.values())))
        timings = dict(minute_read=read_done - stamp, price_build=build_done - read_done,
                       price_write=write_done - build_done, metrics=time.perf_counter() - write_done)
        for key, value in timings.items():
            phase_seconds[key] += value
        print(json.dumps(dict(date=day, wall_seconds=time.perf_counter() - stamp,
                              missing_entry=diagnostic["missing_entry"], phase_seconds=timings)), flush=True)
    summarize_started = time.perf_counter()
    full = pd.concat(daily, ignore_index=True)
    full.to_parquet(output / "daily_metrics.parquet", index=False, compression="zstd")
    coverage = full.drop_duplicates(["date", "exit"]).groupby(["exit", "minutes"], as_index=False).agg(
        fallback_count=("fallback_count", "sum"), priced_stock_days=("N", "sum"))
    coverage["fallback_fraction"] = coverage["fallback_count"] / coverage["priced_stock_days"]
    coverage.sort_values("minutes").to_csv(output / "price_coverage.csv", index=False)
    summary = summarize_daily(full)
    summary.to_csv(output / "summary.csv", index=False)
    grouping = pd.concat(groups, ignore_index=True)
    grouping.to_parquet(output / "stock_group_daily.parquet", index=False, compression="zstd")
    summarize_daily(grouping, keys=("grouping", "group", "exit", "minutes", "q")).to_csv(output / "stock_groups.csv", index=False)
    state_frame = pd.DataFrame(states)
    state_rows = []
    state_audit = []
    for name in [c for c in state_frame if c != "date"]:
        state_frame[f"{name}_group"] = terciles(state_frame[name], state_frame["date"])
        state_audit.append(dict(state=name, missing_days=int(state_frame[name].isna().sum()),
                                group_counts={str(k): int(v) for k, v in state_frame[f"{name}_group"].value_counts().items()}))
        for group, part in state_frame.groupby(f"{name}_group", dropna=True):
            part_metrics = full.loc[full["date"].isin(part["date"]) & full["exit"].isin(GROUP_TIMES) & full["q"].isin((.1, .2))]
            state_rows.append(summarize_daily(part_metrics).assign(state=name, group=int(group)))
    pd.concat(state_rows, ignore_index=True).to_csv(output / "market_states.csv", index=False)
    state_frame.to_csv(output / "state_values.csv", index=False)
    subperiod = full.loc[full["exit"].isin(GROUP_TIMES) & full["q"].isin((.1, .2))].copy()
    period_tables = []
    for period in ("month", "half"):
        subperiod["period"] = subperiod["date"].str[:7] if period == "month" else np.where(subperiod["date"].lt("2026-03"), "2025-10..2026-02", "2026-03..2026-06")
        period_tables.append(summarize_daily(subperiod, keys=("period", "exit", "minutes", "q")).assign(period_type=period))
    pd.concat(period_tables).to_csv(output / "periods.csv", index=False)
    compared = pd.concat(comparisons, ignore_index=True)
    k2 = []
    for alignment, part in compared.groupby("alignment"):
        finite = part.replace([np.inf, -np.inf], np.nan).dropna(subset=["raw_return", "minute_return"])
        differences = finite["minute_return"] - finite["raw_return"]
        k2.append(dict(alignment=alignment, paired_rows=len(finite), omitted_rows=len(part) - len(finite),
                       pearson=float(finite[["raw_return", "minute_return"]].corr().iloc[0, 1]),
                       differences_bp={str(q): float(v * 1e4) for q, v in differences.quantile([0, .01, .1, .5, .9, .99, 1]).items()},
                       mean_difference_bp=float(differences.mean() * 1e4),
                       q20_A_bp=float(np.mean([row[f"{alignment}_A"] for row in baseline]) * 1e4)))
    pd.DataFrame(baseline).to_csv(output / "k2-daily.csv", index=False)
    durable_json(output / "k2.json", cleaned(dict(chosen_alignment="end", reason="供应商以结束时刻标记，09:36 对应 [09:35,09:36)",
                 comparison=k2, raw_return_q20_A_bp=float(np.mean([x["A"] for x in baseline]) * 1e4))))
    durable_json(output / "k3.json", cleaned(dict(passed=all(row["passed"] for row in k3), checks=k3)))
    durable_json(output / "diagnostics.json", dict(days=diagnostics, state_coverage=state_audit))
    phase_seconds["summarize_write"] = time.perf_counter() - summarize_started
    result = dict(revision=revision, signal_sha256=SIGNAL_SHA, dataset_run_id=root.name,
                  dataset_manifest_sha256=_sha256_file(root / "manifest.json"), days=len(days),
                  started_at=started_at, ended_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                  wall_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu,
                  phase_seconds=phase_seconds,
                  opening_amount_available=opening_amount_available,
                  K3_passed=all(row["passed"] for row in k3),
                  peaks=[row for row in summary.loc[summary["metric"].eq("A") & summary["q"].isin((.05, .1, .2))]
                         .sort_values("mean", ascending=False).groupby("q").head(1).to_dict("records")])
    result = cleaned(result)
    durable_json(output / "analysis.json", result)
    return result
