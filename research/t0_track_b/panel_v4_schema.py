"""PanelRowV4 (448B / 112 cols = 104 PanelRowV3 cols + 8 appended) and L2 v3 (48B / 12 cols) binary ABIs, 14:55 exit clock, and lossless BYTE_STREAM_SPLIT + Zstd3 Parquet contract."""
from __future__ import annotations

import io
from typing import Sequence

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, validate_iso_date

from .panel_v2_schema import (
    ALL_PANEL_V2_FEATURE_COLS,
    AM_CLOSE_NS,
    AM_EXIT_SESS_NS,
    AM_OPEN_NS,
    AM_WAKE_MAX_NS,
    AM_WAKE_MIN_NS,
    AUCTION_TWO_SEG_COLS,
    BASE_SNAPSHOT_V2_COLS,
    BOARD_CODES_V2,
    CUTOFF_L2_FEATURE_COLS,
    DECISION_CUTOFFS_NS_V2,
    ETF_159_LEAD_COLS,
    FLAG_BOOK_VALID,
    FLAG_ENTRY_1M_BUY_LOCKED,
    FLAG_ENTRY_1M_SELL_LOCKED,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_ENTRY_NEXT_SELL_LOCKED,
    FLAG_IS_ST,
    FLAG_L1_HALTED,
    HORIZON_DELTAS_NS_V2,
    HORIZON_NAMES_V2,
    MINUTE_NS,
    PM_AUCTION_NS,
    PM_EXIT_SESS_NS,
    PM_OPEN_NS,
    PM_WAKE_MIN_NS,
    SECOND_NS,
    assert_lossless_table_roundtrip,
    read_sealed_parquet_bytes,
)
from .panel_v3_schema import (
    PANEL_V3_APPENDED_DEPTH_COLS,
    PANEL_V3_CAUSAL_DEPTH_COLS,
    PANEL_V3_DIAGNOSTIC_ONLY_COLS,
    PANEL_V3_ROW_DTYPE,
    TRIG_DEFENSIVE_MASK,
    TRIG_DEF_ADVERSE_30S,
    TRIG_DEF_DEPTH_COLLAPSE,
    TRIG_DEF_NEAR_LIMIT,
    TRIG_GRID,
    TRIG_OFFENSIVE_MASK,
    TRIG_WAKE_L10_IMB,
    TRIG_WAKE_TURNOVER,
    count_duplicate_decision_code_rows,
)

PM_WAKE_MAX_V4_NS = 895 * MINUTE_NS                # 14:55:00 (53_700_000_000_000 ns)
OPEN5M_TIMELY_CUTOFF_NS = 575 * MINUTE_NS + 5 * SECOND_NS  # 09:35:05
FLAG_OPEN5M_RCLOCK_TIMELY = 1 << 7                 # 128 (0x80)
TRIG_WAKE_PRICE_PULSE = 1 << 1                     # 2 (reuses offensive bit 1 under v4)

PANEL_V4_APPENDED_COLS: tuple[str, ...] = (
    "pre_buy_sweep_25k_bp",
    "pre_buy_sweep_100k_bp",
    "pre_sell_sweep_25k_bp",
    "pre_sell_sweep_100k_bp",
    "open_gap_rclock_bp",
    "rclock_5m_upper_wick_ratio",
    "rclock_5m_lower_wick_ratio",
    "rclock_5m_turn_surge_ratio",
)

# Exact 448-byte ABI matching C++ struct alignas(8) t0::PanelRowV4 in panel.hpp.
PANEL_V4_ROW_DTYPE = np.dtype(
    list(PANEL_V3_ROW_DTYPE.descr)
    + [(col, "<f4") for col in PANEL_V4_APPENDED_COLS]
)
if PANEL_V4_ROW_DTYPE.itemsize != 448:
    raise AssertionError(f"PANEL_V4_ROW_DTYPE itemsize={PANEL_V4_ROW_DTYPE.itemsize} != 448")

# Exact 48-byte ABI matching C++ struct alignas(8) t0::CutoffL2Row in cutoff_l2.hpp (trigger_kind at byte 22).
L2_V3_ROW_DTYPE = np.dtype([
    ("decision_at_ns", "<i8"),
    ("max_l2_available_at_ns", "<i8"),
    ("code_idx", "<u4"),
    ("slot_id", "u1"),
    ("valid_mask", "u1"),
    ("trigger_kind", "u1"),
    ("reserved_pad", "u1"),
    *((col, "<f4") for col in CUTOFF_L2_FEATURE_COLS),
    ("tail_pad", "<u4"),
])
if L2_V3_ROW_DTYPE.itemsize != 48:
    raise AssertionError(f"L2_V3_ROW_DTYPE itemsize={L2_V3_ROW_DTYPE.itemsize} != 48")

# Exact 16-byte decision input record consumed by collect_cutoff_l2_features --decisions-bin.
L2_V3_DECISION_INPUT_DTYPE = np.dtype([
    ("code_idx", "<u4"),
    ("slot_id", "u1"),
    ("trigger_kind", "u1"),
    ("pad", "<u2"),
    ("decision_at_ns", "<i8"),
])
if L2_V3_DECISION_INPUT_DTYPE.itemsize != 16:
    raise AssertionError(f"L2_V3_DECISION_INPUT_DTYPE itemsize={L2_V3_DECISION_INPUT_DTYPE.itemsize} != 16")

L2_V3_REQUIRED_COLS: tuple[str, ...] = (
    "date",
    "code",
    "slot_id",
    "valid_mask",
    "decision_at_ns",
    "max_l2_available_at_ns",
    *CUTOFF_L2_FEATURE_COLS,
)


def exit_decision_ns_v4(t_dec_ns: int | np.ndarray, horizon_idx: int) -> int | np.ndarray:
    """Exact mirror of C++ panel.hpp::exit_decision_ns with PM wakeup upper bound 14:55:00."""
    if not 0 <= horizon_idx < 6:
        raise ValueError(f"非法平仓持有期索引: {horizon_idx}")
    scalar = isinstance(t_dec_ns, (int, np.integer))
    t = np.atleast_1d(np.asarray(t_dec_ns, dtype=np.int64))
    is_am = t < AM_CLOSE_NS
    valid = (is_am & (t >= AM_OPEN_NS) & (t <= AM_WAKE_MAX_NS)) | (
        (~is_am) & (t >= PM_OPEN_NS) & (t <= PM_WAKE_MAX_V4_NS)
    )
    if not np.all(valid):
        raise ValueError("决策时刻超出连续竞价允许区间 (<= 14:55:00)")

    if horizon_idx == 5:
        out = np.where(is_am, AM_EXIT_SESS_NS, PM_EXIT_SESS_NS).astype(np.int64)
    else:
        delta = HORIZON_DELTAS_NS_V2[horizon_idx]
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


def binary_to_panel_v4_table(
    day: str,
    codes_sorted: Sequence[str],
    raw_bin: bytes,
    *,
    metadata: dict[str, str] | None = None,
) -> pa.Table:
    """Losslessly convert C++ collect_fullday_snapshot_panel --v4 (448B/row) binary output to 112-col Arrow Table."""
    day_checked = validate_iso_date(day)
    if day_checked > DEV_MAX_DATE:
        raise ValueError(f"Snap v4 面板日期越过开发期上界: {day_checked}")
    if len(raw_bin) % PANEL_V4_ROW_DTYPE.itemsize != 0:
        raise ValueError(f"Snap v4 二进制面板字节长度 {len(raw_bin)} 不是 448 的整数倍")

    rec = np.frombuffer(raw_bin, dtype=PANEL_V4_ROW_DTYPE)
    n_rows = len(rec)
    codes_list = list(codes_sorted)
    if n_rows > 0:
        if int(rec["code_idx"].max()) >= len(codes_list):
            raise ValueError("Snap v4 面板 code_idx 超出证券列表范围")
        if int(rec["decision_at_ns"].max()) > PM_WAKE_MAX_V4_NS:
            raise ValueError("Snap v4 面板 decision_at_ns 超过 14:55:00 上界")
        if np.any(rec["max_feature_available_at_ns"] > rec["decision_at_ns"]):
            raise ValueError("Snap v4 面板存在 max_feature_available_at_ns > decision_at_ns 因果违约")
        early_mask = rec["decision_at_ns"] < OPEN5M_TIMELY_CUTOFF_NS
        if np.any((rec["state_flags"][early_mask] & FLAG_OPEN5M_RCLOCK_TIMELY) != 0):
            raise ValueError("Snap v4 面板 < 09:35:05 行违约置位 flag_open5m_rclock_timely")

    dup_cnt = count_duplicate_decision_code_rows(rec["decision_at_ns"], rec["code_idx"])
    if dup_cnt != 0:
        raise ValueError(f"Snap v4 检测到 {dup_cnt} 行重复 (decision_at_ns, code_idx)")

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
        "entry_next_snap_avail_ns": pa.array(rec["entry_next_snap_avail_ns"]),
        "pre_bid1": pa.array(rec["pre_bid1"]),
        "pre_ask1": pa.array(rec["pre_ask1"]),
        "turnover_1m_rmb": pa.array(rec["turnover_1m_rmb"]),
        "turnover_3m_rmb": pa.array(rec["turnover_3m_rmb"]),
        "last_price": pa.array(rec["last_price"]),
    }
    for f_col in ALL_PANEL_V2_FEATURE_COLS:
        cols[f_col] = pa.array(rec[f_col])

    for col_name in (
        "entry_1m_vwap",
        "entry_1m_volume",
        "entry_next_snap_bid1",
        "entry_next_snap_ask1",
        "entry_buy_sweep_extra_bp",
        "entry_sell_sweep_extra_bp",
    ):
        cols[col_name] = pa.array(rec[col_name])

    for h_i, h_name in enumerate(HORIZON_NAMES_V2):
        cols[f"exit_{h_name}_bid1"] = pa.array(rec["exit_bid1"][:, h_i].copy())
        cols[f"exit_{h_name}_ask1"] = pa.array(rec["exit_ask1"][:, h_i].copy())
        cols[f"exit_{h_name}_vwap_1m"] = pa.array(rec["exit_vwap_1m"][:, h_i].copy())
        cols[f"exit_{h_name}_vol_1m"] = pa.array(rec["exit_vol_1m"][:, h_i].copy())
        cols[f"exit_{h_name}_next_bid1"] = pa.array(rec["exit_next_bid1"][:, h_i].copy())
        cols[f"exit_{h_name}_next_ask1"] = pa.array(rec["exit_next_ask1"][:, h_i].copy())
        cols[f"exit_{h_name}_next_buy_sweep_extra_bp"] = pa.array(
            rec["exit_next_buy_sweep_extra_bp"][:, h_i].copy()
        )
        cols[f"exit_{h_name}_next_sell_sweep_extra_bp"] = pa.array(
            rec["exit_next_sell_sweep_extra_bp"][:, h_i].copy()
        )

    for col_name in (
        "close_1456_bid1",
        "close_1456_ask1",
        "close_1456_next_bid1",
        "close_1456_next_ask1",
        *PANEL_V3_APPENDED_DEPTH_COLS,
        *PANEL_V4_APPENDED_COLS,
    ):
        cols[col_name] = pa.array(rec[col_name])

    table = pa.table(cols)
    if table.num_columns != 112:
        raise AssertionError(f"Snap v4 列数异常: {table.num_columns} != 112")
    merged_md = dict(table.schema.metadata or {})
    merged_md[b"t0fp_panel_schema"] = b"snap_v4_448b"
    if metadata:
        for k, v in metadata.items():
            merged_md[str(k).encode("utf-8")] = str(v).encode("utf-8")
    return table.replace_schema_metadata(merged_md)


def binary_to_l2_v3_table(
    day: str,
    codes_sorted: Sequence[str],
    raw_bin: bytes,
    *,
    metadata: dict[str, str] | None = None,
) -> pa.Table:
    """Losslessly convert C++ collect_cutoff_l2_features --decisions-bin (48B/row) to Arrow Table."""
    day_checked = validate_iso_date(day)
    if day_checked > DEV_MAX_DATE:
        raise ValueError(f"L2 v3 面板日期越过开发期上界: {day_checked}")
    if len(raw_bin) % L2_V3_ROW_DTYPE.itemsize != 0:
        raise ValueError(f"L2 v3 二进制字节长度 {len(raw_bin)} 不是 48 的整数倍")

    rec = np.frombuffer(raw_bin, dtype=L2_V3_ROW_DTYPE)
    n_rows = len(rec)
    codes_list = list(codes_sorted)
    if n_rows > 0:
        if int(rec["code_idx"].max()) >= len(codes_list):
            raise ValueError("L2 v3 code_idx 超出证券列表范围")
        if int(rec["decision_at_ns"].max()) > PM_WAKE_MAX_V4_NS:
            raise ValueError("L2 v3 decision_at_ns 超过 14:55:00 上界")
        vm = rec["valid_mask"] > 0
        if np.any(vm) and np.any(rec["max_l2_available_at_ns"][vm] > rec["decision_at_ns"][vm]):
            raise ValueError("L2 v3 存在 max_l2_available_at_ns > decision_at_ns 因果违约")

    dup_cnt = count_duplicate_decision_code_rows(rec["decision_at_ns"], rec["code_idx"])
    if dup_cnt != 0:
        raise ValueError(f"L2 v3 检测到 {dup_cnt} 行重复 (code_idx, decision_at_ns)")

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
        "slot_id": pa.array(rec["slot_id"]),
        "valid_mask": pa.array(rec["valid_mask"]),
        "decision_at_ns": pa.array(rec["decision_at_ns"]),
        "max_l2_available_at_ns": pa.array(rec["max_l2_available_at_ns"]),
    }
    for f_col in CUTOFF_L2_FEATURE_COLS:
        cols[f_col] = pa.array(rec[f_col])
    cols["trigger_kind"] = pa.array(rec["trigger_kind"])

    table = pa.table(cols)
    merged_md = dict(table.schema.metadata or {})
    merged_md[b"t0fp_l2_schema"] = b"l2_v3_48b"
    if metadata:
        for k, v in metadata.items():
            merged_md[str(k).encode("utf-8")] = str(v).encode("utf-8")
    return table.replace_schema_metadata(merged_md)


def encode_lossless_zstd3_parquet_v4(table: pa.Table) -> bytes:
    """Lossless float32 BYTE_STREAM_SPLIT + Zstd(level=3) Parquet encoding (0.0 roundtrip diff)."""
    merged_md = dict(table.schema.metadata or {})
    merged_md[b"t0fp_storage_codec"] = b"lossless_f32_zstd3"
    out_table = table.replace_schema_metadata(merged_md)
    float_cols = [
        field.name
        for field in out_table.schema
        if pa.types.is_floating(field.type)
    ]
    buf = io.BytesIO()
    pq.write_table(
        out_table,
        buf,
        compression="zstd",
        compression_level=3,
        use_dictionary=["date", "code"],
        use_byte_stream_split=float_cols if float_cols else False,
        write_statistics=True,
        row_group_size=max(1, len(out_table)),
    )
    return buf.getvalue()


def extract_l2_decision_input_bytes_from_bin(raw_bin: bytes) -> bytes:
    """Extract sorted 16B --decisions-bin payload directly from raw 448B PanelRowV4 binary."""
    if len(raw_bin) % PANEL_V4_ROW_DTYPE.itemsize != 0:
        raise ValueError("Snap v4 二进制长度不是 448 的整数倍")
    rec = np.frombuffer(raw_bin, dtype=PANEL_V4_ROW_DTYPE)
    order = np.lexsort((rec["decision_at_ns"], rec["code_idx"]))
    out = np.zeros(len(rec), dtype=L2_V3_DECISION_INPUT_DTYPE)
    out["code_idx"] = rec["code_idx"][order]
    out["slot_id"] = rec["slot_id"][order]
    out["trigger_kind"] = rec["trigger_kind"][order]
    out["decision_at_ns"] = rec["decision_at_ns"][order]
    return out.tobytes()


def extract_l2_decision_input_bytes_from_table(
    snap_table: pa.Table,
    codes_sorted: Sequence[str],
) -> bytes:
    """Extract sorted 16B --decisions-bin payload from a sealed Snap v4 Arrow table."""
    code_to_idx = {c: i for i, c in enumerate(codes_sorted)}
    codes_col = snap_table["code"].to_pylist()
    code_idx = np.asarray([code_to_idx[str(c)] for c in codes_col], dtype=np.uint32)
    slot_id = snap_table["slot_id"].to_numpy(zero_copy_only=False).astype(np.uint8, copy=False)
    trig = snap_table["trigger_kind"].to_numpy(zero_copy_only=False).astype(np.uint8, copy=False)
    dec_ns = snap_table["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    dup_cnt = count_duplicate_decision_code_rows(dec_ns, code_idx)
    if dup_cnt != 0:
        raise ValueError(f"Snap v4 决策表含 {dup_cnt} 条重复 (code, decision_at_ns)")
    order = np.lexsort((dec_ns, code_idx))
    out = np.zeros(len(code_idx), dtype=L2_V3_DECISION_INPUT_DTYPE)
    out["code_idx"] = code_idx[order]
    out["slot_id"] = slot_id[order]
    out["trigger_kind"] = trig[order]
    out["decision_at_ns"] = dec_ns[order]
    return out.tobytes()


__all__ = [
    "ALL_PANEL_V2_FEATURE_COLS",
    "AM_WAKE_MAX_NS",
    "AM_WAKE_MIN_NS",
    "AUCTION_TWO_SEG_COLS",
    "BASE_SNAPSHOT_V2_COLS",
    "BOARD_CODES_V2",
    "CUTOFF_L2_FEATURE_COLS",
    "DECISION_CUTOFFS_NS_V2",
    "ETF_159_LEAD_COLS",
    "FLAG_BOOK_VALID",
    "FLAG_ENTRY_1M_BUY_LOCKED",
    "FLAG_ENTRY_1M_SELL_LOCKED",
    "FLAG_ENTRY_NEXT_BUY_LOCKED",
    "FLAG_ENTRY_NEXT_SELL_LOCKED",
    "FLAG_IS_ST",
    "FLAG_L1_HALTED",
    "FLAG_OPEN5M_RCLOCK_TIMELY",
    "HORIZON_NAMES_V2",
    "L2_V3_DECISION_INPUT_DTYPE",
    "L2_V3_REQUIRED_COLS",
    "L2_V3_ROW_DTYPE",
    "OPEN5M_TIMELY_CUTOFF_NS",
    "PANEL_V3_APPENDED_DEPTH_COLS",
    "PANEL_V3_CAUSAL_DEPTH_COLS",
    "PANEL_V3_DIAGNOSTIC_ONLY_COLS",
    "PANEL_V4_APPENDED_COLS",
    "PANEL_V4_ROW_DTYPE",
    "PM_AUCTION_NS",
    "PM_EXIT_SESS_NS",
    "PM_WAKE_MAX_V4_NS",
    "PM_WAKE_MIN_NS",
    "SECOND_NS",
    "TRIG_DEFENSIVE_MASK",
    "TRIG_DEF_ADVERSE_30S",
    "TRIG_DEF_DEPTH_COLLAPSE",
    "TRIG_DEF_NEAR_LIMIT",
    "TRIG_GRID",
    "TRIG_OFFENSIVE_MASK",
    "TRIG_WAKE_L10_IMB",
    "TRIG_WAKE_PRICE_PULSE",
    "TRIG_WAKE_TURNOVER",
    "assert_lossless_table_roundtrip",
    "binary_to_l2_v3_table",
    "binary_to_panel_v4_table",
    "count_duplicate_decision_code_rows",
    "encode_lossless_zstd3_parquet_v4",
    "exit_decision_ns_v4",
    "extract_l2_decision_input_bytes_from_bin",
    "extract_l2_decision_input_bytes_from_table",
    "read_sealed_parquet_bytes",
]
