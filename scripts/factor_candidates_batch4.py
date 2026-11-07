"""Causal daily reductions for the frozen round 20 candidate contracts."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from algobench.factor_candidates_batch1a import history_z, industry_relative
from factor_candidates_batch3a import auction_valid, bbo, canonical_page
from sirui_trading_window import calendar as holiday_calendar, is_trading_day

SYMBOLS = {"IH": "000016.XSHG", "IF": "000300.XSHG", "IC": "000905.XSHG", "IM": "000852.XSHG"}
BASIS = ("VAR-BASIS-IM-001-01", "VAR-BASIS-IM-001-03")
LEAD = tuple(f"VAR-BASIS-LEAD-002-{i:02}" for i in range(1, 5))
ABSORB = tuple(f"VAR-MARKET-ABSORB-001-{i:02}" for i in range(1, 4))
GAP = tuple(f"VAR-GAP-REJECTION-001-{i:02}" for i in (1, 3, 5))
VOL = tuple(f"VAR-VOL-LIMITROOM-001-{i:02}" for i in (3, 4))
INSTABILITY = tuple(f"VAR-AUCTION-INSTABILITY-001-{i:02}" for i in range(1, 6))
NO_LIMIT = "无涨跌幅限制"
LIMITED = ("5%", "10%", "20%", "其他有限制")
LIMIT_CLASSES = (*LIMITED, NO_LIMIT, "未知", "缺失")
VALUE_COLUMNS = (*GAP, *VOL, *INSTABILITY)
KEYS = ["date", "code"]
PRIMITIVES = ["auction", "midpoint", "book_reason", "unknown_arrival_frames",
              "grid_coverage", "tail_coverage", "longest_gap_seconds",
              "wiggle_bp", "variation_bp", "flips", "tail_std_bp"]


def extend_calendar(days, expiry):
    """Use the signed trading dates, then only years covered by the holiday file."""
    if not days or sorted(set(days)) != list(days):
        raise ValueError("signed trading calendar must be strictly increasing")
    end = date.fromisoformat(expiry)
    current = date.fromisoformat(days[-1]) + timedelta(days=1)
    result = list(days)
    while current <= end:
        if str(current.year) not in holiday_calendar():
            raise ValueError(f"expiry outside official holiday calendar: {expiry}")
        if is_trading_day(current):
            result.append(current.isoformat())
        current += timedelta(days=1)
    return result


def minute_endpoints(frame, day):
    columns = ["rq_code", "open_0931", "volume_0931", "close_0935", "volume_0935"]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    stamps = pd.to_datetime(frame["timestamp"], format="ISO8601")
    opening = stamps.eq(pd.Timestamp(f"{day} 09:31"))
    ending = stamps.eq(pd.Timestamp(f"{day} 09:35"))
    first = frame.loc[opening, ["rq_code", "open", "volume"]].set_axis(columns[:3], axis=1)
    last = frame.loc[ending, ["rq_code", "close", "volume"]].set_axis([columns[0], *columns[3:]], axis=1)
    return first.merge(last, on="rq_code", how="outer", validate="one_to_one")


def absorb_day(qualified_codes, endpoints):
    """The previous-day pool sets N before any same-day minute is observed."""
    if len(set(qualified_codes)) != len(qualified_codes):
        raise ValueError("duplicate T−1 qualified stock")
    current = endpoints.set_index("rq_code").reindex(qualified_codes)
    prices = current[["open_0931", "close_0935"]].to_numpy(float)
    volume = current["volume_0931"].to_numpy(float)
    good = np.isfinite(prices).all(axis=1) & (prices > 0).all(axis=1)
    good &= np.isfinite(volume) & (volume > 0)
    n, total = int(good.sum()), len(current)
    if not total or n * 10 < total * 9:
        return np.nan, n, total
    return float(np.median(np.log(prices[good, 1] / prices[good, 0])) * 10_000), n, total


def market_primitives(pairs, absorb):
    """One row per day with synchronized endpoints for the actual contract."""
    row = {column: np.nan for column in (BASIS[0], *LEAD, ABSORB[0])}
    if set(pairs) != set(SYMBOLS):
        raise ValueError("all four futures pair identities are required")
    for (symbol, column) in zip(SYMBOLS, LEAD):
        f_open, f_close, s_open, s_close, remaining_days = pairs[symbol]
        closes = np.asarray([f_close, s_close], dtype=float)
        opens = np.asarray([f_open, s_open], dtype=float)
        if not (np.isfinite(closes).all() and (closes > 0).all()):
            continue
        if symbol == "IM" and remaining_days > 0:
            row[BASIS[0]] = 100 * ((f_close - s_close) / s_close) * 365 / remaining_days
        if np.isfinite(opens).all() and (opens > 0).all():
            row[column] = 10_000 * (f_close / f_open - s_close / s_open)
    row[ABSORB[0]], row["n"], row["N"] = absorb
    return row


def market_history(rows, days):
    f = rows.set_index("date", verify_integrity=True).reindex(days)
    f[BASIS[1]] = history_z(f[BASIS[0]])
    f[ABSORB[1]] = history_z(f[ABSORB[0]])
    f[ABSORB[2]] = f[ABSORB[0]] - f[ABSORB[0]].shift().rolling(20, min_periods=15).median()
    return f.reset_index(names="date")


def instability_arrays(stamps, prices, start, end, *, keep_path=False):
    targets = start + np.arange(60, dtype=np.int64) * 5_000_000_000
    previous = np.searchsorted(stamps, targets, side="left") - 1
    good = previous >= 0
    sampled = np.full(60, np.nan)
    sampled[good] = prices[previous[good]]
    tail = sampled[-12:][good[-12:]]
    boundaries = np.r_[start, stamps[stamps >= start], end]
    longest = float(np.diff(boundaries).max() / 1e9)
    result = dict(grid_coverage=int(good.sum()), tail_coverage=len(tail),
                  longest_gap_seconds=longest, wiggle_bp=np.nan, variation_bp=np.nan,
                  flips=np.nan, tail_std_bp=np.nan)
    if keep_path:
        result["grid_path"] = sampled
    if good.sum() >= 48:
        values = sampled[good]
        changes = np.diff(values)
        total = np.abs(changes).sum()
        nonzero = np.sign(changes[changes != 0])
        result.update(wiggle_bp=(total - abs(values[-1] - values[0])) / values[0] * 10_000,
                      variation_bp=total / values[0] * 10_000,
                      flips=int((nonzero[1:] != nonzero[:-1]).sum()))
    if len(tail) >= 10:
        result["tail_std_bp"] = float(np.std(np.log(tail), ddof=1) * 10_000)
    return result


def instability_grid(frames, day):
    """Match the most recent valid strictly prior same-day reference at each slot."""
    first, last = pd.Timestamp(f"{day} 09:15"), pd.Timestamp(f"{day} 09:25")
    valid = frames["source_event_time"].ge(first) & frames["source_event_time"].lt(last)
    f = frames.loc[valid & auction_valid(frames) & np.isfinite(frames["bid_price_1"])]
    return instability_arrays(f.source_event_time.to_numpy(dtype="datetime64[ns]").view("int64"),
                              f.bid_price_1.to_numpy(float), pd.Timestamp(f"{day} 09:20").value, last.value)


def gap_book(frames, day, *, receive_column="arrival_time"):
    """Reduce GAP endpoints only from frames with attested arrival by cutoff."""
    cutoff = pd.Timestamp(f"{day} 09:35")
    time = frames["source_event_time"]
    match_window = time.ge(pd.Timestamp(f"{day} 09:25")) & time.lt(pd.Timestamp(f"{day} 09:30"))
    book_window = time.ge(cutoff - pd.Timedelta(seconds=15)) & time.lt(cutoff)
    needed = frames.loc[match_window | book_window].copy()
    arrived = needed[receive_column].notna()
    unknown = int((~arrived).sum())
    needed = needed.loc[arrived & needed[receive_column].lt(cutoff)]
    needed = canonical_page(needed, day)
    time = needed["source_event_time"]
    actual = needed.loc[time.ge(pd.Timestamp(f"{day} 09:25")) & time.lt(pd.Timestamp(f"{day} 09:30"))]
    actual = actual.loc[np.isfinite(actual.total_volume) & actual.total_volume.gt(0)]
    if actual[["open_price", "total_volume"]].nunique(dropna=False).gt(1).any():
        raise ValueError("inconsistent pre-continuous opening match state")
    auction = np.nan
    if len(actual) and np.isfinite(actual["open_price"].iloc[-1]) and actual["open_price"].iloc[-1] > 0:
        auction = float(actual["open_price"].iloc[-1])
    recent = needed.loc[time.ge(cutoff - pd.Timedelta(seconds=15))]
    valid, bid, ask, _, _ = bbo(recent)
    two_sided = recent.loc[valid & bid & ask]
    if unknown:
        return auction, np.nan, "unknown_arrival", unknown
    if len(two_sided):
        last = two_sided.iloc[-1]
        return auction, float((last.bid_price_1 + last.ask_price_1) / 2), "valid", 0
    if (valid & (bid ^ ask)).any():
        return auction, np.nan, "one_sided", 0
    if len(recent):
        return auction, np.nan, "invalid_book", 0
    prior = needed.loc[time.lt(cutoff - pd.Timedelta(seconds=15))]
    valid, bid, ask, _, _ = bbo(prior)
    reason = "stale_observed_book" if (valid & bid & ask).any() else "no_fresh_frame"
    return auction, np.nan, reason, 0


def gap_state(frame):
    auction, reference, midpoint = (frame[c].to_numpy(float) for c in ("auction", "prev_close", "midpoint"))
    book = frame["book_reason"].fillna("no_fresh_frame").to_numpy(object)
    auction_ok = np.isfinite(auction) & (auction > 0)
    reference_ok = np.isfinite(reference) & (reference > 0)
    midpoint_ok = np.isfinite(midpoint) & (midpoint > 0)
    reason = np.select(
        [book == "unknown_arrival", ~auction_ok, ~reference_ok, ~midpoint_ok],
        ["unknown_arrival", "no_auction_trade", "invalid_reference", book],
        default="valid",
    )
    difference = auction - reference
    gap = (np.abs(difference) > .02) & ~np.isclose(np.abs(difference), .02, rtol=0, atol=1e-10)
    state = np.select([gap & (difference < 0) & (midpoint >= reference),
                       gap & (difference > 0) & (midpoint <= reference)], [1., -1.], default=0.)
    return pd.Series(np.where(reason == "valid", state, np.nan), index=frame.index), reason


class LimitPriceConflict(ValueError):
    """The minute print and signed bounds disagree for a limited stock-day."""


def limit_room(frame):
    status = frame["ruleset"].astype("string").fillna("缺失")
    if not status.isin(LIMIT_CLASSES).all():
        raise ValueError("unsigned RULESET-06 category")
    price, volume, lower, upper = (frame[c].to_numpy(float) for c in
                                   ("close_0935", "volume_0935", "limit_down", "limit_up"))
    observable = (status.isin(LIMITED).to_numpy() & np.isfinite(price) & (price > 0)
                  & np.isfinite(volume) & (volume > 0) & np.isfinite(lower)
                  & np.isfinite(upper) & (lower > 0) & (upper >= lower))
    outside = observable & ((price < lower) | (price > upper))
    if outside.any():
        raise LimitPriceConflict(f"minute close outside signed limits: {frame.loc[outside, KEYS].head().to_dict('records')}")
    denominator = np.where(observable, price, np.nan)
    return 10_000 * (upper / denominator - 1), 10_000 * (1 - lower / denominator)


def stock_history(stock, days):
    """Compute histories on the public calendar, including slots with no value."""
    stock = stock.sort_values(["code", "date"]).reset_index(drop=True)
    all_history = []
    for _, group in stock.groupby("code", sort=False):
        indexed = group.set_index("date", verify_integrity=True)
        f = indexed.reindex(days)
        valid = f["variation_bp"].dropna()
        baseline = valid.shift().rolling(20, min_periods=20).median().reindex(days).ffill()
        f[INSTABILITY[0]] = f["wiggle_bp"] / baseline.where(baseline.gt(0))
        f[INSTABILITY[2]] = history_z(f[INSTABILITY[0]])
        f[GAP[2]] = history_z(f[GAP[0]])
        columns = [INSTABILITY[0], INSTABILITY[2], GAP[2]]
        all_history.append(f.loc[indexed.index, columns].set_axis(group.index))
    if all_history:
        stock = stock.join(pd.concat(all_history, verify_integrity=True))
    else:
        stock = stock.assign(**{c: np.nan for c in (INSTABILITY[0], INSTABILITY[2], GAP[2])})
    return stock


def stock_cross(stock):
    stock = stock.copy()
    for target, primary in ((GAP[1], GAP[0]), (INSTABILITY[1], INSTABILITY[0])):
        stock[target] = industry_relative(stock, stock[primary])
    stock[INSTABILITY[3]] = stock["flips"]
    stock[INSTABILITY[4]] = stock["tail_std_bp"].where(
        stock["grid_coverage"].ge(48) & stock["tail_coverage"].ge(10))
    return stock
