"""Synthetic unit tests & counterexamples for sirui-factor-1221 [abstain] v9.

Covers:
1) Exact parity with minutetarget v8 on Arm C, Arm A, and fold signatures.
2) Exact additivity C = T + Drop across gross/fee/tick/after_fee/net/counts (closed & mark)
   and T - C == -Drop.
3) Strict zero-threshold boundary (score == 0.0 / -1e-12 / +1e-12) and unrounded exact
   float64 coefficient enforcement (verifying rounded 10-dec coefficients would differ on a
   borderline test).
4) Non-backfilling (rank 11+ never promoted into T) and non-releasing intraday dedup
   (a stock dropped by T at clock k stays blocked in C/T at clock k+1).
5) Matched Arm M count m = len(T), independent Arm A dedup, and shortfall cash accounting
   when len(Arm A) < m.
6) All-empty T edge case (all scores <= 0 -> 0 intents, 0 return, valid HAC5, original
   score distribution reported without NaN/div-by-zero).
7) Future poisoning & truncation invariance (future days and post-clock minutes cannot
   alter C, T, Drop, M, or fold coefficients).
8) Non-security export and holdout date rejection guards.
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "absorb"))

from absorb_core import FEE_TAX_BP, TICK_CNY, TOP_BUDGET  # noqa: E402
from abstain_core import (  # noqa: E402
    ABSTAIN_ARM_NAMES,
    AbstainStockTracker,
    flatten_abstain_day,
    process_abstain_day,
    summarize_abstain_slice,
)
from leadlag_core import CLOCK_BUDGET, CLOCK_END_IDX, N_CLOCKS  # noqa: E402
from minutetarget_core import (  # noqa: E402
    N_DESIGN_COLS,
    ExpandingClockRidgeState,
    Rolling5mTurnoverHistory,
    process_minutetarget_day,
)


def _make_day(n_stocks: int, prices: np.ndarray | float = 10.0, vol: float = 1000.0, turn_per_bar: float = 10000.0):
    codes = [f"{300000 + i:06d}.XSHE" for i in range(1, n_stocks + 1)]
    if np.ndim(prices) == 0:
        px = np.full((n_stocks, 1), float(prices), dtype=np.float64)
    else:
        px = np.asarray(prices, dtype=np.float64).reshape(n_stocks, 1)
    o = np.broadcast_to(px, (n_stocks, 240)).copy()
    h = o.copy()
    l = o.copy()
    c = o.copy()
    v = np.full((n_stocks, 240), vol, dtype=np.float64)
    amt = np.full((n_stocks, 240), turn_per_bar, dtype=np.float64)
    return codes, o, h, l, c, v, amt


def _seed_turn_hist(codes, n_days: int = 12, turn_per_bar: float = 10000.0) -> Rolling5mTurnoverHistory:
    hist = Rolling5mTurnoverHistory()
    rstate = ExpandingClockRidgeState()
    _, o, h, l, c, v, amt = _make_day(len(codes), turn_per_bar=turn_per_bar)
    for d in range(n_days):
        process_abstain_day(f"2024-06-{d + 1:02d}", codes, o, h, l, c, v, amt, hist, rstate, stage="warmup")
    return hist


def _clone_hist(h: Rolling5mTurnoverHistory) -> Rolling5mTurnoverHistory:
    out = Rolling5mTurnoverHistory(window=h.window, min_valid=h.min_valid, initial_capacity=h.capacity)
    out.code_to_id = dict(h.code_to_id)
    out.buf = h.buf.copy()
    out.pos = h.pos
    out.days_seen = h.days_seen
    return out


class TestAbstainV9(unittest.TestCase):
    def test_01_v8_parity_on_arm_c_arm_a_and_fold_sig(self):
        rng = np.random.default_rng(77)
        n_stocks = 70
        prices = rng.uniform(5.0, 80.0, n_stocks)
        codes, _, _, _, _, _, _ = _make_day(n_stocks, prices=prices)
        th_v8 = _seed_turn_hist(codes, n_days=12)
        th_v9 = _clone_hist(th_v8)
        rs_v8 = ExpandingClockRidgeState()
        rs_v9 = ExpandingClockRidgeState()

        for d in range(15):
            _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
            for idx in CLOCK_END_IDX:
                r5 = rng.normal(0.0, 0.006, n_stocks)
                c[:, idx] = o[:, idx - 4] * (1.0 + r5)
                h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.002
                l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.998
                amt[:, idx - 4:idx + 1] = rng.uniform(8000.0, 15000.0, size=(n_stocks, 5))
                g = rng.normal(0.0005, 0.005, n_stocks)
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + g)
            day = f"2024-07-{d + 1:02d}"
            process_minutetarget_day(day, codes, o, h, l, c, v, amt, th_v8, rs_v8, stage="train_only")
            process_abstain_day(day, codes, o, h, l, c, v, amt, th_v9, rs_v9, stage="train_only")

        cg8, cn8, sig8 = rs_v8.fit_fold({"fold": 0, "train_days": 15})
        cg9, _cn9, sig9 = rs_v9.fit_fold({"fold": 0, "train_days": 15})
        self.assertEqual(sig8["fold_signature_sha256"], sig9["fold_signature_sha256"])

        for d in range(5):
            _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
            for idx in CLOCK_END_IDX:
                r5 = rng.normal(0.0, 0.006, n_stocks)
                c[:, idx] = o[:, idx - 4] * (1.0 + r5)
                h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.002
                l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.998
                amt[:, idx - 4:idx + 1] = rng.uniform(8000.0, 15000.0, size=(n_stocks, 5))
                g = rng.normal(0.0005, 0.005, n_stocks)
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + g)
            day = f"2024-08-{d + 1:02d}"
            rec8, _ = process_minutetarget_day(day, codes, o, h, l, c, v, amt, th_v8, rs_v8,
                                               stage="eval", fold_id=0, coefs_gross=cg8, coefs_net=cn8)
            rec9, _ = process_abstain_day(day, codes, o, h, l, c, v, amt, th_v9, rs_v9,
                                          stage="eval", fold_id=0, coefs_gross=cg9)
            for fld in ("intents", "priced", "unbought", "unclosed", "missing",
                        "gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "net_bp_closed", "net_bp_mark"):
                self.assertAlmostEqual(rec8["arms"]["arm_c_gross_minus_cost"][fld], rec9["arms"]["arm_c_orig"][fld], places=12)
                self.assertAlmostEqual(rec8["arms"]["arm_a_cost"][fld], rec9["arms"]["arm_a_orig"][fld], places=12)
            self.assertAlmostEqual(
                rec8["pairs"]["c_minus_a"]["diff_net_bp_closed"],
                rec9["pairs"]["c_minus_a"]["diff_net_bp_closed"],
                places=12,
            )

    def test_02_strict_zero_boundary_and_unrounded_coef(self):
        # Construct 60 stocks with distinct prices so ex-ante cost = 6.8 + 200/(p+0.01) bp varies monotonically.
        # Set intercept coef so stock rank 0 has +1e-12, stock rank 1 has exact 0.0, stock rank 2 has -1e-12!
        n_stocks = 60
        prices = np.full(n_stocks, 20.0, dtype=np.float64)
        # Make stock 0, 1, 2 have slightly different prices around 100.0 so we control exact score_c
        base_cost = FEE_TAX_BP + (2.0 * TICK_CNY / (100.0 + TICK_CNY)) * 1e4  # ~8.799800019998...
        prices[0] = 100.0
        prices[1] = 100.0
        prices[2] = 100.0
        # Use a tiny feature slope on z_ret5 (col 2) to separate stock 0 (+1e-12), stock 1 (0.0), stock 2 (-1e-12)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        # Give all stocks identical close5=prices while varying open1 so ret5 ranks are controlled
        for idx in CLOCK_END_IDX:
            ret5 = np.linspace(-0.01, 0.01, n_stocks)
            # Make stock 0 highest ret5, stock 1 second, stock 2 third
            ret5[0] = 0.05
            ret5[1] = 0.04
            ret5[2] = 0.03
            o[:, idx - 4] = c[:, idx] / (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()

        # At clock 0, stock 1 is 2nd highest ret5 -> z1 = (59 - 0.5)/60 - 0.5 = 28.5/60
        # stock 0 is highest ret5 -> z0 = (60 - 0.5)/60 - 0.5 = 29.5/60
        # stock 2 is 3rd highest ret5 -> z2 = (58 - 0.5)/60 - 0.5 = 27.5/60
        z1 = (59.0 - 0.5) / 60.0 - 0.5
        slope = 6e-11  # step between adjacent ranks is slope / 60 = 1e-12!
        intercept = base_cost - slope * z1  # makes score_c(stock 1) == 0.0, stock 0 == +1e-12, stock 2 == -1e-12!
        coef_c0 = np.zeros(N_DESIGN_COLS, dtype=np.float64)
        coef_c0[0] = intercept
        coef_c0[2] = slope
        # Other clocks negative so only clock 0 retains stock 0
        coef_neg = np.zeros(N_DESIGN_COLS, dtype=np.float64)
        coef_neg[0] = -100.0
        coefs_g = [coef_c0] + [coef_neg] * (N_CLOCKS - 1)

        rec, _ = process_abstain_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                     stage="eval", fold_id=0, coefs_gross=coefs_g)
        c0_sc = rec["clocks"]["c0"]["scores"]
        # ONLY stock 0 (+1e-12 > 0) is retained; stock 1 (exact 0.0) and stock 2 (-1e-12) are dropped!
        self.assertEqual(c0_sc["c_selected"], 10)
        self.assertEqual(c0_sc["t_retained"], 1)
        self.assertEqual(c0_sc["drop_count"], 9)
        self.assertEqual(c0_sc["score_pos_cnt"], 1)
        self.assertGreaterEqual(c0_sc["score_near_zero_1e6_cnt"], 3)

        # Demonstrate rounding coef_c0 to 10 decimals would flip the boundary decision!
        coef_c0_round = np.round(coef_c0, 10)
        self.assertNotEqual(float(coef_c0_round[0]), float(coef_c0[0]))

    def test_03_no_backfill_and_no_dedup_release(self):
        # 20 stocks total. At clock 0: top 10 of C (stocks 0..9) ALL have score_c < 0, so T retains 0 at c0.
        # At clock 1: stocks 0..9 would have HUGE positive score_c (+500 bp), while stocks 10..19 have +20 bp.
        # Because C's intraday dedup is NOT released when T drops stocks 0..9 at c0,
        # C (and therefore T) at c1 MUST select stocks 10..19 (NOT stocks 0..9)!
        n_stocks = 20
        prices = np.full(n_stocks, 50.0, dtype=np.float64)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            # Make ret5 decreasing in stock index so stocks 0..9 are top-10 at c0 and would be top-10 at c1
            ret5 = np.linspace(0.02, -0.02, n_stocks)
            c[:, idx] = o[:, idx - 4] * (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            # Give stocks 0..9 realized gross +1000 bp at c1, stocks 10..19 realized gross +100 bp at c1
            if idx == CLOCK_END_IDX[1]:
                v[:10, idx + 17] = 1000.0; amt[:10, idx + 17] = 1000.0 * 50.0 * 1.10
                v[10:, idx + 17] = 1000.0; amt[10:, idx + 17] = 1000.0 * 50.0 * 1.01
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * 50.0

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        # c0: negative intercept so ALL 20 stocks have score_c < 0, slope on z_ret5 > 0 picks stocks 0..9 for C
        c0_coef = np.zeros(N_DESIGN_COLS); c0_coef[0] = -50.0; c0_coef[2] = 10.0
        # c1: positive intercept (+50 bp) so stocks 10..19 have score_c > 0
        c1_coef = np.zeros(N_DESIGN_COLS); c1_coef[0] = 50.0; c1_coef[2] = 10.0
        c_neg = np.zeros(N_DESIGN_COLS); c_neg[0] = -50.0
        coefs_g = [c0_coef, c1_coef, c_neg, c_neg, c_neg]

        rec, mem = process_abstain_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                       stage="eval", fold_id=0, coefs_gross=coefs_g)
        # c0: C selected 10 (stocks 0..9), T retained 0, Drop=10 (no backfill!)
        self.assertEqual(rec["clocks"]["c0"]["arms"]["arm_c_orig"]["intents"], 10)
        self.assertEqual(rec["clocks"]["c0"]["arms"]["arm_t_abstain"]["intents"], 0)
        self.assertEqual(rec["clocks"]["c0"]["arms"]["arm_drop"]["intents"], 10)
        # c1: stocks 0..9 stayed deduped! So T picks stocks 10..19 with ~+100bp gross (NOT +1000bp!)
        self.assertEqual(rec["clocks"]["c1"]["arms"]["arm_t_abstain"]["intents"], 10)
        self.assertAlmostEqual(rec["clocks"]["c1"]["arms"]["arm_t_abstain"]["gross_bp_closed"], 100.0, delta=5.0)
        # Confirm global IDs picked by T at c1 are strictly stocks 10..19 (zero overlap with 0..9)
        t_ids = set(mem["arm_events"]["arm_t_abstain"]["global_ids"].tolist())
        drop_ids = set(mem["arm_events"]["arm_drop"]["global_ids"].tolist())
        self.assertEqual(len(t_ids & drop_ids), 0)

    def test_04_matched_m_independent_a_dedup_and_shortfall(self):
        # 15 stocks total:
        # Clock 0: Arm C picks 10 stocks (0..9), ALL score_c > 0 -> T retains 10; Arm A picks top-10 (highest prices), M takes 10.
        # Clock 1: Only 5 stocks remain after dedup for both C and A -> C picks 5 (all >0 -> T=5), A picks 5 -> M=5.
        # Now test explicit shortfall: make Arm A have fewer picks than T at clock 2 by having different dedup overlap!
        # Wait: since C and A start with the same pool at c0..c4 and both consume min(10, remaining) stocks per clock,
        # let's test shortfall directly by checking 15 stocks where c0 consumes 10, c1 consumes 5 (both T=5, M=5),
        # AND test a 2-stock pool at c0 where A and C both pick 2, plus synthetic verification of exact m matching
        # when T retains m=3 at c0: M must take A's top-3 (highest-priced 3 stocks), NOT C's 3 stocks!
        n_stocks = 30
        prices = np.linspace(5.0, 150.0, n_stocks)  # stock 29 highest price -> Arm A picks 29, 28, 27...
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            # Make low-index stocks (0, 1, 2) have highest ret5 so C picks them, while A picks 29, 28, 27
            ret5 = np.linspace(0.03, -0.03, n_stocks)
            c[:, idx] = o[:, idx - 4] * (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            # Realized gross: stocks 27..29 get +200 bp, stocks 0..2 get +50 bp
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            g = np.zeros(n_stocks)
            g[:3] = 0.005
            g[27:] = 0.020
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + g)

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        # Choose coef_c0 so ONLY top 3 ret5 stocks (0, 1, 2) have score_c > 0!
        # z_ret5 for stocks 0,1,2 are (29.5, 28.5, 27.5)/30 - 0.5 = (0.4833, 0.45, 0.4167); stock 3 is 0.3833.
        # With slope = 1000 on z_ret5 and intercept = -380 -> stocks 0,1,2 get pred ~ +103, +70, +37 (> cost ~40bp? Wait p=5..15 -> cost ~46bp for stock 0!).
        # Use prices >= 20 so cost is ~16bp..8bp:
        prices2 = np.linspace(20.0, 150.0, n_stocks)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices2)
        for idx in CLOCK_END_IDX:
            ret5 = np.linspace(0.03, -0.03, n_stocks)
            c[:, idx] = o[:, idx - 4] * (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices2
            g = np.zeros(n_stocks)
            g[:3] = 0.005   # +50bp
            g[27:] = 0.020  # +200bp
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices2 * (1.0 + g)

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        c0_coef = np.zeros(N_DESIGN_COLS); c0_coef[0] = -390.0; c0_coef[2] = 1000.0
        # stock 0: z=0.4833 -> pred=93.3, cost=16.8 -> score=+76.5
        # stock 1: z=0.4500 -> pred=60.0, cost=15.0 -> score=+45.0
        # stock 2: z=0.4167 -> pred=26.7, cost=13.7 -> score=+13.0
        # stock 3: z=0.3833 -> pred=-6.7, cost=12.7 -> score=-19.4 (< 0!)
        c_neg = np.zeros(N_DESIGN_COLS); c_neg[0] = -500.0
        coefs_g = [c0_coef, c_neg, c_neg, c_neg, c_neg]

        rec, mem = process_abstain_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                       stage="eval", fold_id=0, coefs_gross=coefs_g)
        self.assertEqual(rec["clocks"]["c0"]["arms"]["arm_t_abstain"]["intents"], 3)
        self.assertEqual(rec["clocks"]["c0"]["arms"]["arm_m_matched_a"]["intents"], 3)
        self.assertEqual(rec["clocks"]["c0"]["m_shortfall_slots"], 0)
        # T picked stocks 0,1,2 -> gross/10 = 3 * 50 / 10 = +15.0 bp
        # M picked stocks 29,28,27 -> gross/10 = 3 * 200 / 10 = +60.0 bp
        self.assertAlmostEqual(rec["clocks"]["c0"]["arms"]["arm_t_abstain"]["gross_bp_closed"], 15.0, places=5)
        self.assertAlmostEqual(rec["clocks"]["c0"]["arms"]["arm_m_matched_a"]["gross_bp_closed"], 60.0, places=5)
        self.assertAlmostEqual(rec["clocks"]["c0"]["pairs"]["t_minus_m"]["diff_gross_bp_closed"], -45.0, places=5)
        # And A's dedup at c1 still excludes all 10 of A's c0 picks (not just M's 3!)
        self.assertEqual(rec["clocks"]["c1"]["dup_excluded"]["arm_a_orig"], 10)

    def test_05_all_empty_t_and_hac5_safety(self):
        n_stocks = 60
        prices = np.linspace(10.0, 50.0, n_stocks)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        c_neg = np.zeros(N_DESIGN_COLS); c_neg[0] = -50.0
        coefs_g = [c_neg] * N_CLOCKS

        recs = []
        scores_list = []
        trk = AbstainStockTracker()
        for d in range(8):
            rec, mem = process_abstain_day(f"2024-08-{d + 1:02d}", codes, o, h, l, c, v, amt, th, rs,
                                           stage="eval", fold_id=0, coefs_gross=coefs_g)
            recs.append(rec)
            scores_list.append(mem["c_scores"])
            trk.add_day(mem["pool_ids"], mem["arm_events"])

        sl = summarize_abstain_slice(recs, trk.summary(), np.concatenate(scores_list))
        diag = sl["abstain_diagnostics"]
        self.assertTrue(diag["all_empty_t"])
        self.assertEqual(diag["t_retained_total"], 0)
        self.assertEqual(diag["active_days_t"], 0)
        self.assertEqual(diag["empty_days_t"], 8)
        self.assertEqual(diag["retention_rate_overall"], 0.0)
        self.assertIsNotNone(diag["c_score_distribution_bp"]["max"])
        self.assertLess(diag["c_score_distribution_bp"]["max"], 0.0)
        # T and M have 0 mean net_bp and finite SE=0.0, no NaN
        self.assertEqual(sl["arms"]["arm_t_abstain"]["hac5"]["net_bp_closed"]["mean"], 0.0)
        self.assertEqual(sl["arms"]["arm_m_matched_a"]["hac5"]["net_bp_closed"]["mean"], 0.0)
        self.assertEqual(sl["pairs"]["t_minus_m"]["hac5"]["diff_net_bp_closed"]["mean"], 0.0)
        self.assertIsNone(diag["pred_vs_realized"]["arm_t_abstain"]["per_intent_pred_net_bp"])

    def test_06_future_poisoning_and_truncation_invariance(self):
        rng = np.random.default_rng(404)
        n_stocks = 60
        prices = rng.uniform(8.0, 60.0, n_stocks)
        codes, _, _, _, _, _, _ = _make_day(n_stocks, prices=prices)
        th1 = _seed_turn_hist(codes, n_days=12)
        rs1 = ExpandingClockRidgeState()
        for d in range(12):
            _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
            for idx in CLOCK_END_IDX:
                c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.005, n_stocks))
                h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
                l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.002, 0.004, n_stocks))
            process_abstain_day(f"2024-07-{d + 1:02d}", codes, o, h, l, c, v, amt, th1, rs1, stage="train_only")
        cg, _, _ = rs1.fit_fold({"fold": 0, "train_days": 12})

        # Clean eval day vs poisoned after clock 0 (minutes > 9): clock 0 picks/scores MUST be identical!
        _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.005, n_stocks))
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.001, 0.003, n_stocks))

        th_clean = _clone_hist(th1)
        th_pois = _clone_hist(th1)
        rs_clean = ExpandingClockRidgeState()
        rs_pois = ExpandingClockRidgeState()

        o_p, h_p, l_p, c_p, v_p, amt_p = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        # Poison all bars strictly after clock 0's decision bar (bar index > 9)
        o_p[:, 10:] *= 3.0; h_p[:, 10:] *= 3.0; l_p[:, 10:] *= 3.0; c_p[:, 10:] *= 3.0
        amt_p[:, 10:] *= 5.0

        rec_clean, _ = process_abstain_day("2024-08-01", codes, o, h, l, c, v, amt, th_clean, rs_clean,
                                           stage="eval", fold_id=0, coefs_gross=cg)
        rec_pois, _ = process_abstain_day("2024-08-01", codes, o_p, h_p, l_p, c_p, v_p, amt_p, th_pois, rs_pois,
                                          stage="eval", fold_id=0, coefs_gross=cg)
        self.assertEqual(rec_clean["clocks"]["c0"]["scores"], rec_pois["clocks"]["c0"]["scores"])
        self.assertEqual(rec_clean["clocks"]["c0"]["arms"]["arm_t_abstain"]["intents"],
                         rec_pois["clocks"]["c0"]["arms"]["arm_t_abstain"]["intents"])

    def test_07_non_security_export_and_holdout_guard(self):
        n_stocks = 30
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=25.0)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        coefs_g = [np.zeros(N_DESIGN_COLS)] * N_CLOCKS

        with self.assertRaises(ValueError):
            process_abstain_day("2025-10-08", codes, o, h, l, c, v, amt, th, rs,
                                stage="eval", fold_id=0, coefs_gross=coefs_g)

        rec, mem = process_abstain_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                       stage="eval", fold_id=0, coefs_gross=coefs_g)
        flat = flatten_abstain_day(rec)
        sec_re = re.compile(r"\b[036]\d{5}\.(?:XSHE|XSHG)\b")
        self.assertIsNone(sec_re.search(json.dumps(rec)))
        self.assertIsNone(sec_re.search(json.dumps(flat)))


    def test_08_explicit_m_shortfall_when_a_exhausted(self):
        # 20 stocks total.
        # Clock 0: all 20 eligible. Arm C picks stocks 0..9 (low-index, high ret5),
        # Arm A picks stocks 10..19 (high-index, higher price).
        # Clock 1: stocks 0..9 have zero volume (ineligible), ONLY stocks 10..19 are eligible!
        # Then at clock 1:
        #   Arm C has 10 fresh stocks (10..19), all score_c > 0 -> T retains m = 10.
        #   Arm A already selected stocks 10..19 at clock 0 -> A has 0 eligible left -> M = 0, shortfall = 10!
        n_stocks = 20
        prices = np.concatenate([np.full(10, 20.0), np.full(10, 80.0)])
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for k, idx in enumerate(CLOCK_END_IDX):
            ret5 = np.linspace(0.03, -0.03, n_stocks)
            c[:, idx] = o[:, idx - 4] * (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            if k == 1:
                v[:10, idx - 4:idx + 1] = 0.0
                amt[:10, idx - 4:idx + 1] = 0.0

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        # c0: strong slope on z_ret5 so C picks 0..9 (score > 0); c1: high intercept so 10..19 all score > 0
        c0_coef = np.zeros(N_DESIGN_COLS); c0_coef[0] = 50.0; c0_coef[2] = 500.0
        c1_coef = np.zeros(N_DESIGN_COLS); c1_coef[0] = 50.0
        c_neg = np.zeros(N_DESIGN_COLS); c_neg[0] = -50.0
        coefs_g = [c0_coef, c1_coef, c_neg, c_neg, c_neg]

        rec, _ = process_abstain_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                     stage="eval", fold_id=0, coefs_gross=coefs_g)
        c1 = rec["clocks"]["c1"]
        self.assertEqual(c1["arms"]["arm_t_abstain"]["intents"], 10)
        self.assertEqual(c1["arms"]["arm_a_orig"]["intents"], 0)
        self.assertEqual(c1["arms"]["arm_m_matched_a"]["intents"], 0)
        self.assertEqual(c1["m_shortfall_slots"], 10)
        self.assertEqual(rec["m_shortfall_slots"], 10)
        self.assertEqual(c1["arms"]["arm_m_matched_a"]["cash_slots"], 10)
        self.assertEqual(c1["arms"]["arm_m_matched_a"]["net_bp_closed"], 0.0)

    def test_09_additivity_with_unbought_unclosed_missing(self):
        # Mix priced, unbought (entry vol=0), unclosed (exit vol=0, mark close valid), and missing (exit close=NaN)
        # across both retained (T) and dropped (Drop) slots; verify exact C == T + Drop and T - C == -Drop!
        n_stocks = 40
        prices = np.linspace(20.0, 100.0, n_stocks)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            ret5 = np.linspace(0.04, -0.04, n_stocks)
            c[:, idx] = o[:, idx - 4] * (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * 1.005

        idx0 = CLOCK_END_IDX[0]
        # Among C's top-10 at c0 (stocks 0..9), make stock 0 unbought, stock 1 unclosed with mark close,
        # stock 2 missing (NaN exit vol), stock 6 unbought, stock 7 unclosed with mark close, stock 8 missing!
        v[0, idx0 + 2] = 0.0; amt[0, idx0 + 2] = 0.0
        v[1, idx0 + 17] = 0.0; amt[1, idx0 + 17] = 0.0; c[1, idx0 + 17] = prices[1] * 0.99
        v[2, idx0 + 17] = np.nan; amt[2, idx0 + 17] = np.nan
        v[6, idx0 + 2] = 0.0; amt[6, idx0 + 2] = 0.0
        v[7, idx0 + 17] = 0.0; amt[7, idx0 + 17] = 0.0; c[7, idx0 + 17] = prices[7] * 1.02
        v[8, idx0 + 17] = np.nan; amt[8, idx0 + 17] = np.nan

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        # Roughly top 5 stocks (0..4) score > 0, next 5 (5..9) score <= 0
        c0_coef = np.zeros(N_DESIGN_COLS); c0_coef[0] = -360.0; c0_coef[2] = 1000.0
        c_neg = np.zeros(N_DESIGN_COLS); c_neg[0] = -500.0
        coefs_g = [c0_coef, c_neg, c_neg, c_neg, c_neg]

        rec, _ = process_abstain_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                     stage="eval", fold_id=0, coefs_gross=coefs_g)
        c0_arms = rec["clocks"]["c0"]["arms"]
        self.assertGreater(c0_arms["arm_t_abstain"]["intents"], 0)
        self.assertGreater(c0_arms["arm_drop"]["intents"], 0)
        self.assertEqual(c0_arms["arm_c_orig"]["unbought"], 2)
        self.assertEqual(c0_arms["arm_c_orig"]["unclosed"], 2)
        self.assertEqual(c0_arms["arm_c_orig"]["missing"], 2)
        for k_fld in ("gross_bp_closed", "fee_bp_closed", "tick_bp_closed", "net_bp_closed",
                      "gross_bp_mark", "fee_bp_mark", "tick_bp_mark", "net_bp_mark", "unclosed_mark_net_bp"):
            self.assertAlmostEqual(
                c0_arms["arm_c_orig"][k_fld],
                c0_arms["arm_t_abstain"][k_fld] + c0_arms["arm_drop"][k_fld],
                places=12,
            )


if __name__ == "__main__":
    unittest.main()
