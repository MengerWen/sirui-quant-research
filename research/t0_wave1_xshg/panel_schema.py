"""全天因果快照面板二进制 ABI、退出时点算子与无损 float32 DevSealedCatalog Parquet 读写契约。"""
from __future__ import annotations

import io
from typing import Sequence

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, DevSealedCatalog, validate_iso_date

SECOND_NS = 1_000_000_000
MINUTE_NS = 60 * SECOND_NS

AM_OPEN_NS = 570 * MINUTE_NS
AM_WAKE_MIN_NS = 571 * MINUTE_NS
AM_WAKE_MAX_NS = 685 * MINUTE_NS
AM_EXIT_SESS_NS = 689 * MINUTE_NS
AM_CLOSE_NS = 690 * MINUTE_NS
PM_OPEN_NS = 780 * MINUTE_NS
PM_WAKE_MIN_NS = 781 * MINUTE_NS
PM_WAKE_MAX_NS = 890 * MINUTE_NS
PM_EXIT_SESS_NS = 896 * MINUTE_NS

DECISION_CUTOFFS_HHMM: tuple[str, ...] = (
    "09:31", "09:35", "09:40", "09:45", "09:55",
    "10:05", "10:20", "10:35", "10:50", "11:05", "11:20",
    "13:05", "13:25", "13:50", "14:15", "14:35",
)

DECISION_CUTOFFS_NS: tuple[int, ...] = tuple(
    (int(t[:2]) * 60 + int(t[3:5])) * MINUTE_NS for t in DECISION_CUTOFFS_HHMM
)

HORIZON_NAMES: tuple[str, ...] = ("15m", "30m", "60m", "session")
HORIZON_DELTAS_NS: tuple[int, ...] = (15 * MINUTE_NS, 30 * MINUTE_NS, 60 * MINUTE_NS)

BOARD_CODES: dict[int, str] = {0: "60", 1: "688", 2: "00", 3: "300"}

FLAG_BOOK_VALID = 1 << 0
FLAG_IS_ST = 1 << 1
FLAG_L1_HALTED = 1 << 2
FLAG_ENTRY_1M_BUY_LOCKED = 1 << 3
FLAG_ENTRY_1M_SELL_LOCKED = 1 << 4

NO_LIMIT_DIST_BP = 20000.0

CAUSAL_SNAPSHOT_FEATURE_COLS: tuple[str, ...] = (
    "snap_l1_imb",
    "snap_l3_imb",
    "snap_l5_imb",
    "snap_l10_imb",
    "snap_book_slope_buy",
    "snap_book_slope_sell",
    "snap_total_qty_overhang",
    "snap_microprice_dev_bp",
    "snap_spread_bp",
    "snap_flow_signed_15s",
    "snap_flow_signed_60s",
    "snap_flow_signed_300s",
    "snap_cancel_asym_15s",
    "snap_cancel_asym_60s",
    "dist_to_limit_up_bp",
    "dist_to_limit_down_bp",
    "ret_1m_bp",
    "ret_3m_bp",
    "ret_5m_bp",
    "ret_15m_bp",
    "ret_from_open_bp",
    "vwap_dev_1m_bp",
)

LOSSLESS_FLOAT32_COLS: tuple[str, ...] = (
    "pre_bid1",
    "pre_ask1",
    "turnover_1m_rmb",
    "turnover_3m_rmb",
    "last_price",
    *CAUSAL_SNAPSHOT_FEATURE_COLS,
    "entry_1m_vwap",
    "entry_1m_volume",
    *(f"exit_{h}_bid1" for h in HORIZON_NAMES),
    *(f"exit_{h}_ask1" for h in HORIZON_NAMES),
    *(f"exit_{h}_vwap_1m" for h in HORIZON_NAMES),
    *(f"exit_{h}_vol_1m" for h in HORIZON_NAMES),
    "close_1456_bid1",
    "close_1456_ask1",
)

# Exact 224-byte ABI matching C++ struct alignas(8) t0::PanelRow in panel.hpp.
PANEL_ROW_DTYPE = np.dtype([
    ("decision_at_ns", "<i8"),
    ("max_feature_available_at_ns", "<i8"),
    ("code_idx", "<u4"),
    ("market_board", "u1"),
    ("trigger_kind", "u1"),
    ("slot_id", "u1"),
    ("state_flags", "u1"),
    ("exit_lock_flags", "<u2"),
    ("reserved_pad", "<u2"),
    ("reserved_pad2", "<u4"),
    ("pre_bid1", "<f4"),
    ("pre_ask1", "<f4"),
    ("turnover_1m_rmb", "<f4"),
    ("turnover_3m_rmb", "<f4"),
    ("last_price", "<f4"),
    *(
        (col_name, "<f4")
        for col_name in CAUSAL_SNAPSHOT_FEATURE_COLS
    ),
    ("entry_1m_vwap", "<f4"),
    ("entry_1m_volume", "<f4"),
    ("exit_bid1", "<f4", (4,)),
    ("exit_ask1", "<f4", (4,)),
    ("exit_vwap_1m", "<f4", (4,)),
    ("exit_vol_1m", "<f4", (4,)),
    ("close_1456_bid1", "<f4"),
    ("close_1456_ask1", "<f4"),
    ("_tail_pad", "<u4"),
])
if PANEL_ROW_DTYPE.itemsize != 224:
    raise AssertionError(f"PANEL_ROW_DTYPE itemsize={PANEL_ROW_DTYPE.itemsize} != 224")


def exit_decision_ns(t_dec_ns: int | np.ndarray, horizon_idx: int) -> int | np.ndarray:
    """与 C++ panel.hpp::exit_decision_ns 逐纳秒完全一致的连续竞价平仓决策时刻算子。"""
    if not 0 <= horizon_idx < 4:
        raise ValueError(f"非法平仓持有期索引: {horizon_idx}")
    scalar = isinstance(t_dec_ns, (int, np.integer))
    t = np.atleast_1d(np.asarray(t_dec_ns, dtype=np.int64))
    is_am = t < AM_CLOSE_NS
    valid = (is_am & (t >= AM_OPEN_NS) & (t <= AM_WAKE_MAX_NS)) | (
        (~is_am) & (t >= PM_OPEN_NS) & (t <= PM_WAKE_MAX_NS)
    )
    if not np.all(valid):
        raise ValueError("决策时刻超出连续竞价允许区间")

    if horizon_idx == 3:
        out = np.where(is_am, AM_EXIT_SESS_NS, PM_EXIT_SESS_NS).astype(np.int64)
    else:
        delta = HORIZON_DELTAS_NS[horizon_idx]
        raw = t + delta
        am_out = np.where(
            raw <= AM_EXIT_SESS_NS,
            raw,
            np.where(
                raw <= AM_CLOSE_NS,
                AM_EXIT_SESS_NS,
                np.minimum(PM_EXIT_SESS_NS, PM_OPEN_NS + (raw - AM_CLOSE_NS)),
            ),
        )
        pm_out = np.minimum(PM_EXIT_SESS_NS, raw)
        out = np.where(is_am, am_out, pm_out).astype(np.int64)

    return int(out[0]) if scalar else out


def binary_to_arrow_table(
    day: str,
    codes_sorted: Sequence[str],
    raw_bin: bytes,
    *,
    metadata: dict[str, str] | None = None,
) -> pa.Table:
    """将 C++ collect_fullday_snapshot_panel 二进制输出无损转换为 float32 列式 Arrow Table。"""
    day_checked = validate_iso_date(day)
    if day_checked > DEV_MAX_DATE:
        raise ValueError(f"面板日期越过开发期上界: {day_checked}")
    if len(raw_bin) % PANEL_ROW_DTYPE.itemsize != 0:
        raise ValueError(f"二进制面板字节长度 {len(raw_bin)} 不是 224 的整数倍")

    rec = np.frombuffer(raw_bin, dtype=PANEL_ROW_DTYPE)
    n_rows = len(rec)
    codes_list = list(codes_sorted)
    if n_rows > 0 and int(rec["code_idx"].max()) >= len(codes_list):
        raise ValueError("面板 code_idx 超出证券列表范围")

    date_dict = pa.DictionaryArray.from_arrays(
        pa.array(np.zeros(n_rows, dtype=np.int8)),
        pa.array([day_checked], type=pa.string()),
    )
    code_dict = pa.DictionaryArray.from_arrays(
        pa.array(rec["code_idx"].astype(np.int32, copy=False)),
        pa.array(codes_list, type=pa.string()),
    )

    cols: dict[str, pa.Array] = {
        "date": date_dict,
        "code": code_dict,
        "market_board": pa.array(rec["market_board"]),
        "trigger_kind": pa.array(rec["trigger_kind"]),
        "slot_id": pa.array(rec["slot_id"]),
        "state_flags": pa.array(rec["state_flags"]),
        "exit_lock_flags": pa.array(rec["exit_lock_flags"]),
        "decision_at_ns": pa.array(rec["decision_at_ns"]),
        "max_feature_available_at_ns": pa.array(rec["max_feature_available_at_ns"]),
        "pre_bid1": pa.array(rec["pre_bid1"]),
        "pre_ask1": pa.array(rec["pre_ask1"]),
        "turnover_1m_rmb": pa.array(rec["turnover_1m_rmb"]),
        "turnover_3m_rmb": pa.array(rec["turnover_3m_rmb"]),
        "last_price": pa.array(rec["last_price"]),
    }
    for f_col in CAUSAL_SNAPSHOT_FEATURE_COLS:
        cols[f_col] = pa.array(rec[f_col])

    cols["entry_1m_vwap"] = pa.array(rec["entry_1m_vwap"])
    cols["entry_1m_volume"] = pa.array(rec["entry_1m_volume"])

    for h_i, h_name in enumerate(HORIZON_NAMES):
        cols[f"exit_{h_name}_bid1"] = pa.array(rec["exit_bid1"][:, h_i].copy())
        cols[f"exit_{h_name}_ask1"] = pa.array(rec["exit_ask1"][:, h_i].copy())
        cols[f"exit_{h_name}_vwap_1m"] = pa.array(rec["exit_vwap_1m"][:, h_i].copy())
        cols[f"exit_{h_name}_vol_1m"] = pa.array(rec["exit_vol_1m"][:, h_i].copy())

    cols["close_1456_bid1"] = pa.array(rec["close_1456_bid1"])
    cols["close_1456_ask1"] = pa.array(rec["close_1456_ask1"])

    table = pa.table(cols)
    if metadata:
        merged_md = dict(table.schema.metadata or {})
        for k, v in metadata.items():
            merged_md[str(k).encode("utf-8")] = str(v).encode("utf-8")
        table = table.replace_schema_metadata(merged_md)
    return table


def encode_parquet_shard_bytes(table: pa.Table) -> bytes:
    """将单日面板直存为无损 float32 Zstd(level=3) Parquet 字节流（严禁任何有损量化或浮点字典编码）。"""
    merged_md = dict(table.schema.metadata or {})
    merged_md[b"t0fp_storage_codec"] = b"lossless_f32_zstd3"
    out_table = table.replace_schema_metadata(merged_md)

    buf = io.BytesIO()
    pq.write_table(
        out_table,
        buf,
        compression="zstd",
        compression_level=3,
        use_dictionary=["date", "code"],
        write_statistics=True,
        row_group_size=max(1, len(out_table)),
    )
    return buf.getvalue()


def read_panel_parquet_bytes(
    catalog: DevSealedCatalog,
    raw_bytes: bytes,
    *,
    day: str,
    columns: list[str] | None = None,
) -> pa.Table:
    """严格经 DevSealedCatalog 三层物理二极管无损回读单日快照面板。"""
    return catalog.read_parquet_bytes(
        raw_bytes,
        columns=columns,
        partition_date=day,
        has_verified_partition_bound=True,
        source_label=f"t0fp-wave1-snap/{day}.parquet",
        date_col="date",
    )


def assert_lossless_panel_roundtrip(original: pa.Table, roundtrip: pa.Table) -> float:
    """逐列断言全部 22 特征与进出场价格/成交量相对原始 float32 往返误差严格为 0.0。"""
    if len(original) != len(roundtrip):
        raise AssertionError(f"回读行数不一致: {len(original)} != {len(roundtrip)}")
    max_diff = 0.0
    for col in LOSSLESS_FLOAT32_COLS:
        a = original[col].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
        b = roundtrip[col].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
        nan_a = np.isnan(a)
        nan_b = np.isnan(b)
        if not np.array_equal(nan_a, nan_b):
            raise AssertionError(f"列 {col} NaN 掩码往返不一致")
        fin = ~nan_a
        if np.any(fin):
            diff = float(np.max(np.abs(a[fin].astype(np.float64) - b[fin].astype(np.float64))))
            if diff != 0.0:
                raise AssertionError(f"列 {col} 存在非零往返误差: max_abs_diff={diff}")
            max_diff = max(max_diff, diff)
    return max_diff
