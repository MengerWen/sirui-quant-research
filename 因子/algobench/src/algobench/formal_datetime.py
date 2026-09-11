"""保留 pandas 日期转换语义，已解析的时间列不再扫描解析缓存。"""
import pandas as pd


def to_datetime(values, *args, **kwargs):
    # Building a string-parser cache scans and boxes hundreds of timestamps
    # even when the input already has a datetime dtype. Conversion, timezone,
    # unit handling and validation still run through the same pandas function.
    if not args and "cache" not in kwargs and getattr(getattr(values, "dtype", None), "kind", None) == "M":
        kwargs["cache"] = False
    return pd.to_datetime(values, *args, **kwargs)
