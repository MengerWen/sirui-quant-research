"""开发期分钟地形与 88 截点累计计数。所有运算的横截面均为同日同组。"""
from __future__ import annotations

import json
import numpy as np
from scipy.stats import rankdata

from .execution import FEE_BP, dev

CLOCK = np.r_[571:691, 781:901]
CUTOFF = np.r_[570:601, 605:691:5, 780:881:5, 881:898, 900]
HORIZONS = (1, 3, 5, 10, 15, 30, 60, "11:30", "14:57")
CHANNELS = ("order", "trade", "cancel", "cancel_submit_1s")
POOLS = ("300", "500", "1000", "2000", "other")
FIELDS = ["n", "iqr", "top10_minus_bottom10", "top15_minus_bottom15", "std",
          "buy_exit_down_proxy", "sell_exit_up_proxy", "amount_p10", "amount_p50", "amount_p90"]


def labels(clock):
    return [f"{t//60:02d}:{t%60:02d}" for t in clock]


def pairs(horizon):
    # 午休不算交易分钟。到固定时刻只接受严格早于该时刻的起点。
    if isinstance(horizon, int):
        t = np.arange(len(CLOCK)-horizon)
        return t, t+horizon
    stop = labels(CLOCK).index(horizon)
    return np.arange(stop), np.full(stop, stop)


def validate_bars(day, close, low, high, volume, amount):
    dev(day)
    if close.ndim != 2 or close.shape[1] != 240 or not all(
            a.shape == close.shape for a in (low, high, volume, amount)):
        raise ValueError("分钟矩阵维度不一致")
    traded = np.isfinite(volume) & (volume > 0)
    good = (np.isfinite(close) & np.isfinite(low) & np.isfinite(high) & np.isfinite(amount) &
            (close > 0) & (low > 0) & (low <= close) & (close <= high) & (amount > 0) & traded)
    vwap = np.divide(amount, volume, where=traded, out=np.zeros_like(close, dtype=float))
    outside = traded & ((vwap < low) | (vwap > high))
    return good, dict(traded=int(traded.sum()), outside=int(outside.sum()), valid_minutes=int(good.sum()),
                      invalid=int((traded & ~good).sum()), valid_days=int((good.sum(1) >= 2).sum()))


def spread(values):
    """每行一个截面。尾组取 ceil 分位数量的等权均值，分位点用线性插值。"""
    a = np.sort(values, axis=1)
    n = np.isfinite(a).sum(axis=1)
    k = np.arange(len(a))
    def quantile(p):
        h = np.maximum(n-1, 0)*p
        j = h.astype(int)
        return a[k, j] + (h-j)*(a[k, np.ceil(h).astype(int)]-a[k, j])
    a = np.nan_to_num(a, nan=0.)
    sums = np.column_stack((np.zeros(len(n)), np.cumsum(a, axis=1)))
    def tail(f):
        m = np.ceil(n*f).astype(int)
        return (sums[k, n]-sums[k, n-m]-sums[k, m])/np.maximum(m, 1)
    count = np.maximum(n, 1)
    std = np.sqrt(np.maximum(0, (a*a).sum(axis=1)/count-(sums[k, n]/count)**2))
    stats = np.column_stack((quantile(.75)-quantile(.25), tail(.1), tail(.15), std))
    stats[n < 2] = np.nan
    return n, stats


def surface(close, low, high, amount, valid, lower, upper, *, kernel=None):
    """单分钟 OHLC 全在一口价仅为封板代理，无法证明对手挂单为空。"""
    traded_price = np.ascontiguousarray(np.where(valid, close, np.nan).T, dtype=float)
    limit = np.column_stack((lower, upper))
    locked = [(high == low) & (low == bound[:, None]) & (bound[:, None] > 0)
              for bound in limit.T]
    out = np.full((len(HORIZONS), 240, len(FIELDS)), np.nan)
    for i, h in enumerate(HORIZONS):
        t, u = pairs(h)
        if kernel is not None:
            out[i, t] = kernel(traded_price, amount, locked, t, u)
            continue
        returns = (traded_price[u]/traded_price[t]-1)*1e4
        ok = np.isfinite(returns)
        n, stats = spread(returns)
        out[i, t, 0] = n
        out[i, t, 1:5] = stats
        for j, lock in enumerate(locked):
            np.divide((lock.T[u] & ok).sum(1), n, out=out[i, :len(t), 5+j], where=n > 0)
        have = n > 0
        if have.any():
            money = np.where(ok[have], amount.T[t[have]], np.nan)
            out[i, t[have], 7:] = np.nanquantile(money, [.1, .5, .9], axis=1).T
    return out


def decode_l2(raw, day):
    dev(day)
    header, payload = map(json.loads, raw.splitlines())
    if (header["cutoffs"] != labels(CUTOFF) or tuple(header["metrics"]) != CHANNELS or
            payload["date"] != day):
        raise ValueError("逐笔计数身份错误")
    data = {}
    missing = 0
    keys = set()
    for row in payload["stocks"]:
        code = row["code"]
        if code in keys:
            raise ValueError("重复计数")
        keys.add(code)
        if row["status"] == "missing_all_tables":
            missing += 1
        elif row["status"] == "observed":
            data[code] = row["counts"]
        else:
            raise ValueError("未知计数状态")
    counts = np.asarray(list(data.values()))
    if counts.shape != (len(data), 88, 4) or counts.dtype.kind != "i" or (counts < 0).any():
        raise ValueError("计数类型或形状不合法")
    diff = np.diff(counts, axis=1, prepend=0)
    if (diff < 0).any():
        raise ValueError("累计笔数下降")
    return list(data), diff, missing


def intraday(counts, pools, liquidity):
    if len(counts) != len(pools) or not np.isfinite(liquidity).all() or len(liquidity) != len(counts):
        raise ValueError("分组参考不全")
    # 流动性以事前可得的上一日成交金额分档。同值同档。
    decile = np.floor(10*(rankdata(liquidity)-.5)/len(counts)).astype(int)+1
    by_group = {}
    for name in POOLS:
        for j in range(1, 11):
            mask = (pools == name) & (decile == j)
            if mask.any():
                by_group[f"{name}/{j}"] = (int(mask.sum()), counts[mask].sum(axis=0))
    return by_group


def survival(total, n):
    # 首格为开盘前累计，午后首格不跨午休摊薄。只在正时长格报告每分钟强度。
    minutes = np.diff(CUTOFF, prepend=CUTOFF[0])
    minutes[CUTOFF == 780] = 0
    rates = np.divide(total, minutes[:, None]*n, where=minutes[:, None] > 0,
                      out=np.full(total.shape, np.nan))
    denom = total.sum(axis=0)
    after = np.divide(denom-total.cumsum(axis=0), denom, where=denom > 0,
                      out=np.full(total.shape, np.nan))
    return dict(stock_days=n, counts=total.tolist(), per_minute=clean(rates), remaining_share=clean(after))


def clean(x):
    return np.where(np.isfinite(x), x, None).tolist()


class Summary:
    def __init__(self):
        self.moments = {}
        self.l2 = {}
        self.audit = {}
        self.days = []

    def add(self, day, surfaces, curves, audit):
        if day in self.days:
            raise ValueError("交易日重复")
        self.days.append(dev(day))
        for name, x in surfaces.items():
            if name not in self.moments:
                self.moments[name] = np.zeros_like(x), np.zeros_like(x, dtype=np.int32)
            value, count = self.moments[name]
            value += np.nan_to_num(x, nan=0.)
            count += np.isfinite(x)
        for key, (n, counts) in curves.items():
            old_n, old = self.l2.get(key, (0, 0))
            self.l2[key] = (old_n+n, old+counts)
        for exchange, stats in audit.items():
            item = self.audit.setdefault(day[:4]+"/"+exchange, {})
            for k, v in stats.items():
                item[k] = item.get(k, 0)+v

    def result(self):
        if not self.days or not self.moments or not self.l2:
            raise ValueError("缺少有效地形或存活曲线")
        for stat in self.audit.values():
            stat["coverage"] = stat["valid_days"]/stat["eligible"]
            stat["st_rate"] = stat["st"]/stat["st_known"]
            stat["st_known_rate"] = stat["st_known"]/stat["eligible"]
            stat["traded_minute_valid_rate"] = stat["valid_minutes"]/max(1, stat["traded"])
            if stat["coverage"] < .95 or not 0 < stat["st_rate"] < 1:
                raise ValueError("股票日覆盖率不足或 ST 单一取值")
        totals = sum(v["eligible"] for v in self.audit.values())
        report = dict(days=len(self.days), max_date=max(self.days), st_and_coverage=self.audit,
                      coverage=sum(v["valid_days"] for v in self.audit.values())/totals,
                      cutoffs=labels(CUTOFF), channels=CHANNELS, minutes=labels(CLOCK),
                      horizons=HORIZONS, fee_bp=FEE_BP, fields=FIELDS+["iqr_net", "tail10_net", "tail15_net", "std_net"],
                      aggregation="equal_day_mean", groups={}, curves={})
        for key, (s, n) in self.moments.items():
            mean = np.divide(s, n, where=n > 0, out=np.full_like(s, np.nan))
            report["groups"][key] = dict(
                values=clean(np.concatenate((mean, mean[:, :, 1:5]-FEE_BP), axis=2)),
                supported_days=n[:, :, 1].tolist())
        for key, (n, counts) in self.l2.items():
            report["curves"][key] = survival(counts, n)
        return report
