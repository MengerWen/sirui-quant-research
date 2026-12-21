"""Synthetic unit tests & counterexamples for sirui-factor-1221 [clockresid] v11.

Covers:
1) Exact v8 fold signature and buy-side Arm B / C / A daily parity.
2) Ties & collinearity stability (constant price -> rank-1 control matrix; heavy tied prices).
3) Pure price confounding counterexample: raw Spearman high, partial Spearman ~ 0 (or NaN if exact).
4) Clock-intercept-only counterexample: zero cross-sectional dispersion -> partial/raw/Q5-Q1 NaN,
   delta_mse_dm == 0.0, mean bias exact.
5) Orthogonal cross-sectional signal: partial Spearman strongly > 0, Q5-Q1 gross strongly > 0,
   delta_mse_dm strongly < 0 (positive cs_r2_dm).
6) Full pre-dedup pool evaluation (confirming clock 1 evaluates ALL eligible stocks, NOT post-dedup),
   plus priced_only vs train_mark coverage conservation (no future pre-dropping).
7) Future poisoning & truncation causality invariance.
8) Non-security export and holdout cutoff guards.
"""
from __future__ import annotations

import json
import math
import re
import sys
import unittest
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "absorb"))

from absorb_core import TICK_CNY, spearman_corr  # noqa: E402
from clockresid_core import (  # noqa: E402
    evaluate_cross_section,
    flatten_clockresid_day,
    process_clockresid_day,
    summarize_clockresid_slice,
)
from leadlag_core import CLOCK_END_IDX, N_CLOCKS  # noqa: E402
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
        process_clockresid_day(f"2024-06-{d + 1:02d}", codes, o, h, l, c, v, amt, hist, rstate, stage="warmup")
    return hist


def _clone_hist(h: Rolling5mTurnoverHistory) -> Rolling5mTurnoverHistory:
    out = Rolling5mTurnoverHistory(window=h.window, min_valid=h.min_valid, initial_capacity=h.capacity)
    out.code_to_id = dict(h.code_to_id)
    out.buf = h.buf.copy()
    out.pos = h.pos
    out.days_seen = h.days_seen
    return out


class TestClockResidV11(unittest.TestCase):
    def test_01_v8_fold_sig_and_buy_bca_parity(self):
        rng = np.random.default_rng(111)
        n_stocks = 70
        prices = rng.uniform(5.0, 80.0, n_stocks)
        codes, _, _, _, _, _, _ = _make_day(n_stocks, prices=prices)
        th8 = _seed_turn_hist(codes, n_days=12)
        th11 = _clone_hist(th8)
        rs8 = ExpandingClockRidgeState()
        rs11 = ExpandingClockRidgeState()

        for d in range(15):
            _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
            for idx in CLOCK_END_IDX:
                c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.006, n_stocks))
                h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
                l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
                amt[:, idx - 4:idx + 1] = rng.uniform(8000.0, 15000.0, size=(n_stocks, 5))
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.0, 0.005, n_stocks))
            day = f"2024-07-{d + 1:02d}"
            process_minutetarget_day(day, codes, o, h, l, c, v, amt, th8, rs8, stage="train_only")
            process_clockresid_day(day, codes, o, h, l, c, v, amt, th11, rs11, stage="train_only")

        cg8, cn8, sig8 = rs8.fit_fold({"fold": 0, "train_days": 15})
        cg11, _, sig11 = rs11.fit_fold({"fold": 0, "train_days": 15})
        self.assertEqual(sig8["fold_signature_sha256"], sig11["fold_signature_sha256"])

        _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.006, n_stocks))
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            amt[:, idx - 4:idx + 1] = rng.uniform(8000.0, 15000.0, size=(n_stocks, 5))
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.0, 0.005, n_stocks))
        rec8, _ = process_minutetarget_day("2024-08-01", codes, o, h, l, c, v, amt, th8, rs8,
                                           stage="eval", fold_id=0, coefs_gross=cg8, coefs_net=cn8)
        rec11 = process_clockresid_day("2024-08-01", codes, o, h, l, c, v, amt, th11, rs11,
                                       stage="eval", fold_id=0, coefs_gross=cg11)
        assert rec11 is not None
        self.assertAlmostEqual(rec8["arms"]["arm_b_gross"]["gross_bp_closed"], rec11["v8_parity"]["arm_b_gross_bp_closed"], places=12)
        self.assertAlmostEqual(rec8["arms"]["arm_b_gross"]["net_bp_closed"], rec11["v8_parity"]["arm_b_net_bp_closed"], places=12)
        self.assertAlmostEqual(rec8["arms"]["arm_c_gross_minus_cost"]["net_bp_closed"], rec11["v8_parity"]["arm_c_net_bp_closed"], places=12)
        self.assertAlmostEqual(rec8["arms"]["arm_a_cost"]["net_bp_closed"], rec11["v8_parity"]["arm_a_net_bp_closed"], places=12)

    def test_02_ties_and_collinearity_stability(self):
        rng = np.random.default_rng(112)
        n = 200
        cr = np.arange(n, dtype=np.int32)
        # Case A: ALL prices identical -> z_cost == 0, z_cost^2 == 0 (rank-1 design matrix)
        x = rng.normal(0.0, 10.0, n)
        y = 0.8 * x + rng.normal(0.0, 5.0, n)
        cost_const = np.full(n, 20.0)
        res_const = evaluate_cross_section(x, y, cost_const, cr)
        self.assertEqual(res_const["partial_valid"], 1)
        self.assertAlmostEqual(res_const["partial_spearman"], res_const["raw_spearman"], places=10)

        # Case B: Massive tied prices (only 2 distinct prices -> rank-2 design matrix)
        cost_two = np.where(np.arange(n) < 100, 10.0, 40.0)
        res_two = evaluate_cross_section(x, y, cost_two, cr)
        self.assertEqual(res_two["partial_valid"], 1)
        self.assertTrue(math.isfinite(res_two["partial_spearman"]))

    def test_03_pure_price_confounding_neutralized(self):
        rng = np.random.default_rng(113)
        n = 500
        cr = np.arange(n, dtype=np.int32)
        prices = np.linspace(2.0, 100.0, n)
        cost = (2.0 * TICK_CNY / (prices + TICK_CNY)) * 1e4
        z_c = (np.arange(n, dtype=np.float64) + 0.5) / n - 0.5  # monotone with prices (anti-monotone with cost)

        # Case A: exact monotone function of price -> zero residual variance beyond cost -> partial_spearman is NaN!
        pred_exact = 25.0 * z_c
        y_conf = 50.0 * z_c + rng.normal(0.0, 5.0, n)
        res_ex = evaluate_cross_section(pred_exact, y_conf, cost, cr)
        self.assertGreater(res_ex["raw_spearman"], 0.85)
        self.assertEqual(res_ex["partial_valid"], 0)
        self.assertTrue(math.isnan(res_ex["partial_spearman"]))

        # Case B: linear + quadratic price confound + independent noise in pred -> raw Spearman high, partial ~ 0!
        pred_noisy_conf = 30.0 * z_c + 20.0 * (z_c ** 2) + rng.normal(0.0, 2.0, n)
        y_quad_conf = 60.0 * z_c + 40.0 * (z_c ** 2) + rng.normal(0.0, 8.0, n)
        res_nc = evaluate_cross_section(pred_noisy_conf, y_quad_conf, cost, cr)
        self.assertGreater(res_nc["raw_spearman"], 0.70)
        self.assertEqual(res_nc["partial_valid"], 1)
        self.assertLess(abs(res_nc["partial_spearman"]), 0.10)

    def test_04_clock_intercept_only_counterexample(self):
        rng = np.random.default_rng(114)
        n = 150
        cr = np.arange(n, dtype=np.int32)
        prices = rng.uniform(5.0, 80.0, n)
        cost = (2.0 * TICK_CNY / (prices + TICK_CNY)) * 1e4
        pred_const = np.full(n, -12.5)  # clock intercept only!
        y = rng.normal(-10.0, 25.0, n)

        res = evaluate_cross_section(pred_const, y, cost, cr)
        self.assertEqual(res["pred_degenerate"], 1)
        self.assertEqual(res["partial_valid"], 0)
        self.assertTrue(math.isnan(res["partial_spearman"]))
        self.assertTrue(math.isnan(res["raw_spearman"]))
        self.assertTrue(math.isnan(res["q5_minus_q1_gross_bp"]))
        # Demeaned MSE change vs zero forecast MUST be identically 0.0!
        self.assertAlmostEqual(res["delta_mse_dm_bp2"], 0.0, places=12)
        self.assertAlmostEqual(res["cs_r2_dm"], 0.0, places=12)
        # Mean bias exact
        self.assertAlmostEqual(res["mean_bias_bp"], -12.5 - float(np.mean(y)), places=10)

    def test_05_orthogonal_signal_positive_partial_q5q1_and_mse_reduction(self):
        rng = np.random.default_rng(115)
        n = 400
        cr = np.arange(n, dtype=np.int32)
        prices = rng.uniform(5.0, 100.0, n)
        cost = (2.0 * TICK_CNY / (prices + TICK_CNY)) * 1e4
        ortho_sig = rng.normal(0.0, 15.0, n)  # independent of price/cost!
        # Give realistic calibration: pred = +5 + ortho_sig, y = +5 + ortho_sig + noise(10)
        pred = 5.0 + ortho_sig
        y = 5.0 + ortho_sig + rng.normal(0.0, 10.0, n)

        res = evaluate_cross_section(pred, y, cost, cr)
        self.assertEqual(res["partial_valid"], 1)
        self.assertGreater(res["partial_spearman"], 0.70)
        self.assertGreater(res["q5_minus_q1_gross_bp"], 30.0)
        self.assertLess(res["delta_mse_dm_bp2"], -100.0)  # MSE reduced!
        self.assertGreater(res["cs_r2_dm"], 0.50)

    def test_06_full_pre_dedup_pool_and_coverage_conservation_and_sensitivity(self):
        # 40 stocks, all eligible across all 5 clocks. Verify:
        # 1) Clock 1 evaluates ALL 40 stocks (NOT 30 after arm dedup!).
        # 2) Coverage counts n_priced + n_unbought + n_unclosed + n_missing == n_elig.
        # 3) train_mark includes unbought (=0) and markable unclosed (exit_close), excludes missing!
        n_stocks = 40
        prices = np.linspace(10.0, 60.0, n_stocks)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            ret5 = np.linspace(-0.02, 0.02, n_stocks)
            o[:, idx - 4] = c[:, idx] / (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + 0.005 * np.sign(ret5))

        # At c0: 2 unbought, 3 unclosed (2 markable, 1 unmarkable NaN close), 1 missing
        idx0 = CLOCK_END_IDX[0]
        v[0:2, idx0 + 2] = 0.0; amt[0:2, idx0 + 2] = 0.0
        v[2:5, idx0 + 17] = 0.0; amt[2:5, idx0 + 17] = 0.0
        c[2:4, idx0 + 17] = prices[2:4] * 1.01
        c[4, idx0 + 17] = np.nan
        v[5, idx0 + 17] = np.nan

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        cg = [np.zeros(N_DESIGN_COLS) for _ in range(N_CLOCKS)]
        for k in range(N_CLOCKS):
            cg[k][2] = 50.0  # slope on z_ret5

        rec = process_clockresid_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                     stage="eval", fold_id=0, coefs_gross=cg)
        assert rec is not None
        c0 = rec["clocks"]["c0"]
        c1 = rec["clocks"]["c1"]
        self.assertEqual(c0["coverage"]["n_elig"], 40)
        self.assertEqual(c0["coverage"]["n_priced"], 34)
        self.assertEqual(c0["coverage"]["n_unbought"], 2)
        self.assertEqual(c0["coverage"]["n_unclosed"], 3)
        self.assertEqual(c0["coverage"]["n_unclosed_markable"], 2)
        self.assertEqual(c0["coverage"]["n_missing"], 1)
        self.assertEqual(c0["priced_only"]["n_eval"], 34)
        self.assertEqual(c0["train_mark"]["n_eval"], 38)  # 34 priced + 2 unbought + 2 markable unclosed
        self.assertEqual(c0["coverage"]["n_train_excluded"], 2)  # 1 missing + 1 unmarkable unclosed
        # Clock 1 MUST still evaluate ALL 40 stocks (pre-dedup full eligible pool!)
        self.assertEqual(c1["coverage"]["n_elig"], 40)
        self.assertEqual(c1["priced_only"]["n_eval"], 40)

        sl = summarize_clockresid_slice([rec])
        self.assertEqual(sl["coverage"]["n_elig_sum"], 200)
        self.assertEqual(sl["daily_ew5"]["priced_only"]["n_eval_total"], 194)

    def test_07_future_poisoning_and_truncation_causality(self):
        rng = np.random.default_rng(117)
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
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.0, 0.004, n_stocks))
            process_clockresid_day(f"2024-07-{d + 1:02d}", codes, o, h, l, c, v, amt, th1, rs1, stage="train_only")
        cg, _, _ = rs1.fit_fold({"fold": 0, "train_days": 12})

        _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.005, n_stocks))
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.0, 0.003, n_stocks))

        # Poison bars strictly after clock 0's exit bar (bar > 26) -> clock 0 metrics MUST be bit-for-bit identical!
        o_p, h_p, l_p, c_p, v_p, amt_p = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        o_p[:, 27:] *= 3.0; h_p[:, 27:] *= 3.0; l_p[:, 27:] *= 3.0; c_p[:, 27:] *= 3.0; amt_p[:, 27:] *= 5.0
        rec_c = process_clockresid_day("2024-08-01", codes, o, h, l, c, v, amt, _clone_hist(th1), ExpandingClockRidgeState(),
                                       stage="eval", fold_id=0, coefs_gross=cg)
        rec_p = process_clockresid_day("2024-08-01", codes, o_p, h_p, l_p, c_p, v_p, amt_p, _clone_hist(th1), ExpandingClockRidgeState(),
                                       stage="eval", fold_id=0, coefs_gross=cg)
        assert rec_c is not None and rec_p is not None
        self.assertEqual(rec_c["clocks"]["c0"], rec_p["clocks"]["c0"])

        # Poison bars strictly after clock 0's decision bar (bar > 9) -> clock 0 eligible pool & mean_pred MUST be identical!
        o_p2, h_p2, l_p2, c_p2, v_p2, amt_p2 = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        v_p2[:, 10:] = 0.0; amt_p2[:, 10:] = 0.0  # destroy all execution bars!
        rec_p2 = process_clockresid_day("2024-08-01", codes, o_p2, h_p2, l_p2, c_p2, v_p2, amt_p2, _clone_hist(th1), ExpandingClockRidgeState(),
                                        stage="eval", fold_id=0, coefs_gross=cg)
        assert rec_p2 is not None
        self.assertEqual(rec_c["clocks"]["c0"]["coverage"]["n_elig"], rec_p2["clocks"]["c0"]["coverage"]["n_elig"])
        self.assertAlmostEqual(rec_c["clocks"]["c0"]["train_mark"]["mean_pred_bp"],
                               rec_p2["clocks"]["c0"]["train_mark"]["mean_pred_bp"], places=12)

    def test_08_non_security_export_and_holdout_guard(self):
        codes, o, h, l, c, v, amt = _make_day(30, prices=25.0)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        cg = [np.zeros(N_DESIGN_COLS)] * N_CLOCKS

        with self.assertRaises(ValueError):
            process_clockresid_day("2025-10-08", codes, o, h, l, c, v, amt, th, rs,
                                   stage="eval", fold_id=0, coefs_gross=cg)
        rec = process_clockresid_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                     stage="eval", fold_id=0, coefs_gross=cg)
        assert rec is not None
        flat = flatten_clockresid_day(rec)
        sec_re = re.compile(r"\b[036]\d{5}\.(?:XSHE|XSHG)\b")
        self.assertIsNone(sec_re.search(json.dumps(rec)))
        self.assertIsNone(sec_re.search(json.dumps(flat)))


if __name__ == "__main__":
    unittest.main()
