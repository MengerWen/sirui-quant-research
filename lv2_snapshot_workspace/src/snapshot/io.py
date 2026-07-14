# 去 E 盘大数据仓库里，只把某天、某只股票、必要字段拿出来

from __future__ import annotations

from pathlib import Path
from typing import Literal

import pandas as pd
import pyarrow.parquet as pq

from .paths import DATASET_ROOT

TABLE_COLUMNS = {
    "order": ["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "order_id", "ord_type"],
    "trade": ["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "bid_id", "ask_id"],
    "cancel": ["seq", "channel_no", "code", "qty", "data_time", "received_time", "order_id"],
}


def day_dir(date: str, dataset_root: str | Path = DATASET_ROOT) -> Path:
    return Path(dataset_root) / "data" / "parquet_by_day" / date


def table_path(date: str, table: Literal["order", "trade", "cancel"], dataset_root: str | Path = DATASET_ROOT) -> Path:
    return day_dir(date, dataset_root) / f"{table}.parquet"


def read_table_for_code(
    date: str,
    table: Literal["order", "trade", "cancel"],
    code: str,
    *,
    dataset_root: str | Path = DATASET_ROOT,
) -> pd.DataFrame:
    path = table_path(date, table, dataset_root)
    if not path.exists():
        raise FileNotFoundError(path)
    filters = [("code", "==", code.encode("ascii"))]
    arrow_table = pq.read_table(path, columns=TABLE_COLUMNS[table], filters=filters)
    return arrow_table.to_pandas()


def read_day_code(date: str, code: str, *, dataset_root: str | Path = DATASET_ROOT) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    return (
        read_table_for_code(date, "order", code, dataset_root=dataset_root),
        read_table_for_code(date, "trade", code, dataset_root=dataset_root),
        read_table_for_code(date, "cancel", code, dataset_root=dataset_root),
    )


def available_dates(dataset_root: str | Path = DATASET_ROOT) -> list[str]:
    manifest = Path(dataset_root) / "manifests" / "dates.tsv"
    if not manifest.exists():
        return []
    dates: list[str] = []
    with manifest.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                dates.append(line.split("\t", 1)[0])
    return dates
