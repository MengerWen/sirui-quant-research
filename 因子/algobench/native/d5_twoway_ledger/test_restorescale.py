"""[restorescale] v19 Python 合成单元测试：验证四规模 9+3 账户契约、无损 gzip 往返与 P2 同态恒等式。"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lotrestore_report import verify_and_summarize_p2_identities
from restorescale_grid import ALL_SCALES, MISSING_SCALES, configs
from restorescale_report import scale_arm_name, write_lossless_gzip


def test_grid_contract():
    rows = configs()
    assert len(rows) == 9
    caps = [r[1] for r in rows]
    assert caps == [20_000_000] * 3 + [30_000_000] * 3 + [50_000_000] * 3
    # Ensure 100M is NOT in newly simulated grid
    assert 100_000_000 not in caps
    assert len(MISSING_SCALES) == 3 and len(ALL_SCALES) == 4
    for r in rows:
        assert r[2] == "morning" and r[3] == "pre" and r[4] == "sz" and r[5] == 0.98 and r[7] == 2
    assert scale_arm_name("P2", "100m") == "lotrestoreP2_eq2_c2"
    assert scale_arm_name("P2", "20m") == "lotrestoreP2_eq2_c2_20m"


def test_lossless_gzip_and_scale_identities():
    with tempfile.TemporaryDirectory() as td:
        raw = Path(td) / "sample.csv"
        gz = Path(td) / "sample.csv.gz"
        raw.write_text("date,s20m_P2_E2_ex0_bp\n2024-07-01,0.123456789\n", encoding="utf-8")
        info = write_lossless_gzip(raw, gz)
        assert info["lossless_roundtrip_verified"] is True
        assert info["uncompressed_bytes"] == raw.stat().st_size
        assert info["gzip_bytes"] == gz.stat().st_size

    # Verify P2 identities on a scaled 20M day (0.2x of 100M)
    p2_arr = [
        {
            "date": "2024-07-01",
            "lr": {
                "r2_triggered": 1.0, "free_cash_yuan": 6.0e5, "target_yuan": 4.0e5,
                "ref_e2_build_reserved_yuan": 3.2e5, "ref_r2_build_reserved_yuan": 0.8e5, "actual_p2_build_reserved_yuan": 1.99e5,
                "ref_r2_head_cap_yuan": 4.2e5, "actual_p2_head_cap_yuan": 4.2e5,
                "ref_r2_active_reserved_yuan": 3.96e5, "actual_p2_active_reserved_yuan": 3.96e5,
                "t0_reserve_yuan": 4.0e5, "restore_budget_yuan": 1.2e5,
                "eligible_nonhead_gap_yuan": 2.0e5, "head_trimmed_build_excluded_yuan": 0.4e5,
                "restored_build_reserved_yuan": 1.19e5, "remaining_restore_cash_yuan": 0.01e5,
                "remaining_eligible_nonhead_yuan": 0.81e5,
                "rem_reason_exhausted_nonhead_yuan": 0.0, "rem_reason_sublot_price_yuan": 0.01e5,
                "restored_lots": 100.0, "restored_slots": 60.0, "restored_from_zero_slots": 40.0, "restore_rounds": 2.0,
                "same_state_active_fill_diffs": 0.0, "same_state_active_flow_abs_diff": 0.0,
            },
        },
    ]
    s = verify_and_summarize_p2_identities(p2_arr, [True])
    assert s["r2_triggered_days"] == 1 and s["restored_positive_days"] == 1
    assert abs(s["restored_build_reserved_fee_incl_yuan_sum"] - 1.19e5) < 1e-6


if __name__ == "__main__":
    test_grid_contract()
    test_lossless_gzip_and_scale_identities()
    print("test_restorescale.py: all synthetic unit tests passed.")
