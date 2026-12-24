"""Wave 4 Route 1 Track 1 unit tests: PanelRowV4 (448B/112col), L2 v3 (48B), BYTE_STREAM_SPLIT+Zstd3, and <=T-1 prior_t3m."""
from __future__ import annotations

import json
from pathlib import Path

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


def test_xshe_302_prefix_accepted_and_invalid_rejected() -> None:
    l1_rows = [
        {"code": "000001", "trades": 1000, "halted": False, "up": "11.0", "down": "9.0", "st": False},
        {"code": "300750", "trades": 1000, "halted": False, "up": "220.0", "down": "180.0", "st": False},
        {"code": "301001", "trades": 1000, "halted": False, "up": "24.0", "down": "16.0", "st": False},
        {"code": "302132", "trades": 1500, "halted": False, "up": "36.0", "down": "24.0", "st": False},
    ]
    prev_close_map = {("2024-01-02", "XSHE", "302132"): "30.000000"}
    prior_t3m_map = r1_runner.compute_causal_prior_t3m_map(
        [("2023-12-29", "XSHE", "302132", 8_000_000.0), ("2024-01-02", "XSHE", "302132", 99_999_999.0)],
        ["2024-01-02"],
    )
    assert abs(prior_t3m_map[("2024-01-02", "XSHE", "302132")] - 100_000.0) < 1e-6

    req_bytes, codes_sorted = r1_runner.build_snap_v4_day_request(
        "2024-01-02", "XSHE", l1_rows, prev_close_map, prior_t3m_map, include_reference_etfs=False
    )
    assert codes_sorted == ["000001", "300750", "301001", "302132"]
    assert b'"302132"' in req_bytes and b'"30.000000"' in req_bytes and b"100000.0" in req_bytes

    for bad_code in ("600001", "30213", "688001"):
        with pytest.raises(ValueError, match="非法证券前缀"):
            r1_runner.build_snap_v4_day_request(
                "2024-01-02", "XSHE",
                [{"code": bad_code, "trades": 100, "halted": False, "up": "11.0", "down": "9.0", "st": False}],
                {}, {}, include_reference_etfs=False,
            )


def test_v1_1_two_tier_pilot_budget_gate_positive_and_negative() -> None:
    import copy

    assert r1_runner.CONTRACT_SCHEMA_ROUTE1 == "t0fp.wave4.route1_three_track_interface_contract.v1_1"
    assert r1_runner.ROUTE1_STRATIFIED_WEIGHTS == (0.45, 0.45, 0.10)
    assert r1_runner.ROUTE1_COMBINED_MAX_BYTES == 18_000_000_000
    assert r1_runner.ROUTE1_DUAL_SNAP_MAX_WALL_S == 12_600.0
    assert r1_runner.ROUTE1_COMBINED_STRATIFIED_MAX_WALL_S == 23_400.0
    assert r1_runner.ROUTE1_COMBINED_UNWEIGHTED_MAX_WALL_S == 27_000.0

    # Verify exact stratified [0.45, 0.45, 0.10] vs unweighted [1/3, 1/3, 1/3] math.
    probes = [
        {"wall_s": 20.0, "parquet_bytes": 20_000_000},
        {"wall_s": 20.0, "parquet_bytes": 20_000_000},
        {"wall_s": 50.0, "parquet_bytes": 50_000_000},
    ]
    sg = r1_runner.project_route1_stage_v1_1(
        probes, setup_s=1.0, batch_wall_s=60.0, ceiling_s=12_600.0, max_bytes=18_000_000_000, day_lanes=2
    )
    assert abs(sg["weighted_day_wall_s"] - 23.0) < 1e-9
    assert abs(sg["graham_stratified_425d_s"] - ((23.0 / 2.0) * 425.0 + 25.0 + 1.0)) < 1e-9
    assert abs(sg["graham_unweighted_425d_s"] - ((30.0 / 2.0) * 425.0 + 25.0 + 1.0)) < 1e-9
    assert sg["projected_stratified_bytes"] == int(round(23_000_000 * 425))
    assert sg["projected_unweighted_bytes"] == int(round(30_000_000 * 425))
    with pytest.raises(ValueError, match="sum to 1.0"):
        r1_runner.project_route1_stage_v1_1(
            probes, setup_s=0.0, batch_wall_s=1.0, ceiling_s=1.0, max_bytes=1, weights=(0.5, 0.5, 0.5)
        )

    def _base_stages() -> dict[str, dict]:
        def _sg(strat_s: float, unw_s: float, strat_b: int, unw_b: int) -> dict:
            return {
                "graham_stratified_425d_s": strat_s,
                "graham_unweighted_425d_s": unw_s,
                "projected_stratified_bytes": strat_b,
                "projected_unweighted_bytes": unw_b,
                "projected_max_bytes": max(strat_b, unw_b),
            }

        return {
            "XSHG_SNAP_V4": {
                "prepared_vs_text_verified": True,
                "etf_cache_parity_verified": True,
                "thin_book_and_flag_ok": True,
                "etf_queries_during_pilot": 0,
                "duplicate_decision_code_rows": 0,
                "max_roundtrip_abs_diff": 0.0,
                "diagnostics_summary": {"total_splits": 0},
                "probe_days": [{"column_count": 112} for _ in range(3)],
                "speed_gate": _sg(4500.0, 4800.0, 6_000_000_000, 6_200_000_000),
            },
            "XSHE_SNAP_V4": {
                "prepared_vs_text_verified": True,
                "etf_cache_parity_verified": True,
                "thin_book_and_flag_ok": True,
                "etf_queries_during_pilot": 0,
                "duplicate_decision_code_rows": 0,
                "max_roundtrip_abs_diff": 0.0,
                "diagnostics_summary": {"total_splits": 0},
                "probe_days": [{"column_count": 112} for _ in range(3)],
                "speed_gate": _sg(5500.0, 6000.0, 7_000_000_000, 7_200_000_000),
            },
            "XSHG_L2_V3": {
                "prepared_vs_text_verified": True,
                "duplicate_decision_code_rows": 0,
                "max_roundtrip_abs_diff": 0.0,
                "diagnostics_summary": {"total_splits": 0},
                "speed_gate": _sg(5500.0, 6500.0, 1_500_000_000, 1_600_000_000),
            },
            "XSHE_L2_V3": {
                "prepared_vs_text_verified": True,
                "duplicate_decision_code_rows": 0,
                "max_roundtrip_abs_diff": 0.0,
                "diagnostics_summary": {"total_splits": 0},
                "speed_gate": _sg(5500.0, 6500.0, 1_500_000_000, 1_600_000_000),
            },
        }

    prior_ok = {"all_verified_unchanged": True, "prefix_count": 4}
    ok_res = r1_runner.evaluate_route1_pilot_v1_1_gate(_base_stages(), prior_before=prior_ok, prior_after=copy.deepcopy(prior_ok))
    assert ok_res["passed"] is True and ok_res["budget_ok"] is True
    assert all(ok_res["budget_checks"].values())
    assert_zero_security_codes(ok_res)

    # Budget failure: stratified bytes >= 18 GB
    s = _base_stages()
    s["XSHE_SNAP_V4"]["speed_gate"]["projected_stratified_bytes"] = 9_000_000_000
    r = r1_runner.evaluate_route1_pilot_v1_1_gate(s, prior_before=prior_ok, prior_after=prior_ok)
    assert r["passed"] is False and r["budget_ok"] is False and r["budget_checks"]["bytes_stratified_ok"] is False
    assert r["budget_checks"]["bytes_unweighted_ok"] is True

    # Budget failure: unweighted bytes >= 18 GB while stratified < 18 GB
    s = _base_stages()
    s["XSHE_SNAP_V4"]["speed_gate"]["projected_unweighted_bytes"] = 8_600_000_000
    r = r1_runner.evaluate_route1_pilot_v1_1_gate(s, prior_before=prior_ok, prior_after=prior_ok)
    assert r["passed"] is False and r["budget_ok"] is False and r["budget_checks"]["bytes_unweighted_ok"] is False
    assert r["budget_checks"]["bytes_stratified_ok"] is True

    # Budget failure: dual Snap v4 unweighted wall >= 3.5h while 4-stage < 6.5h
    s = _base_stages()
    s["XSHG_SNAP_V4"]["speed_gate"]["graham_unweighted_425d_s"] = 6700.0
    r = r1_runner.evaluate_route1_pilot_v1_1_gate(s, prior_before=prior_ok, prior_after=prior_ok)
    assert r["passed"] is False and r["budget_checks"]["dual_snap_wall_unweighted_ok"] is False
    assert r["budget_checks"]["dual_snap_wall_stratified_ok"] is True

    # Budget failure: dual Snap v4 stratified wall >= 3.5h
    s = _base_stages()
    s["XSHG_SNAP_V4"]["speed_gate"]["graham_stratified_425d_s"] = 7200.0
    r = r1_runner.evaluate_route1_pilot_v1_1_gate(s, prior_before=prior_ok, prior_after=prior_ok)
    assert r["passed"] is False and r["budget_checks"]["dual_snap_wall_stratified_ok"] is False

    # Budget failure: 4-stage stratified >= 6.5h while unweighted < 7.5h
    s = _base_stages()
    s["XSHG_L2_V3"]["speed_gate"]["graham_stratified_425d_s"] = 8000.0
    r = r1_runner.evaluate_route1_pilot_v1_1_gate(s, prior_before=prior_ok, prior_after=prior_ok)
    assert r["passed"] is False and r["budget_checks"]["combined_wall_stratified_ok"] is False
    assert r["budget_checks"]["combined_wall_unweighted_ok"] is True

    # Budget failure: 4-stage unweighted >= 7.5h while stratified < 6.5h
    s = _base_stages()
    s["XSHG_L2_V3"]["speed_gate"]["graham_unweighted_425d_s"] = 9800.0
    r = r1_runner.evaluate_route1_pilot_v1_1_gate(s, prior_before=prior_ok, prior_after=prior_ok)
    assert r["passed"] is False and r["budget_checks"]["combined_wall_unweighted_ok"] is False
    assert r["budget_checks"]["combined_wall_stratified_ok"] is True

    # Non-budget invariant failures
    for mut in (
        lambda st: st["XSHG_L2_V3"]["diagnostics_summary"].__setitem__("total_splits", 1),
        lambda st: st["XSHG_SNAP_V4"].__setitem__("etf_queries_during_pilot", 1),
        lambda st: st["XSHE_L2_V3"].__setitem__("duplicate_decision_code_rows", 1),
        lambda st: st["XSHE_SNAP_V4"].__setitem__("max_roundtrip_abs_diff", 1e-6),
        lambda st: st["XSHG_SNAP_V4"].__setitem__("thin_book_and_flag_ok", False),
        lambda st: st["XSHE_L2_V3"].__setitem__("prepared_vs_text_verified", False),
    ):
        s = _base_stages()
        mut(s)
        r = r1_runner.evaluate_route1_pilot_v1_1_gate(s, prior_before=prior_ok, prior_after=prior_ok)
        assert r["budget_ok"] is True and r["passed"] is False

    # Prior sealed prefix drift failure
    prior_drifted = {"all_verified_unchanged": True, "prefix_count": 3}
    r = r1_runner.evaluate_route1_pilot_v1_1_gate(_base_stages(), prior_before=prior_ok, prior_after=prior_drifted)
    assert r["prior_prefixes_immutable_ok"] is False and r["passed"] is False


def test_parse_stages_local_partition_and_hdd_store_guard(tmp_path=None) -> None:
    import tempfile
    from pathlib import Path

    assert r1_runner.parse_route1_stages(None) == r1_runner.ALL_ROUTE1_STAGES
    assert r1_runner.parse_route1_stages("xshe_l2_v3, XSHE_SNAP_V4, xshe_l2_v3") == (
        "XSHE_SNAP_V4", "XSHE_L2_V3",
    )
    assert r1_runner.parse_route1_stages(["XSHG_L2_V3", "XSHG_SNAP_V4"]) == (
        "XSHG_SNAP_V4", "XSHG_L2_V3",
    )
    for bad in ("", "  ", "UNKNOWN_STAGE", "XSHE_SNAP_V4,BAD"):
        with pytest.raises(ValueError):
            r1_runner.parse_route1_stages(bad)

    for bad_path in (
        Path("/home/wangly/hdd-store/outputs/sirui/published/x"),
        Path("/home/wenjie/hdd-store/outputs/sirui/imported/y"),
    ):
        with pytest.raises(ValueError, match="hdd-store"):
            r1_runner._assert_not_hdd_store(bad_path)
    ok_p = Path("/tmp/wangly-t0fp-w4-p1-data/published/t0fp-wave4/route1-xshe-v4-20261224")
    assert r1_runner._assert_not_hdd_store(ok_p) == ok_p

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        day = "2024-01-02"
        rec = np.zeros(2, dtype=PANEL_V4_ROW_DTYPE)
        t0 = DECISION_CUTOFFS_NS_V2[1]
        t1 = PM_WAKE_MAX_V4_NS
        rec["decision_at_ns"] = [t0, t1]
        rec["max_feature_available_at_ns"] = [t0 - SECOND_NS, t1 - SECOND_NS]
        rec["code_idx"] = [0, 1]
        rec["market_board"] = [2, 3]
        rec["slot_id"] = [1, 17]
        tbl = binary_to_panel_v4_table(
            day, ["000001", "302132"], rec.tobytes(),
            metadata={"t0fp_identity": "id1", "t0fp_market": "XSHE", "t0fp_date": day, "t0fp_input_sha256": "in1"},
        )
        pq_b = encode_lossless_zstd3_parquet_v4(tbl)
        part = r1_runner.LocalDayPartition(root, "xshe_snap_v4", "id1", [day], max_bytes=10_000_000)
        part.inspect()
        assert part.verify_existing_day(day, "in1") is None
        part.commit_day(
            day, pq_b,
            {
                "date": day, "market": "XSHE", "identity": "id1", "input_sha256": "in1",
                "parquet_bytes": len(pq_b), "parquet_sha256": r1_runner._sha256(pq_b),
            },
        )
        part2 = r1_runner.LocalDayPartition(root, "xshe_snap_v4", "id1", [day], max_bytes=10_000_000)
        part2.inspect()
        assert part2.verify_existing_day(day, "in1") is not None
        assert part2.verify_existing_day(day, "wrong_in") is None
        assert part2.finalize_local()["object_count"] == 1
        cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
        dec_b = r1_runner._load_decisions_bin_from_local_snap(root / "xshe_snap_v4", day, ["000001", "302132"], cat)
        assert dec_b == extract_l2_decision_input_bytes_from_bin(rec.tobytes())
        # Tamper shard bytes -> verify_existing_day must reject
        (root / "xshe_snap_v4" / f"{day}.parquet").write_bytes(pq_b + b"x")
        assert part2.verify_existing_day(day, "in1") is None


def test_ingest_imported_xshe_seals_and_rejects_tamper(tmp_path=None) -> None:
    import hashlib
    import json
    import tempfile
    from pathlib import Path
    from unittest import mock

    class _FakeCtrl:
        def __init__(self, objs: dict[str, bytes]) -> None:
            self.objs = objs

        def list_level(self, prefix: str, limit: int = 1000):
            keys = sorted(k for k in self.objs if k.startswith(prefix) and "/" not in k[len(prefix):])
            return keys, [], True

        def head(self, key: str):
            b = self.objs.get(key)
            if b is None:
                return None
            return {"key": key, "bytes": len(b), "etag": f'"{hashlib.md5(b).hexdigest()}"'}

        def delete_objects(self, keys: list[str]) -> None:
            for k in keys:
                self.objs.pop(k, None)

        def get(self, key: str):
            return self.objs.get(key)

        def create(self, key: str, data: bytes) -> None:
            self.objs[key] = bytes(data)

    class _FakeStore:
        def __init__(self) -> None:
            self.objs: dict[str, bytes] = {}
            self._ctrl = _FakeCtrl(self.objs)

        def list_level(self, prefix: str, limit: int = 1000):
            return self._ctrl.list_level(prefix, limit=limit)

        def head(self, key: str):
            return self._ctrl.head(key)

        def get(self, key: str):
            return self._ctrl.get(key)

        def create(self, key: str, data: bytes) -> None:
            self._ctrl.create(key, data)

    def _build_fixture(root: Path, day: str, *, market: str = "XSHE", leak: bool = False, dup: bool = False) -> tuple[Path, list[dict]]:
        imp = root / "imp"
        (imp / "xshe_snap_v4").mkdir(parents=True)
        (imp / "xshe_snap_v4_day_receipts").mkdir(parents=True)
        (imp / "xshe_l2_v3").mkdir(parents=True)
        (imp / "xshe_l2_v3_day_receipts").mkdir(parents=True)
        t0 = DECISION_CUTOFFS_NS_V2[1]
        t1 = t0 if dup else t0 + 15 * SECOND_NS

        snap_rec = np.zeros(2, dtype=PANEL_V4_ROW_DTYPE)
        snap_rec["decision_at_ns"] = [t0, t1]
        snap_rec["max_feature_available_at_ns"] = [t0 + 1 if leak else t0 - SECOND_NS, t1 - SECOND_NS]
        snap_rec["code_idx"] = [0, 0]
        snap_rec["market_board"] = [2, 2]
        snap_rec["slot_id"] = [1, 1]
        snap_tbl = binary_to_panel_v4_table(
            day, ["000001"], snap_rec.tobytes(),
            metadata={"t0fp_identity": "snap_id", "t0fp_market": market, "t0fp_date": day, "t0fp_input_sha256": "si"},
        ) if not (leak or dup) else None

        if snap_tbl is None:
            import pyarrow as pa
            base_rec = snap_rec.copy()
            base_rec["max_feature_available_at_ns"] = [t0 - SECOND_NS, t1 - SECOND_NS]
            base_rec["decision_at_ns"] = [t0, t0 + 15 * SECOND_NS]
            snap_tbl = binary_to_panel_v4_table(
                day, ["000001"], base_rec.tobytes(),
                metadata={"t0fp_identity": "snap_id", "t0fp_market": market, "t0fp_date": day, "t0fp_input_sha256": "si"},
            )
            if leak:
                cols = dict(zip(snap_tbl.column_names, snap_tbl.columns))
                cols["max_feature_available_at_ns"] = pa.array([t0 + 1, t0], type=pa.int64())
                snap_tbl = pa.table(cols, metadata=snap_tbl.schema.metadata)
            if dup:
                cols = dict(zip(snap_tbl.column_names, snap_tbl.columns))
                cols["decision_at_ns"] = pa.array([t0, t0], type=pa.int64())
                snap_tbl = pa.table(cols, metadata=snap_tbl.schema.metadata)
        snap_pq = encode_lossless_zstd3_parquet_v4(snap_tbl)
        (imp / f"xshe_snap_v4/{day}.parquet").write_bytes(snap_pq)
        snap_dr = r1_runner._encode_json({
            "date": day, "market": "XSHE", "identity": "snap_id", "input_sha256": "si",
            "parquet_bytes": len(snap_pq), "parquet_sha256": r1_runner._sha256(snap_pq),
        }) + b"\n"
        (imp / f"xshe_snap_v4_day_receipts/{day}.json").write_bytes(snap_dr)
        snap_led = r1_runner._encode_json({
            "market": "XSHE", "identity": "snap_id", "git_revision": "abc123",
            "prefix": "outputs/sirui/trials/t0fp-wave4-xshe-snap-v4-20261224/",
        }) + b"\n"
        (imp / "xshe_snap_v4_ledger.json").write_bytes(snap_led)

        l2_rec = np.zeros(2, dtype=L2_V3_ROW_DTYPE)
        l2_rec["decision_at_ns"] = [t0, t0 + 15 * SECOND_NS]
        l2_rec["max_l2_available_at_ns"] = [t0 - SECOND_NS, t0]
        l2_rec["code_idx"] = [0, 0]
        l2_rec["slot_id"] = [1, 1]
        l2_rec["valid_mask"] = [1, 1]
        l2_tbl = binary_to_l2_v3_table(
            day, ["000001"], l2_rec.tobytes(),
            metadata={"t0fp_identity": "l2_id", "t0fp_market": "XSHE", "t0fp_date": day, "t0fp_input_sha256": "li"},
        )
        l2_pq = encode_lossless_zstd3_parquet_v4(l2_tbl)
        (imp / f"xshe_l2_v3/{day}.parquet").write_bytes(l2_pq)
        l2_dr = r1_runner._encode_json({
            "date": day, "market": "XSHE", "identity": "l2_id", "input_sha256": "li",
            "parquet_bytes": len(l2_pq), "parquet_sha256": r1_runner._sha256(l2_pq),
        }) + b"\n"
        (imp / f"xshe_l2_v3_day_receipts/{day}.json").write_bytes(l2_dr)
        l2_led = r1_runner._encode_json({
            "market": "XSHE", "identity": "l2_id", "git_revision": "abc123",
            "prefix": "outputs/sirui/trials/t0fp-wave4-xshe-l2-v3-20261224/",
        }) + b"\n"
        (imp / "xshe_l2_v3_ledger.json").write_bytes(l2_led)

        files = []
        for p in sorted(imp.rglob("*")):
            if p.is_file():
                rel = p.relative_to(imp).as_posix()
                b = p.read_bytes()
                files.append({"path": rel, "bytes": len(b), "sha256": r1_runner._sha256(b)})
        man_b = r1_runner._encode_json({"run_id": "r1", "producer": "wangly", "files": files}) + b"\n"
        (imp / "TRANSFER_MANIFEST.json").write_bytes(man_b)
        mark_b = r1_runner._encode_json({
            "run_id": "r1", "producer": "wangly", "manifest_sha256": r1_runner._sha256(man_b),
        }) + b"\n"
        (imp / "_IMPORT_VERIFIED").write_bytes(mark_b)
        return imp, files

    # Fake seal to avoid invoking external storage_lifecycle_cli subprocess in unit test
    def _fake_seal(self, work_dir, git_revision, repo_root, **kwargs):
        self.store.create(self.prefix + "_keys.jsonl.gz", b"k")
        self.store.create(self.prefix + "_ledger.json", b'{"objects":1}')
        self.sealed = True
        return {
            "sealed": True, "ledger": {"objects": len(self.days)},
            "ledger_sha256": r1_runner._sha256(b'{"objects":1}'),
            "keys_sha256": r1_runner._sha256(b"k"),
            "total_bytes": self.total_bytes(), "object_count": len(self.days),
        }

    day = "2024-06-24"
    with tempfile.TemporaryDirectory() as td:
        imp, _ = _build_fixture(Path(td), day)
        fstore = _FakeStore()
        # Seed a stale unsealed valid Parquet object with mismatched identity that must be purged
        stale_k = "outputs/sirui/trials/t0fp-wave4-xshe-snap-v4-20261224/2024-06-24.parquet"
        stale_rec = np.zeros(1, dtype=PANEL_V4_ROW_DTYPE)
        stale_rec["decision_at_ns"] = [DECISION_CUTOFFS_NS_V2[1]]
        stale_rec["max_feature_available_at_ns"] = [DECISION_CUTOFFS_NS_V2[1] - SECOND_NS]
        stale_rec["code_idx"] = [0]
        stale_rec["market_board"] = [2]
        stale_rec["slot_id"] = [1]
        stale_tbl = binary_to_panel_v4_table(
            day, ["000001"], stale_rec.tobytes(),
            metadata={"t0fp_identity": "stale_old_id", "t0fp_market": "XSHE", "t0fp_date": day, "t0fp_input_sha256": "stale_in"},
        )
        fstore.create(stale_k, encode_lossless_zstd3_parquet_v4(stale_tbl))
        with mock.patch.object(r1_runner.SealedDayPartition, "seal", _fake_seal):
            res = r1_runner.ingest_imported_xshe(
                import_dir=imp, work_dir=Path(td) / "work", store=fstore,
                days_override=[day], skip_system_checks=True,
            )
        assert res["new_prefixes"]["XSHE_SNAP_V4"]["object_count"] == 1
        assert res["new_prefixes"]["XSHE_SNAP_V4"]["purged_unsealed_days"] == 1
        assert res["new_prefixes"]["XSHE_L2_V3"]["object_count"] == 1
        assert_zero_security_codes(res)

    # Tampered SHA-256 rejected
    with tempfile.TemporaryDirectory() as td:
        imp, _ = _build_fixture(Path(td), day)
        p = imp / f"xshe_snap_v4/{day}.parquet"
        p.write_bytes(p.read_bytes() + b"X")
        with pytest.raises(RuntimeError, match="SHA-256"):
            r1_runner.ingest_imported_xshe(
                import_dir=imp, work_dir=Path(td) / "work", store=_FakeStore(),
                days_override=[day], skip_system_checks=True,
            )

    # Causality violation, duplicate key, and wrong market rejected
    for kw, msg in (
        ({"leak": True}, "因果"),
        ({"dup": True}, "重复"),
        ({"market": "XSHG"}, "元数据"),
    ):
        with tempfile.TemporaryDirectory() as td:
            imp, _ = _build_fixture(Path(td), day, **kw)
            with mock.patch.object(r1_runner.SealedDayPartition, "seal", _fake_seal):
                with pytest.raises(RuntimeError, match=msg):
                    r1_runner.ingest_imported_xshe(
                        import_dir=imp, work_dir=Path(td) / "work", store=_FakeStore(),
                        days_override=[day], skip_system_checks=True,
                    )


def test_xshe_l2_v3_identity_source_anchored_and_snap_resolution():
    import tempfile
    from research.t0_track_b import snap_v4_l2_v3_runner as r1_runner
    from research.t0_track_b.panel_v4_schema import (
        DECISION_CUTOFFS_NS_V2,
        PANEL_V4_ROW_DTYPE,
        SECOND_NS,
        binary_to_panel_v4_table,
        encode_lossless_zstd3_parquet_v4,
    )
    from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, DevSealedCatalog

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        b1 = root / "b1"
        b2 = root / "b2"
        b1.mkdir()
        b2.mkdir()
        (b1 / "collect_cutoff_l2_features").write_bytes(b"bin_host_wenjie")
        (b1 / "doris_prepared_mysql").write_bytes(b"prep_host_wenjie")
        (b2 / "collect_cutoff_l2_features").write_bytes(b"bin_host_wangly_different")
        (b2 / "doris_prepared_mysql").write_bytes(b"prep_host_wangly_different")

        sz1, e1, p1 = r1_runner._l2_v3_identity(b1, "XSHE", "snap_abc")
        sz2, e2, p2 = r1_runner._l2_v3_identity(b2, "XSHE", "snap_abc")
        assert sz1 == sz2
        assert e1 != e2 and p1 != p2

        sh1, _, _ = r1_runner._l2_v3_identity(b1, "XSHG", "snap_abc")
        sh2, _, _ = r1_runner._l2_v3_identity(b2, "XSHG", "snap_abc")
        assert sh1 != sh2

        # _resolve_xshe_snap_ident reads from local ledger or S3 Parquet metadata without touching snap binary.
        day = "2024-05-21"
        rec = np.zeros(1, dtype=PANEL_V4_ROW_DTYPE)
        rec["decision_at_ns"] = [DECISION_CUTOFFS_NS_V2[1]]
        rec["max_feature_available_at_ns"] = [DECISION_CUTOFFS_NS_V2[1] - SECOND_NS]
        rec["code_idx"] = [0]
        rec["market_board"] = [2]
        rec["slot_id"] = [1]
        tbl = binary_to_panel_v4_table(
            day, ["000001"], rec.tobytes(),
            metadata={"t0fp_identity": "xshe_snap_meta_id", "t0fp_market": "XSHE", "t0fp_date": day, "t0fp_input_sha256": "in"},
        )
        pq_b = encode_lossless_zstd3_parquet_v4(tbl)
        local_root = root / "local_snap"
        (local_root / "xshe_snap_v4").mkdir(parents=True)
        (local_root / "xshe_snap_v4" / f"{day}.parquet").write_bytes(pq_b)
        cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

        class _ROStore:
            def __init__(self, objs: dict[str, bytes]) -> None:
                self._objs = objs

            def head(self, k: str):
                return {"bytes": len(self._objs[k])} if k in self._objs else None

            def get(self, k: str):
                return self._objs.get(k)

        empty_s3 = _ROStore({})
        assert r1_runner._resolve_xshe_snap_ident(empty_s3, "pfx/", local_root, day, cat) == "xshe_snap_meta_id"
        (local_root / "xshe_snap_v4_ledger.json").write_bytes(b'{"identity":"xshe_snap_ledger_id"}')
        assert r1_runner._resolve_xshe_snap_ident(empty_s3, "pfx/", local_root, day, cat) == "xshe_snap_ledger_id"

        s3_objs = {"pfx/_ledger.json": b'{"objects":425}', f"pfx/{day}.parquet": pq_b}
        assert r1_runner._resolve_xshe_snap_ident(_ROStore(s3_objs), "pfx/", None, day, cat) == "xshe_snap_meta_id"
        s3_objs["pfx/_ledger.json"] = b'{"objects":425,"identity":"xshe_s3_ledger_id"}'
        assert r1_runner._resolve_xshe_snap_ident(_ROStore(s3_objs), "pfx/", None, day, cat) == "xshe_s3_ledger_id"


def test_build_l2_v3_day_request_aligned_to_snap():
    from research.t0_track_b import snap_v4_l2_v3_runner as r1_runner
    from research.t0_track_b.panel_v4_schema import (
        DECISION_CUTOFFS_NS_V2,
        FLAG_IS_ST,
        FLAG_L1_HALTED,
        PANEL_V4_ROW_DTYPE,
        SECOND_NS,
        binary_to_panel_v4_table,
    )

    day = "2024-05-21"
    rec = np.zeros(2, dtype=PANEL_V4_ROW_DTYPE)
    rec["decision_at_ns"] = [DECISION_CUTOFFS_NS_V2[1], DECISION_CUTOFFS_NS_V2[1]]
    rec["max_feature_available_at_ns"] = [DECISION_CUTOFFS_NS_V2[1] - SECOND_NS, DECISION_CUTOFFS_NS_V2[1] - SECOND_NS]
    rec["code_idx"] = [0, 1]
    rec["market_board"] = [2, 3]
    rec["slot_id"] = [1, 1]
    rec["state_flags"] = [0, FLAG_L1_HALTED | FLAG_IS_ST]
    snap_tbl = binary_to_panel_v4_table(
        day, ["000001", "302001"], rec.tobytes(),
        metadata={"t0fp_identity": "sid", "t0fp_market": "XSHE", "t0fp_date": day, "t0fp_input_sha256": "in"},
    )
    l1_rows = [
        {"code": "000001", "trades": 1234, "halted": False, "up": "11.000000", "down": "9.000000", "st": False,
         "sector_etf": "159922", "prev_close": "10.000000", "prior_t3m_rmb": 1e6},
        {"code": "000002", "trades": 555, "halted": False, "up": "22.000000", "down": "18.000000", "st": False},
    ]
    req_b, codes = r1_runner.build_l2_v3_day_request_aligned_to_snap(day, "XSHE", l1_rows, snap_tbl)
    payload = json.loads(req_b)
    assert codes == ["000001", "302001"]
    assert [s["code"] for s in payload["stocks"]] == ["000001", "302001"]
    assert payload["stocks"][0] == {
        "code": "000001", "trades": 1234, "halted": False, "up": "11.000000", "down": "9.000000", "st": False,
    }
    assert payload["stocks"][1] == {
        "code": "302001", "trades": 1, "halted": True, "up": "NULL", "down": "NULL", "st": True,
    }


def test_ingest_imported_xshe_l2_complementary_merge_and_missing_day_reject():
    import tempfile
    from unittest import mock
    from research.t0_track_b import snap_v4_l2_v3_runner as r1_runner
    from research.t0_track_b.panel_v4_schema import (
        DECISION_CUTOFFS_NS_V2,
        L2_V3_ROW_DTYPE,
        SECOND_NS,
        binary_to_l2_v3_table,
        encode_lossless_zstd3_parquet_v4,
    )
    from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes

    class _FakeCtrl:
        def __init__(self, objs: dict[str, bytes]) -> None:
            self._objs = objs

        def list_objects_all(self, pfx: str) -> list[dict]:
            return [{"key": k, "bytes": len(v)} for k, v in sorted(self._objs.items()) if k.startswith(pfx)]

        def head_object(self, key: str) -> dict | None:
            return {"bytes": len(self._objs[key])} if key in self._objs else None

        def get_object_bytes(self, key: str) -> bytes | None:
            return self._objs.get(key)

        def create(self, key: str, data: bytes) -> None:
            if key in self._objs:
                raise RuntimeError(f"object exists: {key}")
            self._objs[key] = data

        def delete_object(self, key: str) -> None:
            self._objs.pop(key, None)

    class _FakeStore:
        def __init__(self) -> None:
            self._objs: dict[str, bytes] = {}
            self._ctrl = _FakeCtrl(self._objs)

        def list_level(self, pfx: str, limit: int = 1000):
            return [k for k in sorted(self._objs) if k.startswith(pfx)], [], True

        def head(self, key: str):
            return self._ctrl.head_object(key)

        def get(self, key: str):
            return self._ctrl.get_object_bytes(key)

        def create(self, key: str, data: bytes) -> None:
            self._ctrl.create(key, data)

    def _make_l2_day(day: str, ident: str, in_sha: str, stripped: int) -> tuple[bytes, bytes, dict]:
        t0 = DECISION_CUTOFFS_NS_V2[1]
        rec = np.zeros(1, dtype=L2_V3_ROW_DTYPE)
        rec["decision_at_ns"] = [t0]
        rec["max_l2_available_at_ns"] = [t0 - SECOND_NS]
        rec["code_idx"] = [0]
        rec["slot_id"] = [1]
        rec["valid_mask"] = [1]
        tbl = binary_to_l2_v3_table(
            day, ["000001"], rec.tobytes(),
            metadata={"t0fp_identity": ident, "t0fp_market": "XSHE", "t0fp_date": day, "t0fp_input_sha256": in_sha},
        )
        pq_b = encode_lossless_zstd3_parquet_v4(tbl)
        dr_dict = {
            "date": day, "market": "XSHE", "identity": ident, "input_sha256": in_sha,
            "parquet_bytes": len(pq_b), "parquet_sha256": r1_runner._sha256(pq_b),
            "total_queries": 10, "total_splits": 0, "total_raw_bytes": 1024,
            "mean_batch_union_coverage_pct": 25.0,
            "diagnostics": {
                "non_limit_orders_stripped": stripped,
                "valid_slot_rows": 1,
                "empty_slot_rows": 0,
                "max_l2_e_ns": t0 - SECOND_NS,
            },
        }
        return pq_b, r1_runner._encode_json(dr_dict) + b"\n", dr_dict

    def _fake_seal(self, work_dir, git_revision, repo_root, **kwargs):
        self.store.create(self.prefix + "_keys.jsonl.gz", b"k")
        self.store.create(self.prefix + "_ledger.json", b'{"objects":2}')
        self.sealed = True
        return {
            "sealed": True, "ledger": {"objects": len(self.days)},
            "ledger_sha256": r1_runner._sha256(b'{"objects":2}'),
            "keys_sha256": r1_runner._sha256(b"k"),
            "total_bytes": self.total_bytes(), "object_count": len(self.days),
        }

    d1, d2 = "2024-05-21", "2024-11-18"
    pfx = "outputs/sirui/trials/t0fp-wave4-xshe-l2-v3-20261224/"
    ident = "shared_xshe_l2_ident"
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        work = root / "work"
        (work / "xshe_l2_v3_day_receipts").mkdir(parents=True)
        imp = root / "imp"
        (imp / "xshe_l2_v3").mkdir(parents=True)
        (imp / "xshe_l2_v3_day_receipts").mkdir(parents=True)

        pq1, dr1_b, _ = _make_l2_day(d1, ident, "in1", stripped=2)
        pq2, dr2_b, _ = _make_l2_day(d2, ident, "in2", stripped=3)

        fstore = _FakeStore()
        fstore.create(f"{pfx}{d1}.parquet", pq1)
        (work / f"xshe_l2_v3_day_receipts/{d1}.json").write_bytes(dr1_b)

        (imp / f"xshe_l2_v3/{d2}.parquet").write_bytes(pq2)
        (imp / f"xshe_l2_v3_day_receipts/{d2}.json").write_bytes(dr2_b)
        (imp / "xshe_l2_v3_ledger.json").write_bytes(
            r1_runner._encode_json({
                "market": "XSHE", "identity": ident, "git_revision": "rev123", "prefix": pfx, "sliced": True,
            }) + b"\n"
        )
        files = []
        for p in sorted(imp.rglob("*")):
            if p.is_file():
                b = p.read_bytes()
                files.append({"path": p.relative_to(imp).as_posix(), "bytes": len(b), "sha256": r1_runner._sha256(b)})
        man_b = r1_runner._encode_json({"run_id": "part2", "producer": "wangly", "files": files}) + b"\n"
        (imp / "TRANSFER_MANIFEST.json").write_bytes(man_b)
        (imp / "_IMPORT_VERIFIED").write_bytes(
            r1_runner._encode_json({"run_id": "part2", "producer": "wangly", "manifest_sha256": r1_runner._sha256(man_b)}) + b"\n"
        )

        with mock.patch.object(r1_runner.SealedDayPartition, "seal", _fake_seal):
            res = r1_runner.ingest_imported_xshe(
                import_dir=imp, work_dir=work, stages=("XSHE_L2_V3",), store=fstore,
                days_override=[d1, d2], skip_system_checks=True,
            )
        st = res["new_prefixes"]["XSHE_L2_V3"]
        assert st["reused_days"] == 1 and st["ingested_days"] == 1 and st["object_count"] == 2
        led_out = json.loads((work / "export/xshe_l2_v3_ledger.json").read_bytes())
        assert led_out["sliced"] is False and led_out["date_count"] == 2
        assert led_out["diagnostics_summary"]["non_limit_orders_stripped"] == 5
        assert_zero_security_codes(res)

        # Missing day from both S3 and import_dir must fail closed.
        with pytest.raises(FileNotFoundError, match="互补合并缺失交易日"):
            r1_runner.ingest_imported_xshe(
                import_dir=imp, work_dir=root / "work_empty", stages=("XSHE_L2_V3",), store=_FakeStore(),
                days_override=[d1, d2, "2024-11-19"], skip_system_checks=True,
            )
