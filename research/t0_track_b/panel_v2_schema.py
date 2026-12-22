"""PanelRow v2（400 字节）与 CutoffL2Row（48 字节）二进制 ABI、6 期限退出算子与无损 float32 Parquet 读写契约。"""
from __future__ import annotations

import io
from typing import Sequence

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, DevSealedCatalog, validate_iso_date

SECOND_NS = 1_000_000_000
MINUTE_NS = 60 * SECOND_NS

PANEL_FETCH_START_V2_NS = 555 * MINUTE_NS  # 09:15:00
AM_OPEN_NS = 570 * MINUTE_NS               # 09:30:00
AM_WAKE_MIN_NS = 571 * MINUTE_NS           # 09:31:00
AM_WAKE_MAX_NS = 685 * MINUTE_NS           # 11:25:00
AM_EXIT_SESS_NS = 689 * MINUTE_NS          # 11:29:00
AM_CLOSE_NS = 690 * MINUTE_NS              # 11:30:00
PM_OPEN_NS = 780 * MINUTE_NS               # 13:00:00
PM_WAKE_MIN_NS = 781 * MINUTE_NS           # 13:01:00
PM_WAKE_MAX_V2_NS = 894 * MINUTE_NS        # 14:54:00 (<= 14:55:00 且严格满足 t_dec + 60s < 14:56:00)
PM_EXIT_SESS_NS = 896 * MINUTE_NS          # 14:56:00
PM_AUCTION_NS = 897 * MINUTE_NS            # 14:57:00 连续竞价严格开区间上界

DECISION_CUTOFFS_HHMM_V2: tuple[str, ...] = (
    "09:31", "09:35", "09:40", "09:45", "09:55",
    "10:05", "10:20", "10:35", "10:50", "11:05", "11:20",
    "13:05", "13:25", "13:50", "14:15", "14:35", "14:45", "14:50",
)

DECISION_CUTOFFS_NS_V2: tuple[int, ...] = tuple(
    (int(t[:2]) * 60 + int(t[3:5])) * MINUTE_NS for t in DECISION_CUTOFFS_HHMM_V2
)

HORIZON_NAMES_V2: tuple[str, ...] = ("3m", "5m", "15m", "30m", "60m", "session_end")
HORIZON_DELTAS_NS_V2: tuple[int, ...] = (
    3 * MINUTE_NS,
    5 * MINUTE_NS,
    15 * MINUTE_NS,
    30 * MINUTE_NS,
    60 * MINUTE_NS,
)

BOARD_CODES_V2: dict[int, str] = {0: "60", 1: "688", 2: "00", 3: "300"}

FLAG_BOOK_VALID = 1 << 0
FLAG_IS_ST = 1 << 1
FLAG_L1_HALTED = 1 << 2
FLAG_ENTRY_1M_BUY_LOCKED = 1 << 3
FLAG_ENTRY_1M_SELL_LOCKED = 1 << 4
FLAG_ENTRY_NEXT_BUY_LOCKED = 1 << 5
FLAG_ENTRY_NEXT_SELL_LOCKED = 1 << 6

NO_LIMIT_DIST_BP = 20000.0


def exit_1m_buy_bit(h: int) -> int:
    return 1 << (2 * h)


def exit_1m_sell_bit(h: int) -> int:
    return 1 << (2 * h + 1)


CLOSE_1456_1M_BUY_BIT = 1 << 12
CLOSE_1456_1M_SELL_BIT = 1 << 13


def exit_next_buy_bit(h: int) -> int:
    return 1 << (14 + 2 * h)


def exit_next_sell_bit(h: int) -> int:
    return 1 << (14 + 2 * h + 1)


CLOSE_1456_NEXT_BUY_BIT = 1 << 26
CLOSE_1456_NEXT_SELL_BIT = 1 << 27

BASE_SNAPSHOT_V2_COLS: tuple[str, ...] = (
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
    "dist_to_limit_up_bp",
    "dist_to_limit_down_bp",
    "ret_1m_bp",
    "ret_3m_bp",
    "ret_5m_bp",
    "ret_15m_bp",
    "ret_from_open_bp",
    "vwap_dev_1m_bp",
)

AUCTION_TWO_SEG_COLS: tuple[str, ...] = (
    "auc_0915_0920_virtual_drift_bp",
    "auc_0920_0925_irrevocable_drift_bp",
    "auc_two_seg_divergence_bp",
    "auc_0925_unmatched_imbalance_ratio",
)

ETF_159_LEAD_COLS: tuple[str, ...] = (
    "etf_159_broad_rclock_lead_15s_bp",
    "etf_159_broad_rclock_lead_60s_bp",
    "etf_159_sector_rclock_lead_60s_bp",
)

CUTOFF_L2_FEATURE_COLS: tuple[str, ...] = (
    "l2_pre60s_parent_order_net_buy_ratio",
    "l2_pre60s_parent_order_concentration_top5",
    "l2_pre60s_cancel_age_lt1s_limit_spoof_share",
    "l2_pre60s_cancel_age_gt10s_collapse_asym",
    "l2_pre60s_active_sweep_minus_passive_asym",
)

ALL_PANEL_V2_FEATURE_COLS: tuple[str, ...] = (
    *BASE_SNAPSHOT_V2_COLS,
    *AUCTION_TWO_SEG_COLS,
    *ETF_159_LEAD_COLS,
)

# Exact 400-byte ABI matching C++ struct alignas(8) t0::PanelRow in panel.hpp.
PANEL_V2_ROW_DTYPE = np.dtype([
    ("decision_at_ns", "<i8"),
    ("max_feature_available_at_ns", "<i8"),
    ("entry_next_snap_avail_ns", "<i8"),
    ("code_idx", "<u4"),
    ("exit_lock_flags", "<u4"),
    ("market_board", "u1"),
    ("trigger_kind", "u1"),
    ("slot_id", "u1"),
    ("state_flags", "u1"),
    ("reserved_pad", "<u4"),
    ("pre_bid1", "<f4"),
    ("pre_ask1", "<f4"),
    ("turnover_1m_rmb", "<f4"),
    ("turnover_3m_rmb", "<f4"),
    ("last_price", "<f4"),
    *((col, "<f4") for col in ALL_PANEL_V2_FEATURE_COLS),
    ("entry_1m_vwap", "<f4"),
    ("entry_1m_volume", "<f4"),
    ("entry_next_snap_bid1", "<f4"),
    ("entry_next_snap_ask1", "<f4"),
    ("entry_buy_sweep_extra_bp", "<f4"),
    ("entry_sell_sweep_extra_bp", "<f4"),
    ("exit_bid1", "<f4", (6,)),
    ("exit_ask1", "<f4", (6,)),
    ("exit_vwap_1m", "<f4", (6,)),
    ("exit_vol_1m", "<f4", (6,)),
    ("exit_next_bid1", "<f4", (6,)),
    ("exit_next_ask1", "<f4", (6,)),
    ("exit_next_buy_sweep_extra_bp", "<f4", (6,)),
    ("exit_next_sell_sweep_extra_bp", "<f4", (6,)),
    ("close_1456_bid1", "<f4"),
    ("close_1456_ask1", "<f4"),
    ("close_1456_next_bid1", "<f4"),
    ("close_1456_next_ask1", "<f4"),
])
if PANEL_V2_ROW_DTYPE.itemsize != 400:
    raise AssertionError(f"PANEL_V2_ROW_DTYPE itemsize={PANEL_V2_ROW_DTYPE.itemsize} != 400")

# Exact 48-byte ABI matching C++ struct alignas(8) t0::CutoffL2Row in cutoff_l2.hpp.
CUTOFF_L2_ROW_DTYPE = np.dtype([
    ("decision_at_ns", "<i8"),
    ("max_l2_available_at_ns", "<i8"),
    ("code_idx", "<u4"),
    ("slot_id", "u1"),
    ("valid_mask", "u1"),
    ("reserved_pad", "<u2"),
    *((col, "<f4") for col in CUTOFF_L2_FEATURE_COLS),
    ("tail_pad", "<u4"),
])
if CUTOFF_L2_ROW_DTYPE.itemsize != 48:
    raise AssertionError(f"CUTOFF_L2_ROW_DTYPE itemsize={CUTOFF_L2_ROW_DTYPE.itemsize} != 48")


def exit_decision_ns_v2(t_dec_ns: int | np.ndarray, horizon_idx: int) -> int | np.ndarray:
    """与 C++ panel.hpp::exit_decision_ns 逐纳秒完全一致的 6 期限退出决策时刻算子。"""
    if not 0 <= horizon_idx < 6:
        raise ValueError(f"非法平仓持有期索引: {horizon_idx}")
    scalar = isinstance(t_dec_ns, (int, np.integer))
    t = np.atleast_1d(np.asarray(t_dec_ns, dtype=np.int64))
    is_am = t < AM_CLOSE_NS
    valid = (is_am & (t >= AM_OPEN_NS) & (t <= AM_WAKE_MAX_NS)) | (
        (~is_am) & (t >= PM_OPEN_NS) & (t <= PM_WAKE_MAX_V2_NS)
    )
    if not np.all(valid):
        raise ValueError("决策时刻超出连续竞价允许区间")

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


def binary_to_panel_v2_table(
    day: str,
    codes_sorted: Sequence[str],
    raw_bin: bytes,
    *,
    metadata: dict[str, str] | None = None,
) -> pa.Table:
    """将 C++ collect_fullday_snapshot_panel v2 (400B/row) 无损转换为 float32 Arrow Table。"""
    day_checked = validate_iso_date(day)
    if day_checked > DEV_MAX_DATE:
        raise ValueError(f"面板日期越过开发期上界: {day_checked}")
    if len(raw_bin) % PANEL_V2_ROW_DTYPE.itemsize != 0:
        raise ValueError(f"二进制面板字节长度 {len(raw_bin)} 不是 400 的整数倍")

    rec = np.frombuffer(raw_bin, dtype=PANEL_V2_ROW_DTYPE)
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
    ):
        cols[col_name] = pa.array(rec[col_name])

    table = pa.table(cols)
    if metadata:
        merged_md = dict(table.schema.metadata or {})
        for k, v in metadata.items():
            merged_md[str(k).encode("utf-8")] = str(v).encode("utf-8")
        table = table.replace_schema_metadata(merged_md)
    return table


def binary_to_cutoff_l2_table(
    day: str,
    codes_sorted: Sequence[str],
    raw_bin: bytes,
    *,
    metadata: dict[str, str] | None = None,
) -> pa.Table:
    """将 C++ collect_cutoff_l2_features (48B/row) 无损转换为 float32 Arrow Table。"""
    day_checked = validate_iso_date(day)
    if day_checked > DEV_MAX_DATE:
        raise ValueError(f"L2 面板日期越过开发期上界: {day_checked}")
    if len(raw_bin) % CUTOFF_L2_ROW_DTYPE.itemsize != 0:
        raise ValueError(f"二进制 L2 字节长度 {len(raw_bin)} 不是 48 的整数倍")

    rec = np.frombuffer(raw_bin, dtype=CUTOFF_L2_ROW_DTYPE)
    n_rows = len(rec)
    codes_list = list(codes_sorted)
    if n_rows > 0 and int(rec["code_idx"].max()) >= len(codes_list):
        raise ValueError("L2 code_idx 超出证券列表范围")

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

    table = pa.table(cols)
    if metadata:
        merged_md = dict(table.schema.metadata or {})
        for k, v in metadata.items():
            merged_md[str(k).encode("utf-8")] = str(v).encode("utf-8")
        table = table.replace_schema_metadata(merged_md)
    return table


def encode_lossless_zstd3_parquet(table: pa.Table) -> bytes:
    """直存无损 float32 Zstd(level=3) Parquet 字节流（零浮点字典/有损量化）。"""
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


def read_sealed_parquet_bytes(
    catalog: DevSealedCatalog,
    raw_bytes: bytes,
    *,
    day: str,
    columns: Sequence[str] | None = None,
    source_label: str = "sealed_track_b_shard",
) -> pa.Table:
    """强制经 DevSealedCatalog 回读单日无损分片并校验 <= DEV_MAX_DATE。"""
    day_checked = validate_iso_date(day)
    if day_checked > DEV_MAX_DATE:
        raise ValueError(f"拒绝读取盲测期分片: {day_checked}")
    return catalog.read_parquet_bytes(
        raw_bytes,
        columns=columns,
        has_verified_partition_bound=False,
        source_label=source_label,
        date_col="date",
    )


def assert_lossless_table_roundtrip(expected: pa.Table, actual: pa.Table) -> float:
    """逐列断言 int/float32/string 往返最大绝对误差严格为 0.0 且 NaN 掩码逐位一致。"""
    if expected.column_names != actual.column_names or expected.num_rows != actual.num_rows:
        raise AssertionError("无损回读行列结构不一致")
    max_diff = 0.0
    for col in expected.column_names:
        a = expected[col].to_numpy(zero_copy_only=False)
        b = actual[col].to_numpy(zero_copy_only=False)
        if np.issubdtype(a.dtype, np.floating):
            nan_a = np.isnan(a)
            nan_b = np.isnan(b)
            if not np.array_equal(nan_a, nan_b):
                raise AssertionError(f"列 {col} NaN 掩码往返不一致")
            fin = ~nan_a
            if np.any(fin):
                diff = float(np.max(np.abs(a[fin].astype(np.float64) - b[fin].astype(np.float64))))
                max_diff = max(max_diff, diff)
                if diff != 0.0:
                    raise AssertionError(f"列 {col} 出现非零往返误差: {diff}")
        else:
            if not np.array_equal(a, b):
                raise AssertionError(f"非浮点列 {col} 往返不一致")
    return max_diff
