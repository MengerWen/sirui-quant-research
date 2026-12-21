"""Unit tests for holdings_rosters.py and holdings_report.py (synthetic, zero real data)."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import struct
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import holdings_report as hr
import holdings_rosters as hros


class HoldingsAuditTests(unittest.TestCase):
    def test_select_opening_day_no_signal_under_10_days(self):
        cache = {f"2024-07-{d:02d}": [("000001", 100.0, 10.0, 9.8, 1000.0)] for d in range(1, 11)}
        win = [f"2024-07-{d:02d}" for d in range(1, 11)]  # 9 prior + 1 target => count=9 < 10
        codes, digest, avail, nhist = hros.select_opening_day(
            "2024-07-10", win, cache, {"000001": (9.0, 11.0)}
        )
        self.assertEqual(codes, [])
        self.assertEqual(digest, sha256(b"").hexdigest())
        self.assertEqual((avail, nhist), (1, 0))

    def test_select_opening_day_ranking_limit_down_and_tiebreak(self):
        days = [f"2024-07-{d:02d}" for d in range(1, 12)]  # 10 prior + 1 target
        cache = {}
        for d in days[:-1]:
            cache[d] = [
                ("000001", 100.0, 10.0, 10.0, 100.0),
                ("000002", 100.0, 10.0, 10.0, 100.0),
                ("000003", 100.0, 10.0, 10.0, 100.0),
                ("000004", 100.0, 10.0, 10.0, 100.0),
                ("000005", 100.0, 10.0, 10.0, 100.0),
                ("000006", 100.0, 10.0, 10.0, 100.0),
                ("000007", 100.0, 10.0, 10.0, 100.0),
            ]
        # Target day ratios: [0.5, 0.5, 1.0, 1.0, 7.0, 7.0, 7.0] => median center = 1.0!
        cache[days[-1]] = [
            ("000002", 700.0, 10.0, 9.7, 100.0),  # ratio=7, drop=0.03, tie -> 000001 before 000002
            ("000001", 700.0, 10.0, 9.7, 100.0),
            ("000003", 50.0, 10.0, 9.5, 100.0),   # ratio=0.5 (<2x center)
            ("000004", 700.0, 10.0, 9.0, 100.0),  # close == limit_down -> excluded
            ("000005", 50.0, 10.0, 9.5, 100.0),
            ("000006", 100.0, 10.0, 9.95, 100.0), # ratio=1.0, drop=0.005 -> excluded
            ("000007", 100.0, 10.0, 9.5, 100.0),  # ratio=1.0 (<2x center)
        ]
        bands = {c: (9.0, 11.0) for c in ("000001", "000002", "000003", "000004", "000005", "000006", "000007")}
        codes, digest, avail, nhist = hros.select_opening_day(days[-1], days, cache, bands)
        self.assertEqual((avail, nhist), (7, 7))
        self.assertEqual(codes, ["000001", "000002"])
        self.assertEqual(digest, sha256(b"000001\n000002\n").hexdigest())

    def test_hros_binary_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "rosters.bin"
            cal = ["2024-07-01", "2024-07-02"]
            entries = [(True, [], True, [5, 12]), (False, [], True, [0])]
            digest = hros.write_hros_binary(out, cal, entries)
            raw = out.read_bytes()
            self.assertEqual(sha256(raw).hexdigest(), digest)
            self.assertEqual(raw[:8], b"HROS0001")
            (nd,) = struct.unpack_from("<I", raw, 8)
            self.assertEqual(nd, 2)

    def test_independent_opening_inventory_and_conservation(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            (tmp_path / "daily.csv").write_text(
                "date,arm,capital\n"
                "2024-07-01,priority2_5_c3,100000000\n"
                "2024-07-02,priority2_5_c3,100000000\n",
                encoding="utf-8",
            )
            (tmp_path / "daily.csv.cash.csv").write_text(
                "date,arm,capital,panel_id,window,buy,qty,value,fee,cash_after\n"
                "2024-07-01,priority2_5_c3,100000000,10,0,1,500.0,5000.0,0.45,99994999.55\n"
                "2024-07-01,priority2_5_c3,100000000,20,0,1,200.0,2000.0,0.18,99992999.37\n",
                encoding="utf-8",
            )
            (tmp_path / "daily.csv.holdings_check.csv").write_text(
                "date,arm,capital,held_count,sum_opening_old_adj,sum_opening_old_raw,sum_opening_delta_adj,poison_invariance_ok\n"
                "2024-07-01,priority2_5_c3,100000000,0,0.0,0.0,0.0,1\n"
                "2024-07-02,priority2_5_c3,100000000,2,700.0,700.0,0.0,1\n",
                encoding="utf-8",
            )
            res = hr.verify_independent_opening_inventory(tmp_path, ["2024-07-01", "2024-07-02"])
            self.assertEqual(res["checked_account_days"], 2)
            self.assertEqual(res["zero_opening_day0_accounts"], 1)
            self.assertEqual(res["max_held_count_diff"], 0)
            self.assertEqual(res["max_sum_opening_old_adj_diff"], 0.0)

            # Negative test: corrupt sum_opening_old_adj by +1.0 -> must raise!
            (tmp_path / "daily.csv.holdings_check.csv").write_text(
                "date,arm,capital,held_count,sum_opening_old_adj,sum_opening_old_raw,sum_opening_delta_adj,poison_invariance_ok\n"
                "2024-07-01,priority2_5_c3,100000000,0,0.0,0.0,0.0,1\n"
                "2024-07-02,priority2_5_c3,100000000,2,701.0,701.0,0.0,1\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Independent opening_old mismatch"):
                hr.verify_independent_opening_inventory(tmp_path, ["2024-07-01", "2024-07-02"])

    def test_validate_holdings_row_rejects_broken_conservation(self):
        base = {c: 0 for c in hr.INT_COLS}
        base.update({c: 0.0 for c in hr.FLOAT_COLS})
        base.update(
            {
                "date": "2024-07-02",
                "arm": "priority2_5_c3",
                "capital": 100000000,
                "roster": "d4b_tradable_top2",
                "roster_verified": 1,
                "roster_n": 3,
                "no_old_non_member": 1,
                "old_net_sellable_lot": 2,
                "has_actual_old": 2,
                "net_old_gt0": 2,
                "net_old_lot_ge100": 2,
                "surviving_pre_cash": 2,
                "ref100k_demand_zero": 1,
                "ref100k_pos_zero_old": 1,
                "ref100k_pos_full": 1,
                "lim100k_demand_zero": 1,
                "lim100k_pos_zero_old": 1,
                "lim100k_pos_full": 1,
                "alloc_demand_zero": 3,
            }
        )
        hr.validate_holdings_row(base)

        bad = dict(base)
        bad["ref100k_pos_full"] = 2
        with self.assertRaisesRegex(ValueError, "ref100k conservation failed"):
            hr.validate_holdings_row(bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
