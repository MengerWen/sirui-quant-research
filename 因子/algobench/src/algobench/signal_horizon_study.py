"""信号周期研究的可恢复取数、完整性检查与离线测量入口。"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .anchors.rqdata_fetch import MINUTE_FIELDS, _load_rqdata_client, _sha256_file, normalize_price_bars
from .anchors.rqdata_minute_dataset import MinuteDataset, quota_remaining, QuotaWait
from .anchors.rqdata_network import SocketBudget, assert_download_window, load_paced_client, session_rate_applies
from .durable_control import durable_json
from .formal_sse_calibration_records import cleaned
from .signal_horizon import (EXIT_TIMES, GROUP_TIMES, audit_minute_bars, build_exit_prices,
                             eligible_panel, evaluate_day, grouped_day, minute_price_diagnostics, opening_market_quotes, opening_stock_features,
                             prior_market_turnover_ratio, stock_daily_features, summarize_daily, tail_metrics, terciles)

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
    now = lambda: datetime.now(ZoneInfo("Asia/Shanghai"))

    def window():
        assert_download_window(now(), is_trading_day=is_trading_day)
    window()
    budget = SocketBudget(window=window, throttle=lambda: session_rate_applies(now(), is_trading_day=is_trading_day))
    started_at = now().isoformat()
    client = load_paced_client(budget)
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
        with (root / "network_control.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(dict(phase=phase, started_at=started_at, ended_at=now().isoformat(),
                                         revision=revision, **budget.snapshot())) + "\n")
        manifest = dataset.manifest(complete=False)
    if not (budget.bytes["recv"] > 0 and budget.bytes["send"] > 0):
        raise RuntimeError("RQData minute socket pacing was not exercised")
    if phase != "pilot":
        manifest = dataset.manifest(complete=True)
    return manifest


def verify_dataset(root: Path) -> dict:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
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


def check_k1(*, signal: Path, root: Path, output: Path, reuse: Path | None = None) -> dict:
    panel = read_signal(signal)
    manifest = verify_dataset(root)
    if not manifest["complete"]:
        raise ValueError("full dataset is incomplete")
    if reuse is not None:
        return _supplement_k1(panel=panel, root=root, output=output, reuse=reuse)
    codes = [x.split(".")[0] for x in json.loads((root / "codes.json").read_text(encoding="utf-8"))]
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


def _supplement_k1(*, panel: pd.DataFrame, root: Path, output: Path, reuse: Path) -> dict:
    started, cpu = time.perf_counter(), time.process_time()
    source = reuse / "k1-first-round.json"
    if not source.exists():
        source = reuse / "k1.json"
    original = json.loads(source.read_text(encoding="utf-8"))
    manifest_sha = _sha256_file(root / "manifest.json")
    if original["manifest_sha256"] != manifest_sha:
        raise ValueError("prior K1 dataset identity mismatch")
    daily = pd.read_csv(reuse / "k1-daily.csv")
    days = sorted(panel["date"].unique())
    if daily["date"].tolist() != days or int(daily["rows"].sum()) != original["rows"]:
        raise ValueError("prior K1 date or row coverage mismatch")
    output.mkdir(parents=True, exist_ok=True)
    preserved = output / "k1-first-round.json"
    if not preserved.exists():
        preserved.write_bytes(source.read_bytes())
    if output.resolve() != reuse.resolve():
        for name in ("k1-daily.csv", "k1-stock-anomalies.parquet"):
            (output / name).write_bytes((reuse / name).read_bytes())
    clocks, gaps, units = [], [], []
    for row in daily.to_dict("records"):
        day = row["date"]
        bars = pd.read_parquet(root / "stocks" / f"{day}.parquet",
                               columns=["timestamp", "volume", "total_turnover", "low", "high", "close"])
        audit, counts, distances = minute_price_diagnostics(bars)
        if len(bars) != row["rows"] or audit["out_of_price_range_bars"] != row["out_of_price_range_bars"]:
            raise ValueError(f"prior K1 range count mismatch: {day}")
        clocks.append(counts)
        gaps.append(distances)
        units.append(dict(date=day, **audit))
        print(json.dumps(dict(date=day, phase="k1-price-diagnostics", **audit)), flush=True)
    by_clock = pd.concat(clocks).groupby("clock_minute", as_index=False).sum()
    by_clock["clock"] = by_clock["clock_minute"].map(lambda x: f"{x // 60:02}:{x % 60:02}")
    by_clock["fraction_all_bars"] = by_clock["out_of_range_bars"] / by_clock["bars"]
    by_clock["fraction_traded_bars"] = by_clock["out_of_range_bars"] / by_clock["traded_bars"].replace(0, np.nan)
    by_clock.to_csv(output / "k1-minute-clock.csv", index=False)
    pd.DataFrame(units).to_csv(output / "k1-unit-daily.csv", index=False)
    distances = np.concatenate(gaps)
    range_result = dict(out_of_price_range_bars=len(distances),
        fraction_all_bars=len(distances) / int(daily["rows"].sum()),
        fraction_traded_bars=len(distances) / int(daily["traded_bars"].sum()),
        gap_bp_quantiles={str(q): float(v) for q, v in zip((0, .01, .25, .5, .75, .9, .95, .99, 1),
            np.quantile(distances, (0, .01, .25, .5, .75, .9, .95, .99, 1)))}) if len(distances) else dict(out_of_price_range_bars=0)
    durable_json(output / "k1-price-range.json", cleaned(range_result))
    structural = (daily["off_grid_bars"].eq(0) & daily["overfull_codes"].eq(0) &
                  daily["incomplete_codes"].eq(0) & daily["eligible_entry_coverage"].ge(.95) &
                  daily["eligible_full_bar_coverage"].ge(.95)).all()
    result = dict(schema="signal-horizon-k1-d9-v1", passed=bool(structural and all(x["passed_units"] for x in units)),
        days=len(days), rows=int(daily["rows"].sum()), out_of_price_range_bars=len(distances),
        min_eligible_entry_coverage=float(daily["eligible_entry_coverage"].min()), manifest_sha256=manifest_sha,
        signal_sha256=SIGNAL_SHA, prior_evidence_sha256={name: _sha256_file(output / name) for name in
            ("k1-first-round.json", "k1-daily.csv", "k1-stock-anomalies.parquet")},
        unit_check="daily median VWAP/close between 0.1 and 10, finite positive traded closes; range diagnostic only",
        wall_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu)
    durable_json(output / "k1.json", cleaned(result))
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


def _checked_identity(*, signal: Path, root: Path, output: Path) -> tuple[pd.DataFrame, dict]:
    k1 = json.loads((output / "k1.json").read_text(encoding="utf-8"))
    manifest_sha = _sha256_file(root / "manifest.json")
    if not k1["passed"] or k1["manifest_sha256"] != manifest_sha:
        raise ValueError("K1 is not passed for this dataset")
    # K1 已逐文件核对 SHA；后续阶段复用同一封存数据的验收身份。
    if not json.loads((root / "manifest.json").read_text(encoding="utf-8"))["complete"]:
        raise ValueError("full dataset is incomplete")
    return read_signal(signal), dict(signal_sha256=SIGNAL_SHA, dataset_manifest_sha256=manifest_sha)


def check_k2(*, signal: Path, root: Path, output: Path, revision: str) -> dict:
    started, cpu = time.perf_counter(), time.process_time()
    panel, identity = _checked_identity(signal=signal, root=root, output=output)
    daily, compared = [], []
    columns = ["rq_code", "timestamp", "volume", "total_turnover", "close"]
    for day, scores in panel.groupby("date", sort=True):
        bars = pd.read_parquet(root / "stocks" / f"{day}.parquet", columns=columns,
            filters=[("timestamp", "<=", pd.Timestamp(day + " 09:46"))])
        for alignment in ("end", "start"):
            prices = build_exit_prices(bars, codes=scores["code"], alignment=alignment, exits=("09:45",))
            joined = eligible_panel(scores).merge(prices, on=["date", "code"], validate="one_to_one")
            joined["minute_return"] = joined["price_09:45"] / joined["entry_price"] - 1
            valid = (np.isfinite(joined["raw_return"]) & np.isfinite(joined["minute_return"]) &
                     np.isfinite(joined["entry_price"]) & joined["entry_price"].gt(0))
            common = joined.loc[valid].copy()
            raw = tail_metrics(common, quantile=.2, return_column="raw_return")
            minute = tail_metrics(common, quantile=.2, return_column="minute_return")
            keys = common.sort_values("code")["code"].tolist()
            daily.append(dict(date=day, alignment=alignment, signal_eligible=len(joined), paired_rows=len(common),
                omitted_rows=int((~valid).sum()), common_codes_sha256=hashlib.sha256("\n".join(keys).encode()).hexdigest(),
                **{f"raw_{key}": raw[key] for key in ("L", "S", "A", "spread")},
                **{f"minute_{key}": minute[key] for key in ("L", "S", "A", "spread")}))
            compared.append(common[["date", "code", "raw_return", "minute_return"]].assign(alignment=alignment))
    rows = pd.DataFrame(daily)
    rows.to_csv(output / "k2-daily.csv", index=False)
    comparisons = []
    for alignment, part in pd.concat(compared, ignore_index=True).groupby("alignment"):
        changes = (part["minute_return"] - part["raw_return"]) * 1e4
        day_rows = rows.loc[rows["alignment"].eq(alignment)]
        minute_a, raw_a = (float(day_rows[c].mean() * 1e4) for c in ("minute_A", "raw_A"))
        comparisons.append(dict(alignment=alignment, paired_rows=len(part), omitted_rows=int(day_rows["omitted_rows"].sum()),
            pearson=float(part[["raw_return", "minute_return"]].corr().iloc[0, 1]),
            differences_bp={str(q): float(v) for q, v in changes.quantile([0, .01, .1, .5, .9, .99, 1]).items()},
            mean_difference_bp=float(changes.mean()), q20_A_bp=minute_a, raw_return_q20_A_bp=raw_a,
            q20_A_difference_bp=minute_a - raw_a,
            direct_level_reading=abs(minute_a - raw_a) <= 1,
            reading="收益水平可直接读" if abs(minute_a - raw_a) <= 1 else "各时点水平可能有同向偏差，以相对10分钟的曲线形状为主"))
    chosen = next(x for x in comparisons if x["alignment"] == "end")
    result = cleaned(dict(**identity, revision=revision, chosen_alignment="end",
        reason="供应商以结束时刻标记，09:36 对应 [09:35,09:36)", comparison=comparisons,
        raw_return_q20_A_bp=chosen["raw_return_q20_A_bp"], q20_A_difference_bp=chosen["q20_A_difference_bp"],
        direct_level_reading=chosen["direct_level_reading"], reading=chosen["reading"],
        wall_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu))
    durable_json(output / "k2.json", result)
    return result


def check_k3(*, signal: Path, root: Path, output: Path, revision: str) -> dict:
    started, cpu = time.perf_counter(), time.process_time()
    panel, identity = _checked_identity(signal=signal, root=root, output=output)
    k2 = json.loads((output / "k2.json").read_text(encoding="utf-8"))
    if any(k2[k] != v for k, v in identity.items()) or k2["chosen_alignment"] != "end":
        raise ValueError("K2 input identity or alignment mismatch")
    days = sorted(panel["date"].unique())
    checks = []
    for day in sorted({days[0], days[len(days) // 2], days[-1]}):
        bars = pd.read_parquet(root / "stocks" / f"{day}.parquet",
                               columns=["rq_code", "timestamp", "volume", "total_turnover", "close"])
        scores = panel.loc[panel["date"].eq(day)]
        prices = build_exit_prices(bars, codes=scores["code"], exits=("10:05",))
        measured, _, _ = evaluate_day(scores, prices, exits=("10:05",), quantiles=(.2,))
        independent = _independent_check(scores, bars)
        vector = measured.iloc[0]
        errors = {key: abs(independent[key] - vector[key]) / max(abs(independent[key]), 1e-300)
                  for key in ("L", "S", "A")}
        checks.append(dict(date=day, independent=independent, vector={k: float(vector[k]) for k in independent},
                           relative_errors=errors, passed=all(x <= 1e-12 for x in errors.values())))
    result = cleaned(dict(**identity, revision=revision, passed=all(x["passed"] for x in checks), checks=checks,
        wall_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu))
    durable_json(output / "k3.json", result)
    return result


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


def analyze(*, signal: Path, root: Path, output: Path, revision: str) -> dict:
    started, cpu = time.perf_counter(), time.process_time()
    started_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    panel, identity = _checked_identity(signal=signal, root=root, output=output)
    for name in ("k2", "k3"):
        checked = json.loads((output / f"{name}.json").read_text(encoding="utf-8"))
        if any(checked[k] != v for k, v in identity.items()):
            raise ValueError(f"{name.upper()} input identity mismatch")
        if name == "k3" and not checked["passed"]:
            raise ValueError("K3 is not passed")
    reference = pd.concat([pd.read_parquet(p) for p in sorted((root / "reference/price_reference").glob("*.parquet"))])
    caps = pd.concat([pd.read_parquet(p) for p in sorted((root / "reference/circulating_market_cap").glob("*.parquet"))])
    calendar = json.loads((root / "reference_calendar.json").read_text(encoding="utf-8"))
    features = stock_daily_features(reference, caps, calendar)
    feature_days = {day: part for day, part in features.groupby("date", sort=False)}
    turnover = reference.assign(code=reference["rq_code"].str.split(".").str[0]).pivot(
        index="date", columns="code", values="total_turnover").reindex(calendar)
    index = pd.read_parquet(root / "reference/index_daily.parquet").sort_values("date")
    index["M2"] = (index["close"] / index["prev_close"] - 1).shift(1).rolling(20, min_periods=20).std(ddof=1)
    m2 = index.set_index("date")["M2"]
    dominant = json.loads((root / "dominant_contracts.json").read_text(encoding="utf-8"))
    contracts = json.loads((root / "contract_information.json").read_text(encoding="utf-8"))
    daily, groups, states, diagnostics = [], [], [], []
    days = sorted(panel["date"].unique())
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
        feature = feature_days[day].merge(opening, on="code", how="left", validate="one_to_one")
        grouped, state, group_diagnostic = grouped_day(scores, prices, feature)
        state["M7"] = prior_market_turnover_ratio(turnover, trade_date=day, codes=priced["code"])
        groups.append(grouped)
        states.append(dict(date=day, M2=float(m2.loc[day]), **state, **_market_state(root, day, dominant, contracts)))
        diagnostics.append(dict(date=day, **{**diagnostic, **group_diagnostic},
                                wall_seconds=time.perf_counter() - stamp))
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
    durable_json(output / "diagnostics.json", dict(days=diagnostics, state_coverage=state_audit))
    phase_seconds["summarize_write"] = time.perf_counter() - summarize_started
    result = dict(revision=revision, signal_sha256=SIGNAL_SHA, dataset_run_id=root.name,
                  dataset_manifest_sha256=_sha256_file(root / "manifest.json"), days=len(days),
                  started_at=started_at, ended_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                  wall_seconds=time.perf_counter() - started, cpu_seconds=time.process_time() - cpu,
                  phase_seconds=phase_seconds,
                  opening_amount_definition="09:31–09:35 five end-stamped bars including opening auction, divided by prior-20-day ADV",
                  K3_passed=True,
                  peaks=[row for row in summary.loc[summary["metric"].eq("A") & summary["q"].isin((.05, .1, .2))]
                         .sort_values("mean", ascending=False).groupby("q").head(1).to_dict("records")])
    result = cleaned(result)
    durable_json(output / "analysis.json", result)
    return result


def fetch_overnight_limits(*, signal: Path, output: Path, revision: str, is_trading_day) -> dict:
    """仅补取旧预测覆盖日期与证券的一个日线字段。"""
    from .anchors.rqdata_fetch import _atomic_write_parquet
    panel = read_signal(signal)
    now = lambda: datetime.now(ZoneInfo("Asia/Shanghai"))
    window = lambda: assert_download_window(now(), is_trading_day=is_trading_day)
    budget = SocketBudget(window=window, throttle=lambda: session_rate_applies(now(), is_trading_day=is_trading_day))
    output.mkdir(parents=True, exist_ok=True)
    started = now().isoformat()
    try:
        window()
        client = load_paced_client(budget)
        before = dict(client.user.get_quota())
        if quota_remaining(before) < 32 * 1024**2:
            raise QuotaWait("insufficient quota for limit-down reference")
        codes = [c + ".XSHE" for c in sorted(panel["code"].unique())]
        window()
        raw = client.get_price(codes, start_date=panel["date"].min(), end_date=panel["date"].max(),
            frequency="1d", fields=["limit_down"], adjust_type="none", skip_suspended=False, expect_df=True)
        after = dict(client.user.get_quota())
        window()
        frame = raw.reset_index().rename(columns={"order_book_id": "rq_code"})
        frame["date"] = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
        frame["code"] = frame["rq_code"].str.split(".").str[0]
        if frame.duplicated(["date", "code"]).any() or frame.empty:
            raise ValueError("invalid limit-down reference keys")
        path = output / "limit_down.parquet"
        _atomic_write_parquet(frame[["date", "code", "limit_down"]], path, compression="zstd")
        result = dict(status="complete", revision=revision, started_at=started, ended_at=now().isoformat(),
            calls=1, fields=["limit_down"], adjust_type="none", rows=len(frame), before=before, after=after,
            path=str(path), bytes=path.stat().st_size, sha256=_sha256_file(path), network=budget.snapshot())
    except Exception as error:
        # 供应商异常可能含连接信息；D4 受阻不阻止其余离线测量。
        result = dict(status="blocked", revision=revision, started_at=started, ended_at=now().isoformat(),
                      error_type=type(error).__name__, network=budget.snapshot())
    durable_json(output / "limit_down.json", result)
    return result


def _overnight_independent(scores, current_bars, next_bars, reference, *, next_date):
    """K2 直接逐股读原始分钟与日线，独立排序、取均值和计算基准。"""
    def minute_price(block, stamp):
        times = pd.to_datetime(block["timestamp"])
        exact = block.loc[times.eq(stamp)]
        if len(exact) and exact["volume"].iloc[0] > 0 and exact["total_turnover"].iloc[0] > 0:
            return float(exact["total_turnover"].iloc[0] / exact["volume"].iloc[0])
        prior = block.loc[(times < stamp) & block["volume"].gt(0) & block["total_turnover"].gt(0)
                          & np.isfinite(block["close"]) & block["close"].gt(0)].sort_values("timestamp")
        return float(prior["close"].iloc[-1]) if len(prior) else math.nan
    first = {str(c).split(".")[0]: b for c, b in current_bars.groupby("rq_code", sort=False)}
    second = {str(c).split(".")[0]: b for c, b in next_bars.groupby("rq_code", sort=False)}
    refs = reference.set_index("code").to_dict("index")
    rows = []
    day = str(scores["date"].iloc[0])
    for r in scores.to_dict("records"):
        code = r["code"]
        if not r["rank_base"] or not r["entry_valid"] or code not in first:
            continue
        current = first[code]
        exact = current.loc[pd.to_datetime(current["timestamp"]).eq(pd.Timestamp(day + " 09:36"))]
        if exact.empty or not (exact["volume"].iloc[0] > 0 and exact["total_turnover"].iloc[0] > 0):
            continue
        entry = float(exact["total_turnover"].iloc[0] / exact["volume"].iloc[0])
        ref = refs[code]
        if ref["is_suspended"]:
            close = current.loc[pd.to_datetime(current["timestamp"]).eq(pd.Timestamp(day + " 15:00"))]
            close_price = (float(close["close"].iloc[0]) if len(close) and close["volume"].iloc[0] > 0
                           and close["total_turnover"].iloc[0] > 0 else
                           float(current.loc[current["volume"].gt(0) & current["total_turnover"].gt(0)]
                                 .sort_values("timestamp")["close"].iloc[-1]))
            opening, following = close_price, close_price
        else:
            opening = float(ref["open"])
            following = minute_price(second[code], pd.Timestamp(next_date + " 09:36"))
        rows.append((float(r["score"]), code, bool(r["no_long"]), opening / entry - 1, following / entry - 1))
    rows.sort(key=lambda r: (-r[0], r[1]))
    k = math.ceil(.2 * len(rows))
    result = {}
    for clock, column in (("next_open", 3), ("next_09:35", 4)):
        pool = sum(r[column] for r in rows) / len(rows)
        selected = [r[column] for r in rows[:k] if not r[2]]
        l = sum(selected) / len(selected)
        result[clock] = dict(L=l, L_excess=l - pool)
    return result


def _accepted_sources(receipts=None):
    if receipts is None:
        folder = Path(__file__).resolve().parents[4]/"reports/2026-10/2026-10-30-signal-overnight-hold-evidence"
        receipts = [folder/"result-readback.json", folder/"result-readback-r02.json"]
    result = {}
    for receipt in receipts:
        for item in json.loads(Path(receipt).read_text(encoding="utf-8-sig"))["files"].values():
            result[str(Path(item["source"]))] = item
    return result


def _accepted_bytes(path, sources):
    data = Path(path).read_bytes()
    expected = sources[str(Path(path))]
    if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
        raise ValueError("accepted artifact identity differs: "+str(path))
    return data


def _lookup_d12_cases(cases, *, is_trading_day):
    now = lambda: datetime.now(ZoneInfo("Asia/Shanghai"))
    window = lambda: assert_download_window(now(), is_trading_day=is_trading_day)
    budget = SocketBudget(window=window, throttle=lambda: session_rate_applies(now(), is_trading_day=is_trading_day))
    rows, client, init_error, calls = [], None, None, 0
    try:
        window()
        client = load_paced_client(budget)
        before = dict(client.user.get_quota())
        if quota_remaining(before) < 65536:
            raise QuotaWait("insufficient quota for instrument metadata")
    except Exception as error:
        init_error = type(error).__name__
        before = None
    for case in cases:
        item = dict(case, provider="RQData", method="instruments", rule=2, de_listed_date=None,
                    queried_at=now().isoformat(), lookup_status="unavailable")
        if init_error is not None:
            item["error_type"] = init_error
        else:
            try:
                window()
                calls += 1
                instrument = client.instruments(case["code"]+".XSHE")
                window()
                value = getattr(instrument, "de_listed_date", None)
                date = pd.to_datetime(value, errors="coerce")
                item.update(lookup_status="complete", symbol=getattr(instrument, "symbol", None),
                    de_listed_date=None if pd.isna(date) else date.date().isoformat())
                if pd.notna(date) and date.date().isoformat() <= case["next_date"]:
                    item["rule"] = 1
            except Exception as error:
                item["error_type"] = type(error).__name__
        rows.append(item)
    try:
        after = dict(client.user.get_quota()) if client is not None else None
    except Exception:
        after = None
    return dict(cases=rows, instrument_calls=calls, before=before, after=after, network=budget.snapshot())


def fetch_overnight_delistings(*, root: Path, reuse: Path, output: Path, revision: str,
                               is_trading_day, receipts=None):
    sources = _accepted_sources(receipts)
    catalog_path = reuse/"audit-r02/input-audit.json"
    catalog = json.loads(_accepted_bytes(catalog_path, sources))
    if catalog["dataset_manifest_sha256"] != _sha256_file(root/"manifest.json"):
        raise ValueError("D12 coverage catalog belongs to another dataset")
    manifest = json.loads((root/"manifest.json").read_text(encoding="utf-8"))
    files = {x["path"]:x for x in manifest["files"]}
    candidates = []
    for case in catalog["gaps"]:
        path = root/"stocks"/(case["next_date"]+".parquet")
        if _sha256_file(path) != files[path.relative_to(root).as_posix()]["sha256"]:
            raise ValueError("D12 minute source differs")
        bars = pd.read_parquet(path, filters=[("rq_code", "=", case["code"]+".XSHE")])
        if len(bars) or case["is_suspended"] is not False:
            raise ValueError("missing opening price is outside the registered D12 condition")
        candidates.append(dict(case, next_minute_rows=len(bars), minute_sha256=_sha256_file(path)))
    result = dict(revision=revision, signal_sha256=catalog["signal_sha256"],
        dataset_manifest_sha256=catalog["dataset_manifest_sha256"], coverage_catalog_sha256=_sha256_file(catalog_path),
        catalog_days=catalog["days"], **_lookup_d12_cases(candidates, is_trading_day=is_trading_day))
    output.mkdir(parents=True, exist_ok=True)
    durable_json(output/"d12-resolution.json", cleaned(result))
    return result


def analyze_overnight(*, signal: Path, root: Path, source: Path, output: Path, revision: str,
                      limits: Path | None = None, reuse: Path | None = None,
                      d12_resolution: Path | None = None, receipts=None, is_trading_day=None) -> dict:
    from .signal_horizon import (OVERNIGHT_EXITS, QUANTILES, overnight_prices, overnight_day,
                                summarize_overnight, overnight_universe)
    from .anchors.rqdata_fetch import _atomic_write_parquet
    started, cpu = time.perf_counter(), time.process_time()
    started_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    panel, identity = _checked_identity(signal=signal, root=root, output=source)
    old = json.loads((source / "analysis.json").read_text(encoding="utf-8"))
    if any(old[k] != v for k, v in identity.items()) or old["days"] != panel["date"].nunique():
        raise ValueError("source analysis input identity differs")
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    inputs = []
    inventory = {x["path"]: x for x in manifest["files"]}
    def read(path, *, dataset=False):
        digest = _sha256_file(path)
        if dataset and digest != inventory[path.relative_to(root).as_posix()]["sha256"]:
            raise ValueError("dataset content mismatch: " + str(path))
        inputs.append(dict(path=str(path), sha256=digest, bytes=path.stat().st_size))
        return pd.read_parquet(path)
    days = sorted(panel["date"].unique())
    scores = {day: part for day, part in panel.groupby("date", sort=True)}
    calendar = json.loads((root / "reference_calendar.json").read_text(encoding="utf-8"))
    positions = [calendar.index(day) for day in days]
    if any(b != a+1 for a, b in zip(positions[:-1], positions[1:])):
        raise ValueError("signal dates skip a trading day; next-day pairing is undefined")
    cached, same_rows = {}, []
    output.mkdir(parents=True, exist_ok=True)
    for day in days if reuse is None else ():
        prices = read(source / "exit_prices" / f"{day}.parquet")
        cached[day] = prices
        same_rows.append(evaluate_day(scores[day], prices, exits=("close",))[0])
    if reuse is not None:
        accepted = _accepted_sources(receipts)
        k1 = json.loads(_accepted_bytes(reuse/"k1.json", accepted))
        old_k2 = json.loads(_accepted_bytes(reuse/"audit-r02/k2.json", accepted))
        catalog = json.loads(_accepted_bytes(reuse/"audit-r02/input-audit.json", accepted))
        if any(catalog[k] != v for k,v in identity.items()) or not k1["passed"] or not old_k2["passed"]:
            raise ValueError("accepted overnight checks are not valid for these inputs")
        _accepted_bytes(reuse/"audit-r02/control-175-daily.parquet", accepted)
        control = read(reuse/"audit-r02/control-175-daily.parquet")
        turnover_data = _accepted_bytes(reuse/"audit-r02/turnover.csv", accepted)
        import io
        turnover = pd.read_csv(io.BytesIO(turnover_data), float_precision="round_trip").set_index(["date", "q"])
        resolutions = json.loads(Path(d12_resolution).read_text(encoding="utf-8"))
        if any(resolutions[k] != v for k,v in identity.items()):
            raise ValueError("D12 input identity differs")
        resolved = {(x["date"], x["code"]):x for x in resolutions["cases"]}
        changed = {x["date"] for x in resolved.values() if x["rule"] == 1}
        changed_transitions = changed | {days[i+1] for i,d in enumerate(days[:-2]) if d in changed}
        if changed & {x["date"] for x in old_k2["checks"]}:
            raise ValueError("D12 changes a checked K2 sample; additional K2 verification required")
        checks = old_k2["checks"]
    else:
        same = pd.concat(same_rows, ignore_index=True)
        original = read(source / "daily_metrics.parquet")
        original = original.loc[original["exit"].eq("close")].sort_values(["date", "q"]).reset_index(drop=True)
        same = same.sort_values(["date", "q"]).reset_index(drop=True)
        if same[["date", "q"]].to_dict("records") != original[["date", "q"]].to_dict("records"):
            raise ValueError("K1 daily keys differ")
        metrics = ["L", "S", "A", "spread", "L_excess", "S_excess", "A_excess", "spread_excess", "market_return", "IC", "sigma"]
        differences = {m: float((same[m] - original[m]).abs().max() * (1 if m == "IC" else 1e4)) for m in metrics}
        old_summary = pd.read_csv(source / "summary.csv", float_precision="round_trip")
        new_summary = summarize_daily(same)
        comparison = new_summary.merge(old_summary.loc[old_summary["exit"].eq("close")],
            on=["exit", "minutes", "q", "metric"], suffixes=("_new", "_old"), validate="one_to_one")
        summary_error = max(float((comparison[f"{c}_new"] - comparison[f"{c}_old"]).abs().max())
                            for c in ("mean", "std", "t", "positive_fraction", "days", "long_trades", "short_trades"))
        counts_equal = all(same[c].equals(original[c]) for c in ("N", "selected_each", "long_trades", "short_trades", "fallback_count"))
        nulls_equal = same[metrics].isna().equals(original[metrics].isna())
        k1 = dict(passed=counts_equal and nulls_equal and all(v <= 1e-9 for v in differences.values()) and summary_error <= 1e-9,
                  days=len(days), daily_cells=len(same) * len(metrics), daily_max_differences_bp=differences,
                  counts_equal=counts_equal, nulls_equal=nulls_equal,
                  summary_max_difference=summary_error, summary_rows=len(comparison))
        durable_json(output / "k1.json", k1)
        if not k1["passed"]:
            raise ValueError("K1 same-day close differs from source results")
    def reference_dataset(name):
        return pd.concat([read(root / p, dataset=True) for p in inventory if p.startswith("reference/" + name + "/")])
    ref = reference_dataset("price_reference")
    suspension = reference_dataset("suspension_reference")
    ref = ref.merge(suspension[["date", "rq_code", "is_suspended"]], on=["date", "rq_code"], how="outer", validate="one_to_one")
    ref["date"] = pd.to_datetime(ref["date"]).dt.strftime("%Y-%m-%d")
    ref["code"] = ref["rq_code"].str.split(".").str[0]
    if limits is not None:
        lim = read(limits)
        ref = ref.merge(lim[["date", "code", "limit_down"]], on=["date", "code"], how="left", validate="one_to_one")
    index_daily = read(root / "reference/index_daily.parquet", dataset=True).set_index("date")
    index_prices = {}
    for day in days:
        bars = read(root / "indices" / f"{day}.parquet", dataset=True)
        index = bars.loc[bars["rq_code"].eq("000852.XSHG")].set_index("timestamp")
        # 指数成交量额是成分股合计；指数基准使用同一分钟末的指数点位。
        index_prices[day] = {clock: float(index.loc[pd.Timestamp(day + " " + stamp), "close"])
                            for clock, stamp in (("entry", "09:36"), ("09:35", "09:36"), ("10:00", "10:01"),
                                                 ("11:29", "11:30"), ("close", "15:00"))}
    daily, diagnostics, coverage = [], [], []
    if reuse is None:
        checks = []
    previous = None
    sample_days = {days[0], days[(len(days)-1)//2], days[-2]}
    phase = dict(k1_reference_seconds=time.perf_counter()-started, minute_read=0., prices=0., metrics=0., write=0.)
    max_error = 0.
    (output / "exit_prices").mkdir(exist_ok=True)
    for day, following_day in zip(days[:-1], days[1:]):
        stamp = time.perf_counter()
        bars = read(root / "stocks" / f"{following_day}.parquet", dataset=True)
        phase["minute_read"] += time.perf_counter()-stamp
        stamp = time.perf_counter()
        if day not in cached:
            cached[day] = read(source/"exit_prices"/f"{day}.parquet")
        day_scores = scores[day]
        actions = ({code:item["rule"] for (date,code),item in resolved.items() if date == day}
                   if reuse is not None else {})
        day_scores = overnight_universe(day_scores, actions)
        current = eligible_panel(day_scores)[["date", "code"]].merge(cached[day], on=["date", "code"], validate="one_to_one")
        current = current.loc[np.isfinite(current["entry_price"]) & current["entry_price"].gt(0)]
        following = build_exit_prices(bars, codes=current["code"], exits=("09:35", "10:00", "11:29", "close"))
        if reuse is not None:
            next_ref = ref.loc[ref["date"].eq(following_day)].set_index("code")
            unmatched = current.merge(next_ref[["open", "is_suspended"]], on="code", how="left", validate="one_to_one")
            candidates = unmatched.loc[(~np.isfinite(unmatched["open"]) | unmatched["open"].le(0))
                & unmatched["is_suspended"].eq(False) & ~unmatched["code"].isin(bars["rq_code"].str.split(".").str[0])]
            extra = [dict(date=day, next_date=following_day, code=c) for c in candidates["code"] if c not in actions]
            if extra:
                lookup = _lookup_d12_cases(extra, is_trading_day=is_trading_day)
                for item in lookup["cases"]:
                    resolved[(day,item["code"])] = item
                    actions[item["code"]] = item["rule"]
                day_scores = overnight_universe(scores[day], actions)
                current = current.loc[~current["code"].isin({c for c,rule in actions.items() if rule==1})]
                if any(x["rule"]==1 for x in lookup["cases"]):
                    changed.add(day)
                    changed_transitions.update([day, following_day])
        prices = overnight_prices(current, following, ref, bars, next_date=following_day, d12_actions=actions)
        denominator = index_prices[day]["entry"]
        index_returns = dict(same_close=index_prices[day]["close"]/denominator-1,
                            next_open=float(index_daily.loc[following_day, "open"])/denominator-1,
                            **{"next_"+clock:index_prices[following_day][clock]/denominator-1
                               for clock in ("09:35", "10:00", "11:29", "close")})
        phase["prices"] += time.perf_counter()-stamp
        stamp = time.perf_counter()
        accepted_close = None
        if reuse is not None:
            accepted_close = control.loc[control["date"].eq(day)].copy()
            if day in changed:
                accepted_close = evaluate_day(day_scores, cached[day], exits=("close",))[0]
                accepted_close["L_index_excess"] = accepted_close["L"]-index_returns["same_close"]
        measured, selected, diagnostic = overnight_day(day_scores, prices, index_returns,
            previous_longs=previous if reuse is None or day in changed_transitions else None,
            accepted_close=accepted_close)
        previous = selected
        if reuse is not None and day not in changed_transitions:
            measured["turnover"] = measured["q"].map(lambda q:turnover.loc[(day,q),"turnover"])
        max_error = max(max_error, diagnostic["max_chain_error"])
        if reuse is None and day in sample_days:
            current = read(root / "stocks" / f"{day}.parquet", dataset=True)
            independent = _overnight_independent(scores[day], current, bars,
                ref.loc[ref["date"].eq(following_day)], next_date=following_day)
            for clock, values in independent.items():
                vector = measured.loc[measured["exit"].eq(clock) & measured["q"].eq(.2)].iloc[0]
                errors = {m:abs(v-float(vector[m]))/max(abs(v), 1e-300) for m,v in values.items()}
                checks.append(dict(date=day, exit=clock, independent=values, vector={m:float(vector[m]) for m in values},
                                   relative_errors=errors, passed=all(e<=1e-12 for e in errors.values())))
        for clock in OVERNIGHT_EXITS:
            valid = prices.loc[np.isfinite(prices["entry_price"]) & prices["entry_price"].gt(0)]
            coverage.append(dict(date=day, exit=clock, N=len(valid),
                suspended=int(valid["suspended"].sum()) if clock != "same_close" else 0,
                no_t1_quote=int(valid["no_t1_quote"].sum()) if clock != "same_close" else 0,
                stuck=int(valid[f"stuck_{clock}"].sum()), fallback=int(valid[f"fallback_{clock}"].sum()),
                missing_limit=int((valid["limit_down"].isna() & ~valid["suspended"] & ~valid["no_t1_quote"]).sum()) if clock != "same_close" else 0))
        phase["metrics"] += time.perf_counter()-stamp
        stamp = time.perf_counter()
        _atomic_write_parquet(prices, output / "exit_prices" / f"{day}.parquet", compression="zstd")
        phase["write"] += time.perf_counter()-stamp
        diagnostics.append(dict(date=day, next_date=following_day, **diagnostic))
        daily.append(measured)
        print(json.dumps(dict(date=day, next_date=following_day, max_chain_error=max_error)), flush=True)
    full = pd.concat(daily, ignore_index=True)
    _atomic_write_parquet(full, output / "daily_metrics.parquet", compression="zstd")
    summary = summarize_overnight(full)
    summary.to_csv(output / "summary.csv", index=False)
    periods = []
    for label in ("month", "half"):
        part = full.assign(period=full["date"].str[:7] if label=="month" else np.where(
            full["date"].lt("2026-03"), "2025-10..2026-02", "2026-03..2026-06"))
        periods.append(summarize_overnight(part, keys=("period", "exit", "q")).assign(period_type=label))
    pd.concat(periods).to_csv(output / "periods.csv", index=False)
    summarize_overnight(full, keys=("nontrading_gap", "exit", "q")).to_csv(output / "gaps.csv", index=False)
    pd.DataFrame(coverage).to_csv(output / "coverage.csv", index=False)
    durable_json(output / "k1.json", k1)
    durable_json(output / "k2.json", dict(passed=all(x["passed"] for x in checks), checks=checks,
        reused_from=str(reuse/"audit-r02/k2.json") if reuse is not None else None))
    durable_json(output / "k3.json", dict(passed=max_error<=1e-12, max_chain_error=max_error, days=diagnostics))
    durable_json(output / "inputs.json", dict(**identity, files=inputs))
    result = cleaned(dict(**identity, revision=revision, dataset_run_id=root.name, days=len(days)-1,
        started_at=started_at, ended_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu, phase_seconds=phase,
        K1=k1["passed"], K2=all(x["passed"] for x in checks), K3=max_error<=1e-12,
        reuse=dict(source=str(reuse), k1_recomputed=False, k2_recomputed=False,
            close_days_reused=len(days)-1-len(changed), close_days_updated=sorted(changed),
            turnover_transition_days_updated=sorted(d for d in changed_transitions if d in days[:-1])) if reuse is not None else None,
        D4="complete" if limits is not None and not any(x["missing_limit"] for x in coverage) else "blocked_or_partial",
        index_price_definition="minute-end close at 09:36/10:01/11:30, daily opening, 15:00 close; index turnover/volume is not index points"))
    durable_json(output / "analysis.json", result)
    if reuse is not None:
        durable_json(output/"d12-resolution.json", cleaned(dict(**identity, cases=list(resolved.values()))))
    return result


def audit_overnight_inputs(*, signal: Path, root: Path, source: Path, output: Path, revision: str) -> dict:
    """核对下一日开盘估值覆盖，并独立完成三日K2；不替缺价股票指定估值。"""
    from .signal_horizon import overnight_prices, overnight_day, OVERNIGHT_EXITS, QUANTILES
    from .anchors.rqdata_fetch import _atomic_write_parquet
    started, cpu = time.perf_counter(), time.process_time()
    started_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    panel, identity = _checked_identity(signal=signal, root=root, output=source)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    inputs = []
    def read(path, expected=None):
        sha = _sha256_file(path)
        if expected is not None and sha != expected:
            raise ValueError("dataset content mismatch: " + str(path))
        inputs.append(dict(path=str(path), bytes=path.stat().st_size, sha256=sha))
        return pd.read_parquet(path)
    def refs(name):
        return pd.concat([read(root/x["path"], x["sha256"]) for x in manifest["files"]
                          if x["path"].startswith("reference/"+name+"/")])
    reference = refs("price_reference").merge(refs("suspension_reference")[["date", "rq_code", "is_suspended"]],
        on=["date", "rq_code"], how="outer", validate="one_to_one")
    reference["date"] = pd.to_datetime(reference["date"]).dt.strftime("%Y-%m-%d")
    reference["code"] = reference["rq_code"].str.split(".").str[0]
    days = sorted(panel["date"].unique())
    samples = {days[0], days[(len(days)-1)//2], days[-2]}
    gaps, checks, chain, day_audit, controls, turnover_rows = [], [], [], [], [], []
    previous = None
    inventory = {x["path"]:x["sha256"] for x in manifest["files"]}
    for day, next_date in zip(days[:-1], days[1:]):
        scores = panel.loc[panel["date"].eq(day)]
        cached = read(source/"exit_prices"/f"{day}.parquet")
        current = eligible_panel(scores)[["date", "code"]].merge(cached, on=["date", "code"], validate="one_to_one")
        current = current.loc[np.isfinite(current["entry_price"]) & current["entry_price"].gt(0)]
        close_daily = evaluate_day(scores, cached, exits=("close",))[0]
        index = read(root/"indices"/f"{day}.parquet", inventory[f"indices/{day}.parquet"])
        quotes = index.loc[index["rq_code"].eq("000852.XSHG")].set_index("timestamp")["close"]
        index_return = float(quotes.loc[pd.Timestamp(day+" 15:00")]/quotes.loc[pd.Timestamp(day+" 09:36")]-1)
        close_daily["L_index_excess"] = close_daily["L"]-index_return
        close_daily["nontrading_gap"] = (pd.Timestamp(next_date)-pd.Timestamp(day)).days>1
        controls.append(close_daily)
        ordered = eligible_panel(scores).merge(current[["date", "code"]], on=["date", "code"], validate="one_to_one").sort_values(
            ["score", "code"], ascending=[False, True], kind="stable")
        selections = {}
        for q in QUANTILES:
            long = ordered.iloc[:math.ceil(q*len(ordered))].loc[lambda f:~f["no_long"]]
            selections[q] = set(long["code"])
            turnover_rows.append(dict(date=day, q=q, long_stocks=len(long),
                new_stocks=len(selections[q]-previous[q]) if previous is not None else None,
                turnover=len(selections[q]-previous[q])/len(long) if previous is not None and len(long) else math.nan))
        previous = selections
        ref = reference.loc[reference["date"].eq(next_date)]
        joined = current.merge(ref[["code", "open", "is_suspended"]], on="code", how="left", validate="one_to_one")
        unknown = joined["is_suspended"].isna()
        missing_open = ~np.isfinite(joined["open"]) | joined["open"].le(0)
        blocked = unknown | (missing_open & ~joined["is_suspended"].fillna(False).astype(bool))
        bad = joined.loc[blocked, ["date", "code", "entry_price", "price_close", "open", "is_suspended"]]
        if len(bad):
            gaps.extend(bad.assign(next_date=next_date).to_dict("records"))
        day_audit.append(dict(date=day, next_date=next_date, eligible=len(current),
                              unvalued_next_open=int(blocked.sum())))
        if day not in samples:
            continue
        if len(bad):
            checks.append(dict(date=day, passed=False, status="blocked_missing_open"))
            continue
        bars = read(root/"stocks"/f"{next_date}.parquet", inventory[f"stocks/{next_date}.parquet"])
        following = build_exit_prices(bars, codes=current["code"], exits=("09:35", "10:00", "11:29", "close"))
        prices = overnight_prices(current, following, reference, bars, next_date=next_date)
        measured, _, diagnostic = overnight_day(scores, prices, dict.fromkeys(OVERNIGHT_EXITS, 0.), quantiles=(.2,))
        current_bars = read(root/"stocks"/f"{day}.parquet", inventory[f"stocks/{day}.parquet"])
        independent = _overnight_independent(scores, current_bars, bars, ref, next_date=next_date)
        for clock, values in independent.items():
            vector = measured.loc[measured["exit"].eq(clock)].iloc[0]
            errors = {m:abs(v-float(vector[m]))/max(abs(v), 1e-300) for m,v in values.items()}
            checks.append(dict(date=day, exit=clock, independent=values,
                vector={m:float(vector[m]) for m in values}, relative_errors=errors,
                passed=all(e<=1e-12 for e in errors.values())))
        chain.append(dict(date=day, **diagnostic))
    output.mkdir(parents=True, exist_ok=True)
    control = pd.concat(controls, ignore_index=True)
    _atomic_write_parquet(control, output/"control-175-daily.parquet", compression="zstd")
    control_metrics=("L", "S", "A", "spread", "L_excess", "S_excess", "A_excess", "spread_excess", "IC", "sigma", "L_index_excess")
    summarize_daily(control, metrics=control_metrics).to_csv(output/"control-175-summary.csv", index=False)
    period_tables=[]
    for label in ("month", "half"):
        part=control.assign(period=control["date"].str[:7] if label=="month" else np.where(
            control["date"].lt("2026-03"), "2025-10..2026-02", "2026-03..2026-06"))
        period_tables.append(summarize_daily(part, keys=("period", "exit", "minutes", "q"), metrics=("L",)).assign(period_type=label))
    pd.concat(period_tables).to_csv(output/"control-175-periods.csv", index=False)
    summarize_daily(control, keys=("nontrading_gap", "exit", "minutes", "q"), metrics=("L",)).to_csv(output/"control-175-gaps.csv", index=False)
    turnovers=pd.DataFrame(turnover_rows)
    turnovers.to_csv(output/"turnover.csv", index=False)
    turnovers.groupby("q")["turnover"].agg(["mean", "std", "count"]).reset_index().to_csv(output/"turnover-summary.csv", index=False)
    durable_json(output/"k2.json", cleaned(dict(passed=all(c["passed"] for c in checks), checks=checks)))
    durable_json(output/"k3-samples.json", dict(scope="three-sample-days-only", days=chain,
        max_chain_error=max((c["max_chain_error"] for c in chain), default=None), full_175_day_check_complete=False))
    result = cleaned(dict(**identity, revision=revision, started_at=started_at,
        ended_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), eligible_stock_days=sum(d["eligible"] for d in day_audit),
        days=len(days)-1, blocked_stock_days=len(gaps), gaps=gaps, daily=day_audit,
        K2_passed=all(c["passed"] for c in checks), source_inputs=inputs,
        wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu,
        decision_required="D3 has no valuation rule for missing next-day prices with suspension=false" if gaps else None))
    durable_json(output/"input-audit.json", result)
    return result
