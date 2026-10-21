from __future__ import annotations

import pandas as pd

from .order_semantics import SEMANTICS_KEY, is_adapted_frame, table_semantics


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

SOURCE_TIME_COLUMNS = ("received_ts",)


def build_event_stream(order: pd.DataFrame, trade: pd.DataFrame, cancel: pd.DataFrame, *, price_scale: int = 10000) -> pd.DataFrame:
    semantics = table_semantics(order, trade, cancel)
    # 把`order`、`trade`、`cancel` 三个 DataFrame 统一成标准事件，按 `channel_no` 和 `seq` 排序
    parts = [
        normalize_order(order, price_scale=price_scale),
        normalize_trade(trade, price_scale=price_scale),
        normalize_cancel(cancel, price_scale=price_scale),
    ]
    events = pd.concat(parts, ignore_index=True)
    events = events.sort_values(["channel_no", "seq"], kind="mergesort").reset_index(drop=True)
    extra = [column for column in SOURCE_TIME_COLUMNS if column in events]
    events = events[EVENT_COLUMNS + extra]
    if semantics is not None:
        events.attrs[SEMANTICS_KEY] = semantics
        events[SEMANTICS_KEY] = semantics
    return events


def normalize_order(df: pd.DataFrame, *, price_scale: int = 10000) -> pd.DataFrame:
    return pd.DataFrame(dict(_common_columns(df, price_scale=price_scale), evtype='order',
        side=_decode_series(df['side']), order_id=df['order_id'].astype('int64'),
        ord_type=_decode_series(df['ord_type']), bid_id=0, ask_id=0))


def normalize_trade(df: pd.DataFrame, *, price_scale: int = 10000) -> pd.DataFrame:
    return pd.DataFrame(dict(_common_columns(df, price_scale=price_scale), evtype='trade',
        side=_sse_source_side(df), order_id=0, ord_type='', bid_id=df['bid_id'].astype('int64'), ask_id=df['ask_id'].astype('int64')))


def normalize_cancel(df: pd.DataFrame, *, price_scale: int = 10000) -> pd.DataFrame:
    return pd.DataFrame(dict(_common_columns(df, price_scale=price_scale, has_price=False), evtype='cancel',
        side=_sse_source_side(df), order_id=df['order_id'].astype('int64'), ord_type='', bid_id=0, ask_id=0))


def _sse_source_side(df: pd.DataFrame) -> pd.Series:
    """SSE trade direction identifies the leg that need not have a resting A."""
    codes = _decode_series(df['code'])
    side = _decode_series(df['side']).fillna('').str.upper() if 'side' in df else pd.Series('', index=df.index)
    return side.where(codes.str.startswith('6') & (not is_adapted_frame(df)), '')


def datetime_series(values: pd.Series) -> pd.Series:
    """已解析的时间列沿用原精度和时区，其他输入复用pandas解析。"""
    return values if pd.api.types.is_datetime64_any_dtype(values.dtype) else pd.to_datetime(values)


def _to_exchange_local_naive(values: pd.Series) -> pd.Series:
    # Doris DATETIME 没有时区,值本身就是交易所本地时间(北京):服务器实测
    # 2026-06-30 首笔 09:25:00.050、末笔 15:00:02.080。裸时间戳必须原样保留;
    # 只有带时区标签的输入(合成测试、旧 UTC 采集样本)才转换到北京再去标签。
    # 旧实现对裸值强加 utc=True 会整体 +8 小时,把早盘挪出 [09:30,10:30) 窗口。
    parsed = datetime_series(values)
    if isinstance(parsed.dtype, pd.DatetimeTZDtype):
        return parsed.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    if parsed.dtype == object:
        return pd.to_datetime(parsed, utc=True).dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    return parsed


def _common_columns(df: pd.DataFrame, *, price_scale: int, has_price: bool = True) -> dict:
    values = dict(seq=df['seq'].astype('int64'), channel_no=df['channel_no'].astype('int64'),
        code=_decode_series(df['code']), ts=_to_exchange_local_naive(df['data_time']),
        qty=df['qty'].astype('int64'),
        price_i=(pd.to_numeric(df['price']) * price_scale).round().astype('int64') if has_price else 0)
    if 'received_time' in df:
        values['received_ts'] = _to_exchange_local_naive(df['received_time'])
    return values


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
