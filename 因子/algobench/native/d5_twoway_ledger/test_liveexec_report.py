"""Unit tests for liveexec_report.py (synthetic, zero real data)."""
from __future__ import annotations

import math
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import liveexec_report as lr


class LiveExecReportTests(unittest.TestCase):
    def test_hac5_daily_bp_basic(self):
        # 10,000 yuan on 1e8 capital = 1.0 bp/day
        res = lr.hac5_daily_bp([10_000.0] * 10)
        self.assertAlmostEqual(res["mean_daily_bp"], 1.0, places=9)
        self.assertAlmostEqual(res["se_hac5_bp"], 0.0, places=9)
        self.assertEqual(res["days"], 10)

    def test_summarize_pair_reconciliation_and_rejection(self):
        day = {
            "slots": 2.0,
            "zero_orders": 0.0,
            "pos_orders": 2.0,
            "requested_shares": 2000.0,
            "reserved_yuan": 22002.0,
            "d0_pa_delta_net": 150.0,
            "d0_pa_delta_realized_net": 150.0,
            "d0_pa_delta_same_day_direct": 150.0,
            "d0_pa_common_entry_price_save": 100.0,
            "d0_pa_common_entry_fee_save": 0.009,
            "d0_pa_common_entry_save_net": 100.009,
            "d0_pa_common_exit_impact_diff": -0.009,
            "d0_pa_p_extra_net": 70.0,
            "d0_pa_a_extra_net_neg": -20.0,
            "d0_pa_common_shares": 1000.0,
            "d0_pa_p_extra_shares": 500.0,
            "d0_pa_a_extra_shares": 200.0,
            "d0_pa_both_filled_count": 1.0,
            "d0_pa_passive_only_count": 1.0,
            "d0_pa_active_only_count": 0.0,
            "d0_pa_neither_filled_count": 0.0,
            "d0_pa_both_filled_delta_net": 80.0,
            "d0_pa_passive_only_delta_net": 70.0,
            "d0_passive_shares": 1500.0,
            "d0_passive_entry_val": 15000.0,
            "d0_passive_entry_fee": 1.35,
            "d0_passive_total_net": 250.0,
            "d0_active_shares": 1200.0,
            "d0_active_entry_val": 12100.0,
            "d0_active_entry_fee": 1.089,
            "d0_active_total_net": 100.0,
        }
        out = lr.summarize_pair([day, day], "d0_pa", "d0_passive", "d0_active")
        self.assertAlmostEqual(out["reconciliation_yuan"]["delta_net"], 300.0, places=6)
        self.assertAlmostEqual(out["paired_delta_total_net"]["mean_daily_bp"], 150.0 * lr.BP_SCALE, places=9)

        # Corrupt reconciliation -> must raise!
        bad = dict(day)
        bad["d0_pa_delta_net"] = 999.0
        with self.assertRaisesRegex(ValueError, "Slice reconciliation error"):
            lr.summarize_pair([bad, bad], "d0_pa", "d0_passive", "d0_active")


if __name__ == "__main__":
    unittest.main(verbosity=2)
