"""PanelRowV3 (416B / 60 cols) binary ABI, defensive 3s trigger bitmasks, and lossless float32 Zstd3 Parquet contract."""
from __future__ import annotations

from typing import Sequence

import numpy as np
import pyarrow as pa

from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, validate_iso_date

from .panel_v2_schema import (
    ALL_PANEL_V2_FEATURE_COLS,
    AUCTION_TWO_SEG_COLS,
    BASE_SNAPSHOT_V2_COLS,
    BOARD_CODES_V2,
    DECISION_CUTOFFS_NS_V2,
    ETF_159_LEAD_COLS,
    HORIZON_NAMES_V2,
    PANEL_V2_ROW_DTYPE,
    assert_lossless_table_roundtrip,
    encode_lossless_zstd3_parquet,
    exit_decision_ns_v2,
    read_sealed_parquet_bytes,
)

TRIG_GRID = 0
TRIG_WAKE_TURNOVER = 1 << 0
TRIG_WAKE_CANCEL = 1 << 1
TRIG_WAKE_L10_IMB = 1 << 2
TRIG_OFFENSIVE_MASK = 0x07

TRIG_DEF_NEAR_LIMIT = 1 << 3       # 8
TRIG_DEF_ADVERSE_30S = 1 << 4      # 16
TRIG_DEF_DEPTH_COLLAPSE = 1 << 5   # 32
TRIG_DEFENSIVE_MASK = 0x38

PANEL_V3_CAUSAL_DEPTH_COLS: tuple[str, ...] = (
    "pre_d10_ask_rmb",
    "pre_d10_bid_rmb",
)
PANEL_V3_DIAGNOSTIC_ONLY_COLS: tuple[str, ...] = (
    "entry_next_d10_ask_rmb",
    "entry_next_d10_bid_rmb",
)
PANEL_V3_APPENDED_DEPTH_COLS: tuple[str, ...] = (
    *PANEL_V3_CAUSAL_DEPTH_COLS,
    *PANEL_V3_DIAGNOSTIC_ONLY_COLS,
)

# Exact 416-byte ABI matching C++ struct alignas(8) t0::PanelRowV3 in panel.hpp.
PANEL_V3_ROW_DTYPE = np.dtype(
    list(PANEL_V2_ROW_DTYPE.descr)
    + [(col, "<f4") for col in PANEL_V3_APPENDED_DEPTH_COLS]
)
if PANEL_V3_ROW_DTYPE.itemsize != 416:
    raise AssertionError(f"PANEL_V3_ROW_DTYPE itemsize={PANEL_V3_ROW_DTYPE.itemsize} != 416")


def count_duplicate_decision_code_rows(decision_at_ns: np.ndarray, code_idx: np.ndarray) -> int:
    """Count duplicate (decision_at_ns, code_idx) rows via exact lexicographic sort."""
    n = len(decision_at_ns)
    if n <= 1:
        return 0
    order = np.lexsort((decision_at_ns, code_idx))
    c_s = code_idx[order]
    t_s = decision_at_ns[order]
    dup = (c_s[1:] == c_s[:-1]) & (t_s[1:] == t_s[:-1])
    return int(np.count_nonzero(dup))


def binary_to_panel_v3_table(
    day: str,
    codes_sorted: Sequence[str],
    raw_bin: bytes,
    *,
    metadata: dict[str, str] | None = None,
) -> pa.Table:
    """Losslessly convert C++ collect_fullday_snapshot_panel --v3 (416B/row) binary output to Arrow Table."""
    day_checked = validate_iso_date(day)
    if day_checked > DEV_MAX_DATE:
        raise ValueError(f"Snap v3 面板日期越过开发期上界: {day_checked}")
    if len(raw_bin) % PANEL_V3_ROW_DTYPE.itemsize != 0:
        raise ValueError(f"Snap v3 二进制面板字节长度 {len(raw_bin)} 不是 416 的整数倍")

    rec = np.frombuffer(raw_bin, dtype=PANEL_V3_ROW_DTYPE)
    n_rows = len(rec)
    codes_list = list(codes_sorted)
    if n_rows > 0 and int(rec["code_idx"].max()) >= len(codes_list):
        raise ValueError("Snap v3 面板 code_idx 超出证券列表范围")

    dup_cnt = count_duplicate_decision_code_rows(rec["decision_at_ns"], rec["code_idx"])
    if dup_cnt != 0:
        raise ValueError(f"Snap v3 检测到 {dup_cnt} 行重复 (decision_at_ns, code_idx)")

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
    ):
        cols[col_name] = pa.array(rec[col_name])

    table = pa.table(cols)
    merged_md = dict(table.schema.metadata or {})
    merged_md[b"t0fp_panel_schema"] = b"snap_v3_416b"
    if metadata:
        for k, v in metadata.items():
            merged_md[str(k).encode("utf-8")] = str(v).encode("utf-8")
    table = table.replace_schema_metadata(merged_md)
    return table


__all__ = [
    "ALL_PANEL_V2_FEATURE_COLS",
    "AUCTION_TWO_SEG_COLS",
    "BASE_SNAPSHOT_V2_COLS",
    "BOARD_CODES_V2",
    "DECISION_CUTOFFS_NS_V2",
    "ETF_159_LEAD_COLS",
    "HORIZON_NAMES_V2",
    "PANEL_V3_APPENDED_DEPTH_COLS",
    "PANEL_V3_CAUSAL_DEPTH_COLS",
    "PANEL_V3_DIAGNOSTIC_ONLY_COLS",
    "PANEL_V3_ROW_DTYPE",
    "TRIG_DEFENSIVE_MASK",
    "TRIG_DEF_ADVERSE_30S",
    "TRIG_DEF_DEPTH_COLLAPSE",
    "TRIG_DEF_NEAR_LIMIT",
    "TRIG_GRID",
    "TRIG_OFFENSIVE_MASK",
    "TRIG_WAKE_CANCEL",
    "TRIG_WAKE_L10_IMB",
    "TRIG_WAKE_TURNOVER",
    "assert_lossless_table_roundtrip",
    "binary_to_panel_v3_table",
    "count_duplicate_decision_code_rows",
    "encode_lossless_zstd3_parquet",
    "exit_decision_ns_v2",
    "read_sealed_parquet_bytes",
]
