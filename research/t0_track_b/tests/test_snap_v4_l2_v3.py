"""Wave 4 Route 1 Track 1 unit tests: PanelRowV4 (448B/112col), L2 v3 (48B), BYTE_STREAM_SPLIT+Zstd3, and <=T-1 prior_t3m."""
from __future__ import annotations

import numpy as np
import pytest

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    scan_ast_raw_parquet_violations,
)
from research.t0_track_b import snap_v4_l2_v3_runner as r1_runner
from research.t0_track_b.panel_v2_schema import DECISION_CUTOFFS_NS_V2, FLAG_BOOK_VALID, SECOND_NS
from research.t0_track_b.panel_v4_schema import (
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_OPEN5M_RCLOCK_TIMELY,
    L2_V3_DECISION_INPUT_DTYPE,
    L2_V3_REQUIRED_COLS,
    L2_V3_ROW_DTYPE,
    OPEN5M_TIMELY_CUTOFF_NS,
    PANEL_V4_APPENDED_COLS,
    PANEL_V4_ROW_DTYPE,
    PM_WAKE_MAX_V4_NS,
    TRIG_GRID,
    TRIG_WAKE_PRICE_PULSE,
    TRIG_WAKE_TURNOVER,
    assert_lossless_table_roundtrip,
    binary_to_l2_v3_table,
    binary_to_panel_v4_table,
    encode_lossless_zstd3_parquet_v4,
    exit_decision_ns_v4,
    extract_l2_decision_input_bytes_from_bin,
    extract_l2_decision_input_bytes_from_table,
    read_sealed_parquet_bytes,
)


def test_panel_v4_abi_112col_lossless_bss_roundtrip_and_guards() -> None:
    assert PANEL_V4_ROW_DTYPE.itemsize == 448
    assert L2_V3_ROW_DTYPE.itemsize == 48
    assert L2_V3_DECISION_INPUT_DTYPE.itemsize == 16
    assert PM_WAKE_MAX_V4_NS == 53_700_000_000_000
    assert FLAG_OPEN5M_RCLOCK_TIMELY == 128
    assert TRIG_WAKE_PRICE_PULSE == 2
    assert len(PANEL_V4_APPENDED_COLS) == 8

    # Exit clock supports 14:55:00 exactly -> 14:56:00 across all 6 horizons.
    for h in range(6):
        assert exit_decision_ns_v4(PM_WAKE_MAX_V4_NS, h) == 896 * 60 * SECOND_NS
    with pytest.raises(ValueError):
        exit_decision_ns_v4(PM_WAKE_MAX_V4_NS + SECOND_NS, 0)

    rec = np.zeros(3, dtype=PANEL_V4_ROW_DTYPE)
    t_early = DECISION_CUTOFFS_NS_V2[1]  # 09:35:00 < 09:35:05
    t_late = OPEN5M_TIMELY_CUTOFF_NS + 10 * SECOND_NS
    t_pm = PM_WAKE_MAX_V4_NS
    rec["decision_at_ns"] = [t_early, t_late, t_pm]
    rec["max_feature_available_at_ns"] = [t_early - SECOND_NS, t_late - SECOND_NS, t_pm - SECOND_NS]
    rec["code_idx"] = [0, 0, 1]
    rec["market_board"] = [0, 0, 3]
    rec["trigger_kind"] = [TRIG_GRID, TRIG_WAKE_PRICE_PULSE, TRIG_WAKE_TURNOVER]
    rec["slot_id"] = [1, 1, 17]
    rec["state_flags"] = [FLAG_BOOK_VALID, FLAG_BOOK_VALID | FLAG_OPEN5M_RCLOCK_TIMELY, FLAG_BOOK_VALID | FLAG_OPEN5M_RCLOCK_TIMELY]
    rec["pre_d10_ask_rmb"] = [60_000.0, 250_000.0, 45_000.5]
    rec["entry_next_d10_ask_rmb"] = [60_000.0, 240_000.0, 45_000.5]
    rec["entry_buy_sweep_extra_bp"] = [12.345, 3.21, 9.876]
    rec["pre_buy_sweep_25k_bp"] = [2.5, 0.5, 3.25]
    rec["pre_buy_sweep_100k_bp"] = [12.345, 3.21, 9.876]
    rec["pre_sell_sweep_25k_bp"] = [1.5, np.nan, 4.0]
    rec["pre_sell_sweep_100k_bp"] = [8.5, np.nan, 11.25]
    rec["open_gap_rclock_bp"] = [125.0, 125.0, np.nan]
    rec["rclock_5m_upper_wick_ratio"] = [0.25, 0.5, 0.0]
    rec["rclock_5m_lower_wick_ratio"] = [0.35, 0.1, 0.0]
    rec["rclock_5m_turn_surge_ratio"] = [1.8, 2.4, 0.9]

    codes = ["600001", "300750"]
    tbl = binary_to_panel_v4_table("2025-09-30", codes, rec.tobytes())
    assert tbl.num_columns == 112
    md = {k.decode(): v.decode() for k, v in (tbl.schema.metadata or {}).items()}
    assert md["t0fp_panel_schema"] == "snap_v4_448b"

    raw_pq = encode_lossless_zstd3_parquet_v4(tbl)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, raw_pq, day="2025-09-30", source_label="snap_v4_test")
    assert assert_lossless_table_roundtrip(tbl, rt) == 0.0

    # Thin-book audit counts unlocked entries cleanly
    audit = r1_runner.compute_snap_v4_table_audit(tbl)
    assert audit["thin_buy_entries"] == 2 and audit["thin_buy_unlocked"] == 2
    assert audit["thin_buy_extra_bp_pos"] == 2
    assert audit["early_open5m_flag_violations"] == 0
    assert_zero_security_codes(audit)

    # Decision input extraction matches between raw bin and sealed Parquet table
    dec_from_bin = extract_l2_decision_input_bytes_from_bin(rec.tobytes())
    dec_from_tbl = extract_l2_decision_input_bytes_from_table(tbl, codes)
    assert dec_from_bin == dec_from_tbl
    assert len(dec_from_bin) == 3 * 16

    # Guards: > 2025-09-30, duplicate keys, <09:35:05 bit 7, causality violation
    with pytest.raises(ValueError):
        binary_to_panel_v4_table("2025-10-01", codes, rec.tobytes())
    bad_flag = rec.copy()
    bad_flag["state_flags"][0] |= FLAG_OPEN5M_RCLOCK_TIMELY
    with pytest.raises(ValueError, match="09:35:05"):
        binary_to_panel_v4_table("2024-06-24", codes, bad_flag.tobytes())
    bad_dup = rec.copy()
    bad_dup["decision_at_ns"][1] = bad_dup["decision_at_ns"][0]
    bad_dup["max_feature_available_at_ns"][1] = bad_dup["max_feature_available_at_ns"][0]
    bad_dup["state_flags"][1] = bad_dup["state_flags"][0]
    with pytest.raises(ValueError, match="重复"):
        binary_to_panel_v4_table("2024-06-24", codes, bad_dup.tobytes())
    bad_leak = rec.copy()
    bad_leak["max_feature_available_at_ns"][0] = t_early + 1
    with pytest.raises(ValueError, match="因果"):
        binary_to_panel_v4_table("2024-06-24", codes, bad_leak.tobytes())
    # Verify thin-book lock check works inside compute_snap_v4_table_audit
    bad_thin = rec.copy()
    bad_thin["state_flags"][0] |= FLAG_ENTRY_NEXT_BUY_LOCKED
    t_bt = binary_to_panel_v4_table("2024-06-24", codes, bad_thin.tobytes())
    assert r1_runner.compute_snap_v4_table_audit(t_bt)["thin_buy_unlocked"] == 1


def test_l2_v3_abi_roundtrip_outage_and_guards() -> None:
    rec = np.zeros(2, dtype=L2_V3_ROW_DTYPE)
    t0 = DECISION_CUTOFFS_NS_V2[1]
    t1 = PM_WAKE_MAX_V4_NS
    rec["decision_at_ns"] = [t0, t1]
    rec["max_l2_available_at_ns"] = [t0 - SECOND_NS, 0]
    rec["code_idx"] = [0, 0]
    rec["slot_id"] = [1, 17]
    rec["valid_mask"] = [1, 0]
    rec["trigger_kind"] = [TRIG_WAKE_PRICE_PULSE, TRIG_GRID]
    rec["l2_pre60s_parent_order_net_buy_ratio"] = [0.65, np.nan]
    rec["l2_pre60s_parent_order_concentration_top5"] = [0.80, np.nan]
    rec["l2_pre60s_cancel_age_lt1s_limit_spoof_share"] = [0.04, np.nan]
    rec["l2_pre60s_cancel_age_gt10s_collapse_asym"] = [-0.25, np.nan]
    rec["l2_pre60s_active_sweep_minus_passive_asym"] = [0.42, np.nan]

    tbl = binary_to_l2_v3_table("2024-09-27", ["600001"], rec.tobytes())
    for col in L2_V3_REQUIRED_COLS:
        assert col in tbl.column_names
    assert "trigger_kind" in tbl.column_names

    raw_pq = encode_lossless_zstd3_parquet_v4(tbl)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, raw_pq, day="2024-09-27", source_label="l2_v3_outage_test")
    assert assert_lossless_table_roundtrip(tbl, rt) == 0.0

    au = r1_runner.compute_l2_v3_table_audit(rt, "2024-09-27", "XSHG")
    assert au["outage_2024_09_27_all_nan_when_empty"] is True
    assert_zero_security_codes(au)

    bad_dup = rec.copy()
    bad_dup["decision_at_ns"][1] = t0
    with pytest.raises(ValueError, match="重复"):
        binary_to_l2_v3_table("2024-06-24", ["600001"], bad_dup.tobytes())
    bad_leak = rec.copy()
    bad_leak["max_l2_available_at_ns"][0] = t0 + 1
    with pytest.raises(ValueError, match="因果"):
        binary_to_l2_v3_table("2024-06-24", ["600001"], bad_leak.tobytes())


def test_causal_prior_t3m_strictly_t_minus_1_and_etf_v4_overlay() -> None:
    days = [f"2024-01-{d:02d}" for d in range(2, 27)]
    records_a = [(d, "XSHG", "600001", float(i + 1) * 80_000.0) for i, d in enumerate(days)]
    # Mutate the last day's turnover wildly -> MUST NOT change last day's prior_t3m_rmb!
    records_b = list(records_a[:-1]) + [(days[-1], "XSHG", "600001", 999_999_999_999.0)]
    m_a = r1_runner.compute_causal_prior_t3m_map(records_a, [days[-1]])
    m_b = r1_runner.compute_causal_prior_t3m_map(records_b, [days[-1]])
    assert m_a == m_b
    # Prior 20 days are days[4..23] with values 5..24 * 80_000 -> median = 14.5 * 80_000 -> / 80 = 14.5 * 1000 = 14500.0
    assert abs(m_a[(days[-1], "XSHG", "600001")] - 14_500.0) < 1e-6

    # ETF overlay on 448B PanelRowV4 preserves appended columns untouched & enforces causality
    t_base = DECISION_CUTOFFS_NS_V2[1] - 60 * SECOND_NS
    t_dec = DECISION_CUTOFFS_NS_V2[1]
    series_map = {c: (np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)) for c in r1_runner.ETF_REF_CODES_SORTED}
    series_map["159922"] = (np.asarray([t_base, t_dec - 5 * SECOND_NS], dtype=np.int64), np.asarray([1.0, 1.004], dtype=np.float64))
    rec = np.zeros(1, dtype=PANEL_V4_ROW_DTYPE)
    rec["decision_at_ns"] = [t_dec]
    rec["max_feature_available_at_ns"] = [t_dec - 20 * SECOND_NS]
    rec["code_idx"] = [0]
    rec["market_board"] = [0]
    rec["pre_buy_sweep_25k_bp"] = [4.25]
    out_b = r1_runner.apply_cached_etf_features_to_raw_v4_buffer(
        rec.tobytes(), ["600001"], {"600001": "159887"}, series_map
    )
    out = np.frombuffer(out_b, dtype=PANEL_V4_ROW_DTYPE)
    assert np.isclose(out["etf_159_broad_rclock_lead_60s_bp"][0], 40.0, atol=1e-3)
    assert out["pre_buy_sweep_25k_bp"][0] == np.float32(4.25)
    assert out["max_feature_available_at_ns"][0] == t_dec - 5 * SECOND_NS

    # AST zero raw parquet scan inside research/t0_track_b
    assert scan_ast_raw_parquet_violations("research/t0_track_b") == []
