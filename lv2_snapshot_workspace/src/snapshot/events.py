from __future__ import annotations

import pandas as pd


EVENT_COLUMNS = [
    "evtype", # 事件类型：order / trade / cancel
    "seq", # 原始序号
    "channel_no", # 频道号
    "code", # 股票代码
    "ts", # 事件时间戳，上海时区
    "qty", # 数量
    "price_i", # 价格（整数）
    "side", # 买卖方向
    "order_id", # 委托订单号
    "ord_type", # 委托类型
    "bid_id", # 成交里的买方订单号
    "ask_id", # 成交里的卖方订单号
]


def build_event_stream(order: pd.DataFrame, trade: pd.DataFrame, cancel: pd.DataFrame, *, price_scale: int = 10000) -> pd.DataFrame:
    # 把`order`、`trade`、`cancel` 三个 DataFrame 统一成标准事件，按 `channel_no` 和 `seq` 排序
    parts = [
        normalize_order(order, price_scale=price_scale),
        normalize_trade(trade, price_scale=price_scale),
        normalize_cancel(cancel, price_scale=price_scale),
    ]
    events = pd.concat(parts, ignore_index=True)
    events = events.sort_values(["channel_no", "seq"], kind="mergesort").reset_index(drop=True)
    return events[EVENT_COLUMNS]


def normalize_order(df: pd.DataFrame, *, price_scale: int = 10000) -> pd.DataFrame:
    out = pd.DataFrame()
    _copy_common(out, df, price_scale=price_scale)
    out["evtype"] = "order"
    out["side"] = _decode_series(df["side"])
    out["order_id"] = df["order_id"].astype("int64")
    out["ord_type"] = _decode_series(df["ord_type"])
    
    # 新委托不是成交
    out["bid_id"] = 0
    out["ask_id"] = 0
    return out


def normalize_trade(df: pd.DataFrame, *, price_scale: int = 10000) -> pd.DataFrame:
    out = pd.DataFrame()
    _copy_common(out, df, price_scale=price_scale)
    out["evtype"] = "trade"
    out["side"] = ""
    out["order_id"] = 0
    out["ord_type"] = ""
    out["bid_id"] = df["bid_id"].astype("int64")
    out["ask_id"] = df["ask_id"].astype("int64")
    return out
# 成交本身不需要 side/order_id/ord_type，因为它已经通过 bid_id 和 ask_id 指向了两边的订单。
# 因此这些字段填空或 0

def normalize_cancel(df: pd.DataFrame, *, price_scale: int = 10000) -> pd.DataFrame:
    out = pd.DataFrame()
    _copy_common(out, df, price_scale=price_scale, has_price=False)
    out["evtype"] = "cancel"
    out["side"] = ""
    out["order_id"] = df["order_id"].astype("int64")
    out["ord_type"] = ""
    out["bid_id"] = 0
    out["ask_id"] = 0
    return out
# 撤单事件本身不靠价格定位，它靠 `order_id` 找回原来的订单。
# 原订单的价格已经存在 `orderbook.orders` 里了

def _to_exchange_local_naive(values: pd.Series) -> pd.Series:
    # Doris DATETIME 没有时区,值本身就是交易所本地时间(北京):服务器实测
    # 2026-06-30 首笔 09:25:00.050、末笔 15:00:02.080。裸时间戳必须原样保留;
    # 只有带时区标签的输入(合成测试、旧 UTC 采集样本)才转换到北京再去标签。
    # 旧实现对裸值强加 utc=True 会整体 +8 小时,把早盘挪出 [09:30,10:30) 窗口。
    parsed = pd.to_datetime(values)
    if isinstance(parsed.dtype, pd.DatetimeTZDtype):
        return parsed.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    if parsed.dtype == object:
        return pd.to_datetime(parsed, utc=True).dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    return parsed


def _copy_common(out: pd.DataFrame, df: pd.DataFrame, *, price_scale: int, has_price: bool = True) -> None:
    # 三种事件的公共整理
    out["seq"] = df["seq"].astype("int64")
    out["channel_no"] = df["channel_no"].astype("int64")
    out["code"] = _decode_series(df["code"])
    out["ts"] = _to_exchange_local_naive(df["data_time"])
    out["qty"] = df["qty"].astype("int64")
    if has_price:
        out["price_i"] = (pd.to_numeric(df["price"]) * price_scale).round().astype("int64")
    else:
        out["price_i"] = 0


def _decode_series(series: pd.Series) -> pd.Series:
    if isinstance(series.dtype, pd.StringDtype):
        return series.astype("string")
    sample = series.dropna().head(1)
    if sample.empty or not isinstance(sample.iloc[0], (bytes, bytearray)):
        return series.astype("string")
    return series.map(
        lambda value: value.decode("ascii", errors="ignore")
        if isinstance(value, (bytes, bytearray))
        else str(value)
    ).astype("string")
