"""双市全天因果快照面板二进制 ABI、退出时点算子与 DevSealedCatalog Parquet 读写契约。"""
from __future__ import annotations

import io
from typing import Any, Sequence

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


_UNIT_RATIO_FEATURE_COLS: frozenset[str] = frozenset({
    "snap_l1_imb",
    "snap_l3_imb",
    "snap_l5_imb",
    "snap_l10_imb",
    "snap_total_qty_overhang",
    "snap_flow_signed_15s",
    "snap_flow_signed_60s",
    "snap_flow_signed_300s",
    "snap_cancel_asym_15s",
    "snap_cancel_asym_60s",
    "snap_book_slope_buy",
    "snap_book_slope_sell",
})

_LOGICAL_TO_PHYS_DEPS: dict[str, tuple[str, ...]] = {
    "date": ("date",),
    "code": ("code",),
    "market_board": ("market_board",),
    "trigger_kind": ("trigger_kind",),
    "slot_id": ("slot_id",),
    "state_flags": ("state_flags",),
    "exit_lock_flags": ("exit_lock_flags",),
    "decision_at_ns": ("decision_at_ns",),
    "max_feature_available_at_ns": ("decision_at_ns", "feature_lag_ns"),
    "pre_bid1": ("pre_bid1",),
    "pre_ask1": ("pre_bid1", "d_pre_ask1"),
    "last_price": ("pre_bid1", "d_last_price"),
    "entry_1m_vwap": ("pre_bid1", "d_entry_1m_vwap"),
    "entry_1m_volume": ("entry_1m_volume",),
    "turnover_1m_rmb": ("turnover_1m_rmb",),
    "turnover_3m_rmb": ("turnover_3m_rmb",),
    **{fc: (fc,) for fc in CAUSAL_SNAPSHOT_FEATURE_COLS},
    **{f"exit_{h}_bid1": ("pre_bid1", f"d_exit_{h}_bid1") for h in HORIZON_NAMES},
    **{f"exit_{h}_ask1": ("pre_bid1", f"d_exit_{h}_bid1", f"d_exit_{h}_ask1") for h in HORIZON_NAMES},
    **{f"exit_{h}_vwap_1m": ("pre_bid1", f"d_exit_{h}_bid1", f"d_exit_{h}_vwap_1m") for h in HORIZON_NAMES},
    **{f"exit_{h}_vol_1m": (f"exit_{h}_vol_1m",) for h in HORIZON_NAMES},
    "close_1456_bid1": ("pre_bid1", "d_close_1456_bid1"),
    "close_1456_ask1": ("pre_bid1", "d_close_1456_bid1", "d_close_1456_ask1"),
}


def _q_float32_mantissa(arr: Any, mask: int = 0xFFFE0000, add: int = 0x10000) -> np.ndarray:
    v = np.asarray(arr, dtype=np.float32).copy()
    bits = v.view(np.uint32)
    fin = np.isfinite(v) & (v != 0.0)
    rounded = (bits + np.uint32(add)) & np.uint32(mask)
    return np.where(fin, rounded, bits).view(np.float32)


def _q_dyadic_f32(arr: Any, scale: float) -> np.ndarray:
    v = np.asarray(arr, dtype=np.float64)
    out = np.where(np.isfinite(v), np.round(v * scale) / scale, np.nan)
    return out.astype(np.float32)


def _encode_tick_delta_f32(px: Any, ref: np.ndarray) -> np.ndarray:
    p = np.asarray(px, dtype=np.float64)
    out = np.where(p > 0.0, np.round((p - ref) * 10000.0) / 10000.0, np.nan)
    return out.astype(np.float32)


def _decode_tick_delta_f32(delta: Any, ref: np.ndarray) -> np.ndarray:
    d = np.asarray(delta, dtype=np.float64)
    out = np.where(np.isfinite(d), np.round((ref + d) * 10000.0) / 10000.0, 0.0)
    return out.astype(np.float32)


def _encode_vwap_delta_f32(vwap: Any, ref: np.ndarray) -> np.ndarray:
    v = np.asarray(vwap, dtype=np.float64)
    out = np.where(v > 0.0, np.round((v - ref) * 512.0) / 512.0, np.nan)
    return out.astype(np.float32)


def _decode_vwap_delta_f32(delta: Any, ref: np.ndarray) -> np.ndarray:
    d = np.asarray(delta, dtype=np.float64)
    out = np.where(np.isfinite(d), ref + d, 0.0)
    return out.astype(np.float32)


def encode_parquet_shard_bytes(table: pa.Table) -> bytes:
    """将单日面板序列化为带统计元数据的紧凑 float32 Zstd Parquet 字节流 (<1.8GB/425d)。"""
    dec_ns = table["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    avail_ns = table["max_feature_available_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    lag_ns = np.where(avail_ns > 0, dec_ns - avail_ns, -1).astype(np.int64)
    b0 = np.round(
        table["pre_bid1"].to_numpy(zero_copy_only=False).astype(np.float64) * 10000.0
    ) / 10000.0

    phys_cols: dict[str, pa.Array | pa.ChunkedArray] = {
        "date": table["date"],
        "code": table["code"],
        "market_board": table["market_board"],
        "trigger_kind": table["trigger_kind"],
        "slot_id": table["slot_id"],
        "state_flags": table["state_flags"],
        "exit_lock_flags": table["exit_lock_flags"],
        "decision_at_ns": pa.array(dec_ns, type=pa.int64()),
        "feature_lag_ns": pa.array(lag_ns, type=pa.int64()),
        "pre_bid1": pa.array(b0.astype(np.float32)),
        "d_pre_ask1": pa.array(_encode_tick_delta_f32(table["pre_ask1"].to_numpy(zero_copy_only=False), b0)),
        "d_last_price": pa.array(_encode_tick_delta_f32(table["last_price"].to_numpy(zero_copy_only=False), b0)),
        "d_entry_1m_vwap": pa.array(_encode_vwap_delta_f32(table["entry_1m_vwap"].to_numpy(zero_copy_only=False), b0)),
        "entry_1m_volume": pa.array(_q_float32_mantissa(table["entry_1m_volume"].to_numpy(zero_copy_only=False))),
        "turnover_1m_rmb": pa.array(_q_float32_mantissa(table["turnover_1m_rmb"].to_numpy(zero_copy_only=False))),
        "turnover_3m_rmb": pa.array(_q_float32_mantissa(table["turnover_3m_rmb"].to_numpy(zero_copy_only=False))),
    }
    for fc in CAUSAL_SNAPSHOT_FEATURE_COLS:
        raw_fc = table[fc].to_numpy(zero_copy_only=False)
        scale = 256.0 if fc in _UNIT_RATIO_FEATURE_COLS else 2.0
        phys_cols[fc] = pa.array(_q_dyadic_f32(raw_fc, scale))

    for h in HORIZON_NAMES:
        eb = np.round(
            table[f"exit_{h}_bid1"].to_numpy(zero_copy_only=False).astype(np.float64) * 10000.0
        ) / 10000.0
        ref_b = np.where(eb > 0.0, eb, b0)
        phys_cols[f"d_exit_{h}_bid1"] = pa.array(_encode_tick_delta_f32(eb, b0))
        phys_cols[f"d_exit_{h}_ask1"] = pa.array(
            _encode_tick_delta_f32(table[f"exit_{h}_ask1"].to_numpy(zero_copy_only=False), ref_b)
        )
        phys_cols[f"d_exit_{h}_vwap_1m"] = pa.array(
            _encode_vwap_delta_f32(table[f"exit_{h}_vwap_1m"].to_numpy(zero_copy_only=False), ref_b)
        )
        phys_cols[f"exit_{h}_vol_1m"] = pa.array(
            _q_float32_mantissa(table[f"exit_{h}_vol_1m"].to_numpy(zero_copy_only=False))
        )

    cb = np.round(
        table["close_1456_bid1"].to_numpy(zero_copy_only=False).astype(np.float64) * 10000.0
    ) / 10000.0
    ref_cb = np.where(cb > 0.0, cb, b0)
    phys_cols["d_close_1456_bid1"] = pa.array(_encode_tick_delta_f32(cb, b0))
    phys_cols["d_close_1456_ask1"] = pa.array(
        _encode_tick_delta_f32(table["close_1456_ask1"].to_numpy(zero_copy_only=False), ref_cb)
    )

    merged_md = dict(table.schema.metadata or {})
    merged_md[b"t0fp_storage_codec"] = b"dyadic_delta_v2"
    phys_table = pa.table(phys_cols).replace_schema_metadata(merged_md)
    dict_cols = [
        "date",
        "code",
        "decision_at_ns",
        "feature_lag_ns",
        *(f.name for f in phys_table.schema if pa.types.is_floating(f.type)),
    ]

    buf = io.BytesIO()
    pq.write_table(
        phys_table,
        buf,
        compression="zstd",
        compression_level=9,
        use_dictionary=dict_cols,
        write_statistics=True,
        row_group_size=max(1, len(phys_table)),
    )
    return buf.getvalue()


def read_panel_parquet_bytes(
    catalog: DevSealedCatalog,
    raw_bytes: bytes,
    *,
    day: str,
    columns: list[str] | None = None,
) -> pa.Table:
    """严格经 DevSealedCatalog 三层物理二极管回读单日快照面板并无损还原逻辑列。"""
    wanted = list(_LOGICAL_TO_PHYS_DEPS) if columns is None else list(columns)
    phys_needed: list[str] = ["date"]
    seen_phys: set[str] = {"date"}
    for col in wanted:
        deps = _LOGICAL_TO_PHYS_DEPS.get(col, (col,))
        for dep in deps:
            if dep not in seen_phys:
                seen_phys.add(dep)
                phys_needed.append(dep)

    phys_tbl = catalog.read_parquet_bytes(
        raw_bytes,
        columns=phys_needed if columns is not None else None,
        partition_date=day,
        has_verified_partition_bound=True,
        source_label=f"t0fp-wave1-snap/{day}.parquet",
        date_col="date",
    )
    md = dict(phys_tbl.schema.metadata or {})
    if md.get(b"t0fp_storage_codec") != b"dyadic_delta_v2":
        return phys_tbl.select(wanted) if columns is not None else phys_tbl

    b0_cache: np.ndarray | None = None
    eb_cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    cb_cache: tuple[np.ndarray, np.ndarray] | None = None

    def _get_b0() -> np.ndarray:
        nonlocal b0_cache
        if b0_cache is None:
            b0_cache = np.round(
                phys_tbl["pre_bid1"].to_numpy(zero_copy_only=False).astype(np.float64) * 10000.0
            ) / 10000.0
        return b0_cache

    def _get_eb(h: str) -> tuple[np.ndarray, np.ndarray]:
        if h not in eb_cache:
            b0 = _get_b0()
            eb = _decode_tick_delta_f32(phys_tbl[f"d_exit_{h}_bid1"].to_numpy(zero_copy_only=False), b0)
            eb64 = np.round(eb.astype(np.float64) * 10000.0) / 10000.0
            eb_cache[h] = (eb, np.where(eb64 > 0.0, eb64, b0))
        return eb_cache[h]

    def _get_cb() -> tuple[np.ndarray, np.ndarray]:
        nonlocal cb_cache
        if cb_cache is None:
            b0 = _get_b0()
            cb = _decode_tick_delta_f32(phys_tbl["d_close_1456_bid1"].to_numpy(zero_copy_only=False), b0)
            cb64 = np.round(cb.astype(np.float64) * 10000.0) / 10000.0
            cb_cache = (cb, np.where(cb64 > 0.0, cb64, b0))
        return cb_cache

    out_cols: dict[str, pa.Array | pa.ChunkedArray] = {}
    for col in wanted:
        if col in phys_tbl.column_names and col not in ("max_feature_available_at_ns",):
            out_cols[col] = phys_tbl[col]
        elif col == "max_feature_available_at_ns":
            dec = phys_tbl["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
            lag = phys_tbl["feature_lag_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
            out_cols[col] = pa.array(np.where(lag >= 0, dec - lag, 0).astype(np.int64), type=pa.int64())
        elif col == "pre_ask1":
            out_cols[col] = pa.array(
                _decode_tick_delta_f32(phys_tbl["d_pre_ask1"].to_numpy(zero_copy_only=False), _get_b0())
            )
        elif col == "last_price":
            out_cols[col] = pa.array(
                _decode_tick_delta_f32(phys_tbl["d_last_price"].to_numpy(zero_copy_only=False), _get_b0())
            )
        elif col == "entry_1m_vwap":
            out_cols[col] = pa.array(
                _decode_vwap_delta_f32(phys_tbl["d_entry_1m_vwap"].to_numpy(zero_copy_only=False), _get_b0())
            )
        elif col == "close_1456_bid1":
            out_cols[col] = pa.array(_get_cb()[0])
        elif col == "close_1456_ask1":
            out_cols[col] = pa.array(
                _decode_tick_delta_f32(phys_tbl["d_close_1456_ask1"].to_numpy(zero_copy_only=False), _get_cb()[1])
            )
        else:
            matched_h = False
            for h in HORIZON_NAMES:
                if col == f"exit_{h}_bid1":
                    out_cols[col] = pa.array(_get_eb(h)[0])
                    matched_h = True
                    break
                if col == f"exit_{h}_ask1":
                    out_cols[col] = pa.array(
                        _decode_tick_delta_f32(phys_tbl[f"d_exit_{h}_ask1"].to_numpy(zero_copy_only=False), _get_eb(h)[1])
                    )
                    matched_h = True
                    break
                if col == f"exit_{h}_vwap_1m":
                    out_cols[col] = pa.array(
                        _decode_vwap_delta_f32(phys_tbl[f"d_exit_{h}_vwap_1m"].to_numpy(zero_copy_only=False), _get_eb(h)[1])
                    )
                    matched_h = True
                    break
            if not matched_h:
                raise KeyError(f"未知快照面板逻辑列: {col}")

    return pa.table(out_cols).replace_schema_metadata(md)
