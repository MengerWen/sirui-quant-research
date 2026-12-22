"""开发期物理二极管 (DevSealedCatalog) 与 AST 裸读静态门禁。

严格强制开发期时间上界 max_date='2025-09-30'：
1. 路径与分区层前置硬拦截：任何文件名或分区路径含 > max_date 的日期/月份立即拒绝，不打开句柄；
2. Parquet 元数据层前置硬拦截：打开文件后先核验全部日期/时间列的 RowGroup statistics.max，
   凡含 > max_date 的未截断跨期整表一律拒绝解码；
3. 解码后二次硬断言：实读全部日期/时间列二次断言 max(date) <= max_date，缺日期列且无已验分区日期亦拒绝；
4. 一次性物理截断物化：仅在物化只读切片时用 Arrow 谓词过滤 <= max_date 落盘并固化 SHA-256 清单，
   严禁任何 > max_date 行进入统计或计算。
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Any, Callable, Iterable

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

DEV_MIN_DATE = "2024-01-02"
DEV_MAX_DATE = "2025-09-30"

DATE_CANDIDATE_COLUMNS = (
    "date",
    "trade_date",
    "trading_date",
    "dt",
    "timestamp",
    "datetime",
)

FORBIDDEN_PARQUET_CALLS = frozenset({
    "read_parquet",
    "read_table",
    "dataset",
    "open_dataset",
    "ParquetFile",
    "ParquetDataset",
})

FORBIDDEN_EXPORT_KEYS = frozenset({
    "code",
    "codes",
    "rq_code",
    "order_book_id",
    "ticker",
    "symbol",
    "stock_id",
    "order_id",
    "sec_code",
})

_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_PARTITION_KV_RE = re.compile(
    r"^(?:date|dt|trade_date|month)=(\d{4}-\d{2}-\d{2}|\d{4}-\d{2}|\d{8}|\d{6})$"
)
_YEAR_KV_RE = re.compile(r"^year=(\d{4})$")
_MONTH_KV_RE = re.compile(r"^month=(\d{1,2})$")
_PURE_YM_RE = re.compile(r"^(\d{4})-(\d{2})$")
_PURE_COMPACT_YMD_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_PURE_COMPACT_YM_RE = re.compile(r"^(\d{4})(\d{2})$")
_HEX_SHA_RE = re.compile(r"^[a-f0-9]{40}$|^[a-f0-9]{64}$")
_ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
_STOCK_LIKE_RE = re.compile(r"(?<![0-9A-Za-z])[036]\d{5}(?![0-9A-Za-z])")
_EXCH_CODE_RE = re.compile(r"\b\d{6}\.(?:XSHE|XSHG|SH|SZ)\b")
_FUT_CONTRACT_RE = re.compile(r"(?<![A-Za-z])(?:IF|IC|IM|IH)\d{4}(?![0-9A-Za-z])")


class CatalogBoundaryError(ValueError):
    """开发期数据边界违规（路径越界、跨期整表元数据越界、实读日期越界或未登记切片）。"""


def validate_iso_date(day_str: str) -> str:
    if not isinstance(day_str, str) or len(day_str) != 10:
        raise CatalogBoundaryError(f"非法 ISO 日期格式: {day_str!r}")
    try:
        parsed = date.fromisoformat(day_str)
    except ValueError as exc:
        raise CatalogBoundaryError(f"非法 ISO 日期: {day_str!r}") from exc
    if parsed.isoformat() != day_str:
        raise CatalogBoundaryError(f"非规范 ISO 日期: {day_str!r}")
    return day_str


def assert_zero_security_codes(obj: Any, *, path: str = "$") -> None:
    """递归校验导出回执不含任何证券代码、期货合约代码及非有限浮点数。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            k_str = str(k)
            if k_str.lower() in FORBIDDEN_EXPORT_KEYS:
                raise ValueError(f"{path}.{k_str}: 导出对象严禁包含证券标识字段")
            assert_zero_security_codes(k_str, path=f"{path}.<key:{k_str}>")
            assert_zero_security_codes(v, path=f"{path}.{k_str}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            assert_zero_security_codes(item, path=f"{path}[{idx}]")
    elif isinstance(obj, str):
        if _HEX_SHA_RE.fullmatch(obj) or _ISO_DATETIME_RE.fullmatch(obj):
            return
        if _STOCK_LIKE_RE.search(obj) or _EXCH_CODE_RE.search(obj) or _FUT_CONTRACT_RE.search(obj):
            raise ValueError(f"{path}: 检测到疑似证券或合约代码字面量")
    elif isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError(f"{path}: 导出浮点数必须有限")
    elif obj is not None and not isinstance(obj, (bool, int)):
        raise ValueError(f"{path}: 不支持的导出标量类型 {type(obj).__name__}")


def file_sha256(path: Path) -> str:
    h = sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _normalize_stat_date(raw_val: Any) -> str | None:
    if raw_val is None:
        return None
    if isinstance(raw_val, bytes):
        raw_val = raw_val.decode("utf-8", errors="replace")
    if isinstance(raw_val, datetime):
        return raw_val.date().isoformat()
    if isinstance(raw_val, date):
        return raw_val.isoformat()
    text = str(raw_val).strip()
    if len(text) >= 10 and _ISO_DATE_RE.match(text[:10]):
        return validate_iso_date(text[:10])
    return None


def extract_path_date_tokens(path: str | Path) -> tuple[list[str], list[str]]:
    """从路径各段与文件名提取显式日期 (YYYY-MM-DD) 与月份 (YYYY-MM) 标记。"""
    p_str = str(path).replace("\\", "/")
    parts = [seg for seg in p_str.split("/") if seg]
    if ".." in parts:
        raise CatalogBoundaryError(f"禁止路径穿越: {path}")

    found_dates: list[str] = []
    found_months: list[str] = []
    pending_year: str | None = None

    for idx, seg in enumerate(parts):
        is_last = idx == len(parts) - 1
        stem = seg.split(".", 1)[0] if is_last else seg

        for iso_hit in _ISO_DATE_RE.findall(seg):
            found_dates.append(validate_iso_date(iso_hit))

        ym_kv = _YEAR_KV_RE.match(seg)
        if ym_kv:
            pending_year = ym_kv.group(1)
            continue
        m_kv = _MONTH_KV_RE.match(seg)
        if m_kv and pending_year is not None:
            m_num = int(m_kv.group(1))
            if not 1 <= m_num <= 12:
                raise CatalogBoundaryError(f"非法分区月份: {path}")
            found_months.append(f"{pending_year}-{m_num:02d}")
            pending_year = None
            continue
        pending_year = None

        kv = _PARTITION_KV_RE.match(seg)
        token = kv.group(1) if kv else stem
        if _PURE_YM_RE.match(token):
            m_num = int(token[5:7])
            if not 1 <= m_num <= 12:
                raise CatalogBoundaryError(f"非法月份标记: {path}")
            found_months.append(token)
        elif (kv or is_last) and _PURE_COMPACT_YMD_RE.match(token):
            y, m, d = token[:4], token[4:6], token[6:8]
            if 1990 <= int(y) <= 2100:
                found_dates.append(validate_iso_date(f"{y}-{m}-{d}"))
        elif (kv or is_last) and _PURE_COMPACT_YM_RE.match(token):
            y, m = token[:4], token[4:6]
            if 1990 <= int(y) <= 2100 and 1 <= int(m) <= 12:
                found_months.append(f"{y}-{m}")

    return found_dates, found_months


def assert_path_within_cutoff(path: str | Path, max_date: str = DEV_MAX_DATE) -> str | None:
    """路径与分区层硬拦截：存在 > max_date 的日期或月份分区时在打开文件前直接阻断。

    返回从路径中唯一识别出的最大合法分区日期（若路径仅含月份则返回该月上界，若均无则返回 None）。
    """
    max_d = validate_iso_date(max_date)
    max_ym = max_d[:7]
    found_dates, found_months = extract_path_date_tokens(path)

    for d in found_dates:
        if d > max_d:
            raise CatalogBoundaryError(f"路径日期越过开发期上界 ({d} > {max_d}): {path}")
    for ym in found_months:
        if ym > max_ym:
            raise CatalogBoundaryError(f"路径月份分区越过开发期上界 ({ym} > {max_ym}): {path}")

    if found_dates:
        return max(found_dates)
    if found_months:
        best_ym = max(found_months)
        return max_d if best_ym == max_ym else f"{best_ym}-31"
    return None


def _find_date_columns(schema_names: Iterable[str], explicit_date_col: str | None = None) -> list[str]:
    names = list(schema_names)
    if explicit_date_col is not None:
        if explicit_date_col not in names:
            raise CatalogBoundaryError(f"指定日期列 {explicit_date_col!r} 不在 Parquet schema 中: {names}")
        return [explicit_date_col]
    lower_to_orig = {n.lower(): n for n in names}
    return [lower_to_orig[c] for c in DATE_CANDIDATE_COLUMNS if c in lower_to_orig]


def assert_parquet_metadata_within_cutoff(
    pf: pq.ParquetFile,
    *,
    max_date: str = DEV_MAX_DATE,
    source_label: str = "<buffer>",
    date_col: str | None = None,
    has_verified_partition_date: bool = False,
) -> list[str]:
    """Parquet 元数据层硬拦截：禁止打开任何 RowGroup statistics 含 > max_date 的未截断整表。"""
    max_d = validate_iso_date(max_date)
    schema_names = pf.schema_arrow.names
    date_cols = _find_date_columns(schema_names, date_col)
    if not date_cols and not has_verified_partition_date:
        raise CatalogBoundaryError(
            f"Parquet 缺少日期/时间列且无已核验分区日期，拒绝盲读: {source_label}"
        )

    md = pf.metadata
    for col_name in date_cols:
        col_idx = schema_names.index(col_name)
        for rg_i in range(md.num_row_groups):
            rg = md.row_group(rg_i)
            if rg.num_rows == 0:
                continue
            st = rg.column(col_idx).statistics
            if st is None or not st.has_min_max:
                if not has_verified_partition_date:
                    raise CatalogBoundaryError(
                        f"未分区整表 {source_label} 列 {col_name} RowGroup[{rg_i}] 缺失 min/max 统计元数据，拒绝打开"
                    )
                continue
            stat_max = _normalize_stat_date(st.max)
            if stat_max is None:
                if not has_verified_partition_date:
                    raise CatalogBoundaryError(
                        f"未分区整表 {source_label} 列 {col_name} RowGroup[{rg_i}] max 统计不可解析: {st.max!r}"
                    )
                continue
            if stat_max > max_d:
                raise CatalogBoundaryError(
                    f"禁止打开含越界元数据的未截断整表 {source_label}: "
                    f"列 {col_name} RowGroup[{rg_i}] metadata.max={stat_max} > {max_d}"
                )
    return date_cols


def _extract_column_min_max_iso_date(col: pa.ChunkedArray | pa.Array, source_label: str) -> tuple[str, str]:
    if len(col) == 0:
        raise CatalogBoundaryError(f"日期列为空，无法核验边界: {source_label}")
    if col.null_count == len(col):
        raise CatalogBoundaryError(f"日期列全为 null，拒绝签收: {source_label}")

    arr = col.combine_chunks() if isinstance(col, pa.ChunkedArray) else col
    if pa.types.is_dictionary(arr.type):
        arr = arr.dictionary_decode()

    if pa.types.is_date(arr.type) or pa.types.is_timestamp(arr.type):
        mm = pc.min_max(arr).as_py()
        d_min = _normalize_stat_date(mm["min"])
        d_max = _normalize_stat_date(mm["max"])
        if d_min is None or d_max is None:
            raise CatalogBoundaryError(f"时间列 min/max 无法解析为日期: {source_label}")
        return d_min, d_max

    str_arr = pc.utf8_slice_codeunits(pc.cast(arr, pa.string()), 0, 10)
    mm = pc.min_max(str_arr).as_py()
    d_min = _normalize_stat_date(mm["min"])
    d_max = _normalize_stat_date(mm["max"])
    if d_min is None or d_max is None:
        raise CatalogBoundaryError(f"字符串日期列含非法日期格式: {source_label}")
    return d_min, d_max


def assert_table_dates_within_cutoff(
    table: pa.Table,
    date_cols: Iterable[str],
    *,
    max_date: str = DEV_MAX_DATE,
    source_label: str = "<buffer>",
    partition_date: str | None = None,
) -> str:
    """读取后二次硬断言：对实读出的全部日期/时间列核验 max(date) <= max_date。"""
    max_d = validate_iso_date(max_date)
    date_cols = list(date_cols)
    observed_max: str | None = None

    if partition_date is not None:
        p_d = validate_iso_date(partition_date)
        if p_d > max_d:
            raise CatalogBoundaryError(f"分区日期越界 ({p_d} > {max_d}): {source_label}")
        observed_max = p_d

    if len(table) == 0:
        if observed_max is not None:
            return observed_max
        if date_cols:
            return ""
        raise CatalogBoundaryError(f"空表且缺少日期列与分区日期: {source_label}")

    for col_name in date_cols:
        _, col_max = _extract_column_min_max_iso_date(table[col_name], f"{source_label}:{col_name}")
        if col_max > max_d:
            raise CatalogBoundaryError(
                f"实读数据越过开发期上界 ({col_name} max={col_max} > {max_d}): {source_label}"
            )
        if observed_max is None or col_max > observed_max:
            observed_max = col_max

    if observed_max is None:
        raise CatalogBoundaryError(f"表缺少可核验日期列与分区日期: {source_label}")
    return observed_max


@dataclass(frozen=True)
class SealedSliceRecord:
    key: str
    path: str
    sha256: str
    bytes: int
    rows: int
    min_date: str
    max_date: str


class DevSealedCatalog:
    """开发期唯一合法 Parquet 数据读取二极管 (默认冻结 max_date='2025-09-30')。"""

    def __init__(
        self,
        *,
        max_date: str = DEV_MAX_DATE,
        manifest_path: str | Path | None = None,
        byte_reader: Callable[[dict[str, Any]], bytes] | None = None,
    ) -> None:
        self.max_date = validate_iso_date(max_date)
        if self.max_date > DEV_MAX_DATE:
            raise CatalogBoundaryError(
                f"开发期二极管不允许设置高于 {DEV_MAX_DATE} 的 max_date: {self.max_date}"
            )
        self._byte_reader = byte_reader
        self.manifest_path = Path(manifest_path) if manifest_path is not None else None
        self.slices: dict[str, SealedSliceRecord] = {}
        if self.manifest_path is not None:
            self._load_manifest(self.manifest_path)

    def _load_manifest(self, manifest_path: Path) -> None:
        doc = json.loads(manifest_path.read_text(encoding="utf-8"))
        if doc.get("max_date") != self.max_date:
            raise CatalogBoundaryError(
                f"清单 max_date={doc.get('max_date')!r} 与二极管 {self.max_date!r} 不一致"
            )
        if doc.get("database_queries") != 0:
            raise CatalogBoundaryError("开发期清单 database_queries 必须严格为 0")
        assert_zero_security_codes(doc)
        base_dir = Path(doc.get("sealed_root", manifest_path.parent))
        for key, item in doc.get("slices", {}).items():
            s_max = validate_iso_date(item["max_date"])
            if s_max > self.max_date:
                raise CatalogBoundaryError(f"清单切片 {key} max_date={s_max} 越界")
            rel_or_abs = Path(item["relative_path"])
            resolved = rel_or_abs if rel_or_abs.is_absolute() else (base_dir / rel_or_abs)
            self.slices[key] = SealedSliceRecord(
                key=key,
                path=str(resolved),
                sha256=str(item["sha256"]),
                bytes=int(item["bytes"]),
                rows=int(item["rows"]),
                min_date=validate_iso_date(item["min_date"]),
                max_date=s_max,
            )

    def read_sealed_slice(self, key: str, columns: list[str] | None = None) -> pa.Table:
        if key not in self.slices:
            raise CatalogBoundaryError(f"未在 catalog_manifest 登记的开发期切片: {key!r}")
        rec = self.slices[key]
        return self.read_parquet(
            {"path": rec.path, "sha256": rec.sha256, "bytes": rec.bytes},
            columns=columns,
        )

    def read_parquet(
        self,
        source: str | Path | dict[str, Any],
        columns: list[str] | None = None,
        *,
        partition_date: str | None = None,
        date_col: str | None = None,
    ) -> pa.Table:
        """经三层边界校验（路径分区 -> Parquet元数据 -> 解码后实值）读取 Arrow Table。"""
        if isinstance(source, dict):
            raw_path = source["path"]
            expected_sha = source.get("sha256")
            expected_bytes = source.get("bytes")
        else:
            raw_path = source
            expected_sha = None
            expected_bytes = None

        path_obj = Path(raw_path)
        inferred_part_date = assert_path_within_cutoff(path_obj, self.max_date)
        if partition_date is not None:
            p_checked = validate_iso_date(partition_date)
            if p_checked > self.max_date:
                raise CatalogBoundaryError(f"显式分区日期越界 ({p_checked} > {self.max_date}): {path_obj}")
            effective_part_date: str | None = p_checked
        elif inferred_part_date is not None and not inferred_part_date.endswith("-31"):
            effective_part_date = inferred_part_date
        elif inferred_part_date is not None:
            try:
                effective_part_date = validate_iso_date(inferred_part_date)
            except CatalogBoundaryError:
                effective_part_date = None
        else:
            effective_part_date = None

        has_partition_bound = inferred_part_date is not None or effective_part_date is not None

        if path_obj.is_file():
            raw_bytes = path_obj.read_bytes()
        elif isinstance(source, dict):
            reader = self._byte_reader
            if reader is None:
                from .inputs import read_bytes as default_s3_reader
                reader = default_s3_reader
            raw_bytes = reader(source)
        else:
            raise FileNotFoundError(f"开发期输入文件不存在: {path_obj}")

        if expected_bytes is not None and len(raw_bytes) != int(expected_bytes):
            raise CatalogBoundaryError(
                f"文件字节长度不符 ({len(raw_bytes)} != {expected_bytes}): {path_obj}"
            )
        if expected_sha is not None:
            actual_sha = sha256(raw_bytes).hexdigest()
            if actual_sha != expected_sha:
                raise CatalogBoundaryError(
                    f"文件 SHA-256 校验不符 ({actual_sha} != {expected_sha}): {path_obj}"
                )

        return self.read_parquet_bytes(
            raw_bytes,
            columns=columns,
            partition_date=effective_part_date,
            has_verified_partition_bound=has_partition_bound,
            source_label=str(path_obj),
            date_col=date_col,
        )

    def read_parquet_bytes(
        self,
        raw_bytes: bytes,
        columns: list[str] | None = None,
        *,
        partition_date: str | None = None,
        has_verified_partition_bound: bool = False,
        source_label: str = "<memory_buffer>",
        date_col: str | None = None,
    ) -> pa.Table:
        if partition_date is not None:
            p_checked = validate_iso_date(partition_date)
            if p_checked > self.max_date:
                raise CatalogBoundaryError(f"缓冲区显式分区日期越界 ({p_checked} > {self.max_date}): {source_label}")
            has_verified_partition_bound = True

        pf = pq.ParquetFile(pa.BufferReader(raw_bytes))
        date_cols = assert_parquet_metadata_within_cutoff(
            pf,
            max_date=self.max_date,
            source_label=source_label,
            date_col=date_col,
            has_verified_partition_date=has_verified_partition_bound,
        )

        if columns is None:
            read_cols = None
            extra_cols: list[str] = []
        else:
            avail_set = set(pf.schema_arrow.names)
            missing = [c for c in columns if c not in avail_set]
            if missing:
                raise KeyError(f"{source_label} 缺少请求列: {missing}")
            extra_cols = [c for c in date_cols if c not in columns]
            read_cols = [*columns, *extra_cols]

        table = pf.read(columns=read_cols, use_threads=False)
        assert_table_dates_within_cutoff(
            table,
            date_cols,
            max_date=self.max_date,
            source_label=source_label,
            partition_date=partition_date,
        )
        if extra_cols:
            table = table.select(columns)
        return table

    def schema_names(
        self,
        raw_bytes: bytes,
        *,
        partition_date: str | None = None,
        source_label: str = "<memory_buffer>",
    ) -> list[str]:
        """在强制核验 Parquet 元数据不越界的前提下返回列名列表。"""
        has_bound = False
        if partition_date is not None:
            p_checked = validate_iso_date(partition_date)
            if p_checked > self.max_date:
                raise CatalogBoundaryError(f"分区日期越界 ({p_checked} > {self.max_date})")
            has_bound = True
        pf = pq.ParquetFile(pa.BufferReader(raw_bytes))
        assert_parquet_metadata_within_cutoff(
            pf,
            max_date=self.max_date,
            source_label=source_label,
            has_verified_partition_date=has_bound,
        )
        return list(pf.schema_arrow.names)


DEFAULT_DEV_CATALOG = DevSealedCatalog(max_date=DEV_MAX_DATE)


def scan_ast_raw_parquet_violations(package_root: str | Path) -> list[dict[str, Any]]:
    """AST 静态扫描：拦截 package_root 内除 dev_catalog.py 外一切裸调
    read_parquet / read_table / dataset / open_dataset / ParquetFile / ParquetDataset。
    """
    root = Path(package_root).resolve()
    violations: list[dict[str, Any]] = []

    for py_path in sorted(root.rglob("*.py")):
        if py_path.name == "dev_catalog.py" and py_path.parent == root:
            continue
        source_text = py_path.read_text(encoding="utf-8")
        violations.extend(
            scan_source_for_raw_parquet_violations(
                source_text,
                rel_path=py_path.relative_to(root).as_posix(),
            )
        )
    return violations


def scan_source_for_raw_parquet_violations(
    source_text: str,
    *,
    rel_path: str = "<inline>",
) -> list[dict[str, Any]]:
    tree = ast.parse(source_text, filename=rel_path)
    violations: list[dict[str, Any]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "pyarrow.dataset" or alias.name.endswith(".dataset"):
                    violations.append({
                        "file": rel_path,
                        "line": node.lineno,
                        "kind": "import",
                        "symbol": alias.name,
                    })
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "pyarrow.dataset" or mod.endswith(".dataset"):
                violations.append({
                    "file": rel_path,
                    "line": node.lineno,
                    "kind": "import_from_module",
                    "symbol": mod,
                })
            for alias in node.names:
                if alias.name in FORBIDDEN_PARQUET_CALLS:
                    violations.append({
                        "file": rel_path,
                        "line": node.lineno,
                        "kind": "import_from_name",
                        "symbol": f"{mod}.{alias.name}" if mod else alias.name,
                    })
        elif isinstance(node, ast.Call):
            fn = node.func
            call_name: str | None = None
            if isinstance(fn, ast.Name) and fn.id in FORBIDDEN_PARQUET_CALLS:
                call_name = fn.id
            elif isinstance(fn, ast.Attribute) and fn.attr in FORBIDDEN_PARQUET_CALLS:
                # 允许且仅允许显式通过 catalog.read_parquet(...) 调用二极管接口
                is_catalog_method = fn.attr == "read_parquet" and not (
                    isinstance(fn.value, ast.Name) and fn.value.id in {"pd", "pandas", "pq", "parquet", "dd", "pl"}
                )
                if not is_catalog_method:
                    call_name = fn.attr
            if call_name is not None:
                violations.append({
                    "file": rel_path,
                    "line": node.lineno,
                    "kind": "call",
                    "symbol": call_name,
                })
    return violations


def _make_readonly(path: Path) -> None:
    mode = path.stat().st_mode
    path.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def materialize_truncated_parquet_slice(
    raw_source_bytes: bytes,
    *,
    source_sha256: str,
    out_path: Path,
    date_col: str = "date",
    max_date: str = DEV_MAX_DATE,
) -> dict[str, Any]:
    """一次性将跨期原始 Parquet 表在 Arrow I/O 层按 date <= max_date 物理截断落盘为只读切片。

    仅保留 <= max_date 行并立即释放原始缓冲区，严禁对 > max_date 行做任何统计或计算。
    """
    max_d = validate_iso_date(max_date)
    actual_src_sha = sha256(raw_source_bytes).hexdigest()
    if actual_src_sha != source_sha256:
        raise CatalogBoundaryError(f"原始跨期表 SHA-256 校验失败: {actual_src_sha} != {source_sha256}")
    source_bytes_len = len(raw_source_bytes)

    raw_table = pq.ParquetFile(io.BytesIO(raw_source_bytes)).read(use_threads=False)
    del raw_source_bytes
    if date_col not in raw_table.schema.names:
        raise CatalogBoundaryError(f"待截断表缺少日期列 {date_col!r}")

    col = raw_table[date_col]
    if pa.types.is_date(col.type) or pa.types.is_timestamp(col.type):
        date_iso = pc.utf8_slice_codeunits(pc.cast(col, pa.string()), 0, 10)
    else:
        date_iso = pc.utf8_slice_codeunits(pc.cast(col, pa.string()), 0, 10)

    keep_mask = pc.and_(pc.is_valid(date_iso), pc.less_equal(date_iso, pa.scalar(max_d)))
    truncated = raw_table.filter(keep_mask)
    del raw_table, col, date_iso, keep_mask

    if len(truncated) == 0:
        raise CatalogBoundaryError(f"截断后 <= {max_d} 结果为空表: {out_path}")

    d_min, d_max = _extract_column_min_max_iso_date(truncated[date_col], str(out_path))
    if d_max > max_d:
        raise CatalogBoundaryError(f"截断失败，最大日期仍越界: {d_max} > {max_d}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        os.chmod(out_path, stat.S_IRUSR | stat.S_IWUSR)
        out_path.unlink()

    pq.write_table(
        truncated,
        out_path,
        compression="zstd",
        write_statistics=True,
        row_group_size=max(1, len(truncated)),
    )
    _make_readonly(out_path)

    out_bytes = out_path.read_bytes()
    out_sha = sha256(out_bytes).hexdigest()

    # 立即用物理二极管二次回读验真（核验 Parquet metadata.max <= max_date 且实读 <= max_date）
    verifier = DevSealedCatalog(max_date=max_d)
    roundtrip = verifier.read_parquet(
        {"path": str(out_path), "sha256": out_sha, "bytes": len(out_bytes)},
        date_col=date_col,
    )
    if len(roundtrip) != len(truncated):
        raise CatalogBoundaryError("截断切片回读行数不一致")

    return {
        "sha256": out_sha,
        "bytes": len(out_bytes),
        "rows": int(len(truncated)),
        "min_date": d_min,
        "max_date": d_max,
        "parquet_metadata_max_date": d_max,
        "read_only": True,
        "source_sha256": source_sha256,
        "source_bytes": int(source_bytes_len),
    }


def materialize_wangly_dev_sealed_inputs(
    out_dir: str | Path,
    *,
    futures_root: str | Path = "/home/wangly/hdd-store/outputs/sirui/imported/wenjie/rqdata-futures-contracts/rq-futures-contracts-20261102-r01",
    futures_manifest_sha: str = "121199cdfd45bd31205e811183f4e9cd1a9330bea169f39c53f81e42594933ee",
    industry_root: str | Path | None = None,
    industry_manifest_sha: str | None = None,
    max_date: str = DEV_MAX_DATE,
    byte_reader: Callable[[dict[str, Any]], bytes] | None = None,
    network_audit: str = "offline_verified_bytes",
) -> dict[str, Any]:
    """在 wangly 热区一次性物理截断跨期整表输入（股指期货 daily.parquet 与 coverage.parquet）
    并生成零证券代码的只读 catalog_manifest.json 与 SHA256SUMS.txt。
    """
    max_d = validate_iso_date(max_date)
    if max_d != DEV_MAX_DATE:
        raise CatalogBoundaryError(f"正式开发期物化 max_date 必须为 {DEV_MAX_DATE}")

    if byte_reader is None:
        from .inputs import read_bytes as default_reader
        byte_reader = default_reader

    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    fut_root = Path(futures_root)

    fut_man_raw = byte_reader({
        "path": str(fut_root / "TRANSFER_MANIFEST.json"),
        "sha256": futures_manifest_sha,
    })
    fut_man = json.loads(fut_man_raw)
    files_by_rel = {row["path"]: row for row in fut_man["files"]}

    slices: dict[str, Any] = {}
    sealed_files_for_sums: list[str] = []

    for key, src_rel, dst_rel in (
        ("futures_daily", "daily.parquet", "futures/daily.parquet"),
        ("futures_coverage", "coverage.parquet", "futures/coverage.parquet"),
    ):
        src_entry = files_by_rel[src_rel]
        raw_buf = byte_reader({
            "path": str(fut_root / src_rel),
            "sha256": src_entry["sha256"],
            "bytes": src_entry["bytes"],
        })
        dst_path = out_root / dst_rel
        meta = materialize_truncated_parquet_slice(
            raw_buf,
            source_sha256=src_entry["sha256"],
            out_path=dst_path,
            date_col="date",
            max_date=max_d,
        )
        del raw_buf
        meta["relative_path"] = dst_rel
        meta["source_manifest_sha256"] = futures_manifest_sha
        slices[key] = meta
        sealed_files_for_sums.append(dst_rel)

    if industry_root is not None and industry_manifest_sha is not None:
        ind_r = Path(industry_root)
        ind_man = json.loads(
            byte_reader({
                "path": str(ind_r / "TRANSFER_MANIFEST.json"),
                "sha256": industry_manifest_sha,
            })
        )
        ind_files = {row["path"]: row for row in ind_man["files"]}
        if "index-000300.parquet" in ind_files:
            idx_entry = ind_files["index-000300.parquet"]
            idx_buf = byte_reader({
                "path": str(ind_r / "index-000300.parquet"),
                "sha256": idx_entry["sha256"],
                "bytes": idx_entry["bytes"],
            })
            dst_idx_rel = "benchmarks/csi300_daily.parquet"
            idx_meta = materialize_truncated_parquet_slice(
                idx_buf,
                source_sha256=idx_entry["sha256"],
                out_path=out_root / dst_idx_rel,
                date_col="date",
                max_date=max_d,
            )
            del idx_buf
            idx_meta["relative_path"] = dst_idx_rel
            idx_meta["source_manifest_sha256"] = industry_manifest_sha
            slices["csi300_benchmark_daily"] = idx_meta
            sealed_files_for_sums.append(dst_idx_rel)

    # 统计分片源中 <= 2025-09-30 的合法分片清单摘要（不触碰任何 > 2025-09-30 文件）
    dev_minute_shards = 0
    blocked_post_dev_minute_shards = 0
    max_minute_shard_date = ""
    for rel_p in files_by_rel:
        if not (rel_p.startswith("minute/") and rel_p.endswith(".parquet")):
            continue
        try:
            p_d = assert_path_within_cutoff(rel_p, max_d)
        except CatalogBoundaryError:
            blocked_post_dev_minute_shards += 1
            continue
        dev_minute_shards += 1
        if p_d and p_d > max_minute_shard_date:
            max_minute_shard_date = p_d

    overall_max = max(s["max_date"] for s in slices.values())
    if max_minute_shard_date:
        overall_max = max(overall_max, max_minute_shard_date)
    if overall_max > max_d:
        raise CatalogBoundaryError(f"汇总 max_date 越界: {overall_max} > {max_d}")

    manifest_doc: dict[str, Any] = {
        "schema": "t0fp.dev_sealed_catalog_manifest.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dev_min_date": DEV_MIN_DATE,
        "max_date": max_d,
        "observed_max_date": overall_max,
        "database_queries": 0,
        "network_audit": network_audit,
        "dev_catalog_py_sha256": file_sha256(Path(__file__).resolve()),
        "sealed_root": out_root.as_posix(),
        "slices": slices,
        "futures_minute_partition_audit": {
            "source_manifest_sha256": futures_manifest_sha,
            "allowed_dev_shards": dev_minute_shards,
            "blocked_post_dev_shards": blocked_post_dev_minute_shards,
            "max_allowed_shard_date": max_minute_shard_date,
        },
    }
    assert_zero_security_codes(manifest_doc)

    manifest_path = out_root / "catalog_manifest.json"
    if manifest_path.exists():
        os.chmod(manifest_path, stat.S_IRUSR | stat.S_IWUSR)
        manifest_path.unlink()
    manifest_bytes = (
        json.dumps(manifest_doc, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    ).encode("utf-8")
    manifest_path.write_bytes(manifest_bytes)
    _make_readonly(manifest_path)
    sealed_files_for_sums.append("catalog_manifest.json")

    # 写 SHA256SUMS.txt 并逐项回读核验
    sums_path = out_root / "SHA256SUMS.txt"
    if sums_path.exists():
        os.chmod(sums_path, stat.S_IRUSR | stat.S_IWUSR)
        sums_path.unlink()
    lines = [
        f"{file_sha256(out_root / rel)}  {rel}\n"
        for rel in sorted(sealed_files_for_sums)
    ]
    sums_path.write_text("".join(lines), encoding="utf-8", newline="\n")
    _make_readonly(sums_path)

    # 通过带清单的 DevSealedCatalog 完整回读所有物化切片做闭环自检
    cat = DevSealedCatalog(max_date=max_d, manifest_path=manifest_path)
    for key, meta in slices.items():
        tbl = cat.read_sealed_slice(key)
        if len(tbl) != meta["rows"]:
            raise CatalogBoundaryError(f"切片 {key} 清单回读行数不符")

    return manifest_doc


def _cli() -> int:
    parser = argparse.ArgumentParser(description="物化并核验开发期物理截断输入切片")
    sub = parser.add_subparsers(dest="cmd", required=True)
    m_p = sub.add_parser("materialize")
    m_p.add_argument("--out-dir", type=Path, required=True)
    m_p.add_argument(
        "--futures-root",
        type=Path,
        default=Path(
            "/home/wangly/hdd-store/outputs/sirui/imported/wenjie/rqdata-futures-contracts/rq-futures-contracts-20261102-r01"
        ),
    )
    m_p.add_argument(
        "--futures-manifest-sha",
        default="121199cdfd45bd31205e811183f4e9cd1a9330bea169f39c53f81e42594933ee",
    )
    m_p.add_argument(
        "--industry-root",
        type=Path,
        default=Path(
            "/home/wangly/hdd-store/outputs/sirui/imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01"
        ),
    )
    m_p.add_argument(
        "--industry-manifest-sha",
        default="eb361c5b593d7d32b6855c194a6e83222098d5244edc12b436d06b4443cf58cb",
    )
    args = parser.parse_args()
    if args.cmd == "materialize":
        from .__main__ import constrain_io
        io_guard = constrain_io("XSHE")
        doc = materialize_wangly_dev_sealed_inputs(
            args.out_dir,
            futures_root=args.futures_root,
            futures_manifest_sha=args.futures_manifest_sha,
            industry_root=args.industry_root,
            industry_manifest_sha=args.industry_manifest_sha,
            network_audit="python_socket_connect_storage_only",
        )
        if io_guard.blocked != 0:
            raise RuntimeError("检测到非本桶对象存储连接")
        print(json.dumps({
            "status": "ok",
            "max_date": doc["max_date"],
            "observed_max_date": doc["observed_max_date"],
            "database_queries": doc["database_queries"],
            "slices": {k: {"rows": v["rows"], "sha256": v["sha256"]} for k, v in doc["slices"].items()},
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
