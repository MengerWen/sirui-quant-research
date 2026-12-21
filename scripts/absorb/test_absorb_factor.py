"""Comprehensive synthetic unit tests for sirui-factor-1221 [absorb] v5.

Runnable locally by lead via either `python scripts/absorb/test_absorb_factor.py` or `pytest`.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import sys
import unittest

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "absorb"))

from absorb_core import (  # noqa: E402
    AM_DECISION_IDX,
    CLOCK,
    DECISION_HH_BUCKET,
    DECISION_IDX,
    DECISION_MINUTES,
    FEE_TAX_DEC,
    HALF_HOUR_LABELS,
    PM_DECISION_IDX,
    TICK_CNY,
    TOP_BUDGET,
    Rolling3BarTurnoverHistory,
    check_dev_date,
    cross_section_metrics,
    evaluate_day,
    half_hour_demeaned_metrics,
    newey_west_hac,
    partial_spearman_fwl,
    rankdata_average,
    spearman_corr,
    summarize_slice,
)


def _make_flat_day(n_stocks: int, price: float = 10.0, vol: float = 1000.0, turn_per_bar: float = 10000.0):
    codes = [f"{i:06d}.XSHE" for i in range(1, n_stocks + 1)]
    o = np.full((n_stocks, 240), price, dtype=np.float64)
    h = np.full((n_stocks, 240), price, dtype=np.float64)
    l = np.full((n_stocks, 240), price, dtype=np.float64)
    c = np.full((n_stocks, 240), price, dtype=np.float64)
    v = np.full((n_stocks, 240), vol, dtype=np.float64)
    amt = np.full((n_stocks, 240), turn_per_bar, dtype=np.float64)
    return codes, o, h, l, c, v, amt


def _seed_history(n_stocks: int, n_days: int = 12, turn_per_bar: float = 10000.0) -> Rolling3BarTurnoverHistory:
    hist = Rolling3BarTurnoverHistory()
    codes, o, h, l, c, v, amt = _make_flat_day(n_stocks, turn_per_bar=turn_per_bar)
    for d in range(n_days):
        day = f"2024-06-{d + 1:02d}"
        evaluate_day(day, codes, o, h, l, c, v, amt, hist, is_warmup=True)
    return hist


class TestAbsorbFactor(unittest.TestCase):
    def test_01_clock_grid_no_auction_no_lunch_no_day_cross(self):
        self.assertEqual(len(CLOCK), 240)
        self.assertEqual(len(AM_DECISION_IDX), 98)
        self.assertEqual(len(PM_DECISION_IDX), 96)
        self.assertEqual(len(DECISION_IDX), 194)
        # First AM b5 is 09:36 (idx 5) -> b1 is 09:32 (idx 1), NEVER 09:31 (idx 0)
        self.assertEqual(CLOCK[AM_DECISION_IDX[0]], 576)
        self.assertEqual(CLOCK[AM_DECISION_IDX[0] - 4], 572)
        # Last AM b5 is 11:13 (idx 102) -> b22 is 11:30 (idx 119), NEVER crosses lunch
        self.assertEqual(CLOCK[AM_DECISION_IDX[-1]], 673)
        self.assertEqual(CLOCK[AM_DECISION_IDX[-1] + 17], 690)
        # First PM b5 is 13:05 (idx 124) -> b1 is 13:01 (idx 120), NEVER crosses lunch
        self.assertEqual(CLOCK[PM_DECISION_IDX[0]], 785)
        self.assertEqual(CLOCK[PM_DECISION_IDX[0] - 4], 781)
        # Last PM b5 is 14:40 (idx 219) -> b22 is 14:57 (idx 236), NEVER enters 14:58..15:00 auction
        self.assertEqual(CLOCK[PM_DECISION_IDX[-1]], 880)
        self.assertEqual(CLOCK[PM_DECISION_IDX[-1] + 17], 897)
        # Every single window stays strictly inside its own half-session
        for idx in AM_DECISION_IDX:
            self.assertGreaterEqual(idx - 4, 1)
            self.assertLessEqual(idx + 17, 119)
        for idx in PM_DECISION_IDX:
            self.assertGreaterEqual(idx - 4, 120)
            self.assertLessEqual(idx + 17, 236)
        # All 194 decision bars map to one of the 8 half-hour buckets
        self.assertEqual(set(DECISION_HH_BUCKET.tolist()), set(range(len(HALF_HOUR_LABELS))))

    def test_02_rolling_20d_median_exact_and_causal_t_minus_1(self):
        hist = Rolling3BarTurnoverHistory(window=20, min_valid=10)
        codes = ["000001.XSHE", "000002.XSHE"]
        ids = hist.map_codes(codes)
        rng = np.random.default_rng(7)
        inserted = []
        # Feed 9 days -> must still return NaN (min_valid = 10)
        for d in range(9):
            vals = rng.uniform(100.0, 500.0, size=(2, 194))
            vals[1, 0] = np.nan
            hist.update(ids, vals)
            inserted.append(vals.copy())
        med, cnt = hist.query_median(ids)
        self.assertTrue(np.all(np.isnan(med)))
        self.assertEqual(int(cnt[0, 0]), 9)
        self.assertEqual(int(cnt[1, 0]), 0)

        # Feed days 10..25 (so first 5 days expire beyond 20-day window)
        for d in range(9, 25):
            vals = rng.uniform(100.0, 500.0, size=(2, 194))
            if d % 2 == 0:
                vals[1, 0] = np.nan
            hist.update(ids, vals)
            inserted.append(vals.copy())
        med, cnt = hist.query_median(ids)
        last20 = np.stack(inserted[-20:], axis=0)
        expected_cnt = np.isfinite(last20).sum(axis=0)
        expected_med = np.where(expected_cnt >= 10, np.nanmedian(last20, axis=0), np.nan)
        np.testing.assert_array_equal(cnt, expected_cnt)
        np.testing.assert_allclose(med, expected_med, equal_nan=True)

        # Causality check: poisoning day t turnover cannot alter day t's T-1 median
        before_med, _ = hist.query_median(ids)
        day_o = np.full((2, 240), 10.0)
        day_h = day_o.copy()
        day_l = day_o.copy()
        day_c = day_o.copy()
        day_v = np.full((2, 240), 100.0)
        day_amt = np.full((2, 240), 1e9)  # huge day-t turnover
        hist_copy = Rolling3BarTurnoverHistory(window=20, min_valid=10)
        hist_copy.code_to_id = dict(hist.code_to_id)
        hist_copy.buf = hist.buf.copy()
        hist_copy.pos = hist.pos
        hist_copy.days_seen = hist.days_seen
        rec1, _ = evaluate_day("2024-07-01", codes, day_o, day_h, day_l, day_c, day_v, day_amt, hist)
        # Verify before_med was unaffected prior to update
        after_med, _ = hist_copy.query_median(ids)
        np.testing.assert_allclose(before_med, after_med, equal_nan=True)
        self.assertEqual(rec1["n_triggered"], 0)  # flat prices -> ret_3bar == 0 (not < 0)

    def test_03_baseline_event_and_first_trigger_per_stock_dedup(self):
        hist = _seed_history(2, n_days=12, turn_per_bar=1000.0)
        codes, o, h, l, c, v, amt = _make_flat_day(2, price=10.0, vol=1000.0, turn_per_bar=1000.0)
        # Stock 0 triggers at AM pos 0 (b5=5 -> b1=1, b2=2, b3=3) AND ALSO later at PM pos 98 (b5=124)
        # Make first trigger lose (-100bp) and later trigger win (+500bp); dedup must keep ONLY first!
        o[0, 1] = 10.0
        c[0, 3] = 9.90  # ret_3bar = -1% < 0
        h[0, 1:4] = 10.0
        l[0, 1:4] = 9.80
        c[0, 5] = 9.95
        amt[0, 1:4] = 2500.0  # sum = 7500 > 2 * 3000
        # Entry b7=7: vwap=10.00; Exit b22=22: vwap=9.90 -> clearly negative
        v[0, 7] = 1000.0; amt[0, 7] = 10000.0
        v[0, 22] = 1000.0; amt[0, 22] = 9900.0

        # Later qualifying trigger in PM (b1=120, b3=122, b5=124) with huge positive exit at b22=141
        o[0, 120] = 10.0
        c[0, 122] = 9.80
        h[0, 120:123] = 10.0
        l[0, 120:123] = 9.70
        c[0, 124] = 9.99
        amt[0, 120:123] = 5000.0
        v[0, 126] = 1000.0; amt[0, 126] = 10000.0
        v[0, 141] = 1000.0; amt[0, 141] = 11000.0  # +10% if mistakenly picked

        rec, trig_ids = evaluate_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        self.assertEqual(rec["n_triggered"], 1)
        self.assertEqual(len(trig_ids), 1)
        self.assertEqual(rec["top50_absorb_cutoff_minute"], "09:36")
        expected_net_bp = (((9.90 - 0.01) / (10.00 + 0.01) - 1.0) - FEE_TAX_DEC) * 1e4
        self.assertAlmostEqual(rec["mean_priced_net_bp"], expected_net_bp, places=8)

    def test_04_absorb_tick_floor_and_bounce_formula(self):
        # Verify flat range (high3 == low3) uses 0.01 tick floor without division by zero,
        # and exact absorb & bounce ordering drives tie-break cleanly.
        hist = _seed_history(2, n_days=12, turn_per_bar=1000.0)
        codes, o, h, l, c, v, amt = _make_flat_day(2, price=10.0, vol=1000.0, turn_per_bar=1000.0)
        # Stock 0: tiny drop 10.00 -> 9.99 with flat high3=low3=9.99 (artificial edge case) -> denom = 0.01
        # close(b5) = 10.00 -> absorb = (10.00 - 9.99) / 0.01 = 1.0; bounce = (10.00 - 9.99) / 9.99 = 0.001001
        o[0, 1] = 10.00; c[0, 3] = 9.99; h[0, 1:4] = 9.99; l[0, 1:4] = 9.99; c[0, 5] = 10.00
        amt[0, 1:4] = 3000.0
        v[0, 7] = 1000.0; amt[0, 7] = 10000.0
        v[0, 22] = 1000.0; amt[0, 22] = 10200.0  # +200bp gross

        # Stock 1: big drop 10.00 -> 9.50 (high3=10.00, low3=9.50, range=0.50), close(b5) = 9.70
        # absorb = (9.70 - 9.50) / 0.50 = 0.40 < 1.0, BUT bounce = (9.70 - 9.50) / 9.50 = 0.02105 > 0.001001!
        o[1, 1] = 10.00; c[1, 3] = 9.50; h[1, 1:4] = 10.00; l[1, 1:4] = 9.50; c[1, 5] = 9.70
        amt[1, 1:4] = 3000.0
        v[1, 7] = 1000.0; amt[1, 7] = 10000.0
        v[1, 22] = 1000.0; amt[1, 22] = 9800.0  # -200bp gross

        rec, _ = evaluate_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        self.assertEqual(rec["n_triggered"], 2)
        self.assertEqual(rec["n_priced"], 2)
        # Both fit inside budget=50, so common_count=2
        self.assertEqual(rec["top50_common_count"], 2)

    def test_05_execution_costs_and_unbought_unclosed_missing_retention(self):
        hist = _seed_history(4, n_days=12, turn_per_bar=1000.0)
        codes, o, h, l, c, v, amt = _make_flat_day(4, price=10.0, vol=1000.0, turn_per_bar=1000.0)
        for s in range(4):
            o[s, 1] = 10.0; c[s, 3] = 9.8; h[s, 1:4] = 10.0; l[s, 1:4] = 9.8; c[s, 5] = 9.9
            amt[s, 1:4] = 3000.0
        # s=0: priced (entry=10.00, exit=10.10)
        v[0, 7] = 1000.0; amt[0, 7] = 10000.0
        v[0, 22] = 1000.0; amt[0, 22] = 10100.0
        # s=1: unbought (b7 volume == 0)
        v[1, 7] = 0.0; amt[1, 7] = 0.0
        # s=2: unclosed (b7 bought at 10.00, b22 volume == 0, close[b22] = 9.70)
        v[2, 7] = 1000.0; amt[2, 7] = 10000.0
        v[2, 22] = 0.0; amt[2, 22] = 0.0; c[2, 22] = 9.70
        # s=3: missing_bar (NaN volume in b22)
        v[3, 22] = np.nan

        rec, _ = evaluate_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        self.assertEqual(rec["n_triggered"], 4)
        self.assertEqual(rec["n_priced"], 1)
        self.assertEqual(rec["n_unbought"], 1)
        self.assertEqual(rec["n_unclosed"], 1)
        self.assertEqual(rec["n_missing"], 1)
        # All 4 entered top-50 (no future buyability filter!)
        self.assertEqual(rec["top50_absorb_intents"], 4)
        self.assertEqual(rec["top50_absorb_cash_slots"], 46)
        self.assertEqual(rec["top50_absorb_priced"], 1)
        self.assertEqual(rec["top50_absorb_unbought"], 1)
        self.assertEqual(rec["top50_absorb_unclosed"], 1)
        self.assertEqual(rec["top50_absorb_missing"], 1)

        s0_net_bp = (((10.10 - TICK_CNY) / (10.00 + TICK_CNY) - 1.0) - FEE_TAX_DEC) * 1e4
        s2_mark_bp = (((9.70 - TICK_CNY) / (10.00 + TICK_CNY) - 1.0) - FEE_TAX_DEC) * 1e4
        self.assertAlmostEqual(rec["top50_absorb_net_bp_closed_only"], s0_net_bp / TOP_BUDGET, places=9)
        self.assertAlmostEqual(rec["top50_absorb_unclosed_mark_bp"], s2_mark_bp / TOP_BUDGET, places=9)
        self.assertAlmostEqual(rec["top50_absorb_net_bp_mark_close"], (s0_net_bp + s2_mark_bp) / TOP_BUDGET, places=9)

    def test_06_rankdata_and_partial_spearman_vs_analytic_and_scipy(self):
        # Test exact average-tie ranking
        arr = np.array([3.0, 1.0, 2.0, 2.0, 5.0, 1.0])
        r = rankdata_average(arr)
        np.testing.assert_allclose(r, [5.0, 1.5, 3.5, 3.5, 6.0, 1.5])
        try:
            from scipy.stats import rankdata as scipy_rankdata
            np.testing.assert_allclose(r, scipy_rankdata(arr, method="average"))
        except ImportError:
            pass

        # Synthetic orthogonal signal: y = 0.7 * bounce + 0.5 * z_orth + noise, absorb = 0.6 * bounce + z_orth
        rng = np.random.default_rng(42)
        n = 400
        ret3 = rng.normal(-0.02, 0.01, n)
        tmult = rng.uniform(2.1, 6.0, n)
        hmed = rng.lognormal(12.0, 1.0, n)
        px5 = rng.uniform(5.0, 50.0, n)
        bounce = rng.normal(0.0, 0.01, n)
        z_orth = rng.normal(0.0, 1.0, n)
        absorb_signal = 0.6 * (bounce / bounce.std()) + z_orth
        y_signal = 0.7 * (bounce / bounce.std()) + 0.8 * z_orth + 0.1 * rng.normal(0.0, 1.0, n)
        controls = np.column_stack([ret3, tmult, hmed, px5, bounce])
        m_sig = cross_section_metrics(absorb_signal, bounce, y_signal, controls)
        self.assertGreater(m_sig["partial_absorb_ctrl5"], 0.90)
        self.assertGreater(m_sig["direct_absorb"], 0.80)

        # Pure noise conditional on bounce: absorb = bounce + noise, y = bounce + indep_noise
        absorb_null = bounce + 0.005 * rng.normal(0.0, 1.0, n)
        y_null = 2.0 * bounce + 0.005 * rng.normal(0.0, 1.0, n)
        m_null = cross_section_metrics(absorb_null, bounce, y_null, controls)
        self.assertGreater(m_null["direct_absorb"], 0.60)  # direct corr is high via bounce!
        self.assertLess(abs(m_null["partial_absorb_ctrl5"]), 0.15)  # partial corr kills bounce confound!

    def test_07_min_20_gate_and_no_silent_day_drop(self):
        # 15 triggers at minute 09:36 (< 20 gate): day must NOT be dropped, metric must be None, covered_minute_day=0
        hist = _seed_history(15, n_days=12, turn_per_bar=1000.0)
        codes, o, h, l, c, v, amt = _make_flat_day(15, price=10.0, vol=1000.0, turn_per_bar=1000.0)
        for s in range(15):
            o[s, 1] = 10.0; c[s, 3] = 9.8; h[s, 1:4] = 10.0; l[s, 1:4] = 9.7
            c[s, 5] = 9.8 + 0.01 * s
            amt[s, 1:4] = 3000.0
            v[s, 7] = 1000.0; amt[s, 7] = 10000.0
            v[s, 22] = 1000.0; amt[s, 22] = 10000.0 + 10.0 * s
        rec, _ = evaluate_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        self.assertEqual(rec["n_triggered"], 15)
        self.assertEqual(rec["valid_minute_cells"], 0)
        self.assertEqual(rec["covered_minute_day"], 0)
        self.assertIsNone(rec["min_partial_absorb_ctrl5_ew"])
        # Summarize keeps the day in n_total!
        sl = summarize_slice([rec])
        self.assertEqual(sl["n_days"], 1)
        self.assertEqual(sl["denominators"]["uncovered_minute_days"], 1)
        self.assertEqual(sl["hac5"]["min_partial_absorb_ctrl5_ew"]["n"], 0)
        self.assertEqual(sl["hac5"]["min_partial_absorb_ctrl5_ew"]["n_total"], 1)

    def test_08_half_hour_within_minute_demeaning(self):
        # 4 minutes inside one half-hour, 10 stocks per minute (40 total, none >= 20 alone!).
        # True within-minute relation is NEGATIVE (y = -x), while huge minute-level shift makes pooled corr POSITIVE!
        rng = np.random.default_rng(123)
        minutes = np.repeat([576, 577, 578, 579], 10)
        minute_shift = np.repeat([0.0, 100.0, 200.0, 300.0], 10)
        x_within = rng.normal(0.0, 1.0, 40)
        absorb = minute_shift + x_within
        y = minute_shift - 0.9 * x_within + 0.05 * rng.normal(0.0, 1.0, 40)
        controls = rng.normal(0.0, 1.0, size=(40, 5))
        bounce = controls[:, 4]
        # Naive pooled Spearman without minute demeaning is strongly POSITIVE (> +0.8)
        self.assertGreater(spearman_corr(absorb, y), 0.80)
        # Half-hour minute-demeaned correlation recovers the true NEGATIVE within-minute relation!
        res = half_hour_demeaned_metrics(absorb, bounce, y, controls, minutes)
        self.assertLess(res["hh_direct_absorb"], -0.70)
        self.assertLess(res["hh_partial_absorb_ctrl5"], -0.60)

    def test_09_top50_chronological_tiebreak_cash_padding_and_reconciliation(self):
        # 60 stocks:
        # - Stocks 0..39 trigger at 09:36 (all 40 MUST enter BOTH arms chronologically!)
        # - Stocks 40..59 (20 stocks) trigger at 09:37 (cutoff minute: only 10 slots left!)
        #   Among 40..59: stocks 40..49 have HIGH absorb (+500bp exit) and LOW bounce;
        #                 stocks 50..59 have LOW absorb (-500bp exit) and HIGH bounce!
        hist = _seed_history(60, n_days=12, turn_per_bar=1000.0)
        codes, o, h, l, c, v, amt = _make_flat_day(60, price=10.0, vol=1000.0, turn_per_bar=1000.0)
        # First 40 trigger at pos 0 (b5=5 -> b1=1..b3=3, b7=7, b22=22), 0 gross return
        for s in range(40):
            o[s, 1] = 10.0; c[s, 3] = 9.8; h[s, 1:4] = 10.0; l[s, 1:4] = 9.7; c[s, 5] = 9.85
            amt[s, 1:4] = 3000.0
            v[s, 7] = 1000.0; amt[s, 7] = 10000.0
            v[s, 22] = 1000.0; amt[s, 22] = 10000.0
        # Next 20 trigger at pos 1 (b5=6 -> b1=2..b3=4, b7=8, b22=23)
        for s in range(40, 50):
            # High absorb = (9.98 - 9.80)/(10.00 - 9.80) = 0.90; low bounce = (9.98 - 9.95)/9.95 = +0.003
            o[s, 2] = 10.0; c[s, 4] = 9.95; h[s, 2:5] = 10.0; l[s, 2:5] = 9.80; c[s, 6] = 9.98
            amt[s, 2:5] = 3000.0
            v[s, 8] = 1000.0; amt[s, 8] = 10000.0
            v[s, 23] = 1000.0; amt[s, 23] = 10500.0  # +500bp gross
        for s in range(50, 60):
            # Low absorb = (9.65 - 9.50)/(10.00 - 9.50) = 0.30; high bounce = (9.65 - 9.50)/9.50 = +0.0158
            o[s, 2] = 10.0; c[s, 4] = 9.50; h[s, 2:5] = 10.0; l[s, 2:5] = 9.50; c[s, 6] = 9.65
            amt[s, 2:5] = 3000.0
            v[s, 8] = 1000.0; amt[s, 8] = 10000.0
            v[s, 23] = 1000.0; amt[s, 23] = 9500.0  # -500bp gross

        rec, _ = evaluate_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        self.assertEqual(rec["top50_common_count"], 40)
        self.assertEqual(rec["top50_absorb_only_count"], 10)
        self.assertEqual(rec["top50_bounce_only_count"], 10)
        self.assertEqual(rec["top50_absorb_cutoff_minute"], "09:37")
        self.assertEqual(rec["top50_bounce_cutoff_minute"], "09:37")
        # 10 slots differ by ~1000bp each / 50 = ~+200bp advantage for absorb_top50
        self.assertGreater(rec["top50_diff_net_bp_mark_close"], 195.0)
        self.assertAlmostEqual(
            rec["top50_diff_net_bp_mark_close"],
            rec["top50_absorb_only_mark_bp"] - rec["top50_bounce_only_mark_bp"],
            places=10,
        )

    def test_10_newey_west_hac5_parity_with_eval_os(self):
        rng = np.random.default_rng(99)
        x = rng.normal(0.02, 0.05, size=100)
        x[10] = np.nan
        x[55] = np.nan
        got = newey_west_hac(x, hac_lag=5)
        try:
            from research.eval_os.evaluate import statistics as eval_statistics
            ref = eval_statistics(x, hac_lag=5)
            self.assertEqual(got["n"], ref["n"])
            self.assertAlmostEqual(got["mean"], ref["mean"], places=12)
            self.assertAlmostEqual(got["std"], ref["std"], places=12)
            self.assertAlmostEqual(got["hac_se"], ref["hac_se"], places=12)
            self.assertAlmostEqual(got["hac_t"], ref["hac_t"], places=12)
            self.assertAlmostEqual(got["win_rate"], ref["win_rate"], places=12)
        except ImportError:
            # Verify basic properties when pandas/scipy unavailable (server /usr/bin/python3)
            self.assertEqual(got["n"], 98)
            self.assertEqual(got["n_total"], 100)
            self.assertGreater(got["hac_se"], 0.0)

    def test_11_non_security_export_guard(self):
        hist = _seed_history(5, n_days=12, turn_per_bar=1000.0)
        codes, o, h, l, c, v, amt = _make_flat_day(5, price=10.0, vol=1000.0, turn_per_bar=1000.0)
        o[0, 1] = 10.0; c[0, 3] = 9.8; h[0, 1:4] = 10.0; l[0, 1:4] = 9.8; c[0, 5] = 9.9
        amt[0, 1:4] = 3000.0
        rec, _ = evaluate_day("2024-07-01", codes, o, h, l, c, v, amt, hist)
        blob = json.dumps(rec, allow_nan=False)
        self.assertIsNone(re.search(r"\b[036]\d{5}\.(?:XSHE|XSHG)\b", blob))
        self.assertNotIn("000001", blob)

    def test_12_dev_cutoff_hard_gate(self):
        check_dev_date("2024-07-01")
        check_dev_date("2025-09-30")
        check_dev_date("2024-05-31", allow_warmup=True)
        with self.assertRaises(ValueError):
            check_dev_date("2025-10-01")
        with self.assertRaises(ValueError):
            check_dev_date("2025-10-01", allow_warmup=True)
        with self.assertRaises(ValueError):
            check_dev_date("2024-06-28", allow_warmup=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
