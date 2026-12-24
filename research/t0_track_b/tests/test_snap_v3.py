"""Route A P1-A unit tests: PanelRowV3 (416B) schema, duplicate checks, XSHG ETF request, & 4-prefix immutability."""
from __future__ import annotations

import hashlib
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
from research.t0_track_b import snap_v3_runner as v3_runner
from research.t0_track_b.panel_v2_schema import (
    DECISION_CUTOFFS_NS_V2,
    FLAG_BOOK_VALID,
    PANEL_V2_ROW_DTYPE,
    SECOND_NS,
)
from research.t0_track_b.panel_v3_schema import (
    PANEL_V3_APPENDED_DEPTH_COLS,
    PANEL_V3_ROW_DTYPE,
    TRIG_DEF_ADVERSE_30S,
    TRIG_DEF_DEPTH_COLLAPSE,
    TRIG_DEF_NEAR_LIMIT,
    TRIG_DEFENSIVE_MASK,
    TRIG_OFFENSIVE_MASK,
    TRIG_WAKE_TURNOVER,
    assert_lossless_table_roundtrip,
    binary_to_panel_v3_table,
    encode_lossless_zstd3_parquet,
    read_sealed_parquet_bytes,
)
from research.t0_track_b.xshe_panel_runner import SealedDayPartition, XSHE_REFERENCE_ETFS


def test_snap_v3_abi_lossless_roundtrip_and_dev_cutoff() -> None:
    assert PANEL_V2_ROW_DTYPE.itemsize == 400
    assert PANEL_V3_ROW_DTYPE.itemsize == 416
    assert TRIG_OFFENSIVE_MASK == 0x07
    assert TRIG_DEFENSIVE_MASK == 0x38
    assert (TRIG_DEF_NEAR_LIMIT | TRIG_DEF_ADVERSE_30S | TRIG_DEF_DEPTH_COLLAPSE) == TRIG_DEFENSIVE_MASK
    assert PANEL_V3_APPENDED_DEPTH_COLS == (
        "pre_d10_ask_rmb",
        "pre_d10_bid_rmb",
        "entry_next_d10_ask_rmb",
        "entry_next_d10_bid_rmb",
    )

    rec = np.zeros(2, dtype=PANEL_V3_ROW_DTYPE)
    rec["decision_at_ns"] = [DECISION_CUTOFFS_NS_V2[1], DECISION_CUTOFFS_NS_V2[1] + 3 * SECOND_NS]
    rec["max_feature_available_at_ns"] = [DECISION_CUTOFFS_NS_V2[1] - SECOND_NS, DECISION_CUTOFFS_NS_V2[1] + 3 * SECOND_NS]
    rec["code_idx"] = [0, 0]
    rec["market_board"] = [0, 1]
    rec["trigger_kind"] = [0, TRIG_WAKE_TURNOVER | TRIG_DEF_NEAR_LIMIT]
    rec["slot_id"] = [1, 1]
    rec["state_flags"] = [FLAG_BOOK_VALID, FLAG_BOOK_VALID]
    rec["pre_d10_ask_rmb"] = [250_123.5, 0.0]
    rec["pre_d10_bid_rmb"] = [310_456.25, 198_765.0]
    rec["entry_next_d10_ask_rmb"] = [220_000.0, 0.0]
    rec["entry_next_d10_bid_rmb"] = [295_000.75, 180_000.5]

    tbl = binary_to_panel_v3_table("2025-09-30", ["600001", "688001"], rec.tobytes())
    assert tbl.num_columns == 60 or "pre_d10_ask_rmb" in tbl.column_names
    for col in PANEL_V3_APPENDED_DEPTH_COLS:
        assert col in tbl.column_names

    raw_pq = encode_lossless_zstd3_parquet(tbl)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, raw_pq, day="2025-09-30", source_label="snap_v3_test")
    assert assert_lossless_table_roundtrip(tbl, rt) == 0.0

    # Reject > 2025-09-30 holdout date
    with pytest.raises(ValueError):
        binary_to_panel_v3_table("2025-10-01", ["600001"], rec[:1].tobytes())

    # Reject duplicate (decision_at_ns, code_idx)
    dup = rec.copy()
    dup["decision_at_ns"] = [DECISION_CUTOFFS_NS_V2[1], DECISION_CUTOFFS_NS_V2[1]]
    dup["code_idx"] = [0, 0]
    with pytest.raises(ValueError, match="重复"):
        binary_to_panel_v3_table("2024-06-03", ["600001"], dup.tobytes())


def test_xshg_snap_v3_request_includes_21_reference_etfs() -> None:
    assert len(XSHE_REFERENCE_ETFS) == 21
    l1 = [
        {"code": "600001", "trades": 1000, "halted": False, "up": "11.0", "down": "9.0", "st": False, "sector_etf": "159887"},
        {"code": "688001", "trades": 500, "halted": False, "up": "120.0", "down": "80.0", "st": False, "sector_etf": "159995"},
    ]
    req_b, codes = v3_runner.build_xshg_snap_v3_day_request("2024-06-03", l1, include_reference_etfs=True)
    parsed = json.loads(req_b)
    assert codes == ["600001", "688001"]
    assert len(parsed["reference_etfs"]) == 21
    assert all(e["is_reference_etf"] is True for e in parsed["reference_etfs"])

    with pytest.raises(ValueError):
        v3_runner.build_xshg_snap_v3_day_request(
            "2024-06-03",
            [{"code": "000001", "trades": 100, "halted": False, "up": "11.0", "down": "9.0", "st": False}],
        )


def test_verify_four_prior_sealed_prefixes_and_ast_zero_raw_parquet(tmp_path: Path) -> None:
    assert len(v3_runner.ALL_FOUR_PRIOR_SEALED_PREFIXES) == 4
    assert scan_ast_raw_parquet_violations("research/t0_track_b") == []

    class _MockStore:
        def __init__(self, blobs: dict[str, bytes]) -> None:
            self.blobs = blobs
        def get(self, key: str) -> bytes | None:
            return self.blobs.get(key)

    orig = dict(v3_runner.ALL_FOUR_PRIOR_SEALED_PREFIXES)
    blobs: dict[str, bytes] = {}
    patched: dict[str, tuple[str, str, str]] = {}
    for name, (pfx, _, _) in orig.items():
        lb = f'{{"prefix":"{name}"}}'.encode("utf-8")
        kb = f"keys-{name}".encode("utf-8")
        blobs[pfx + "_ledger.json"] = lb
        blobs[pfx + "_keys.jsonl.gz"] = kb
        patched[name] = (pfx, hashlib.sha256(lb).hexdigest(), hashlib.sha256(kb).hexdigest())

    v3_runner.ALL_FOUR_PRIOR_SEALED_PREFIXES = patched
    try:
        res = v3_runner.verify_all_four_prior_sealed_prefixes_immutable(_MockStore(blobs))  # type: ignore[arg-type]
        assert res["all_verified_unchanged"] is True
        assert res["prefix_count"] == 4

        # Mutate the 4th prefix (xshg_l2_v2) -> MUST raise RuntimeError
        pfx4 = orig["xshg_l2_v2"][0]
        blobs[pfx4 + "_ledger.json"] = b'{"tampered":true}'
        with pytest.raises(RuntimeError, match="漂移"):
            v3_runner.verify_all_four_prior_sealed_prefixes_immutable(_MockStore(blobs))  # type: ignore[arg-type]
    finally:
        v3_runner.ALL_FOUR_PRIOR_SEALED_PREFIXES = orig

    # SealedDayPartition must refuse writing to ANY of the 4 prior sealed prefixes
    for pfx in v3_runner.PROTECTED_PREFIX_TUPLE:
        with pytest.raises(RuntimeError, match="严禁写入"):
            SealedDayPartition(
                _MockStore({}), pfx, "id", ["2024-06-03"], tmp_path, 1_000_000,  # type: ignore[arg-type]
                protected_prefixes=v3_runner.PROTECTED_PREFIX_TUPLE,
            )


def test_v12_gates_compact_etf_ranges_and_cache_overlay(tmp_path: Path) -> None:
    assert v3_runner.XSHG_SNAP_V3_MAX_BYTES == 7_500_000_000
    assert v3_runner.XSHE_SNAP_V3_MAX_BYTES == 9_000_000_000
    assert v3_runner.XSHG_SNAP_V3_SPEED_GATE_S == 7800.0
    assert v3_runner.XSHE_SNAP_V3_SPEED_GATE_S == 8400.0
    assert v3_runner.DEFENSIVE_ROW_DELTA_MAX_PCT == 5.0
    assert v3_runner.PILOT_NORMAL_DAY_DEFENSIVE_MAX_PCT == 3.0
    assert v3_runner.PILOT_EXTREME_STRESS_DAY_DEFENSIVE_MAX_PCT == 15.0
    assert v3_runner.PILOT_3PROBE_UNWEIGHTED_DEFENSIVE_MAX_PCT == 6.0
    assert "2024-10-08" in v3_runner.PILOT_EXTREME_STRESS_PROBE_DAYS

    ranges = v3_runner.build_compact_etf_code_ranges(max_gap=10)
    assert len(ranges) == 12
    total_span = sum(int(hi) - int(lo) + 1 for lo, hi in ranges)
    assert total_span == 47
    sql = v3_runner.build_etf_snapshot_range_sql(
        "2024-06-03", ranges[0][0], ranges[0][1],
        v3_runner.ETF_CACHE_FETCH_START_S, v3_runner.ETF_CACHE_FETCH_END_S,
    )
    assert "FROM etf_snapshot" in sql and "source_receive_time" in sql and "09:25:00" in sql and "14:57:00" in sql
    with pytest.raises(ValueError):
        v3_runner.build_etf_snapshot_range_sql(
            "2025-10-01", "159611", "159611",
            v3_runner.ETF_CACHE_FETCH_START_S, v3_runner.ETF_CACHE_FETCH_END_S,
        )

    # Mirror C++ build_etf_ref_series: drop out-of-order stale frame & conflicting same-(eff, e) quote
    t0 = 573 * 60 * SECOND_NS + 55 * SECOND_NS
    t1 = 574 * 60 * SECOND_NS + 55 * SECOND_NS
    e_ns = np.asarray([t0, t0 + 100, t0 - 10, t1, t1], dtype=np.int64)
    r_ns = np.asarray([t0 + 10, t0 + 200, t0 + 300, t1 + 10, t1 + 10], dtype=np.int64)
    a1 = np.asarray([1_000_500, 1_000_500, 1_009_000, 1_002_500, 1_002_600], dtype=np.int64)
    b1 = np.asarray([999_500, 999_500, 990_000, 1_001_500, 1_001_500], dtype=np.int64)
    aq1 = np.asarray([1_000_000] * 5, dtype=np.int64)
    bq1 = np.asarray([1_000_000] * 5, dtype=np.int64)
    eff_s, mid_s = v3_runner.build_etf_ref_series_from_arrays(e_ns, r_ns, a1, b1, aq1, bq1)
    assert eff_s.tolist() == [t0 + 10, t0 + 200]
    assert np.allclose(mid_s, [1.0, 1.0])

    # Build synthetic cached .npz series and test broad_main vs broad_chinext + sector fallback + causality
    t_base = DECISION_CUTOFFS_NS_V2[1] - 60 * SECOND_NS
    t_dec = DECISION_CUTOFFS_NS_V2[1]
    eff_up = np.asarray([t_base, t_dec - 10 * SECOND_NS], dtype=np.int64)
    mid_main = np.asarray([1.0, 1.002], dtype=np.float64)    # +20bp
    mid_chi = np.asarray([1.0, 1.005], dtype=np.float64)     # +50bp
    mid_sec = np.asarray([1.0, 1.003], dtype=np.float64)     # +30bp
    series_map = {c: (np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)) for c in v3_runner.ETF_REF_CODES_SORTED}
    series_map["159922"] = (eff_up, mid_main)
    series_map["159915"] = (eff_up, mid_chi)
    series_map["159995"] = (eff_up, mid_sec)
    cache_dir = tmp_path / "etf_cache"
    v3_runner._save_etf_cache_npz(cache_dir / "2024-06-03.npz", series_map, raw_rows=100, retained_rows=90)
    loaded_map, hit_tel = v3_runner.load_or_build_day_etf_cache("2024-06-03", cache_dir)
    assert hit_tel["cache_hit"] is True and hit_tel["queries"] == 0 and hit_tel["retained"] == 90

    rec = np.zeros(3, dtype=PANEL_V3_ROW_DTYPE)
    rec["decision_at_ns"] = [t_dec, t_dec, t_dec]
    rec["max_feature_available_at_ns"] = [t_dec - 50 * SECOND_NS] * 3
    rec["code_idx"] = [0, 1, 2]
    rec["market_board"] = [0, 1, 3]
    out_bin = v3_runner.apply_cached_etf_features_to_raw_v3_buffer(
        rec.tobytes(),
        ["600001", "688001", "300001"],
        {"600001": "159995", "688001": "159887", "300001": "159995"},
        loaded_map,
    )
    out = np.frombuffer(out_bin, dtype=PANEL_V3_ROW_DTYPE)
    assert np.isclose(out["etf_159_broad_rclock_lead_60s_bp"][0], 20.0, atol=1e-3)
    assert np.isclose(out["etf_159_sector_rclock_lead_60s_bp"][0], 30.0, atol=1e-3)
    # 688001 has empty sector ETF 159887 -> falls back to broad_main (20bp)
    assert np.isclose(out["etf_159_sector_rclock_lead_60s_bp"][1], 20.0, atol=1e-3)
    # 300001 (board 3) uses broad_chinext (50bp) and sector 159995 (30bp)
    assert np.isclose(out["etf_159_broad_rclock_lead_60s_bp"][2], 50.0, atol=1e-3)
    assert np.isclose(out["etf_159_sector_rclock_lead_60s_bp"][2], 30.0, atol=1e-3)
    assert np.all(out["max_feature_available_at_ns"] == t_dec - 10 * SECOND_NS)
    assert np.all(out["max_feature_available_at_ns"] <= out["decision_at_ns"])


def test_v12_pilot_stratified_defensive_gate_and_full_425d_gate() -> None:
    xshg_ok = v3_runner.evaluate_pilot_defensive_gate(
        [
            {"date": "2024-06-03", "defensive_only_row_delta_pct": 1.17},
            {"date": "2024-08-15", "defensive_only_row_delta_pct": 0.86},
            {"date": "2024-10-08", "defensive_only_row_delta_pct": 12.47},
        ],
        aggregate_def_delta_pct=5.31,
    )
    assert xshg_ok["passed"] is True
    assert xshg_ok["normal_days_lt_3pct"] is True
    assert xshg_ok["extreme_stress_days_le_15pct"] is True
    assert xshg_ok["unweighted_3probe_le_6pct"] is True
    assert_zero_security_codes(xshg_ok)

    xshe_ok = v3_runner.evaluate_pilot_defensive_gate(
        [
            {"date": "2024-06-03", "defensive_only_row_delta_pct": 1.53},
            {"date": "2024-08-15", "defensive_only_row_delta_pct": 1.41},
            {"date": "2024-10-08", "defensive_only_row_delta_pct": 12.37},
        ],
        aggregate_def_delta_pct=5.55,
    )
    assert xshe_ok["passed"] is True
    assert xshe_ok["normal_days_lt_3pct"] is True
    assert xshe_ok["extreme_stress_days_le_15pct"] is True
    assert xshe_ok["unweighted_3probe_le_6pct"] is True
    assert_zero_security_codes(xshe_ok)

    normal_eq_3 = v3_runner.evaluate_pilot_defensive_gate(
        [
            {"date": "2024-06-03", "defensive_only_row_delta_pct": 3.0},
            {"date": "2024-08-15", "defensive_only_row_delta_pct": 1.0},
            {"date": "2024-10-08", "defensive_only_row_delta_pct": 12.0},
        ],
        aggregate_def_delta_pct=5.0,
    )
    assert normal_eq_3["normal_days_lt_3pct"] is False
    assert normal_eq_3["passed"] is False

    stress_eq_15 = v3_runner.evaluate_pilot_defensive_gate(
        [
            {"date": "2024-06-03", "defensive_only_row_delta_pct": 1.0},
            {"date": "2024-08-15", "defensive_only_row_delta_pct": 1.0},
            {"date": "2024-10-08", "defensive_only_row_delta_pct": 15.0},
        ],
        aggregate_def_delta_pct=6.0,
    )
    assert stress_eq_15["extreme_stress_days_le_15pct"] is True
    assert stress_eq_15["unweighted_3probe_le_6pct"] is True
    assert stress_eq_15["passed"] is True

    stress_gt_15 = v3_runner.evaluate_pilot_defensive_gate(
        [
            {"date": "2024-06-03", "defensive_only_row_delta_pct": 1.0},
            {"date": "2024-08-15", "defensive_only_row_delta_pct": 1.0},
            {"date": "2024-10-08", "defensive_only_row_delta_pct": 15.01},
        ],
        aggregate_def_delta_pct=5.5,
    )
    assert stress_gt_15["extreme_stress_days_le_15pct"] is False
    assert stress_gt_15["passed"] is False

    agg_gt_6 = v3_runner.evaluate_pilot_defensive_gate(
        [
            {"date": "2024-06-03", "defensive_only_row_delta_pct": 1.0},
            {"date": "2024-08-15", "defensive_only_row_delta_pct": 1.0},
            {"date": "2024-10-08", "defensive_only_row_delta_pct": 14.0},
        ],
        aggregate_def_delta_pct=6.01,
    )
    assert agg_gt_6["unweighted_3probe_le_6pct"] is False
    assert agg_gt_6["passed"] is False

    full_ok = v3_runner.evaluate_full_425d_defensive_gate({
        "XSHG": {"diagnostics_summary": {"total_panel_rows": 1019, "non_defensive_rows": 1000, "defensive_only_row_delta_pct": 1.9}},
        "XSHE": {"diagnostics_summary": {"total_panel_rows": 1021, "non_defensive_rows": 1000, "defensive_only_row_delta_pct": 2.1}},
    })
    assert full_ok["passed"] is True
    assert full_ok["requires_coordinator_review"] is False
    assert full_ok["review_reason"] is None
    assert_zero_security_codes(full_ok)

    full_ge_5 = v3_runner.evaluate_full_425d_defensive_gate({
        "XSHG": {"diagnostics_summary": {"total_panel_rows": 1050, "non_defensive_rows": 1000, "defensive_only_row_delta_pct": 5.0}},
        "XSHE": {"diagnostics_summary": {"total_panel_rows": 1020, "non_defensive_rows": 1000, "defensive_only_row_delta_pct": 2.0}},
    })
    assert full_ge_5["passed"] is False
    assert full_ge_5["all_markets_defensive_delta_lt_5pct"] is False
    assert full_ge_5["requires_coordinator_review"] is True
    assert bool(full_ge_5["review_reason"]) is True
    assert_zero_security_codes(full_ge_5)

    full_gt_5 = v3_runner.evaluate_full_425d_defensive_gate({
        "XSHG": {"diagnostics_summary": {"total_panel_rows": 1054, "non_defensive_rows": 1000, "defensive_only_row_delta_pct": 5.4}},
        "XSHE": {"diagnostics_summary": {"total_panel_rows": 1054, "non_defensive_rows": 1000, "defensive_only_row_delta_pct": 5.4}},
    })
    assert full_gt_5["passed"] is False
    assert full_gt_5["combined_defensive_delta_lt_5pct"] is False
    assert full_gt_5["requires_coordinator_review"] is True
    assert bool(full_gt_5["review_reason"]) is True
    assert_zero_security_codes(full_gt_5)
