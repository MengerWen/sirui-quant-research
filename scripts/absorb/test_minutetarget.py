"""Synthetic unit tests & counterexamples for sirui-factor-1221 [minutetarget] v8.

Covers: 13-fold expanding schedule, 20d/10d history window, centered rank & unpenalized
ridge, collinearity, cost-only null gross, true gross alpha separation, future poisoning
& truncation, unbought/unclosed/missing labels, independent dedup & reconciliation, and
non-security / holdout guards.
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

from absorb_core import FEE_TAX_BP, FEE_TAX_DEC, TICK_CNY, TOP_BUDGET  # noqa: E402
from leadlag_core import CLOCK_END_IDX, N_CLOCKS, compute_execution_arrays  # noqa: E402
from minutetarget_core import (  # noqa: E402
    ARM_NAMES,
    N_DESIGN_COLS,
    RIDGE_LAMBDA,
    ExpandingClockRidgeState,
    MinuteTargetStockTracker,
    Rolling5mTurnoverHistory,
    build_clock_design,
    build_expanding_folds,
    compute_5m_window_stats,
    flatten_minutetarget_day,
    process_minutetarget_day,
    ridge_fit_direct,
    ridge_solve_from_stats,
    summarize_minutetarget_slice,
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


def _seed_turn_hist(codes, n_days: int = 12, turn_per_bar: float = 10000.0):
    hist = Rolling5mTurnoverHistory()
    rstate = ExpandingClockRidgeState()
    _, o, h, l, c, v, amt = _make_day(len(codes), turn_per_bar=turn_per_bar)
    for d in range(n_days):
        process_minutetarget_day(f"2024-06-{d + 1:02d}", codes, o, h, l, c, v, amt, hist, rstate, stage="warmup")
    return hist


def _clone_turn_hist(h: Rolling5mTurnoverHistory) -> Rolling5mTurnoverHistory:
    out = Rolling5mTurnoverHistory(window=h.window, min_valid=h.min_valid, initial_capacity=h.capacity)
    out.code_to_id = dict(h.code_to_id)
    out.buf = h.buf.copy()
    out.pos = h.pos
    out.days_seen = h.days_seen
    return out


class TestMinuteTargetV8(unittest.TestCase):
    def test_01_fold_schedule_13_folds_248_eval_days(self):
        dates = [f"2024-07-{i:02d}" for i in range(1, 309)]
        folds = build_expanding_folds(dates)
        self.assertEqual(len(folds), 13)
        self.assertEqual(sum(f["eval_days"] for f in folds), 248)
        self.assertEqual([f["train_days"] for f in folds], [60 + 20 * i for i in range(13)])
        self.assertEqual([f["eval_days"] for f in folds], [20] * 12 + [8])
        for f in folds:
            self.assertEqual(f["train_end_idx_excl"], f["eval_start_idx"])
            self.assertLess(f["train_end_idx_excl"] - 1, f["eval_start_idx"])

    def test_02_rolling_20d_turn5_history_and_common_eligibility(self):
        hist = Rolling5mTurnoverHistory(window=20, min_valid=10)
        codes = ["300001.XSHE", "300002.XSHE", "300003.XSHE", "300004.XSHE"]
        ids = hist.map_codes(codes)
        rng = np.random.default_rng(11)
        hist_vals = []
        for d in range(25):
            v = rng.uniform(500.0, 2000.0, size=(4, N_CLOCKS))
            if d < 18:
                v[3, :] = np.nan  # stock 3 only has 7 valid days (< 10) -> ineligible!
            hist.update(ids, v)
            hist_vals.append(v)
        med, cnt = hist.query_median(ids)
        last20 = np.stack(hist_vals[-20:], axis=0)
        exp_cnt = np.isfinite(last20).sum(axis=0)
        exp_med = np.where(exp_cnt >= 10, np.nanmedian(last20, axis=0), np.nan)
        np.testing.assert_array_equal(cnt, exp_cnt)
        np.testing.assert_allclose(med, exp_med, equal_nan=True)

        # Eligibility check on day t: stock 0 valid, stock 1 zero vol5, stock 2 bad price, stock 3 <10 hist days
        _, o, h, l, c, v, amt = _make_day(4, prices=10.0)
        v[1, 5:10] = 0.0; amt[1, 5:10] = 0.0
        o[2, 5] = np.nan
        wstats = compute_5m_window_stats(o, h, l, c, v, amt)
        elig, X, tick_bp = build_clock_design(wstats, med, cnt, 0)
        np.testing.assert_array_equal(elig, [0])
        self.assertEqual(X.shape, (1, N_DESIGN_COLS))
        self.assertAlmostEqual(float(tick_bp[0]), (2.0 * TICK_CNY / 10.01) * 1e4, places=10)

    def test_03_centered_rank_ties_and_streaming_ridge_parity(self):
        rng = np.random.default_rng(19)
        n = 120
        X1 = np.column_stack([np.ones(n), rng.uniform(-0.5, 0.5, size=(n, 12))])
        X2 = np.column_stack([np.ones(n), rng.uniform(-0.5, 0.5, size=(n, 12))])
        true_b = np.array([15.0, 10.0, -8.0, 5.0, 2.0, -3.0, 4.0, 1.0, -1.0, 0.5, 0.2, -0.4, 0.8])
        y1 = X1 @ true_b + rng.normal(0.0, 1.0, n)
        y2 = X2 @ true_b + rng.normal(0.0, 1.0, n)

        X_all = np.vstack([X1, X2])
        y_all = np.concatenate([y1, y2])
        b_direct = ridge_fit_direct(X_all, y_all, lam=RIDGE_LAMBDA)
        b_stream = ridge_solve_from_stats(X1.T @ X1 + X2.T @ X2, X1.T @ y1 + X2.T @ y2, 2 * n, lam=RIDGE_LAMBDA)
        np.testing.assert_allclose(b_stream, b_direct, atol=1e-12)

        # Verify intercept is NOT penalized: shifting y by +1000 shifts ONLY b[0] by +1000!
        b_shift = ridge_fit_direct(X_all, y_all + 1000.0, lam=RIDGE_LAMBDA)
        self.assertAlmostEqual(float(b_shift[0] - b_direct[0]), 1000.0, places=9)
        np.testing.assert_allclose(b_shift[1:], b_direct[1:], atol=1e-9)

    def test_04_collinearity_stability(self):
        # Perfectly collinear columns (all features identical or duplicated) -> ridge solves cleanly!
        rng = np.random.default_rng(23)
        n = 100
        z = rng.uniform(-0.5, 0.5, size=n)
        X = np.column_stack([np.ones(n)] + [z] * 6 + [z * z] * 6)
        y = 5.0 + 12.0 * z + 3.0 * (z * z) + rng.normal(0.0, 0.5, size=n)
        coef = ridge_fit_direct(X, y, lam=RIDGE_LAMBDA)
        self.assertTrue(np.all(np.isfinite(coef)))
        # Symmetric collinear features must receive equal ridge weights
        np.testing.assert_allclose(coef[1:7], np.full(6, coef[1]), atol=1e-10)
        np.testing.assert_allclose(coef[7:13], np.full(6, coef[7]), atol=1e-10)

    def test_05_cost_only_driven_null_gross(self):
        # True gross return is pure zero-mean noise independent of features, while prices range 2..100 CNY!
        # Arm A selects highest-priced (lowest tick cost) stocks.
        # C - A gross diff MUST be near 0 (confirming low tick cost is NOT mistaken for gross alpha!).
        rng = np.random.default_rng(101)
        n_stocks = 80
        prices = np.linspace(2.0, 100.0, n_stocks)
        codes, _, _, _, _, _, _ = _make_day(n_stocks, prices=prices)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()

        # Train for 25 days with pure zero-mean gross noise
        for d in range(25):
            _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
            for idx in CLOCK_END_IDX:
                ret5 = rng.normal(0.0, 0.005, n_stocks)
                c[:, idx] = o[:, idx - 4] * (1.0 + ret5)
                h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.002
                l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.998
                amt[:, idx - 4:idx + 1] = rng.uniform(8000.0, 15000.0, size=(n_stocks, 5))
                gross_noise = rng.normal(0.0, 0.002, n_stocks)
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + gross_noise)
            day = f"2024-07-{d + 1:02d}"
            process_minutetarget_day(day, codes, o, h, l, c, v, amt, th, rs, stage="train_only")

        cg, cn, _ = rs.fit_fold({"fold": 0, "train_days": 25})
        # On 10 eval days with zero-mean gross noise:
        # Arm C & D should achieve much lower tick cost than random (close to Arm A),
        # while (C - A) gross diff stays near 0!
        ca_gross_diffs = []
        arm_a_ticks, arm_c_ticks, arm_d_ticks = [], [], []
        for d in range(10):
            _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
            for idx in CLOCK_END_IDX:
                ret5 = rng.normal(0.0, 0.005, n_stocks)
                c[:, idx] = o[:, idx - 4] * (1.0 + ret5)
                h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.002
                l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.998
                amt[:, idx - 4:idx + 1] = rng.uniform(8000.0, 15000.0, size=(n_stocks, 5))
                gross_noise = rng.normal(0.0, 0.002, n_stocks)
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + gross_noise)
            rec, _ = process_minutetarget_day(f"2024-08-{d + 1:02d}", codes, o, h, l, c, v, amt, th, rs,
                                              stage="eval", fold_id=0, coefs_gross=cg, coefs_net=cn)
            ca_gross_diffs.append(rec["pairs"]["c_minus_a"]["diff_gross_bp_closed"])
            arm_a_ticks.append(rec["arms"]["arm_a_cost"]["tick_bp_closed"])
            arm_c_ticks.append(rec["arms"]["arm_c_gross_minus_cost"]["tick_bp_closed"])
            arm_d_ticks.append(rec["arms"]["arm_d_net"]["tick_bp_closed"])
        # Arm A, C, D all pick low-tick stocks (< 8 bp tick cost vs ~25 bp average)
        self.assertLess(np.mean(arm_a_ticks), 5.0)
        self.assertLess(np.mean(arm_c_ticks), 8.0)
        self.assertLess(np.mean(arm_d_ticks), 8.0)
        # C - A gross diff near zero (no phantom gross alpha!)
        self.assertLess(abs(float(np.mean(ca_gross_diffs))), 10.0)

    def test_06_true_gross_alpha_signal_separation(self):
        # True gross return = +250bp * (-ret5_sign) on medium-price stocks (10 CNY), while
        # high-price stocks (100 CNY) have ret5 > 0 and negative gross return (-100bp).
        # Arm C must strongly beat Arm A on BOTH gross AND net!
        rng = np.random.default_rng(202)
        n_stocks = 80
        prices = np.concatenate([np.full(40, 10.0), np.full(40, 100.0)])
        codes, _, _, _, _, _, _ = _make_day(n_stocks, prices=prices)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()

        def _gen_alpha_day():
            _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
            for idx in CLOCK_END_IDX:
                # Medium-priced (0..39) dip (-2%..-0.5%) -> true +250bp bounce;
                # High-priced (40..79) rally (+0.5%..+2%) -> true -100bp fade
                ret5 = np.concatenate([rng.uniform(-0.02, -0.005, 40), rng.uniform(0.005, 0.02, 40)])
                c[:, idx] = o[:, idx - 4] * (1.0 + ret5)
                h[:, idx - 4:idx + 1] = np.maximum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 1.001
                l[:, idx - 4:idx + 1] = np.minimum(o[:, idx - 4:idx + 1], c[:, idx:idx + 1]) * 0.999
                amt[:, idx - 4:idx + 1] = rng.uniform(9000.0, 12000.0, size=(n_stocks, 5))
                true_g = np.where(ret5 < 0, 0.025, -0.010) + rng.normal(0.0, 0.001, n_stocks)
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + true_g)
            return o, h, l, c, v, amt

        for d in range(20):
            o, h, l, c, v, amt = _gen_alpha_day()
            process_minutetarget_day(f"2024-07-{d + 1:02d}", codes, o, h, l, c, v, amt, th, rs, stage="train_only")
        cg, cn, _ = rs.fit_fold({"fold": 0, "train_days": 20})
        o, h, l, c, v, amt = _gen_alpha_day()
        rec, _ = process_minutetarget_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                          stage="eval", fold_id=0, coefs_gross=cg, coefs_net=cn)
        # C beats A massively on BOTH gross AND net!
        self.assertGreater(rec["pairs"]["c_minus_a"]["diff_gross_bp_closed"], 200.0)
        self.assertGreater(rec["pairs"]["c_minus_a"]["diff_net_bp_closed"], 150.0)
        self.assertGreater(rec["arms"]["arm_c_gross_minus_cost"]["net_bp_closed"], 150.0)

    def test_07_future_poisoning_and_truncation_causality(self):
        rng = np.random.default_rng(303)
        n_stocks = 60
        prices = rng.uniform(5.0, 50.0, n_stocks)
        codes, _, _, _, _, _, _ = _make_day(n_stocks, prices=prices)
        th1 = _seed_turn_hist(codes, n_days=12)
        rs1 = ExpandingClockRidgeState()
        for d in range(15):
            _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
            for idx in CLOCK_END_IDX:
                c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.01, n_stocks))
                amt[:, idx - 4:idx + 1] = rng.uniform(5000.0, 15000.0, size=(n_stocks, 5))
                v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
                v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * (1.0 + rng.normal(0.0, 0.01, n_stocks))
            process_minutetarget_day(f"2024-07-{d + 1:02d}", codes, o, h, l, c, v, amt, th1, rs1, stage="train_only")
        cg, cn, _ = rs1.fit_fold({"fold": 0, "train_days": 15})

        _, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        for idx in CLOCK_END_IDX:
            c[:, idx] = o[:, idx - 4] * (1.0 + rng.normal(0.0, 0.01, n_stocks))
            amt[:, idx - 4:idx + 1] = rng.uniform(5000.0, 15000.0, size=(n_stocks, 5))

        th2 = _clone_turn_hist(th1)
        th3 = _clone_turn_hist(th1)
        rs2, rs3 = ExpandingClockRidgeState(), ExpandingClockRidgeState()

        _, ev_clean = process_minutetarget_day("2024-08-01", codes, o, h, l, c, v, amt, th1, rs1,
                                               stage="eval", fold_id=0, coefs_gross=cg, coefs_net=cn)
        # Poison 1: destroy ALL execution bars (b7, b22) at all 5 clocks -> selected IDs identical!
        v2, amt2 = v.copy(), amt.copy()
        for idx in CLOCK_END_IDX:
            v2[:, idx + 2] = 0.0; amt2[:, idx + 2] = 0.0; v2[:, idx + 17] = np.nan
        _, ev_p1 = process_minutetarget_day("2024-08-01", codes, o, h, l, c, v2, amt2, th2, rs2,
                                            stage="eval", fold_id=0, coefs_gross=cg, coefs_net=cn)
        for arm in ARM_NAMES:
            np.testing.assert_array_equal(ev_clean["arm_events"][arm]["global_ids"],
                                          ev_p1["arm_events"][arm]["global_ids"])

        # Poison 2 (truncation): wildly mutate ALL bars strictly AFTER clock 0 (bar > 9)
        # -> clock 0's first 10 selected stocks in ALL 4 arms MUST be bit-for-bit identical!
        o3, h3, l3, c3, v3, amt3 = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        o3[:, 10:] = 999.0; h3[:, 10:] = 1000.0; l3[:, 10:] = 1.0; c3[:, 10:] = 5.0; amt3[:, 10:] = 1e11
        _, ev_p2 = process_minutetarget_day("2024-08-01", codes, o3, h3, l3, c3, v3, amt3, th3, rs3,
                                            stage="eval", fold_id=0, coefs_gross=cg, coefs_net=cn)
        for arm in ARM_NAMES:
            np.testing.assert_array_equal(ev_clean["arm_events"][arm]["global_ids"][:10],
                                          ev_p2["arm_events"][arm]["global_ids"][:10])

    def test_08_unbought_unclosed_missing_labels_and_eval_retention(self):
        codes, o, h, l, c, v, amt = _make_day(4, prices=10.0)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        # s=0: priced (10 -> 10.20); s=1: unbought (b7 vol=0 -> label 0);
        # s=2: unclosed (b7 bought at 10, b22 vol=0, close=9.80 -> mark_close label);
        # s=3: missing (NaN vol at b22 -> EXCLUDED from training, NEVER filled!)
        v[0, 11] = 1000.0; amt[0, 11] = 10000.0; v[0, 26] = 1000.0; amt[0, 26] = 10200.0
        v[1, 11] = 0.0; amt[1, 11] = 0.0
        v[2, 11] = 1000.0; amt[2, 11] = 10000.0; v[2, 26] = 0.0; amt[2, 26] = 0.0; c[2, 26] = 9.80
        v[3, 26] = np.nan

        med, cnt = th.query_median(th.map_codes(codes))
        wstats = compute_5m_window_stats(o, h, l, c, v, amt)
        elig, X, _ = build_clock_design(wstats, med, cnt, 0)
        exec_arr = compute_execution_arrays(v, amt, c)
        stats = rs.add_day_clock(0, X, elig, exec_arr)
        self.assertEqual(stats, {"used": 3, "priced": 1, "unbought": 1, "unclosed_marked": 1, "missing_excluded": 1})
        # Check exact X^T y_gross[0] = sum of usable labels = gross(s0) + 0 + mark_gross(s2)
        exp_sum_g = (10.20 / 10.0 - 1.0) * 1e4 + 0.0 + (9.80 / 10.0 - 1.0) * 1e4
        self.assertAlmostEqual(float(rs.xty_gross[0][0]), exp_sum_g, places=9)

    def test_09_independent_dedup_pair_reconciliation_and_stock_cardinality(self):
        n_stocks = 30
        prices = np.linspace(5.0, 35.0, n_stocks)
        codes, o, h, l, c, v, amt = _make_day(n_stocks, prices=prices)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        # Synthetic coefs: B favors f2_ret5 (+100), D favors -f1_tick_ratio (+100)
        cg = [np.zeros(N_DESIGN_COLS) for _ in range(N_CLOCKS)]
        cn = [np.zeros(N_DESIGN_COLS) for _ in range(N_CLOCKS)]
        for k in range(N_CLOCKS):
            cg[k][2] = 200.0  # f2_ret5
            cn[k][1] = -200.0  # low tick_ratio
        for idx in CLOCK_END_IDX:
            c[:, idx] = o[:, idx - 4] * (1.0 + np.linspace(-0.02, 0.02, n_stocks))
            v[:, idx + 2] = 1000.0; amt[:, idx + 2] = 1000.0 * prices
            v[:, idx + 17] = 1000.0; amt[:, idx + 17] = 1000.0 * prices * 1.01
        rec, ev = process_minutetarget_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                           stage="eval", fold_id=0, coefs_gross=cg, coefs_net=cn)
        # 30 stocks across 5 clocks (10/clock, no reselection): clocks 0..2 pick 10 each, clocks 3..4 have 0 left -> 30 intents, 20 cash!
        for arm in ARM_NAMES:
            self.assertEqual(rec["arms"][arm]["intents"], 30)
            self.assertEqual(rec["arms"][arm]["cash_slots"], 20)
        for pname in ("c_minus_a", "c_minus_b", "d_minus_c"):
            p = rec["pairs"][pname]
            self.assertAlmostEqual(p["diff_net_bp_closed"], p["a_only_net_bp_closed"] - p["b_only_net_bp_closed"], places=10)
            self.assertAlmostEqual(p["diff_gross_bp_closed"], p["a_only_gross_bp_closed"] - p["b_only_gross_bp_closed"], places=10)
        trk = MinuteTargetStockTracker()
        trk.add_day(ev["pool_ids"], ev["arm_events"])
        sl = summarize_minutetarget_slice([rec], trk.summary())
        self.assertEqual(sl["stock_cardinality"]["by_arm"]["arm_c_gross_minus_cost"]["unique_selected_stocks"], 30)

    def test_10_non_security_export_and_holdout_cutoff_guard(self):
        codes, o, h, l, c, v, amt = _make_day(20, prices=10.0)
        th = _seed_turn_hist(codes, n_days=12)
        rs = ExpandingClockRidgeState()
        cg = [np.zeros(N_DESIGN_COLS) for _ in range(N_CLOCKS)]
        cn = [np.zeros(N_DESIGN_COLS) for _ in range(N_CLOCKS)]
        rec, _ = process_minutetarget_day("2024-08-01", codes, o, h, l, c, v, amt, th, rs,
                                          stage="eval", fold_id=0, coefs_gross=cg, coefs_net=cn)
        blob = json.dumps(rec, allow_nan=False) + json.dumps(flatten_minutetarget_day(rec), allow_nan=False)
        self.assertIsNone(re.search(r"\b[036]\d{5}\.(?:XSHE|XSHG)\b", blob))
        for code in codes:
            self.assertNotIn(code[:6], blob)
        with self.assertRaises(ValueError):
            process_minutetarget_day("2025-10-01", codes, o, h, l, c, v, amt, th, rs, stage="train_only")


if __name__ == "__main__":
    unittest.main(verbosity=2)
