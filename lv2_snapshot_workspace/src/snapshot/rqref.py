from __future__ import annotations

from pathlib import Path

import pandas as pd


def rq_order_book_id(code: str) -> str:
    suffix = "XSHE" if code.startswith(("0", "3")) else "XSHG"
    return f"{code}.{suffix}"


def load_ref(
    code: str,
    date: str,
    *,
    cache_root: str | Path = "outputs/ref",
    price_scale: int = 10000,
    refresh: bool = False,
) -> pd.DataFrame:
    cache_path = Path(cache_root) / f"{code}_{date}.parquet" # 优先看本地有没有缓存
    if cache_path.exists() and not refresh:
        return pd.read_parquet(cache_path)

    import rqdatac

    rqdatac.init()
    raw = rqdatac.get_price(rq_order_book_id(code), start_date=date, end_date=date, frequency="tick")
    # 拿到官方3s答案
    
    if raw is None or len(raw) == 0:
        raise ValueError(f"rqdatac returned no tick data for {code} {date}")
    
    # 标准化
    df = raw.reset_index()
    df.columns = [str(c).lower() for c in df.columns]
    
    # 检查必须有时间列
    if "datetime" not in df.columns:
        raise ValueError(f"unexpected rqdatac columns: {list(df.columns)}")
    df["dt"] = pd.to_datetime(df["datetime"])
    df["code"] = code
    
    # 价格整数化
    for col in ["open", "last", "high", "low", "prev_close", "limit_up", "limit_down"]:
        if col in df.columns:
            df[f"{col}_i"] = (pd.to_numeric(df[col]) * price_scale).round().astype("int64")
    for side in ("a", "b"):
        for i in range(1, 6):
            px_col = f"{side}{i}"
            if px_col in df.columns:
                df[f"{px_col}_i"] = (pd.to_numeric(df[px_col]) * price_scale).round().astype("int64")
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(cache_path, index=False)
    return df
