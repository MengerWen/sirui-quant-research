"""Synthetic unit tests & counterexamples for sirui-factor-1221 [clockrisk] v12.

Covers:
1) Exact v11 daily parity (q5/q1 gross, q5_minus_q1_gross_bp, partial_spearman) and v8 fold sig parity.
2) Pure scale/volatility counterexample: Q5 has symmetric 2x scale vs Q1 (gross_diff==0,
   upside_diff == loss_diff > 0), and ex-ante cost stratification neutralizes price-driven scale!
3) Pure mean shift counterexample: Q5 = Q1 + 20 bp -> gross_diff==+20, loss_diff<0, upside_diff>0,
   exact conservation gross_diff == upside_diff - loss_diff both unstratified and stratified.
4) All-zero returns (zero_frac==1, cond_up/cond_down=None, zero crash) AND zero common support
   (disjoint cost strata -> strat_valid==0, stratified diffs=None, exact unmatched counts).
5) Missing / unbought / unclosed coverage across Q5 & Q1 in priced_only vs train_mark.
6) Extreme outlier values (+/- 5000 bp) conservation & exact pos_frac*cond_up == upside.
7) PM2 - AM3 daily contrast exact arithmetic & future poisoning causality invariance.
8) Non-security export and holdout cutoff guards.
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

from absorb_core import TICK_CNY  # noqa: E402
from clockresid_core import process_clockresid_day  # noqa: E402
from clockrisk_core import (  # noqa: E402
    evaluate_risk_cross_section,
    flatten_clockrisk_day,
    process_clockrisk_day,
    summarize_clockrisk_slice,
)
from leadlag_core import CLOCK_END_IDX, N_CLOCKS  # noqa: E402
from minutetarget_core import (  # noqa: E402
    N_DESIGN_COLS,
    ExpandingClockRidgeState,
    Rolling5mTurnoverHistory,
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
        process_clockrisk_day(f"2024-06-{d + 1:02d}", codes, o, h, l, c, v, amt, hist, rstate, stage="warmup")
    return hist


def _clone_hist(h: Rolling5mTurnoverHistory) -> Rolling5mTurnoverHistory:
    out = Rolling5mTurnoverHistory(window=h.window, min_valid=h.min_valid, initial_capacity=h.capacity)
    out.code_to_id = dict(h.code_to_id)
    out.buf = h.buf.copy()
    out.pos = h.pos
    out.days_seen = h.days_seen
    return out


class TestClockRiskV12(unittest.TestCase):
    def test_01_v11_daily_and_fold_sig_parity(self):
        rng = np.random.default_rng(121)
        n_stocks = 70
        prices = rng.uniform(5.0, 80.0, n_stocks)
        codes, _, _, _, _, _, _ = _make_day(n_stocks, prices=prices)
        th11 = _seed_turn_hist(codes, n_days=12)
        th12 = _clone_hist(th11)
        rs11 = ExpandingClockRidgeState()
        rs12 = ExpandingClockRidgeState()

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
            process_clockresid_day(day, codes, o, h, l, c, v, amt, th11, rs11, stage="train_only")
            process_clockrisk_day(day, codes, o, h, l, c, v, amt, th12, rs12, stage="train_only")

        cg11, _, sig11 = rs11.fit_fold({"fold": 0, "train_days": 15})
        cg12, _, sig12 = rs12.fit_fold({"fold": 0, "train_days": 15})
        self.assertEqual(sig11["fold_signature_sha256"], sig12["fold_signature_sha256"])

        _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.006, n_stocks))
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            amt[:, idx - 4:idx + 1] = rng.uniform(8000.0, 15000.0, size=(n_stocks, 5))
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.0, 0.005, n_stocks))
        r11 = process_clockresid_day("2024-08-01", codes, o, h, l, c, v, amt, th11, rs11,
                                     stage="eval", fold_id=0, coefs_gross=cg11)
        r12 = process_clockrisk_day("2024-08-01", codes, o, h, l, c, v, amt, th12, rs12,
                                    stage="eval", fold_id=0, coefs_gross=cg12)
        assert r11 is not None and r12 is not None
        for sp in ("priced_only", "train_mark"):
            for fld in ("partial_spearman", "raw_spearman", "q5_gross_bp", "q1_gross_bp", "q5_minus_q1_gross_bp"):
                self.assertAlmostEqual(r11["daily_ew5"][sp][fld], r12["daily_ew5"][sp][fld], places=12)

    def test_02_pure_scale_volatility_and_cost_stratified_neutralization(self):
        # 100 stocks across 5 equal cost strata (20/stratum):
        # Volatility depends ONLY on cost stratum s: stratum s has symmetric returns +/- (20*(s+1)) bp!
        # Let pred_g place 16 stocks of s=4 (high vol +/-100) + 4 stocks of s=0 (low vol +/-20) in Q5,
        # and 16 stocks of s=0 + 4 stocks of s=4 in Q1!
        # Unstratified: gross_diff == 0, upside_diff > 0, loss_diff > 0 (pure scale difference!).
        # Ex-ante cost-stratified: within EACH stratum Q5 and Q1 have identical symmetric returns ->
        # strat_loss_diff == 0.0, strat_upside_diff == 0.0, strat_gross_diff == 0.0!
        n = 100
        strata = np.repeat(np.arange(5, dtype=np.int8), 20)
        prices = np.repeat([100.0, 50.0, 25.0, 10.0, 4.0], 20)
        rt = (2.0 * TICK_CNY / (prices + TICK_CNY)) * 1e4
        w1 = (TICK_CNY / prices) * 1e4
        st = np.zeros(n, dtype=np.int8)
        cr = np.arange(n, dtype=np.int32)

        # Exact symmetric returns inside every block of 2 adjacent stocks: +vol, -vol
        vols = 20.0 * (strata.astype(np.float64) + 1.0)
        signs = np.where(np.arange(n) % 2 == 0, 1.0, -1.0)
        y = vols * signs

        # Build pred_g so Q1 (bottom 20) = s0[0:16] + s4[0:4], Q5 (top 20) = s4[4:20] + s0[16:20]
        pred = np.zeros(n, dtype=np.float64)
        pred[0:16] = -10.0      # s0 -> Q1 (16 stocks)
        pred[80:84] = -9.0      # s4 -> Q1 (4 stocks)
        pred[84:100] = 10.0     # s4 -> Q5 (16 stocks)
        pred[16:20] = 9.0       # s0 -> Q5 (4 stocks)
        pred[20:80] = np.linspace(-1.0, 1.0, 60)

        res = evaluate_risk_cross_section(pred, y, rt, w1, strata, st, cr)
        # Unstratified: pure symmetric scale -> gross_diff == 0, upside_diff == loss_diff == +24.0 bp!
        self.assertAlmostEqual(res["q5_minus_q1_gross_bp"], 0.0, places=10)
        self.assertAlmostEqual(res["q5_minus_q1_loss_bp"], 24.0, places=10)
        self.assertAlmostEqual(res["q5_minus_q1_upside_bp"], 24.0, places=10)
        # Stratified: common support = min(4,16) in s0 + min(16,4) in s4 = 8; diffs MUST be identically 0!
        self.assertEqual(res["strat_valid"], 1)
        self.assertEqual(res["strat_common_support_n"], 8)
        self.assertEqual(res["strat_unmatched_q5_n"], 12)
        self.assertEqual(res["strat_unmatched_q1_n"], 12)
        self.assertAlmostEqual(res["strat_loss_diff_bp"], 0.0, places=10)
        self.assertAlmostEqual(res["strat_upside_diff_bp"], 0.0, places=10)
        self.assertAlmostEqual(res["strat_gross_diff_bp"], 0.0, places=10)

    def test_03_pure_mean_shift_counterexample(self):
        n = 100
        strata = np.tile(np.arange(5, dtype=np.int8), 20)
        prices = np.tile([100.0, 50.0, 25.0, 10.0, 5.0], 20)
        rt = (2.0 * TICK_CNY / (prices + TICK_CNY)) * 1e4
        w1 = (TICK_CNY / prices) * 1e4
        st = np.zeros(n, dtype=np.int8)
        cr = np.arange(n, dtype=np.int32)

        pred = np.arange(n, dtype=np.float64)
        base_y = np.tile([-30.0, -10.0, 10.0, 30.0], 25)  # mean 0, identical across all strata & quintiles
        y = base_y.copy()
        y[80:100] += 20.0  # pure +20 bp mean shift on Q5!

        res = evaluate_risk_cross_section(pred, y, rt, w1, strata, st, cr)
        self.assertAlmostEqual(res["q5_minus_q1_gross_bp"], 20.0, places=10)
        self.assertLess(res["q5_minus_q1_loss_bp"], 0.0)   # Q5 has LESS downside loss!
        self.assertGreater(res["q5_minus_q1_upside_bp"], 0.0)
        self.assertAlmostEqual(res["q5_minus_q1_upside_bp"] - res["q5_minus_q1_loss_bp"], 20.0, places=10)
        # Perfect overlap across all 5 strata (common support = 20 / 20)
        self.assertEqual(res["strat_common_support_n"], 20)
        self.assertEqual(res["strat_unmatched_q5_n"], 0)
        self.assertAlmostEqual(res["strat_gross_diff_bp"], 20.0, places=10)
        self.assertAlmostEqual(res["strat_loss_diff_bp"], res["q5_minus_q1_loss_bp"], places=10)

    def test_04_all_zero_returns_and_zero_common_support(self):
        n = 50
        # Q1 = stratum 0 (idx 0..9), Q5 = stratum 4 (idx 40..49) -> ZERO common support!
        strata = np.repeat(np.arange(5, dtype=np.int8), 10)
        prices = np.repeat([100.0, 50.0, 25.0, 10.0, 5.0], 10)
        rt = (2.0 * TICK_CNY / (prices + TICK_CNY)) * 1e4
        w1 = (TICK_CNY / prices) * 1e4
        st = np.zeros(n, dtype=np.int8)
        cr = np.arange(n, dtype=np.int32)
        pred = np.arange(n, dtype=np.float64)
        y_zero = np.zeros(n, dtype=np.float64)

        res = evaluate_risk_cross_section(pred, y_zero, rt, w1, strata, st, cr)
        # All-zero returns: exact zero_frac=1.0, cond_up/cond_down None, 0 loss/upside/gross
        self.assertEqual(res["q5_zero_frac"], 1.0)
        self.assertEqual(res["q1_zero_frac"], 1.0)
        self.assertEqual(res["q5_pos_frac"], 0.0)
        self.assertEqual(res["q5_neg_frac"], 0.0)
        self.assertIsNone(res["q5_cond_up_bp"])
        self.assertIsNone(res["q5_cond_down_loss_bp"])
        self.assertEqual(res["q5_minus_q1_loss_bp"], 0.0)
        # Disjoint cost strata -> W == 0 -> strat_valid == 0 & ALL stratified diffs None!
        self.assertEqual(res["strat_valid"], 0)
        self.assertEqual(res["strat_common_support_n"], 0)
        self.assertEqual(res["strat_unmatched_q5_n"], 10)
        self.assertEqual(res["strat_unmatched_q1_n"], 10)
        self.assertIsNone(res["strat_loss_diff_bp"])
        self.assertIsNone(res["strat_upside_diff_bp"])
        self.assertIsNone(res["strat_gross_diff_bp"])

    def test_05_missing_unbought_unclosed_coverage(self):
        n_stocks = 50
        prices = np.linspace(10.0, 60.0, n_stocks)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            ret5 = np.linspace(-0.02, 0.02, n_stocks)  # stock 40..49 highest -> Q5; stock 0..9 -> Q1
            o[:, idx - 4] = c[:, idx] / (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + 0.004 * np.sign(ret5))

        idx0 = CLOCK_END_IDX[0]
        # In Q1 (0..9): 1 unbought, 1 unclosed; In Q5 (40..49): 2 unbought, 1 unclosed, 1 missing
        v[0, idx0 + 2] = 0.0; amt[0, idx0 + 2] = 0.0
        v[1, idx0 + 17] = 0.0; amt[1, idx0 + 17] = 0.0; c[1, idx0 + 17] = prices[1] * 0.98
        v[40:42, idx0 + 2] = 0.0; amt[40:42, idx0 + 2] = 0.0
        v[42, idx0 + 17] = 0.0; amt[42, idx0 + 17] = 0.0; c[42, idx0 + 17] = prices[42] * 1.02
        v[43, idx0 + 17] = np.nan

        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        cg = [np.zeros(N_DESIGN_COLS) for _ in range(N_CLOCKS)]
        for k in range(N_CLOCKS):
            cg[k][2] = 100.0
        rec = process_clockrisk_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                    stage="eval", fold_id=0, coefs_gross=cg)
        assert rec is not None
        c0_cov = rec["clocks"]["c0"]["coverage"]
        self.assertEqual(c0_cov["elig_q1_unbought"], 1)
        self.assertEqual(c0_cov["elig_q1_unclosed"], 1)
        self.assertEqual(c0_cov["elig_q5_unbought"], 2)
        self.assertEqual(c0_cov["elig_q5_unclosed"], 1)
        self.assertEqual(c0_cov["elig_q5_missing"], 1)
        self.assertEqual(rec["clocks"]["c0"]["priced_only"]["q5_unbought"], 0)
        self.assertGreater(rec["clocks"]["c0"]["train_mark"]["q5_unbought"], 0)

    def test_06_extreme_outliers_conservation(self):
        n = 50
        strata = np.tile(np.arange(5, dtype=np.int8), 10)
        prices = np.tile([80.0, 40.0, 20.0, 10.0, 5.0], 10)
        rt = (2.0 * TICK_CNY / (prices + TICK_CNY)) * 1e4
        w1 = (TICK_CNY / prices) * 1e4
        st = np.zeros(n, dtype=np.int8)
        cr = np.arange(n, dtype=np.int32)
        pred = np.arange(n, dtype=np.float64)
        y = np.zeros(n, dtype=np.float64)
        y[0] = -5000.0   # extreme -50% crash in Q1
        y[1] = 2500.0
        y[48] = 5000.0   # extreme +50% surge in Q5
        y[49] = -1000.0

        res = evaluate_risk_cross_section(pred, y, rt, w1, strata, st, cr)
        self.assertAlmostEqual(res["q5_minus_q1_gross_bp"], res["q5_minus_q1_upside_bp"] - res["q5_minus_q1_loss_bp"], places=9)
        self.assertAlmostEqual(res["strat_gross_diff_bp"], res["strat_upside_diff_bp"] - res["strat_loss_diff_bp"], places=9)
        self.assertAlmostEqual(res["q1_loss_bp"], 500.0, places=9)
        self.assertAlmostEqual(res["q5_loss_bp"], 100.0, places=9)
        self.assertAlmostEqual(res["q5_minus_q1_loss_bp"], -400.0, places=9)

    def test_07_pm2_minus_am3_and_future_poisoning(self):
        rng = np.random.default_rng(127)
        n_stocks = 50
        prices = rng.uniform(8.0, 60.0, n_stocks)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for k, idx in enumerate(CLOCK_END_IDX):
            ret5 = np.linspace(-0.02, 0.02, n_stocks)
            o[:, idx - 4] = c[:, idx] / (1.0 + ret5)
            h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
            l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            # Make PM clocks (c3, c4) have strong downside avoidance in Q5 vs AM clocks (c0..c2)
            r_out = np.where(ret5 < 0, -0.020 if k >= 3 else -0.005, 0.002)
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + r_out)

        th = _seed_turn_hist(codes, n_days=12)
        cg = [np.zeros(N_DESIGN_COLS) for _ in range(N_CLOCKS)]
        for k in range(N_CLOCKS):
            cg[k][2] = 50.0

        rec = process_clockrisk_day("2024-08-01", codes, o, h, l, c, v, amt, _clone_hist(th), ExpandingClockRidgeState(),
                                    stage="eval", fold_id=0, coefs_gross=cg)
        assert rec is not None
        am_loss = np.mean([rec["clocks"][f"c{k}"]["priced_only"]["q5_minus_q1_loss_bp"] for k in (0, 1, 2)])
        pm_loss = np.mean([rec["clocks"][f"c{k}"]["priced_only"]["q5_minus_q1_loss_bp"] for k in (3, 4)])
        self.assertAlmostEqual(rec["daily_pm2_minus_am3"]["priced_only"]["q5_minus_q1_loss_bp"], pm_loss - am_loss, places=10)
        self.assertLess(rec["daily_pm2_minus_am3"]["priced_only"]["q5_minus_q1_loss_bp"], -100.0)

        # Future poisoning strictly after clock 0 exit (bar > 26): clock 0 MUST be bit-for-bit identical!
        o_p, h_p, l_p, c_p, v_p, amt_p = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        o_p[:, 27:] *= 3.0; c_p[:, 27:] *= 3.0; amt_p[:, 27:] *= 5.0
        rec_p = process_clockrisk_day("2024-08-01", codes, o_p, h_p, l_p, c_p, v_p, amt_p, _clone_hist(th), ExpandingClockRidgeState(),
                                      stage="eval", fold_id=0, coefs_gross=cg)
        assert rec_p is not None
        self.assertEqual(rec["clocks"]["c0"], rec_p["clocks"]["c0"])

        sl = summarize_clockrisk_slice([rec])
        self.assertEqual(sl["n_days"], 1)

    def test_08_non_security_export_and_holdout_guard(self):
        codes, o, h, l, c, v, amt = _make_day(30, prices=25.0)
        th = _seed_turn_hist(codes, n_days=12)
        cg = [np.zeros(N_DESIGN_COLS)] * N_CLOCKS
        with self.assertRaises(ValueError):
            process_clockrisk_day("2025-10-08", codes, o, h, l, c, v, amt, th, ExpandingClockRidgeState(),
                                  stage="eval", fold_id=0, coefs_gross=cg)
        rec = process_clockrisk_day("2024-08-01", codes, o, h, l, c, v, amt, th, ExpandingClockRidgeState(),
                                    stage="eval", fold_id=0, coefs_gross=cg)
        assert rec is not None
        flat = flatten_clockrisk_day(rec)
        sec_re = re.compile(r"\b[036]\d{5}\.(?:XSHE|XSHG)\b")
        self.assertIsNone(sec_re.search(json.dumps(rec)))
        self.assertIsNone(sec_re.search(json.dumps(flat)))


if __name__ == "__main__":
    unittest.main()
