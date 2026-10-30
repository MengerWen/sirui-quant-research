"""分钟价格表与任意截面打分的每笔收益评估。"""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np
import pandas as pd
from scipy.stats import rankdata


EXIT_TIMES = ("09:40", "09:45", "09:50", "09:55", "10:00", "10:05", "10:15", "10:35",
              "11:05", "11:29", "13:00", "13:30", "14:00", "14:30", "14:56", "close")
QUANTILES = (.01, .02, .05, .10, .20, .30, .50)
GROUP_TIMES = ("09:45", "10:05", "10:35", "close")


def holding_minutes(clock: str) -> int:
    if clock == "close":
        return 235
    hour, minute = map(int, clock.split(":"))
    total = hour * 60 + minute
    return total - 575 - (90 if total >= 780 else 0)


def minute_frame(bars: pd.DataFrame, *, alignment: str = "end") -> pd.DataFrame:
    if alignment not in {"end", "start"}:
        raise ValueError("alignment must be end or start")
    work = bars.copy()
    if "code" not in work:
        work["code"] = work["rq_code"].astype(str).str.split(".").str[0]
    work["code"] = work["code"].astype(str).str.zfill(6)
    work["timestamp"] = pd.to_datetime(work["timestamp"])
    if work["timestamp"].dt.tz is not None:
        work["timestamp"] = work["timestamp"].dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    if work.duplicated(["code", "timestamp"]).any():
        raise ValueError("duplicate stock minute")
    if work["timestamp"].dt.normalize().nunique() != 1:
        raise ValueError("minute_frame requires exactly one trading date")
    work["minute_start"] = work["timestamp"] - pd.Timedelta(minutes=int(alignment == "end"))
    work["traded"] = (np.isfinite(work["volume"]) & work["volume"].gt(0) &
                      np.isfinite(work["total_turnover"]) & work["total_turnover"].gt(0))
    work["vwap"] = (work["total_turnover"] / work["volume"]).where(work["traded"])
    return work.sort_values(["code", "minute_start"]).reset_index(drop=True)


def build_exit_prices(bars: pd.DataFrame, *, codes: Sequence[str] | None = None,
                      alignment: str = "end", exits: Sequence[str] = EXIT_TIMES) -> pd.DataFrame:
    """每股一行；回退只能取同日、出场分钟之前的有成交收盘价。"""
    work = minute_frame(bars, alignment=alignment)
    day = work["timestamp"].iloc[0].normalize()
    universe = pd.Index(sorted(set(codes if codes is not None else work["code"])), name="code")
    entry = work.loc[work["minute_start"].eq(day + pd.Timedelta(hours=9, minutes=35))].set_index("code")
    result = pd.DataFrame(index=universe)
    result["date"] = day.date().isoformat()
    result["entry_price"] = entry["vwap"].reindex(universe)
    valid_close = work["traded"] & np.isfinite(work["close"]) & work["close"].gt(0)
    for clock in exits:
        if clock == "close":
            exact = work.loc[work["timestamp"].eq(day + pd.Timedelta(hours=15))].set_index("code")
            prices = exact["close"].where(exact["traded"]).reindex(universe)
            cutoff = day + pd.Timedelta(hours=15)
            prior = work.loc[valid_close & work["timestamp"].lt(cutoff)]
        else:
            cutoff = day + pd.Timedelta(hours=int(clock[:2]), minutes=int(clock[3:]))
            exact = work.loc[work["minute_start"].eq(cutoff)].set_index("code")
            prices = exact["vwap"].reindex(universe)
            prior = work.loc[valid_close & work["minute_start"].lt(cutoff)]
        previous = prior.groupby("code", sort=False).tail(1).set_index("code")["close"].reindex(universe)
        result[f"fallback_{clock}"] = prices.isna() & previous.notna()
        result[f"price_{clock}"] = prices.fillna(previous)
    return result.reset_index()


def audit_minute_bars(bars: pd.DataFrame, *, expected_codes: Sequence[str],
                      alignment: str = "end") -> tuple[dict, pd.DataFrame]:
    work = minute_frame(bars, alignment=alignment)
    counts = work.groupby("code").size().reindex(list(expected_codes), fill_value=0)
    price_audit, _, _ = minute_price_diagnostics(work)
    starts = work["minute_start"].dt.hour * 60 + work["minute_start"].dt.minute
    expected_grid = set(range(570, 690)) | set(range(780, 900))
    off_grid = int((~starts.isin(expected_grid)).sum())
    anomalies = counts[counts.ne(240)].rename("bars").reset_index().rename(columns={"index": "code"})
    return {
        "rows": len(work), "expected_codes": len(expected_codes), "observed_codes": work["code"].nunique(),
        "zero_bar_codes": int(counts.eq(0).sum()), "incomplete_codes": int(counts.between(1, 239).sum()),
        "overfull_codes": int(counts.gt(240).sum()), **price_audit, "off_grid_bars": off_grid,
        "first_timestamp": str(work["timestamp"].min()), "last_timestamp": str(work["timestamp"].max()),
    }, anomalies


def minute_price_diagnostics(bars: pd.DataFrame) -> tuple[dict, pd.DataFrame, np.ndarray]:
    """价格越界仅作诊断；单位检查识别相对报价的系统性数量级错误。"""
    volume, amount, low, high, close = (bars[c].to_numpy(dtype=float) for c in
                                      ("volume", "total_turnover", "low", "high", "close"))
    traded = np.isfinite(volume) & (volume > 0) & np.isfinite(amount) & (amount > 0)
    vwap = np.full(len(bars), np.nan)
    np.divide(amount, volume, out=vwap, where=traded)
    below = traded & (vwap < low * (1 - 1e-4) - 1e-8)
    above = traded & (vwap > high * (1 + 1e-4) + 1e-8)
    invalid_close = traded & (~np.isfinite(close) | (close <= 0))
    bad = below | above
    ratios = vwap[traded & ~invalid_close] / close[traded & ~invalid_close]
    median_ratio = float(np.median(ratios)) if len(ratios) else math.nan
    # 元/分、股/手错误至少为 100 倍；两侧数量级的几何中点为 0.1 和 10。
    passed_units = bool(.1 < median_ratio < 10 and not invalid_close.any())
    stamps = pd.to_datetime(bars["timestamp"])
    minutes = (stamps.dt.hour * 60 + stamps.dt.minute).to_numpy()
    counts = {"bars": np.bincount(minutes, minlength=1440),
              "traded_bars": np.bincount(minutes[traded], minlength=1440),
              "out_of_range_bars": np.bincount(minutes[bad], minlength=1440),
              "below_low_bars": np.bincount(minutes[below], minlength=1440),
              "above_high_bars": np.bincount(minutes[above], minlength=1440)}
    by_clock = pd.DataFrame(counts).rename_axis("clock_minute").reset_index()
    by_clock = by_clock.loc[by_clock["bars"].gt(0)].copy()
    gaps = np.maximum((low[bad] - vwap[bad]) / low[bad],
                      (vwap[bad] - high[bad]) / high[bad]) * 1e4
    result = dict(traded_bars=int(traded.sum()), out_of_price_range_bars=int(bad.sum()),
                  invalid_traded_close_bars=int(invalid_close.sum()),
                  vwap_close_median_ratio=median_ratio, passed_units=passed_units)
    return result, by_clock, gaps


def eligible_panel(panel: pd.DataFrame) -> pd.DataFrame:
    required = {"date", "code", "score", "rank_base", "entry_valid", "no_long", "no_short"}
    if not required.issubset(panel):
        raise ValueError(f"missing score panel fields: {sorted(required - set(panel))}")
    work = panel.copy()
    work["date"] = pd.to_datetime(work["date"]).dt.strftime("%Y-%m-%d")
    work["code"] = work["code"].astype(str).str.zfill(6)
    if work.duplicated(["date", "code"]).any():
        raise ValueError("duplicate score panel keys")
    for name in ("rank_base", "entry_valid", "no_long", "no_short"):
        if work[name].isna().any() or not work[name].isin([True, False]).all():
            raise ValueError(f"invalid boolean flag: {name}")
    work = work.loc[work["rank_base"] & work["entry_valid"]].copy()
    if not np.isfinite(work["score"]).all():
        raise ValueError("eligible scores must be finite")
    return work


def tail_metrics(frame: pd.DataFrame, *, quantile: float,
                 return_column: str = "return", baseline: float | None = None) -> dict:
    """排序、取固定数量、方向剔除、集合内均值；不补选。"""
    if not 0 < quantile <= .5 or frame.empty:
        raise ValueError("nonempty cross-section and 0 < q <= .5 required")
    ordered = frame.sort_values(["score", "code"], ascending=[False, True], kind="stable")
    if not np.isfinite(ordered[return_column]).all():
        raise ValueError("every eligible stock needs a finite exit valuation")
    k = math.ceil(quantile * len(ordered))
    long = ordered.iloc[:k].loc[lambda x: ~x["no_long"]]
    short = ordered.iloc[-k:].loc[lambda x: ~x["no_short"]]
    market = float(ordered[return_column].mean()) if baseline is None else float(baseline)
    l = float(long[return_column].mean()) if len(long) else math.nan
    s = -float(short[return_column].mean()) if len(short) else math.nan
    le, se = l - market, s + market
    values = ordered[return_column].to_numpy(dtype=float)
    score = ordered["score"].to_numpy(dtype=float)
    ic = (float(np.corrcoef(rankdata(score), rankdata(values))[0, 1])
          if len(score) > 1 and np.ptp(score) > 0 and np.ptp(values) > 0 else math.nan)
    return dict(q=quantile, N=len(ordered), selected_each=k, long_trades=len(long), short_trades=len(short),
                L=l, S=s, A=(l + s) / 2, spread=l + s,
                L_excess=le, S_excess=se, A_excess=(le + se) / 2, spread_excess=le + se,
                market_return=market, IC=ic, sigma=float(np.std(values, ddof=1)) if len(values) > 1 else math.nan)


def evaluate_day(panel: pd.DataFrame, prices: pd.DataFrame, *, quantiles: Sequence[float] = QUANTILES,
                 exits: Sequence[str] = EXIT_TIMES) -> tuple[pd.DataFrame, dict, pd.DataFrame]:
    universe = eligible_panel(panel)
    work = universe.merge(prices, on=["date", "code"], how="left", validate="one_to_one")
    missing = ~np.isfinite(work["entry_price"]) | work["entry_price"].le(0)
    diagnostics = dict(signal_eligible=len(work), missing_entry=int(missing.sum()))
    work = work.loc[~missing].copy()
    if work.empty:
        raise ValueError("no minute-priced eligible stock")
    rows = []
    for clock in exits:
        work["return"] = work[f"price_{clock}"] / work["entry_price"] - 1
        for q in quantiles:
            rows.append(dict(date=work["date"].iloc[0], exit=clock, minutes=holding_minutes(clock),
                             fallback_count=int(work[f"fallback_{clock}"].sum()),
                             **tail_metrics(work, quantile=q)))
    return pd.DataFrame(rows), diagnostics, work.drop(columns=["return"])


def summarize_daily(daily: pd.DataFrame, *, keys: Sequence[str] = ("exit", "minutes", "q"),
                    metrics: Sequence[str] | None = None) -> pd.DataFrame:
    rows = []
    if metrics is None:
        metrics = ("L", "S", "A", "spread", "L_excess", "S_excess", "A_excess", "spread_excess", "IC", "sigma")
    for group_key, group in daily.groupby(list(keys), dropna=False, sort=True):
        group_key = group_key if isinstance(group_key, tuple) else (group_key,)
        base = dict(zip(keys, group_key))
        for metric in metrics:
            values = group[metric].dropna().to_numpy(dtype=float)
            n = len(values)
            mean = float(np.mean(values)) if n else math.nan
            std = float(np.std(values, ddof=1)) if n > 1 else math.nan
            scale = 1 if metric == "IC" else 1e4
            rows.append(dict(**base, metric=metric, mean=mean * scale, std=std * scale,
                             t=mean / std * math.sqrt(n) if std > 0 else math.nan,
                             positive_fraction=float(np.mean(values > 0)) if n else math.nan,
                             days=n, long_trades=int(group["long_trades"].sum()),
                             short_trades=int(group["short_trades"].sum())))
    return pd.DataFrame(rows)


def terciles(values: pd.Series, tie_keys: pd.Series) -> pd.Series:
    """有限值按数值、稳定身份排序分三档，缺失单列。"""
    work = pd.DataFrame({"value": values, "tie": tie_keys}, index=values.index)
    work = work.loc[np.isfinite(work["value"])].sort_values(["value", "tie"], kind="stable")
    out = pd.Series(pd.NA, index=values.index, dtype="Int64")
    for group, positions in enumerate(np.array_split(np.arange(len(work)), 3), start=1):
        out.loc[work.index[positions]] = group
    return out


def stock_daily_features(reference: pd.DataFrame, caps: pd.DataFrame,
                         calendar: Sequence[str]) -> pd.DataFrame:
    ref = reference.copy()
    ref["code"] = ref["rq_code"].str.split(".").str[0]
    ref["date"] = pd.to_datetime(ref["date"]).dt.strftime("%Y-%m-%d")
    if ref.duplicated(["date", "code"]).any():
        raise ValueError("duplicate daily reference")
    grid = pd.MultiIndex.from_product([sorted(ref["code"].unique()), list(calendar)], names=["code", "date"])
    ref = ref.set_index(["code", "date"]).reindex(grid).reset_index()
    ref["daily_return"] = ref["close"] / ref["prev_close"] - 1
    groups = ref.groupby("code", sort=False)
    ref["previous_return"] = groups["daily_return"].shift(1)
    ref["previous_turnover"] = groups["total_turnover"].shift(1)
    ref["adv20"] = groups["total_turnover"].transform(lambda x: x.shift(1).rolling(20, min_periods=20).mean())
    ref["previous_adv20"] = groups["total_turnover"].transform(lambda x: x.shift(2).rolling(20, min_periods=20).mean())
    cap = caps.copy()
    cap["code"] = cap["rq_code"].str.split(".").str[0]
    cap["date"] = pd.to_datetime(cap["date"]).dt.strftime("%Y-%m-%d")
    ref = ref.merge(cap[["date", "code", "circulating_market_cap"]], on=["date", "code"], how="left", validate="one_to_one")
    ref["previous_cap"] = ref.groupby("code")["circulating_market_cap"].shift(1)
    ref["opening_gap"] = ref["open"] / ref["prev_close"] - 1
    return ref


def opening_stock_features(bars: pd.DataFrame, *, alignment: str) -> pd.DataFrame:
    work = minute_frame(bars, alignment=alignment)
    minute = work["minute_start"].dt.hour * 60 + work["minute_start"].dt.minute
    opening = work.loc[minute.ge(570) & minute.lt(575) & work["traded"]]
    amounts = opening.groupby("code")["total_turnover"].sum().rename("opening_turnover")
    last = opening.groupby("code").tail(1).set_index("code")["close"].rename("opening_last")
    first = opening.groupby("code").head(1).set_index("code")["open"].rename("opening_first")
    return pd.concat([amounts, last, first], axis=1).reset_index()


def prior_market_turnover_ratio(turnover: pd.DataFrame, *, trade_date: str, codes: Sequence[str]) -> float:
    """固定当日股票池，先逐日合计，再取前一日与更早二十日的比值。"""
    history = turnover.loc[turnover.index < trade_date, list(codes)].tail(21)
    if len(history) != 21:
        return math.nan
    totals = history.sum(axis=1, min_count=1)
    if totals.isna().any():
        return math.nan
    denominator = float(totals.iloc[:-1].mean())
    return float(totals.iloc[-1] / denominator) if denominator > 0 else math.nan


def opening_market_quotes(bars: pd.DataFrame) -> pd.DataFrame:
    """指数是报价序列；开收盘报价的可用性不依赖成交量额。"""
    if bars.empty:
        return pd.DataFrame(columns=["code", "opening_first", "opening_last"])
    work = minute_frame(bars, alignment="end")
    minute = work["minute_start"].dt.hour * 60 + work["minute_start"].dt.minute
    opening = work.loc[minute.ge(570) & minute.lt(575)]
    first = opening.groupby("code", sort=False).head(1).set_index("code")["open"].rename("opening_first")
    last = opening.loc[np.isfinite(opening["close"]) & opening["close"].gt(0)].groupby(
        "code", sort=False).tail(1).set_index("code")["close"].rename("opening_last")
    first = first.where(np.isfinite(first) & first.gt(0))
    return pd.concat([first, last], axis=1).reset_index()


OVERNIGHT_EXITS = ("same_close", "next_open", "next_09:35", "next_10:00", "next_11:29", "next_close")


def overnight_universe(panel: pd.DataFrame, actions: dict | None = None) -> pd.DataFrame:
    """D12①的已公告退市股票日不进入隔日排序池。"""
    actions = actions or {}
    if any(rule not in (1, 2) for rule in actions.values()):
        raise ValueError("D12 actions must be rule 1 or 2")
    excluded = {code for code, rule in actions.items() if rule == 1}
    return panel.loc[~panel["code"].isin(excluded)].copy()


def overnight_prices(current: pd.DataFrame, following: pd.DataFrame, reference: pd.DataFrame,
                     bars: pd.DataFrame, *, next_date: str, d12_actions: dict | None = None) -> pd.DataFrame:
    """配对相邻交易日；全天停牌按进场日收盘估值，其余缺价不静默剔除。"""
    day = str(current["date"].iloc[0])
    if next_date <= day or set(following["date"].astype(str)) != {next_date}:
        raise ValueError("following prices must belong to the next trading date")
    result = overnight_universe(current, d12_actions)[["date", "code", "entry_price", "price_close", "fallback_close"]].copy()
    result = result.rename(columns={"price_close": "price_same_close", "fallback_close": "fallback_same_close"})
    ref = reference.copy()
    if "code" not in ref:
        ref["code"] = ref["rq_code"].str.split(".").str[0]
    ref = ref.loc[ref["date"].astype(str).eq(next_date)].set_index("code")
    if ref.index.has_duplicates:
        raise ValueError("duplicate next-day reference")
    ref = ref.reindex(result["code"])
    if ref["is_suspended"].isna().any():
        raise ValueError("unknown next-day suspension status")
    result["next_date"] = next_date
    result["nontrading_gap"] = (pd.Timestamp(next_date) - pd.Timestamp(day)).days > 1
    result["suspended"] = ref["is_suspended"].to_numpy(dtype=bool)
    result["no_t1_quote"] = result["code"].isin({c for c, rule in (d12_actions or {}).items() if rule == 2})
    result["price_next_open"] = ref["open"].to_numpy(dtype=float)
    result["fallback_next_open"] = False
    follow = following.set_index("code").reindex(result["code"])
    for clock in ("09:35", "10:00", "11:29", "close"):
        result[f"price_next_{clock}"] = follow[f"price_{clock}"].to_numpy()
        result[f"fallback_next_{clock}"] = follow[f"fallback_{clock}"].fillna(False).to_numpy(dtype=bool)
    for clock in OVERNIGHT_EXITS[1:]:
        carried = result["suspended"] | result["no_t1_quote"]
        result.loc[carried, f"price_{clock}"] = result.loc[carried, "price_same_close"]
        result.loc[carried, f"fallback_{clock}"] = False
    work = minute_frame(bars)
    limit = ref["limit_down"].to_numpy(dtype=float) if "limit_down" in ref else np.full(len(ref), np.nan)
    result["limit_down"] = limit
    known = np.isfinite(limit) & (limit > 0) & ~(result["suspended"] | result["no_t1_quote"]).to_numpy()
    for clock in OVERNIGHT_EXITS:
        result[f"stuck_{clock}"] = False
    result["stuck_next_open"] = known & np.isclose(result["price_next_open"], limit, rtol=0, atol=1e-8)
    for clock in ("09:35", "10:00", "11:29", "close"):
        stamp = pd.Timestamp(next_date + (" 15:00" if clock == "close" else " " + clock))
        if clock != "close":
            stamp += pd.Timedelta(minutes=1)
        exact = work.loc[work["timestamp"].eq(stamp)].set_index("code").reindex(result["code"])
        result[f"stuck_next_{clock}"] = (known & np.isclose(exact["high"], limit, rtol=0, atol=1e-8)
                                         & np.isclose(exact["low"], limit, rtol=0, atol=1e-8))
    return result


def overnight_day(panel: pd.DataFrame, prices: pd.DataFrame, index_returns: dict, *,
                  previous_longs: dict | None = None, quantiles=QUANTILES,
                  accepted_close: pd.DataFrame | None = None):
    """沿用当日股票池与排序；分段及标记在同一个多头集合上归约。"""
    work = eligible_panel(panel).merge(prices, on=["date", "code"], how="left", validate="one_to_one")
    missing = ~np.isfinite(work["entry_price"]) | work["entry_price"].le(0)
    work = work.loc[~missing].copy()
    for clock in OVERNIGHT_EXITS:
        if not (np.isfinite(work[f"price_{clock}"]) & work[f"price_{clock}"].gt(0)).all():
            codes = work.loc[~np.isfinite(work[f"price_{clock}"]) | work[f"price_{clock}"].le(0), "code"].tolist()
            raise ValueError(f"missing overnight exit valuation: {clock}, codes={codes[:10]}; registered valuation decision required")
    ordered = work.sort_values(["score", "code"], ascending=[False, True], kind="stable")
    selections, rows, max_error = {}, [], 0.
    for q in quantiles:
        long = ordered.iloc[:math.ceil(q * len(ordered))].loc[lambda x: ~x["no_long"]]
        selections[q] = set(long["code"])
        turnover = (len(selections[q] - previous_longs[q]) / len(long)
                    if previous_longs is not None and len(long) else math.nan)
        for clock in OVERNIGHT_EXITS:
            values = work.assign(**{"return": work[f"price_{clock}"] / work["entry_price"] - 1})
            selected_return = long[f"price_{clock}"] / long["entry_price"] - 1
            first = long["price_same_close"] / long["entry_price"] - 1
            overnight = long["price_next_open"] / long["price_same_close"] - 1
            last = long[f"price_{clock}"] / long["price_next_open"] - 1
            if clock == "same_close":
                overnight, last = overnight * 0, last * 0
            error = float(np.max(np.abs((1 + first) * (1 + overnight) * (1 + last) - 1 - selected_return))) if len(long) else 0.
            # K3 覆盖整个股票池，包括没有入选多头的股票。
            all_first = work["price_same_close"] / work["entry_price"]
            all_overnight = work["price_next_open"] / work["price_same_close"]
            all_last = work[f"price_{clock}"] / work["price_next_open"]
            all_error = (all_first * all_overnight * all_last - work[f"price_{clock}"] / work["entry_price"]).abs().max()
            max_error = max(max_error, error, float(all_error))
            flags = {}
            for name, mask in (("suspended", long["suspended"] & (clock != "same_close")),
                               ("no_t1_quote", long["no_t1_quote"] & (clock != "same_close")),
                               ("stuck", long[f"stuck_{clock}"]), ("fallback", long[f"fallback_{clock}"])):
                flags.update({f"{name}_count": int(mask.sum()), f"{name}_fraction": float(mask.mean()),
                              f"{name}_return": float(selected_return.loc[mask].mean())})
            metrics = (accepted_close.loc[accepted_close["q"].eq(q)].iloc[0].to_dict()
                       if clock == "same_close" and accepted_close is not None else tail_metrics(values, quantile=q))
            metric_keys = ("q", "N", "selected_each", "long_trades", "short_trades", "L", "S", "A", "spread",
                           "L_excess", "S_excess", "A_excess", "spread_excess", "market_return", "IC", "sigma")
            rows.append(dict(date=str(work["date"].iloc[0]), next_date=str(work["next_date"].iloc[0]),
                exit=clock, nontrading_gap=bool(work["nontrading_gap"].iloc[0]),
                **{key:metrics[key] for key in metric_keys},
                L_index_excess=(metrics["L_index_excess"] if clock == "same_close" and "L_index_excess" in metrics
                                else float(selected_return.mean()) - index_returns[clock]),
                index_return=index_returns[clock], segment_day=float(first.mean()), segment_overnight=float(overnight.mean()),
                segment_next=float(last.mean()), turnover=turnover, **flags))
    return pd.DataFrame(rows), selections, dict(missing_entry=int(missing.sum()), max_chain_error=max_error)


def summarize_overnight(daily: pd.DataFrame, *, keys=("exit", "q")) -> pd.DataFrame:
    base = summarize_daily(daily, keys=keys)
    extra = ("L_index_excess", "segment_day", "segment_overnight", "segment_next", "turnover",
             "suspended_fraction", "stuck_fraction", "fallback_fraction", "suspended_return", "stuck_return", "fallback_return",
             "no_t1_quote_fraction", "no_t1_quote_return")
    rows = []
    for key, group in daily.groupby(list(keys), dropna=False, sort=True):
        key = key if isinstance(key, tuple) else (key,)
        for metric in extra:
            values = group[metric].dropna().to_numpy(dtype=float)
            n = len(values)
            mean = float(np.mean(values)) if n else math.nan
            std = float(np.std(values, ddof=1)) if n > 1 else math.nan
            scale = 1 if metric == "turnover" or metric.endswith("_fraction") else 1e4
            rows.append(dict(zip(keys, key), metric=metric, mean=mean * scale, std=std * scale,
                t=mean / std * math.sqrt(n) if std > 0 else math.nan,
                positive_fraction=float(np.mean(values > 0)) if n else math.nan, days=n,
                long_trades=int(group["long_trades"].sum()), short_trades=int(group["short_trades"].sum())))
    return pd.concat([base, pd.DataFrame(rows)], ignore_index=True)


def grouped_day(panel: pd.DataFrame, prices: pd.DataFrame, features: pd.DataFrame, *,
                quantiles: Sequence[float] = (.1, .2)) -> tuple[pd.DataFrame, dict, dict]:
    _, diagnostics, priced = evaluate_day(panel, prices)
    work = priced.merge(features, on=["date", "code"], how="left", validate="one_to_one")
    work["opening_fraction"] = work["opening_turnover"] / work["adv20"]
    groups = {"C1": "previous_cap", "C3": "previous_return", "C4": "opening_gap", "C5": "opening_fraction"}
    for label, column in groups.items():
        work[label] = terciles(work[column], work["code"])
    work["C2"] = np.where(work["code"].str.startswith("00"), "main", "growth")
    rows = []
    missing = {label: int(work[label].isna().sum()) for label in (*groups, "C2")}
    for clock in GROUP_TIMES:
        work["return"] = work[f"price_{clock}"] / work["entry_price"] - 1
        market = float(work["return"].mean())
        for label in (*groups, "C2"):
            for group, part in work.groupby(label, dropna=True, sort=True):
                for q in quantiles:
                    rows.append(dict(date=work["date"].iloc[0], exit=clock, minutes=holding_minutes(clock),
                                     grouping=label, group=str(group), **tail_metrics(part, quantile=q, baseline=market)))
    state = {"M1": float((work["opening_last"] / work["prev_close"] - 1).mean()),
             "M4": float(work["score"].std(ddof=1)), "M6": float(work["previous_return"].mean())}
    return pd.DataFrame(rows), state, {**diagnostics, "missing_groups": missing}
