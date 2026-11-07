"""Independent scalar-prefix checks and acceptance summaries for batch 4."""
from __future__ import annotations

from itertools import combinations, product
from math import fsum, isclose, isfinite, log, nan
from statistics import median, stdev
from tempfile import TemporaryDirectory
from pathlib import Path

import numpy as np
import pandas as pd

import factor_candidates_batch4 as math4
from factor_candidates_batch4_sources import stage


def equal(left, right):
    if pd.isna(left):
        return bool(pd.isna(right))
    return pd.notna(right) and isclose(float(left), float(right), rel_tol=1e-8, abs_tol=1e-8)


def scalar_z(current, history):
    previous = [float(v) for v in history if pd.notna(v)]
    if pd.isna(current) or len(previous) < 40:
        return nan
    scale = stdev(previous)
    return (current - fsum(previous) / len(previous)) / scale if scale else nan


def select_dates(days):
    if len(days) < 10:
        raise ValueError("ten independent dates are required for formal verification")
    return [days[i] for i in np.linspace(0, len(days) - 1, 10, dtype=int)]


def _positive(value):
    return pd.notna(value) and isfinite(value) and value > 0


def scalar_market_primitive(pairs, eligible, minute_rows, day):
    values = {}
    for (symbol, result) in zip(math4.SYMBOLS, math4.LEAD):
        f0, f1, s0, s1, remaining = pairs[symbol]
        values[result] = (((f1 - f0) / f0 - (s1 - s0) / s0) * 10_000
                          if all(map(_positive, (f0, f1, s0, s1))) else nan)
        if symbol == "IM":
            values[math4.BASIS[0]] = (36_500 * (f1 / s1 - 1) / remaining
                                      if remaining > 0 and _positive(f1) and _positive(s1) else nan)
    left, right = {}, {}
    for row in minute_rows.itertuples():
        clock = pd.Timestamp(row.timestamp)
        if clock == pd.Timestamp(f"{day} 09:31") and _positive(row.volume) and _positive(row.open):
            left[row.rq_code] = row.open
        if clock == pd.Timestamp(f"{day} 09:35") and _positive(row.close):
            right[row.rq_code] = row.close
    eligible = set(eligible)
    results = [10_000 * log(right[c] / left[c]) for c in eligible.intersection(left, right)]
    values[math4.ABSORB[0]] = median(results) if eligible and len(results) >= .9 * len(eligible) else nan
    return values


def market_prefixes(days, rows, values):
    rows = rows.set_index("date").reindex(days)
    panel = values.set_index("date").reindex(days)
    audits = []
    for day in select_dates(days):
        i = days.index(day)
        row = rows.loc[day]
        oracle = {c: row[f"oracle_{c}"] for c in (math4.BASIS[0], *math4.LEAD, math4.ABSORB[0])}
        oracle[math4.BASIS[1]] = scalar_z(oracle[math4.BASIS[0]], rows[math4.BASIS[0]].iloc[max(0, i-60):i])
        oracle[math4.ABSORB[1]] = scalar_z(oracle[math4.ABSORB[0]], rows[math4.ABSORB[0]].iloc[max(0, i-60):i])
        previous = rows[math4.ABSORB[0]].iloc[max(0, i-20):i].dropna()
        oracle[math4.ABSORB[2]] = oracle[math4.ABSORB[0]] - median(previous) if len(previous) >= 15 else nan
        mutated = rows.copy()
        for c in (math4.BASIS[0], *math4.LEAD, math4.ABSORB[0]):
            mutated.loc[mutated.index > day, c] = 91.2345
        replay = math4.market_history(mutated.reset_index(), days).set_index("date").loc[day]
        for column, expected in oracle.items():
            audits.append(dict(date=day, column=column, prefix=equal(expected, panel.loc[day, column]),
                               future=bool(row["intraday_future_pass"]) and equal(replay[column], panel.loc[day, column])))
    return audits


def scalar_grid(frames, day):
    before = pd.Timestamp(f"{day} 09:25")
    first = pd.Timestamp(f"{day} 09:15")
    ref = []
    for row in frames.itertuples():
        if not first <= row.source_event_time < before:
            continue
        quantities = [row.bid_qty_1, row.ask_qty_1, row.bid_qty_2, row.ask_qty_2]
        if (_positive(row.bid_price_1) and row.bid_price_1 == row.ask_price_1
                and all(pd.notna(q) and q >= 0 for q in quantities) and quantities[0] == quantities[1]):
            ref.append((row.source_event_time, float(row.bid_price_1)))
    slots = pd.date_range(f"{day} 09:20", periods=60, freq="5s")
    picked = [next((p for t, p in reversed(ref) if t < slot), None) for slot in slots]
    values = [p for p in picked if p is not None]
    tail = [log(p) for p in picked[-12:] if p is not None]
    wiggle = variation = flips = nan
    if len(values) >= 48:
        changes = [b - a for a, b in zip(values, values[1:])]
        move = fsum(abs(c) for c in changes)
        wiggle = (move - abs(values[-1] - values[0])) / values[0] * 10_000
        variation = move / values[0] * 10_000
        nonzero = [c for c in changes if c]
        flips = sum(a*b < 0 for a,b in zip(nonzero, nonzero[1:]))
    return dict(wiggle_bp=wiggle, variation_bp=variation, flips=flips,
                tail_std_bp=stdev(tail) * 10_000 if len(tail) >= 10 else nan,
                grid_coverage=len(values), tail_coverage=len(tail))


def scalar_gap(row):
    a, p, m = row.auction, row.prev_close, row.midpoint
    if row.book_reason != "valid" or not all(map(_positive, (a, p, m))):
        return nan
    if abs(a - p) < .02 or isclose(abs(a - p), .02, abs_tol=1e-10):
        return 0
    if a < p <= m:
        return 1
    if a > p >= m:
        return -1
    return 0


def _stock_prefix(frame, code, day, calendar, day_frame):
    i = calendar.index(day)
    history = frame.set_index("date").reindex(calendar[:i+1])
    row = history.loc[day]

    def ratio(at):
        current = history.loc[at, "wiggle_bp"]
        previous = history.loc[history.index < at, "variation_bp"].dropna().tail(20)
        divisor = median(previous) if len(previous) == 20 else nan
        return current / divisor if _positive(divisor) else nan

    instability = ratio(day)
    gap = scalar_gap(row)
    p, q, upper, lower = row.close_0935, row.volume_0935, row.limit_up, row.limit_down
    room = ((upper/p-1)*10000, (1-lower/p)*10000) if (
        row.ruleset in math4.LIMITED and all(map(_positive, (p, q, upper, lower))) and lower <= p <= upper
    ) else (nan, nan)

    def relative(value, primary):
        if pd.isna(value) or pd.isna(row.industry):
            return nan
        peers = day_frame.loc[day_frame.industry.eq(row.industry) & day_frame.code.ne(code), primary].dropna()
        return value - median(peers) if len(peers) >= 5 else nan

    tail = calendar[max(0, i-60):i]
    return {
        math4.GAP[0]: gap, math4.GAP[1]: relative(gap, math4.GAP[0]),
        math4.GAP[2]: scalar_z(gap, [scalar_gap(r) for r in history.reindex(tail).itertuples()]),
        math4.VOL[0]: room[0], math4.VOL[1]: room[1],
        math4.INSTABILITY[0]: instability, math4.INSTABILITY[1]: relative(instability, math4.INSTABILITY[0]),
        math4.INSTABILITY[2]: scalar_z(instability, [ratio(d) for d in tail]),
        math4.INSTABILITY[3]: row.flips,
        math4.INSTABILITY[4]: row.tail_std_bp if row.grid_coverage >= 48 and row.tail_coverage >= 10 else nan,
    }


def stock_prefixes(panel, calendar, samples, source_audits, minute_audits):
    by_code = {k: group for k, group in panel.loc[panel.code.isin({c for _, c in samples})].groupby("code")}
    by_day = {k: group for k, group in panel.loc[panel.date.isin({d for d, _ in samples})].groupby("date")}
    results = []
    for day, code in samples:
        frame, daily = by_code[code], by_day[day]
        expected = _stock_prefix(frame, code, day, calendar, daily)
        current = daily.loc[daily.code.eq(code)].iloc[0]
        changed = frame.copy()
        future = changed.date.gt(day)
        fields = [math4.GAP[0], "variation_bp", "wiggle_bp"]
        changed.loc[future, fields] = 999.25
        replay = math4.stock_history(changed.drop(columns=[math4.GAP[2], math4.INSTABILITY[0], math4.INSTABILITY[2]]), calendar)
        replay = replay.loc[replay.date.eq(day)].iloc[0]
        source = source_audits.get((day, code), {})
        for column, scalar in expected.items():
            primitive_ok = bool(source.get("prefix")) if column not in math4.VOL else True
            future_ok = minute_audits.get(day, False) if column in math4.VOL else bool(source.get("future"))
            if column in (math4.GAP[2], math4.INSTABILITY[0], math4.INSTABILITY[2]):
                future_ok = future_ok and equal(replay[column], current[column])
            results.append(dict(date=day, code=code, column=column,
                                prefix=bool(primitive_ok and equal(scalar, current[column])), future=bool(future_ok)))
    return results


def missing_by_year(frame, columns, structural, *, market=False):
    work = frame.assign(year=frame.date.str[:4])
    groups = ["year"] if market else ["year", "market"]
    result = []
    for key, group in work.groupby(groups, sort=True):
        key = key if isinstance(key, tuple) else (key,)
        for column in columns:
            missing = group[column].isna()
            reasons = structural.get(column)
            structural_missing = int((missing & reasons.reindex(group.index).fillna(False)).sum()) if reasons is not None else 0
            result.append(dict(zip(groups, key), column=column, rows=len(group), missing=int(missing.sum()),
                               rate=float(missing.mean()), structural_missing=structural_missing))
    return result


def correlation(left, right):
    a, b = left.align(right, join="inner")
    valid = a.notna() & b.notna()
    value = a[valid].corr(b[valid]) if valid.sum() > 1 else nan
    return dict(n=int(valid.sum()), r=float(value) if isfinite(value) else None,
                above_095=bool(isfinite(value) and abs(value) > .95))


def market_pairs(panel, other):
    local = panel.set_index("date")
    cols = [*math4.BASIS, *math4.LEAD, *math4.ABSORB]
    pairs = [dict(left=a, right=b, **correlation(local[a], local[b])) for a,b in combinations(cols, 2)]
    for review, parts in other.items():
        signed = pd.concat(parts, ignore_index=True)
        signed["date"] = pd.to_datetime(signed.date, format="ISO8601").dt.strftime("%Y-%m-%d")
        for b in signed.columns.drop("date"):
            reference = signed[["date", b]].dropna().drop_duplicates().set_index("date", verify_integrity=True)[b]
            pairs.extend(dict(left=a, right=b, signed_review=review, **correlation(local[a], reference)) for a in cols)
    return pairs


def _moments(left, right):
    good = np.isfinite(left) & np.isfinite(right)
    x, y = left[good], right[good]
    if not len(x):
        return np.zeros(6)
    return np.array([len(x), x.sum(), y.sum(), np.dot(x,x), np.dot(y,y), np.dot(x,y)])


def _pooled_correlation(sums):
    n, x, y, xx, yy, xy = sums
    a, b = (xx-x*x/n, yy-y*y/n) if n > 1 else (0., 0.)
    value = (xy-x*y/n) / (a*b)**.5 if min(a,b) > 0 else nan
    if isfinite(value):
        value = min(1., max(-1., value))
    return dict(n=int(n), r=float(value) if isfinite(value) else None,
                above_095=bool(isfinite(value) and abs(value) > .95))


def stock_pairs(panel, comparison, hot, columns):
    scope = panel.set_index(math4.KEYS, verify_integrity=True)
    pairs = [dict(left=a, right=b, **correlation(scope[a], scope[b])) for a,b in combinations(columns, 2)]
    accumulated = {}
    for row in comparison:
        with TemporaryDirectory(dir=hot, prefix="corr-") as directory:
            local = Path(directory)/"signed.parquet"
            stage(row, local)
            prior = pd.read_parquet(local, columns=[*math4.KEYS, *row["columns"]])
        prior["date"] = pd.to_datetime(prior.date, format="ISO8601").dt.strftime("%Y-%m-%d")
        prior["code"] = prior.code.astype(str).str.zfill(6)
        signed = prior.set_index(math4.KEYS, verify_integrity=True).select_dtypes(include="number")
        current = scope.reindex(signed.index)
        for a,b in product(columns, signed.columns):
            family_column = b.rsplit("__mkt_",1)[0]
            key = (row["review"], a, family_column)
            previous = accumulated.setdefault(key, np.zeros(6))
            previous += _moments(current[a].to_numpy(float), signed[b].to_numpy(float))
    pairs.extend(dict(left=a, right=b, signed_review=review, **_pooled_correlation(sums))
                 for (review,a,b), sums in accumulated.items())
    return pairs
