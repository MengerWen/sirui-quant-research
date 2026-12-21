"""Synthetic unit tests & causality counterexamples for sirui-factor-1221 [timebudget] v6.

Runnable locally by lead via `python scripts/absorb/test_timebudget.py` or `pytest`.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import unittest

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "absorb"))

from absorb_core import (  # noqa: E402
    DECISION_IDX,
    FEE_TAX_BP,
    FEE_TAX_DEC,
    N_DECISIONS,
    TICK_CNY,
    TOP_BUDGET,
    Rolling3BarTurnoverHistory,
    evaluate_day,
)
from timebudget_core import (  # noqa: E402
    BLOCK_BUDGET,
    BLOCK_META,
    BLOCK_POSITIONS,
    DECISION_BLOCK,
    N_BLOCKS,
    SliceStockCardinalityTracker,
    evaluate_timebudget_day,
    flatten_day_for_csv,
    summarize_timebudget_slice,
)


def _make_day(n_stocks: int, price: float = 10.0, vol: float = 1000.0, turn: float = 1000.0):
    codes = [f"{i:06d}.XSHE" for i in range(1, n_stocks + 1)]
    o = np.full((n_stocks, 240), price, dtype=np.float64)
    h = np.full((n_stocks, 240), price, dtype=np.float64)
    l = np.full((n_stocks, 240), price, dtype=np.float64)
    c = np.full((n_stocks, 240), price, dtype=np.float64)
    v = np.full((n_stocks, 240), vol, dtype=np.float64)
    amt = np.full((n_stocks, 240), turn, dtype=np.float64)
    return codes, o, h, l, c, v, amt


def _seed_hist(n_stocks: int, n_days: int = 12, turn: float = 1000.0) -> Rolling3BarTurnoverHistory:
    hist = Rolling3BarTurnoverHistory()
    codes, o, h, l, c, v, amt = _make_day(n_stocks, turn=turn)
    for d in range(n_days):
        evaluate_timebudget_day(f"2024-06-{d + 1:02d}", codes, o, h, l, c, v, amt, hist, is_warmup=True)
    return hist


def _clone_hist(hist: Rolling3BarTurnoverHistory) -> Rolling3BarTurnoverHistory:
    out = Rolling3BarTurnoverHistory(window=hist.window, min_valid=hist.min_valid, initial_capacity=hist.capacity)
    out.code_to_id = dict(hist.code_to_id)
    out.buf = hist.buf.copy()
    out.pos = hist.pos
    out.days_seen = hist.days_seen
    return out


def _inject_trigger(o, h, l, c, v, amt, s: int, dec_pos: int, *,
                    drop: float = 0.2, rec_c5: float = 9.9,
                    entry_px: float = 10.0, exit_px: float = 10.1,
                    e_vol: float = 1000.0, x_vol: float = 1000.0,
                    x_close: float | None = None):
    b5 = int(DECISION_IDX[dec_pos])
    b1, b3 = b5 - 4, b5 - 2
    o[s, b1] = 10.0
    c[s, b3] = 10.0 - drop
    h[s, b1:b3 + 1] = 10.0
    l[s, b1:b3 + 1] = 10.0 - drop - 0.05
    c[s, b5] = rec_c5
    amt[s, b1:b3 + 1] = 3000.0  # sum=9000 > 2*3000
    v[s, b5 + 2] = e_vol
    amt[s, b5 + 2] = e_vol * entry_px
    v[s, b5 + 17] = x_vol
    amt[s, b5 + 17] = x_vol * exit_px
    if x_close is not None:
        c[s, b5 + 17] = x_close


class TestTimeBudgetV6(unittest.TestCase):
    def test_01_five_blocks_array_split_exact_boundaries(self):
        self.assertEqual(N_BLOCKS, 5)
        self.assertEqual(BLOCK_BUDGET, 10)
        self.assertEqual([len(a) for a in BLOCK_POSITIONS], [39, 39, 39, 39, 38])
        self.assertEqual(sum(len(a) for a in BLOCK_POSITIONS), N_DECISIONS)
        concat = np.concatenate(BLOCK_POSITIONS)
        np.testing.assert_array_equal(concat, np.arange(N_DECISIONS))
        # Exact minute spans
        self.assertEqual(BLOCK_META[0]["label"], "09:36..10:14")
        self.assertEqual(BLOCK_META[1]["label"], "10:15..10:53")
        self.assertEqual(BLOCK_META[2]["label"], "10:54..11:13 & 13:05..13:23")
        self.assertEqual(BLOCK_META[3]["label"], "13:24..14:02")
        self.assertEqual(BLOCK_META[4]["label"], "14:03..14:40")
        self.assertEqual(int(DECISION_BLOCK[0]), 0)
        self.assertEqual(int(DECISION_BLOCK[38]), 0)
        self.assertEqual(int(DECISION_BLOCK[39]), 1)
        self.assertEqual(int(DECISION_BLOCK[156]), 4)
        self.assertEqual(int(DECISION_BLOCK[193]), 4)

    def test_02_exact_parity_with_v5_evaluate_day(self):
        rng = np.random.default_rng(2026)
        n_stocks = 80
        hist1 = _seed_hist(n_stocks, n_days=12, turn=1000.0)
        hist2 = _clone_hist(hist1)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, turn=1000.0)
        for s in range(70):
            dec_pos = 0 if s < 60 else int(rng.integers(1, 194))
            drop = float(rng.uniform(0.05, 0.5))
            rec = float(10.0 - drop + rng.uniform(-0.05, 0.4))
            exit_px = float(10.0 + rng.uniform(-0.3, 0.3))
            e_v = 0.0 if s == 5 else 1000.0
            x_v = 0.0 if s == 8 else 1000.0
            _inject_trigger(o, h, l, c, v, amt, s, dec_pos, drop=drop, rec_c5=rec,
                            entry_px=10.0, exit_px=exit_px, e_vol=e_v, x_vol=x_v, x_close=9.85)
        v5_rec, _ = evaluate_day("2024-07-01", codes, o, h, l, c, v, amt, hist1)
        v6_rec, _ = evaluate_timebudget_day("2024-07-01", codes, o, h, l, c, v, amt, hist2)

        for arm_v5, arm_v6 in (("absorb", "first50_absorb"), ("bounce", "first50_bounce")):
            a6 = v6_rec["arms"][arm_v6]
            self.assertEqual(v5_rec[f"top50_{arm_v5}_intents"], a6["intents"])
            self.assertEqual(v5_rec[f"top50_{arm_v5}_cash_slots"], a6["cash_slots"])
            self.assertEqual(v5_rec[f"top50_{arm_v5}_priced"], a6["priced"])
            self.assertEqual(v5_rec[f"top50_{arm_v5}_unbought"], a6["unbought"])
            self.assertEqual(v5_rec[f"top50_{arm_v5}_unclosed"], a6["unclosed"])
            self.assertEqual(v5_rec[f"top50_{arm_v5}_missing"], a6["missing"])
            self.assertEqual(v5_rec[f"top50_{arm_v5}_cutoff_minute"], a6["last_sig_min"])
            self.assertAlmostEqual(v5_rec[f"top50_{arm_v5}_gross_closed_bp"], a6["gross_bp_closed"], places=11)
            self.assertAlmostEqual(v5_rec[f"top50_{arm_v5}_net_bp_closed_only"], a6["net_bp_closed"], places=11)
            self.assertAlmostEqual(v5_rec[f"top50_{arm_v5}_unclosed_mark_bp"], a6["unclosed_mark_net_bp"], places=11)
            self.assertAlmostEqual(v5_rec[f"top50_{arm_v5}_net_bp_mark_close"], a6["net_bp_mark"], places=11)

        p = v6_rec["pairs"]["v5_first50_absorb_minus_bounce"]
        self.assertEqual(v5_rec["top50_common_count"], p["common_count"])
        self.assertAlmostEqual(v5_rec["top50_diff_net_bp_mark_close"], p["diff_net_bp_mark"], places=11)
        self.assertAlmostEqual(v5_rec["top50_diff_net_bp_closed_only"], p["diff_net_bp_closed"], places=11)

    def test_03_global_first_trigger_no_reset_across_blocks(self):
        # 15 stocks trigger at Block 0 pos 0 (09:36). Stocks 0..9 win Block 0 top-10 (higher bounce).
        # Stocks 10..14 are NOT selected in Block 0, AND they also qualify in Block 1 pos 40 (10:16).
        # Because global first-event does NOT reset across blocks, Block 1 MUST have 0 triggers and 0 selected!
        hist = _seed_hist(15, n_days=12, turn=1000.0)
        codes, o, h, l, c, v, amt = _make_day(15, turn=1000.0)
        for s in range(15):
            rec_c5 = 9.95 if s < 10 else 9.81  # stocks 0..9 higher bounce than 10..14
            _inject_trigger(o, h, l, c, v, amt, s, 0, drop=0.2, rec_c5=rec_c5, exit_px=10.1)
        for s in range(10, 15):
            # Also inject a huge qualifying trigger in Block 1 (pos 40)
            _inject_trigger(o, h, l, c, v, amt, s, 40, drop=0.2, rec_c5=9.99, exit_px=12.0)

        rec, _ = evaluate_timebudget_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        self.assertEqual(rec["blocks"]["b0"]["triggered"], 15)
        self.assertEqual(rec["blocks"]["b0"]["split5_bounce"]["intents"], 10)
        self.assertEqual(rec["blocks"]["b1"]["triggered"], 0)
        self.assertEqual(rec["blocks"]["b1"]["split5_bounce"]["intents"], 0)
        self.assertEqual(rec["arms"]["split5_bounce"]["intents"], 10)
        self.assertEqual(rec["arms"]["split5_bounce"]["cash_slots"], 40)

    def test_04_unfilled_block_stays_cash_no_cross_block_rollover(self):
        # Block 0 has only 3 triggers; Block 1 has 20 triggers.
        # Unfilled 7 slots in Block 0 stay cash; Block 1 is STILL capped at 10 (total = 13, cash = 37).
        hist = _seed_hist(23, n_days=12, turn=1000.0)
        codes, o, h, l, c, v, amt = _make_day(23, turn=1000.0)
        for s in range(3):
            _inject_trigger(o, h, l, c, v, amt, s, 0, drop=0.2, rec_c5=9.9, exit_px=10.1)
        for s in range(3, 23):
            _inject_trigger(o, h, l, c, v, amt, s, 39, drop=0.2, rec_c5=9.8 + 0.005 * (s - 3), exit_px=10.2)

        rec, _ = evaluate_timebudget_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        self.assertEqual(rec["blocks"]["b0"]["split5_bounce"]["intents"], 3)
        self.assertEqual(rec["blocks"]["b0"]["split5_bounce"]["cash_slots"], 7)
        self.assertEqual(rec["blocks"]["b1"]["split5_bounce"]["intents"], 10)
        self.assertEqual(rec["blocks"]["b1"]["split5_bounce"]["cash_slots"], 0)
        self.assertEqual(rec["arms"]["split5_bounce"]["intents"], 13)
        self.assertEqual(rec["arms"]["split5_bounce"]["cash_slots"], 37)
        # Meanwhile first50_bounce takes all 23 (3 + 20)
        self.assertEqual(rec["arms"]["first50_bounce"]["intents"], 23)

    def test_05_causality_poison_future_cannot_change_selected(self):
        # Poisoning ALL future bars (b6..b22 and later blocks) must NEVER alter selected stocks!
        hist1 = _seed_hist(60, n_days=12, turn=1000.0)
        hist2 = _clone_hist(hist1)
        hist3 = _clone_hist(hist1)
        codes, o, h, l, c, v, amt = _make_day(60, turn=1000.0)
        # 15 triggers in Block 0 (pos 0 -> b5=5), 15 in Block 1 (pos 45 -> b5=50), 15 in Block 3 (pos 120 -> b5=146)
        for s in range(15):
            _inject_trigger(o, h, l, c, v, amt, s, 0, drop=0.2, rec_c5=9.81 + 0.01 * s, exit_px=10.1)
        for s in range(15, 30):
            _inject_trigger(o, h, l, c, v, amt, s, 45, drop=0.2, rec_c5=9.81 + 0.01 * (s - 15), exit_px=10.1)
        for s in range(30, 45):
            _inject_trigger(o, h, l, c, v, amt, s, 120, drop=0.2, rec_c5=9.81 + 0.01 * (s - 30), exit_px=10.1)

        rec_clean, ev_clean = evaluate_timebudget_day("2024-07-01", codes, o, h, l, c, v, amt, hist1)

        # Poison 1: destroy ALL entry/exit bars (b7, b22) for every stock -> selected IDs MUST stay identical!
        o2, h2, l2, c2, v2, amt2 = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        for pos in (0, 45, 120):
            b5 = int(DECISION_IDX[pos])
            v2[:, b5 + 2] = 0.0
            amt2[:, b5 + 2] = 0.0
            v2[:, b5 + 17] = np.nan
        _, ev_poison_exec = evaluate_timebudget_day("2024-07-01", codes, o2, h2, l2, c2, v2, amt2, hist2)
        for arm in ("first50_bounce", "split5_bounce", "first50_absorb", "split5_absorb"):
            np.testing.assert_array_equal(ev_clean["arm_events"][arm]["global_ids"],
                                          ev_poison_exec["arm_events"][arm]["global_ids"])

        # Poison 2a: wildly mutate ALL bars strictly after Block 0's 09:36 decision (bar index > 5)
        # -> Block 0's 10 selected stocks (already filled at 09:36) MUST be bit-for-bit identical!
        o3, h3, l3, c3, v3, amt3 = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        o3[:, 6:] = 50.0; h3[:, 6:] = 55.0; l3[:, 6:] = 40.0; c3[:, 6:] = 42.0; amt3[:, 6:] = 9e7
        _, ev_p3 = evaluate_timebudget_day("2024-07-01", codes, o3, h3, l3, c3, v3, amt3, hist3)
        np.testing.assert_array_equal(
            ev_clean["arm_events"]["split5_bounce"]["global_ids"][:10],
            ev_p3["arm_events"]["split5_bounce"]["global_ids"][:10],
        )
        np.testing.assert_array_equal(
            ev_clean["arm_events"]["split5_absorb"]["global_ids"][:10],
            ev_p3["arm_events"]["split5_absorb"]["global_ids"][:10],
        )

        # Poison 2b: wildly mutate ALL bars strictly after Block 0 ends (bar index > 43, i.e., Block 1..4)
        # -> Block 0 trigger count AND selected stocks MUST BOTH be bit-for-bit identical!
        hist4 = _clone_hist(hist1)
        # Re-seed clean hist4 from pre-eval state (hist1 already updated; re-build clean)
        hist4 = _seed_hist(60, n_days=12, turn=1000.0)
        o4, h4, l4, c4, v4, amt4 = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        o4[:, 44:] = 50.0; h4[:, 44:] = 55.0; l4[:, 44:] = 40.0; c4[:, 44:] = 42.0; amt4[:, 44:] = 9e7
        rec_p4, ev_p4 = evaluate_timebudget_day("2024-07-01", codes, o4, h4, l4, c4, v4, amt4, hist4)
        self.assertEqual(rec_clean["blocks"]["b0"]["triggered"], rec_p4["blocks"]["b0"]["triggered"])
        np.testing.assert_array_equal(
            ev_clean["arm_events"]["split5_bounce"]["global_ids"][:10],
            ev_p4["arm_events"]["split5_bounce"]["global_ids"][:10],
        )

    def test_06_cost_decomposition_and_breakeven_ticks_exact(self):
        hist = _seed_hist(2, n_days=12, turn=1000.0)
        codes, o, h, l, c, v, amt = _make_day(2, turn=1000.0)
        # Stock 0: priced, entry=10.00, exit=10.20 (+200bp gross)
        _inject_trigger(o, h, l, c, v, amt, 0, 0, drop=0.2, rec_c5=9.9, entry_px=10.00, exit_px=10.20)
        # Stock 1: unclosed (x_vol=0), entry=20.00, close[b22]=20.10 (+50bp gross mark)
        _inject_trigger(o, h, l, c, v, amt, 1, 0, drop=0.2, rec_c5=9.85, entry_px=20.00, exit_px=20.10, x_vol=0.0, x_close=20.10)

        rec, _ = evaluate_timebudget_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        a = rec["arms"]["first50_bounce"]
        # Exact manual closed values (only stock 0)
        g0 = (10.20 / 10.00 - 1.0) * 1e4
        f0 = FEE_TAX_BP
        t0 = (TICK_CNY * (10.00 + 10.20) / (10.00 * 10.01)) * 1e4
        n0 = (((10.20 - 0.01) / 10.01 - 1.0) - FEE_TAX_DEC) * 1e4
        self.assertAlmostEqual(a["gross_bp_closed"], g0 / TOP_BUDGET, places=11)
        self.assertAlmostEqual(a["fee_bp_closed"], f0 / TOP_BUDGET, places=11)
        self.assertAlmostEqual(a["tick_bp_closed"], t0 / TOP_BUDGET, places=11)
        self.assertAlmostEqual(a["net_bp_closed"], n0 / TOP_BUDGET, places=11)
        self.assertAlmostEqual(a["gross_bp_closed"] - a["fee_bp_closed"] - a["tick_bp_closed"], a["net_bp_closed"], places=11)
        self.assertAlmostEqual(a["be_each_way_ticks_closed"], (g0 - f0) / t0, places=11)
        self.assertAlmostEqual(a["be_roundtrip_ticks_closed"], 2.0 * (g0 - f0) / t0, places=11)
        # Mark-close includes stock 1
        self.assertEqual(a["unclosed"], 1)
        self.assertAlmostEqual(a["gross_bp_mark"] - a["fee_bp_mark"] - a["tick_bp_mark"], a["net_bp_mark"], places=11)

    def test_07_common_and_unique_contribution_reconciliation(self):
        # Block 0 has 15 triggers (0..14), Block 1 has 10 triggers (15..24).
        # first50_bounce selects all 25; split5_bounce selects 10 (Block 0) + 10 (Block 1) = 20.
        # Common = 20, split5_only = 0, first50_only = 5.
        hist = _seed_hist(25, n_days=12, turn=1000.0)
        codes, o, h, l, c, v, amt = _make_day(25, turn=1000.0)
        for s in range(15):
            _inject_trigger(o, h, l, c, v, amt, s, 0, drop=0.2, rec_c5=9.81 + 0.01 * s, exit_px=9.80 if s < 5 else 10.20)
        for s in range(15, 25):
            _inject_trigger(o, h, l, c, v, amt, s, 40, drop=0.2, rec_c5=9.90, exit_px=10.30)

        rec, _ = evaluate_timebudget_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        p = rec["pairs"]["primary_split5_minus_first50_bounce"]
        self.assertEqual(p["common_count"], 20)
        self.assertEqual(p["a_only_count"], 0)
        self.assertEqual(p["b_only_count"], 5)
        self.assertAlmostEqual(p["diff_net_bp_closed"], p["a_only_net_bp_closed"] - p["b_only_net_bp_closed"], places=11)
        self.assertAlmostEqual(p["diff_net_bp_mark"], p["a_only_net_bp_mark"] - p["b_only_net_bp_mark"], places=11)
        # Because the 5 dropped stocks lost -200bp gross, split5_bounce outperforms first50_bounce!
        self.assertGreater(p["diff_net_bp_closed"], 15.0)

    def test_08_zero_signal_and_unclosed_days_retained(self):
        hist = _seed_hist(5, n_days=12, turn=1000.0)
        codes, o, h, l, c, v, amt = _make_day(5, turn=1000.0)
        rec, ev = evaluate_timebudget_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        self.assertEqual(rec["zero_signal_day"], 1)
        self.assertEqual(rec["arms"]["split5_bounce"]["intents"], 0)
        self.assertEqual(rec["arms"]["split5_bounce"]["cash_slots"], 50)
        self.assertEqual(rec["arms"]["split5_bounce"]["net_bp_closed"], 0.0)
        self.assertIsNone(rec["arms"]["split5_bounce"]["be_each_way_ticks_closed"])
        trk = SliceStockCardinalityTracker()
        trk.add_day(ev["pool_ids"], ev["trig_ids"], ev["arm_events"])
        sl = summarize_timebudget_slice([rec], trk.summary())
        self.assertEqual(sl["n_days"], 1)
        self.assertEqual(sl["global_denominators"]["zero_signal_days"], 1)
        self.assertEqual(sl["arms"]["split5_bounce"]["totals"]["days_zero_intents"], 1)

    def test_09_unique_and_profitable_stock_cardinality_tracking(self):
        # Day 1: 60 triggers in Block 0 (0..59, losing), 10 triggers in Block 1 (60..69, winning).
        # first50_bounce picks 0..49 (0 winners); split5_bounce picks 10 from Block 0 + 10 from Block 1 (10 winners!).
        hist = _seed_hist(70, n_days=12, turn=1000.0)
        codes, o, h, l, c, v, amt = _make_day(70, turn=1000.0)
        for s in range(60):
            _inject_trigger(o, h, l, c, v, amt, s, 0, drop=0.2, rec_c5=9.81 + 0.002 * s, exit_px=9.80)
        for s in range(60, 70):
            _inject_trigger(o, h, l, c, v, amt, s, 45, drop=0.2, rec_c5=9.90, exit_px=10.50)

        rec, ev = evaluate_timebudget_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        trk = SliceStockCardinalityTracker()
        trk.add_day(ev["pool_ids"], ev["trig_ids"], ev["arm_events"])
        sc = trk.summary()
        self.assertEqual(sc["by_arm"]["first50_bounce"]["unique_selected_stocks"], 50)
        self.assertEqual(sc["by_arm"]["first50_bounce"]["unique_net_win_stocks_closed"], 0)
        self.assertEqual(sc["by_arm"]["split5_bounce"]["unique_selected_stocks"], 20)
        self.assertEqual(sc["by_arm"]["split5_bounce"]["unique_net_win_stocks_closed"], 10)
        self.assertEqual(sc["pair_deltas"]["split5_minus_first50_bounce"]["a_added_unique_net_win_closed"], 10)
        self.assertEqual(sc["pair_deltas"]["split5_minus_first50_bounce"]["a_added_unique_cum_net_pos_closed"], 10)

    def test_10_non_security_export_and_dev_cutoff_guard(self):
        hist = Rolling3BarTurnoverHistory()
        codes = ["300750.XSHE", "002415.XSHE", "000858.XSHE", "300059.XSHE", "000333.XSHE"]
        _, o, h, l, c, v, amt = _make_day(5, turn=1000.0)
        for d in range(12):
            evaluate_timebudget_day(f"2024-06-{d + 1:02d}", codes, o, h, l, c, v, amt, hist, is_warmup=True)
        _inject_trigger(o, h, l, c, v, amt, 0, 0, drop=0.2, rec_c5=9.9, exit_px=10.1)
        rec, _ = evaluate_timebudget_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        blob = json.dumps(rec, allow_nan=False) + json.dumps(flatten_day_for_csv(rec), allow_nan=False)
        self.assertIsNone(re.search(r"\b[036]\d{5}\.(?:XSHE|XSHG)\b", blob))
        for code in codes:
            self.assertNotIn(code[:6], blob)
        with self.assertRaises(ValueError):
            evaluate_timebudget_day("2025-10-01", codes, o, h, l, c, v, amt, hist)


if __name__ == "__main__":
    unittest.main(verbosity=2)
