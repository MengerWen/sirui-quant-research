"""对重复字符串只转换唯一值，保留 pandas 的值、类型和缺失语义。"""
from __future__ import annotations

import pandas as pd


def normalized_text(series: pd.Series, *, strip: bool = False) -> pd.Series:
    """等价于可选 str.strip 后的 str.upper，不更改调用方的类型转换。"""
    def transform(values):
        return (values.str.strip() if strip else values).str.upper()

    if (len(series) < 4096
            or not (series.dtype == object or isinstance(series.dtype, pd.StringDtype))
            or isinstance(series.dtype, pd.StringDtype) and series.dtype.storage == 'pyarrow'
            or series.dtype == object and series.hasnans):
        return transform(series)
    codes, unique = pd.factorize(series, sort=False)
    dictionary = transform(pd.Series(unique, dtype=series.dtype))
    restored = dictionary.array.take(codes, allow_fill=True)
    return pd.Series(restored, index=series.index, name=series.name).__finalize__(series)
