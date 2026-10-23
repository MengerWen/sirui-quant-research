"""有界 SQL 页的本地解析与逐股稳定分组。"""

from __future__ import annotations

from dataclasses import dataclass
import io
import time
from typing import Literal, Sequence

import numpy as np
import pandas as pd

from . import io as doris_io

PageParser = Literal["incremental", "buffered"]


@dataclass
class PageProcessing:
    frames: dict[str, pd.DataFrame]
    read_rows: int
    retained_rows: int
    parse_seconds: float
    grouping_seconds: float
    cpu_seconds: float


def group_code_page(
    page: pd.DataFrame, codes: Sequence[str]
) -> tuple[dict[str, pd.DataFrame], int]:
    """保留每股输入行序和列类型，按股票代码顺序返回分组。"""
    expected = doris_io.validate_codes(codes)
    if "code" not in page:
        raise ValueError("page requires code")
    if page.empty:
        return {}, 0
    try:
        positions, distinct = pd.factorize(page['code'], sort=False)
    except (TypeError, ValueError):
        positions, distinct = None, ()
    if positions is None or any(not isinstance(value, str) for value in distinct):
        positions, distinct = pd.factorize(page['code'].astype('string'), sort=False)
    if np.any(positions < 0):
        raise doris_io.DorisQueryError("Doris returned NULL in the code column")
    normalized_codes = pd.Series(distinct, dtype='string').str.zfill(6)
    keep = normalized_codes.isin(expected).to_numpy()[positions]
    retained = int(keep.sum())
    if not retained:
        return {}, 0
    canonical_ids, canonical_codes = pd.factorize(normalized_codes, sort=False)
    retained_positions = np.flatnonzero(keep)
    keys = pd.Series(canonical_ids[positions[retained_positions]], copy=False)
    groups = {}
    for group, indices in keys.groupby(keys, sort=False).indices.items():
        code = str(canonical_codes[group])
        frame = page.iloc[retained_positions[indices]].reset_index(drop=True)
        frame['code'] = pd.Series(code, index=frame.index, dtype=normalized_codes.dtype)
        groups[code] = frame
    return {code: groups[code] for code in sorted(groups)}, retained


def arrow_column_types(columns: Sequence[str]):
    import pyarrow as pa

    result = {}
    for column in columns:
        if column in doris_io._STRING_COLUMNS:
            result[column] = pa.string()
        elif column in doris_io._TIMESTAMP_COLUMNS:
            result[column] = pa.timestamp("ns")
        elif column == "price":
            result[column] = pa.float64()
        elif column == "channel_no":
            result[column] = pa.int32()
        else:
            result[column] = pa.int64()
    return result


def process_code_range_payload(
    data: bytes,
    spec: doris_io.DorisQuerySpec,
    *,
    parser: PageParser = "buffered",
    threads: int = 4,
    max_bytes: int = 64 << 20,
    max_rows: int = 1_000_000,
    block_size: int = 32 << 20,
) -> PageProcessing:
    """完整页读完后解析；数据库页大小与 parser block 分别受限。"""
    if spec.code_range is None or spec.codes is None or "code" not in spec.columns:
        raise ValueError("payload requires a code-range spec with explicit codes")
    if parser not in {"incremental", "buffered"}:
        raise ValueError("parser must be incremental or buffered")
    if isinstance(threads, bool) or not isinstance(threads, int) or not 1 <= threads <= 16:
        raise ValueError("threads must be within 1..16")
    if min(max_bytes, max_rows, block_size) <= 0:
        raise ValueError("page limits must be positive")
    if len(data) > max_bytes:
        raise doris_io.DorisQueryError("page exceeded byte budget")
    lines = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
    if lines > max_rows:
        raise doris_io.DorisQueryError("page exceeded row budget")
    started = time.perf_counter()
    cpu_started = time.process_time()
    if not data:
        return PageProcessing({}, 0, 0, 0.0, 0.0, 0.0)
    if parser == "incremental":
        raw = doris_io._CountingRaw(io.BytesIO(data), started=started)
        parts = list(
            doris_io._iter_pyarrow_frames(
                raw, spec.columns, arrow_threads=threads, block_size=block_size
            )
        )
        page = parts[0] if len(parts) == 1 else pd.concat(parts, ignore_index=True)
    else:
        import pyarrow as pa
        import pyarrow.csv as csv

        pa.set_cpu_count(threads)
        table = csv.read_csv(
            pa.BufferReader(data),
            read_options=csv.ReadOptions(
                column_names=list(spec.columns), block_size=block_size, use_threads=threads > 1
            ),
            parse_options=csv.ParseOptions(delimiter="\t"),
            convert_options=csv.ConvertOptions(
                column_types=arrow_column_types(spec.columns),
                null_values=[r"\N"], strings_can_be_null=True,
            ),
        )
        page = table.to_pandas(split_blocks=True)
    parse_seconds = time.perf_counter() - started
    if len(page) > max_rows:
        raise doris_io.DorisQueryError("page exceeded row budget")
    grouping_started = time.perf_counter()
    frames, retained = group_code_page(page, spec.codes)
    grouping_seconds = time.perf_counter() - grouping_started
    return PageProcessing(
        frames, len(page), retained, parse_seconds, grouping_seconds,
        time.process_time() - cpu_started,
    )
