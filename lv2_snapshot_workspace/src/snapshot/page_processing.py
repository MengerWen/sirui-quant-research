"""有界 SQL 页的本地解析与逐股稳定分组。"""

from __future__ import annotations

from dataclasses import dataclass
import io
import time
from typing import Literal, Sequence, TYPE_CHECKING

import numpy as np
import pandas as pd

from . import io as doris_io

if TYPE_CHECKING:
    import pyarrow as pa

PageParser = Literal["incremental", "buffered"]


@dataclass
class PageProcessing:
    frames: dict[str, pd.DataFrame | pa.Table]
    read_rows: int
    retained_rows: int
    parse_seconds: float
    grouping_seconds: float
    cpu_seconds: float


def _group_code_indices(positions, distinct, expected):
    normalized_codes = pd.Series(distinct, dtype="string").str.zfill(6)
    from .native_page_groups import group_indices, page_group_build
    native = page_group_build()
    if native is not None:
        return group_indices(native[0], positions, normalized_codes, expected)
    keep = normalized_codes.isin(expected).to_numpy()[positions]
    retained = int(keep.sum())
    if not retained:
        return {}, 0, None
    canonical_ids, canonical_codes = pd.factorize(normalized_codes, sort=False)
    retained_positions = np.flatnonzero(keep)
    keys = pd.Series(canonical_ids[positions[retained_positions]], copy=False)
    groups = {str(canonical_codes[group]): retained_positions[indices]
              for group, indices in keys.groupby(keys, sort=False).indices.items()}
    return {code: groups[code] for code in sorted(groups)}, retained, None


def group_code_page(
    page: pd.DataFrame, codes: Sequence[str]
) -> tuple[dict[str, pd.DataFrame], int]:
    """保留每股输入行序和列类型，按股票代码顺序返回分组。"""
    expected = doris_io.validate_codes(codes)
    if "code" not in page:
        raise ValueError("page requires code")
    if page.empty:
        return {}, 0
    normalized = page["code"].astype("string")
    if normalized.isna().any():
        raise doris_io.DorisQueryError("Doris returned NULL in the code column")
    positions, distinct = pd.factorize(normalized, sort=False)
    groups, retained, _ = _group_code_indices(positions, distinct, expected)
    frames = {}
    for code, indices in groups.items():
        frame = page.iloc[indices].reset_index(drop=True)
        frame["code"] = pd.Series(code, index=frame.index, dtype=normalized.dtype)
        frames[code] = frame
    return frames, retained


def stock_page_to_pandas(page: pa.Table) -> pd.DataFrame:
    """复用已有逐股输入身份的列类型与补齐后的代码。"""
    frame = page.to_pandas(split_blocks=True, use_threads=False)
    frame["code"] = frame["code"].astype("string")
    return frame


def _group_arrow_page(table: pa.Table, codes: Sequence[str]):
    import pyarrow as pa
    import pyarrow.compute as pc

    code_index = table.schema.get_field_index("code")
    code_column = table.column(code_index)
    if code_column.null_count:
        raise doris_io.DorisQueryError("Doris returned NULL in the code column")
    # Pandas 会对整列可空整数改变 dtype，旧包也会将浮点 NaN 写作 Arrow null。
    if (any(pa.types.is_integer(col.type) and col.null_count for col in table.columns)
            or ("price" in table.column_names and pc.any(pc.is_nan(table["price"])).as_py())):
        return group_code_page(table.to_pandas(split_blocks=True), codes)
    expected = doris_io.validate_codes(codes)
    if len(expected) == 1 and pc.all(pc.equal(code_column, expected[0])).as_py():
        return {expected[0]: table}, len(table)
    encoded = pc.dictionary_encode(code_column.combine_chunks())
    groups, retained, indices = _group_code_indices(encoded.indices.to_numpy(), encoded.dictionary.to_pylist(),
                                           expected)
    if not groups:
        return {}, 0
    # 同一有界页只聚拢一次。各股切片保留分组前的行序。
    if indices is None:
        indices = np.concatenate(tuple(groups.values()))
    selected = table.take(indices)
    code_field = table.schema.field(code_index)
    frames = {}
    offset = 0
    for code, rows in groups.items():
        count = len(rows)
        frame = selected.slice(offset, count)
        frames[code] = frame.set_column(code_index, code_field, pa.repeat(code, count))
        offset += count
    return frames, retained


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
    arrow_frames: bool = False,
) -> PageProcessing:
    """完整页读完后解析；数据库页大小与 parser block 分别受限。"""
    if spec.code_range is None or spec.codes is None or "code" not in spec.columns:
        raise ValueError("payload requires a code-range spec with explicit codes")
    if parser not in {"incremental", "buffered"}:
        raise ValueError("parser must be incremental or buffered")
    if arrow_frames and parser != "buffered":
        raise ValueError("Arrow stock pages require the buffered parser")
    if isinstance(threads, bool) or not isinstance(threads, int) or not 1 <= threads <= 16:
        raise ValueError("threads must be within 1..16")
    if min(max_bytes, max_rows, block_size) <= 0:
        raise ValueError("page limits must be positive")
    from .native_page_groups import PipePage
    packet = data if isinstance(data, PipePage) else None
    if packet is not None:
        data = packet.data
    if len(data) > max_bytes:
        raise doris_io.DorisQueryError("page exceeded byte budget")
    lines = packet.rows if packet is not None else data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
    if lines > max_rows:
        raise doris_io.DorisQueryError("page exceeded row budget")
    started = time.perf_counter()
    cpu_started = time.process_time()
    if not len(data):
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
        page = table if arrow_frames else table.to_pandas(split_blocks=True)
    parse_seconds = time.perf_counter() - started
    if len(page) > max_rows:
        raise doris_io.DorisQueryError("page exceeded row budget")
    grouping_started = time.perf_counter()
    group = _group_arrow_page if arrow_frames else group_code_page
    frames, retained = group(page, spec.codes)
    grouping_seconds = time.perf_counter() - grouping_started
    return PageProcessing(
        frames, len(page), retained, parse_seconds, grouping_seconds,
        time.process_time() - cpu_started,
    )
