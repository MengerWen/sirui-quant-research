"""Synthetic unit tests & counterexamples for sirui-factor-1221 [sellforecast] v10.

Covers:
1) Exact v8 fold prefix signature and buy-side A/C parity.
2) Sell-first buy-back-later direction, sell_exec denominator, and gross-fee-tick==net identity.
3) Non-positive price (sell_vwap<=0.01, buy_vwap<=0), unsold, uncovered (mark close+0.01),
   missing, and -10% stress10 per uncovered slot + exact S == P + S_drop additivity.
4) Cross-clock dedup uses original S (dropped slots stay deduped), no rank-11 backfill,
   and independent Arm A dedup.
5) Strict zero threshold (+1e-12 retained, 0.0 / -1e-12 dropped) with unrounded float64 coefs.
6) Matched M shortfall when Arm A exhausted + exact uniform-sampling expectation U = (m_k/10)*S_k.
7) All-empty P edge case (zero intents, zero return, valid HAC5, original S score dist reported).
8) Future poisoning & truncation causality invariance.
9) Non-security export and holdout cutoff guards.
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

from absorb_core import FEE_TAX_BP, FEE_TAX_DEC, TICK_CNY, TOP_BUDGET  # noqa: E402
from leadlag_core import CLOCK_BUDGET, CLOCK_END_IDX, N_CLOCKS  # noqa: E402
from minutetarget_core import (  # noqa: E402
    N_DESIGN_COLS,
    ExpandingClockRidgeState,
    Rolling5mTurnoverHistory,
    process_minutetarget_day,
)
from sellforecast_core import (  # noqa: E402
    STRESS10_PER_UNCOVERED_BP,
    SellForecastStockTracker,
    compute_sell_execution_arrays,
    flatten_sellforecast_day,
    process_sellforecast_day,
    summarize_sellforecast_slice,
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
        process_sellforecast_day(f"2024-06-{d + 1:02d}", codes, o, h, l, c, v, amt, hist, rstate, stage="warmup")
    return hist


def _clone_hist(h: Rolling5mTurnoverHistory) -> Rolling5mTurnoverHistory:
    out = Rolling5mTurnoverHistory(window=h.window, min_valid=h.min_valid, initial_capacity=h.capacity)
    out.code_to_id = dict(h.code_to_id)
    out.buf = h.buf.copy()
    out.pos = h.pos
    out.days_seen = h.days_seen
    return out


class TestSellForecastV10(unittest.TestCase):
    def test_01_v8_fold_prefix_and_buy_ac_parity(self):
        rng = np.random.default_rng(107)
        n_stocks = 70
        prices = rng.uniform(5.0, 80.0, n_stocks)
        codes, _, _, _, _, _, _ = _make_day(n_stocks, prices=prices)
        th8 = _seed_turn_hist(codes, n_days=12)
        th10 = _clone_hist(th8)
        rs8 = ExpandingClockRidgeState()
        rs10 = ExpandingClockRidgeState()

        for d in range(15):
            _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
            for idx in CLOCK_END_IDX:
                c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.005, n_stocks))
                h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
                l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
                amt[:, idx - 4:idx + 1] = rng.uniform(8000.0, 15000.0, size=(n_stocks, 5))
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.0, 0.005, n_stocks))
            day = f"2024-07-{d + 1:02d}"
            process_minutetarget_day(day, codes, o, h, l, c, v, amt, th8, rs8, stage="train_only")
            process_sellforecast_day(day, codes, o, h, l, c, v, amt, th10, rs10, stage="train_only")

        cg8, cn8, sig8 = rs8.fit_fold({"fold": 0, "train_days": 15})
        cg10, _, sig10 = rs10.fit_fold({"fold": 0, "train_days": 15})
        self.assertEqual(sig8["fold_signature_sha256"], sig10["fold_signature_sha256"])

        _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.005, n_stocks))
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            amt[:, idx - 4:idx + 1] = rng.uniform(8000.0, 15000.0, size=(n_stocks, 5))
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.0, 0.005, n_stocks))
        rec8, _ = process_minutetarget_day("2024-08-01", codes, o, h, l, c, v, amt, th8, rs8,
                                           stage="eval", fold_id=0, coefs_gross=cg8, coefs_net=cn8)
        rec10, _ = process_sellforecast_day("2024-08-01", codes, o, h, l, c, v, amt, th10, rs10,
                                            stage="eval", fold_id=0, coefs_gross=cg10)
        self.assertAlmostEqual(rec8["arms"]["arm_c_gross_minus_cost"]["net_bp_closed"],
                               rec10["v8_buy_parity"]["buy_c_net_bp_closed"], places=12)
        self.assertAlmostEqual(rec8["arms"]["arm_a_cost"]["net_bp_closed"],
                               rec10["v8_buy_parity"]["buy_a_net_bp_closed"], places=12)

    def test_02_sell_direction_denominator_and_cost_identity(self):
        # Stock 0: sell_vwap = 10.00, buy_vwap = 9.80 (price drops 2% -> PROFIT for sell-first!)
        #   sell_exec = 9.99, buy_exec = 9.81
        #   gross = (10.00 - 9.80) / 10.00 = +200 bp
        #   net = ((9.99 - 9.81) / 9.99 - 0.00068) * 1e4 = (0.18 / 9.99 - 0.00068) * 1e4 = +173.38018018... bp
        # Stock 1: sell_vwap = 10.00, buy_vwap = 10.20 (price rises 2% -> LOSS for sell-first!)
        codes, o, h, l, c, v, amt = _make_day(2, prices=10.0)
        idx0 = CLOCK_END_IDX[0]
        v[0, idx0 + 2] = 1000.0; amt[0, idx0 + 2] = 10000.0
        v[0, idx0 + 17] = 1000.0; amt[0, idx0 + 17] = 9800.0
        v[1, idx0 + 2] = 1000.0; amt[1, idx0 + 2] = 10000.0
        v[1, idx0 + 17] = 1000.0; amt[1, idx0 + 17] = 10200.0

        ex = compute_sell_execution_arrays(v, amt, c)
        self.assertEqual(int(ex["status"][0, 0]), 0)
        self.assertEqual(int(ex["status"][1, 0]), 0)
        exp_g0 = (1.0 - 9.80 / 10.00) * 1e4
        exp_n0 = ((1.0 - 9.81 / 9.99) - FEE_TAX_DEC) * 1e4
        exp_tk0 = (0.01 * (10.00 + 9.80) / (10.00 * 9.99)) * 1e4
        self.assertAlmostEqual(float(ex["gross_c"][0, 0]), exp_g0, places=10)
        self.assertAlmostEqual(float(ex["fee_c"][0, 0]), FEE_TAX_BP, places=10)
        self.assertAlmostEqual(float(ex["tick_c"][0, 0]), exp_tk0, places=10)
        self.assertAlmostEqual(float(ex["net_c"][0, 0]), exp_n0, places=10)
        self.assertAlmostEqual(float(ex["gross_c"][0, 0] - ex["fee_c"][0, 0] - ex["tick_c"][0, 0]), exp_n0, places=10)
        # Stock 1 loses > 200 bp
        self.assertLess(float(ex["net_c"][1, 0]), -200.0)

    def test_03_zero_nonpositive_price_and_uncovered_stress10_and_additivity(self):
        # 20 stocks; inspect clock 0 statuses across top-10 of S (stocks 0..9):
        #  s0: priced (sell 20, buy 19.80)
        #  s1: unsold (e_vol=0, e_amt=0) -> status=1
        #  s2: uncovered (e_vol>0, x_vol=0, x_close=20.40) -> status=2, mark=(1-20.41/19.99-0.00068)*1e4, stress10=-1000/10=-100bp!
        #  s3: non-positive sell_exec (e_vol=1000, e_amt=10.0 -> sell_vwap=0.01 -> sell_exec=0.0!) -> status=4
        #  s4: non-positive buy_vwap (x_vol=1000, x_amt=0.0 -> buy_vwap=0.0) -> status=4
        #  s5: missing (x_vol=NaN) -> status=3
        #  s6: uncovered in dropped half -> verifies S == P + S_drop on stress10 too!
        n_stocks = 20
        prices = np.full(n_stocks, 20.0)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            ret5 = np.linspace(0.03, -0.03, n_stocks)
            o[:, idx - 4] = c[:, idx] / (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 20000.0
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 19800.0

        idx0 = CLOCK_END_IDX[0]
        v[1, idx0 + 2] = 0.0; amt[1, idx0 + 2] = 0.0
        v[2, idx0 + 17] = 0.0; amt[2, idx0 + 17] = 0.0; c[2, idx0 + 17] = 20.40
        v[3, idx0 + 2] = 1000.0; amt[3, idx0 + 2] = 10.0  # sell_vwap == 0.01 -> sell_exec == 0.0!
        v[4, idx0 + 17] = 1000.0; amt[4, idx0 + 17] = 0.0  # buy_vwap == 0.0!
        v[5, idx0 + 17] = np.nan; amt[5, idx0 + 17] = np.nan
        v[6, idx0 + 17] = 0.0; amt[6, idx0 + 17] = 0.0; c[6, idx0 + 17] = 20.20

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        # Note score_sell = -pred_g - cost! To make stocks 0..4 have score_sell > 0 and stocks 5..9 score_sell < 0,
        # give coef_gross negative slope on z_ret5 so -pred_g is high for stocks 0..4!
        # For n=20: z(stock 4) = (15.5)/20 - 0.5 = 0.275, z(stock 5) = 0.225.
        # Cost at p=20 is 6.8 + 200/20.01 = 16.795 bp.
        # Set pred_g = 233 - 1000 * z_ret5 -> -pred_g = 1000*z_ret5 - 233 -> score_sell = 1000*z_ret5 - 249.795:
        # stock 4 (z=0.275): +25.2 > 0; stock 5 (z=0.225): -24.8 < 0!
        c0_coef = np.zeros(N_DESIGN_COLS); c0_coef[0] = 233.0; c0_coef[2] = -1000.0
        c_pos_g = np.zeros(N_DESIGN_COLS); c_pos_g[0] = 500.0  # -pred_g = -500 -> all drop at c1..c4
        coefs_g = [c0_coef] + [c_pos_g] * (N_CLOCKS - 1)

        rec, _ = process_sellforecast_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                          stage="eval", fold_id=0, coefs_gross=coefs_g)
        p0 = rec["clocks"]["c0"]["arms"]["arm_p_pos"]
        s0 = rec["clocks"]["c0"]["arms"]["arm_s_full"]
        d0 = rec["clocks"]["c0"]["arms"]["arm_s_drop"]
        self.assertEqual(p0["intents"], 5)
        self.assertEqual(p0["priced"], 1)
        self.assertEqual(p0["unsold"], 1)
        self.assertEqual(p0["uncovered"], 1)
        self.assertEqual(p0["non_positive_price"], 2)
        self.assertEqual(p0["missing"], 0)
        self.assertEqual(d0["missing"], 1)
        self.assertEqual(d0["uncovered"], 1)
        # Stress10 penalty for 1 uncovered in clock budget 10 is -100.0 bp; on daily budget 50 is -20.0 bp!
        self.assertAlmostEqual(p0["stress10_penalty_bp"], -100.0, places=9)
        self.assertAlmostEqual(rec["arms"]["arm_p_pos"]["stress10_penalty_bp"], -20.0, places=9)
        self.assertAlmostEqual(s0["stress10_penalty_bp"], p0["stress10_penalty_bp"] + d0["stress10_penalty_bp"], places=9)
        # Uncovered mark contribution at c0 for stock 2 (close=20.40, buy_exec=20.41, sell_exec=19.99)
        exp_m2 = ((1.0 - 20.41 / 19.99) - FEE_TAX_DEC) * 1e4 / CLOCK_BUDGET
        self.assertAlmostEqual(p0["uncovered_mark_net_bp"], exp_m2, places=9)
        self.assertAlmostEqual(p0["net_bp_stress10_on_mark"], p0["net_bp_mark"] - 100.0, places=9)

    def test_04_cross_clock_dedup_uses_orig_s_and_no_backfill(self):
        n_stocks = 20
        prices = np.full(n_stocks, 50.0)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            ret5 = np.linspace(0.02, -0.02, n_stocks)
            o[:, idx - 4] = c[:, idx] / (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            if idx == CLOCK_END_IDX[1]:
                # stocks 0..9 drop 10% (+1000bp sell profit), stocks 10..19 drop 1% (+100bp sell profit)
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 50000.0
                v[:10, idx + 17] = 1000.0; amt[:10, idx + 17] = 45000.0
                v[10:, idx + 17] = 1000.0; amt[10:, idx + 17] = 49500.0

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        # c0: S selects 0..9, ALL score_sell < 0 -> P retains 0, Drop = 10
        c0_coef = np.zeros(N_DESIGN_COLS); c0_coef[0] = 50.0; c0_coef[2] = -10.0
        # c1: high negative pred_g (-50) -> score_sell > 0 for all remaining stocks (10..19 only!)
        c1_coef = np.zeros(N_DESIGN_COLS); c1_coef[0] = -50.0; c1_coef[2] = -10.0
        c_drop = np.zeros(N_DESIGN_COLS); c_drop[0] = 50.0
        coefs_g = [c0_coef, c1_coef, c_drop, c_drop, c_drop]

        rec, mem = process_sellforecast_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                            stage="eval", fold_id=0, coefs_gross=coefs_g)
        self.assertEqual(rec["clocks"]["c0"]["arms"]["arm_p_pos"]["intents"], 0)
        self.assertEqual(rec["clocks"]["c0"]["arms"]["arm_s_full"]["intents"], 10)
        self.assertEqual(rec["clocks"]["c1"]["arms"]["arm_p_pos"]["intents"], 10)
        # P at c1 must pick stocks 10..19 (~+100 bp sell gross, NOT +1000 bp!)
        self.assertAlmostEqual(rec["clocks"]["c1"]["arms"]["arm_p_pos"]["gross_bp_closed"], 100.0, delta=5.0)
        p_ids = set(mem["arm_events"]["arm_p_pos"]["global_ids"].tolist())
        d_ids = set(mem["arm_events"]["arm_s_drop"]["global_ids"].tolist())
        self.assertEqual(len(p_ids & d_ids), 0)

    def test_05_strict_zero_threshold_and_unrounded_coef(self):
        n_stocks = 60
        prices = np.full(n_stocks, 100.0)
        base_cost = FEE_TAX_BP + (2.0 * TICK_CNY / (100.0 + TICK_CNY)) * 1e4
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            ret5 = np.linspace(-0.01, 0.01, n_stocks)
            ret5[0], ret5[1], ret5[2] = 0.05, 0.04, 0.03
            o[:, idx - 4] = c[:, idx] / (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        z1 = (59.0 - 0.5) / 60.0 - 0.5
        slope = -6e-11  # -pred_g has slope +6e-11 -> step 1e-12 per rank!
        intercept = -(base_cost + slope * z1)  # Wait: -pred_g = -(intercept + slope*z1) = base_cost -> score_sell(s1)==0.0!
        coef_c0 = np.zeros(N_DESIGN_COLS)
        coef_c0[0] = -base_cost - slope * z1
        coef_c0[2] = slope
        coef_drop = np.zeros(N_DESIGN_COLS); coef_drop[0] = 100.0
        coefs_g = [coef_c0] + [coef_drop] * (N_CLOCKS - 1)

        rec, _ = process_sellforecast_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                          stage="eval", fold_id=0, coefs_gross=coefs_g)
        c0_sc = rec["clocks"]["c0"]["scores"]
        self.assertEqual(c0_sc["t_retained"], 1)
        self.assertEqual(c0_sc["drop_count"], 9)
        self.assertGreaterEqual(c0_sc["score_near_zero_1e6_cnt"], 3)

    def test_06_matched_m_shortfall_and_uniform_sampling_control(self):
        n_stocks = 20
        prices = np.concatenate([np.full(10, 20.0), np.full(10, 80.0)])
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for k, idx in enumerate(CLOCK_END_IDX):
            ret5 = np.linspace(0.03, -0.03, n_stocks)
            o[:, idx - 4] = c[:, idx] / (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            # At c0: top 3 of S (stocks 0..2) drop 3% (+300bp sell gross), stocks 3..9 drop 0%
            g_drop = np.zeros(n_stocks)
            if k == 0:
                g_drop[:3] = 0.03
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 - g_drop)
            if k == 1:
                v[:10, idx - 4:idx + 1] = 0.0; amt[:10, idx - 4:idx + 1] = 0.0

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        # c0: S selects 0..9, ONLY stocks 0..2 have score_sell > 0 (m_0 = 3)
        # z(2)=0.375, z(3)=0.325; cost(20)=16.795 -> -pred_g = 1000*z - 333.2 -> score_sell = 1000*z - 350
        c0_coef = np.zeros(N_DESIGN_COLS); c0_coef[0] = 333.2; c0_coef[2] = -1000.0
        # c1: stocks 10..19 all score_sell > 0 (m_1 = 10), while A already picked 10..19 at c0 -> M shortfall = 10!
        c1_coef = np.zeros(N_DESIGN_COLS); c1_coef[0] = -50.0
        c_drop = np.zeros(N_DESIGN_COLS); c_drop[0] = 50.0
        coefs_g = [c0_coef, c1_coef, c_drop, c_drop, c_drop]

        rec, _ = process_sellforecast_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                          stage="eval", fold_id=0, coefs_gross=coefs_g)
        c0 = rec["clocks"]["c0"]
        c1 = rec["clocks"]["c1"]
        self.assertEqual(c0["arms"]["arm_p_pos"]["intents"], 3)
        self.assertEqual(c0["arms"]["arm_m_matched_a"]["intents"], 3)
        self.assertEqual(c0["m_shortfall_slots"], 0)
        self.assertEqual(c1["arms"]["arm_p_pos"]["intents"], 10)
        self.assertEqual(c1["arms"]["arm_m_matched_a"]["intents"], 0)
        self.assertEqual(c1["m_shortfall_slots"], 10)
        # Uniform expectation at c0: (3/10) * S_c0_gross; since S_c0_gross = 90 bp and P_c0_gross = 90 bp,
        # U_c0_gross = 27 bp, so P - U = +63 bp!
        self.assertAlmostEqual(c0["uniform_s"]["gross_bp_closed"], 0.3 * c0["arms"]["arm_s_full"]["gross_bp_closed"], places=10)
        self.assertAlmostEqual(c0["p_minus_uniform"]["diff_gross_bp_closed"], 63.0, delta=0.5)
        # Daily uniform expectation equals exact mean across 5 clocks
        exp_day_u = np.mean([rec["clocks"][f"c{k}"]["uniform_s"]["net_bp_closed"] for k in range(N_CLOCKS)])
        self.assertAlmostEqual(rec["uniform_s"]["net_bp_closed"], exp_day_u, places=12)

    def test_07_all_empty_p_and_hac5_safety(self):
        n_stocks = 60
        prices = np.linspace(10.0, 50.0, n_stocks)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        c_drop = np.zeros(N_DESIGN_COLS); c_drop[0] = 50.0  # -pred_g = -50 -> all score_sell < 0
        coefs_g = [c_drop] * N_CLOCKS

        recs, s_list = [], []
        trk = SellForecastStockTracker()
        for d in range(8):
            rec, mem = process_sellforecast_day(f"2024-08-{d + 1:02d}", codes, o, h, l, c, v, amt, th, rs,
                                                stage="eval", fold_id=0, coefs_gross=coefs_g)
            recs.append(rec); s_list.append(mem["s_scores"])
            trk.add_day(mem["pool_ids"], mem["arm_events"])
        sl = summarize_sellforecast_slice(recs, trk.summary(), np.concatenate(s_list))
        sd = sl["sell_diagnostics"]
        self.assertTrue(sd["all_empty_p"])
        self.assertEqual(sd["p_retained_total"], 0)
        self.assertEqual(sd["empty_days_p"], 8)
        self.assertLess(sd["s_score_distribution_bp"]["max"], 0.0)
        self.assertEqual(sl["arms"]["arm_p_pos"]["hac5"]["net_bp_closed"]["mean"], 0.0)
        self.assertEqual(sl["uniform_control"]["uniform_s_hac5"]["net_bp_closed"]["mean"], 0.0)

    def test_08_future_poisoning_and_truncation_causality(self):
        rng = np.random.default_rng(505)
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
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(-0.002, 0.004, n_stocks))
            process_sellforecast_day(f"2024-07-{d + 1:02d}", codes, o, h, l, c, v, amt, th1, rs1, stage="train_only")
        cg, _, _ = rs1.fit_fold({"fold": 0, "train_days": 12})

        _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.005, n_stocks))
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.0, 0.003, n_stocks))

        o_p, h_p, l_p, c_p, v_p, amt_p = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        o_p[:, 10:] *= 4.0; h_p[:, 10:] *= 4.0; l_p[:, 10:] *= 4.0; c_p[:, 10:] *= 4.0; amt_p[:, 10:] *= 8.0

        rec_c, _ = process_sellforecast_day("2024-08-01", codes, o, h, l, c, v, amt, _clone_hist(th1), ExpandingClockRidgeState(),
                                            stage="eval", fold_id=0, coefs_gross=cg)
        rec_p, _ = process_sellforecast_day("2024-08-01", codes, o_p, h_p, l_p, c_p, v_p, amt_p, _clone_hist(th1), ExpandingClockRidgeState(),
                                            stage="eval", fold_id=0, coefs_gross=cg)
        self.assertEqual(rec_c["clocks"]["c0"]["scores"], rec_p["clocks"]["c0"]["scores"])
        self.assertEqual(rec_c["clocks"]["c0"]["arms"]["arm_p_pos"]["intents"],
                         rec_p["clocks"]["c0"]["arms"]["arm_p_pos"]["intents"])

    def test_09_non_security_export_and_holdout_guard(self):
        codes, o, h, l, c, v, amt = _make_day(30, prices=25.0)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        coefs_g = [np.zeros(N_DESIGN_COLS)] * N_CLOCKS

        with self.assertRaises(ValueError):
            process_sellforecast_day("2025-10-08", codes, o, h, l, c, v, amt, th, rs,
                                     stage="eval", fold_id=0, coefs_gross=coefs_g)
        rec, _ = process_sellforecast_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                          stage="eval", fold_id=0, coefs_gross=coefs_g)
        flat = flatten_sellforecast_day(rec)
        sec_re = re.compile(r"\b[036]\d{5}\.(?:XSHE|XSHG)\b")
        self.assertIsNone(sec_re.search(json.dumps(rec)))
        self.assertIsNone(sec_re.search(json.dumps(flat)))


if __name__ == "__main__":
    unittest.main()
