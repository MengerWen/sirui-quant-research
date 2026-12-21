"""Synthetic unit tests & causality counterexamples for sirui-factor-1221 [leadlag] v7.

Runnable locally by lead via `python scripts/absorb/test_leadlag.py` or `pytest`.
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

from absorb_core import CLOCK, FEE_TAX_BP, FEE_TAX_DEC, TICK_CNY, TOP_BUDGET  # noqa: E402
from leadlag_core import (  # noqa: E402
    CLOCK_BUDGET,
    CLOCK_END_IDX,
    CLOCK_LABELS,
    N_CLOCKS,
    LeadLagHistory,
    LeadLagStockTracker,
    compute_5m_returns,
    evaluate_leadlag_day,
    flatten_leadlag_day,
    freeze_leader_group,
    summarize_leadlag_slice,
)


def _make_day(n_stocks: int, price: float = 10.0, vol: float = 1000.0, turn_per_bar: float = 1000.0):
    codes = [f"{300000 + i:06d}.XSHE" for i in range(1, n_stocks + 1)]
    o = np.full((n_stocks, 240), price, dtype=np.float64)
    h = np.full((n_stocks, 240), price, dtype=np.float64)
    l = np.full((n_stocks, 240), price, dtype=np.float64)
    c = np.full((n_stocks, 240), price, dtype=np.float64)
    v = np.full((n_stocks, 240), vol, dtype=np.float64)
    amt = np.full((n_stocks, 240), turn_per_bar, dtype=np.float64)
    return codes, o, h, l, c, v, amt


def _clone_hist(h: LeadLagHistory) -> LeadLagHistory:
    out = LeadLagHistory(window=h.window, min_valid=h.min_valid, initial_capacity=h.capacity)
    out.code_to_id = dict(h.code_to_id)
    out.turn_buf = h.turn_buf.copy()
    out.turn_pos = h.turn_pos
    out.turn_days_seen = h.turn_days_seen
    out.stock_ret_buf = h.stock_ret_buf.copy()
    out.leader_ret_buf = h.leader_ret_buf.copy()
    out.reg_pos = h.reg_pos
    out.reg_days_seen = h.reg_days_seen
    return out


def _seed_two_stage(n_stocks: int, n_leaders: int, beta_vec: np.ndarray, *, n_s1: int = 12, n_s2: int = 15):
    """Seed strictly causal Stage 1 (turnover) + Stage 2 (frozen-leader regression pairs)."""
    rng = np.random.default_rng(77)
    hist = LeadLagHistory()
    codes, o, h, l, c, v, amt = _make_day(n_stocks, turn_per_bar=1000.0)
    # Stocks 0..n_leaders-1 have 10x daily turnover -> deterministic leader group
    amt[:n_leaders, :] = 10000.0
    for d in range(n_s1):
        evaluate_leadlag_day(f"2024-05-{d + 1:02d}", codes, o, h, l, c, v, amt, hist, stage="warmup_stage1")
    for d in range(n_s2):
        od, hd, ld, cd, vd, amtd = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        for k, c_idx in enumerate(CLOCK_END_IDX):
            rl = float(rng.uniform(-0.02, 0.02))
            if abs(rl) < 0.002:
                rl = 0.01
            od[:n_leaders, c_idx - 4] = 10.0
            cd[:n_leaders, c_idx] = 10.0 * (1.0 + rl)
            # Candidates follow alpha + beta_i * rl
            for s in range(n_leaders, n_stocks):
                alpha_s = 0.001 * ((s % 5) - 2)
                od[s, c_idx - 4] = 10.0
                cd[s, c_idx] = 10.0 * (1.0 + alpha_s + beta_vec[s] * rl)
        evaluate_leadlag_day(f"2024-06-{d + 1:02d}", codes, od, hd, ld, cd, vd, amtd, hist, stage="warmup_stage2")
    return hist, codes


class TestLeadLagV7(unittest.TestCase):
    def test_01_five_clocks_and_5m_return_boundaries(self):
        self.assertEqual(CLOCK_LABELS, ("09:40", "10:10", "10:40", "13:10", "13:40"))
        self.assertEqual(len(CLOCK_END_IDX), N_CLOCKS)
        for idx in CLOCK_END_IDX:
            # First bar of 5m window (idx-4) never touches 09:31 (idx 0) or crosses lunch
            if idx < 120:
                self.assertGreaterEqual(idx - 4, 1)
                self.assertLessEqual(idx + 17, 119)
            else:
                self.assertGreaterEqual(idx - 4, 120)
                self.assertLessEqual(idx + 17, 236)
        # Verify exact 5m first-open to last-close return formula
        _, o, _, _, c, _, _ = _make_day(2, price=10.0)
        o[0, 5] = 10.0  # 09:36 open
        c[0, 9] = 10.5  # 09:40 close
        r = compute_5m_returns(o, c)
        self.assertAlmostEqual(r[0, 0], 0.05, places=12)
        self.assertAlmostEqual(r[1, 0], 0.0, places=12)

    def test_02_leader_group_strictly_prior_not_same_day(self):
        # 20 stocks: stocks 0..1 are high-turnover leaders in Stage 1 & 2.
        # On Dev day, poison stocks 10..19 with 1e12 full-day turnover -> MUST NOT enter day d's leader group!
        betas = np.ones(20, dtype=np.float64)
        hist, codes = _seed_two_stage(20, 2, betas)
        _, o, h, l, c, v, amt = _make_day(20, turn_per_bar=1000.0)
        amt[10:, :] = 1e9  # massive SAME-DAY turnover on candidates!
        # Make historical leaders (0..1) rise +2% at 09:40, while poisoned candidates (10..19) drop -5%
        o[:2, 5] = 10.0; c[:2, 9] = 10.2
        o[10:, 5] = 10.0; c[10:, 9] = 9.5
        rec, _ = evaluate_leadlag_day("2024-07-01", codes, o, h, l, c, v, amt, hist, stage="dev")
        # If same-day turnover had leaked into L(d), leader_ret5 would be -5% (untriggered)!
        self.assertEqual(rec["leader_count"], 2)
        self.assertAlmostEqual(rec["clocks"]["c0"]["leader_ret5"], 0.02, places=12)
        self.assertEqual(rec["clocks"]["c0"]["triggered"], 1)

        # Also verify historical days use each day's OWN frozen leader group (not current day's)!
        hist2 = LeadLagHistory()
        codes2, o2, h2, l2, c2, v2, amt2 = _make_day(20, turn_per_bar=1000.0)
        # Days 1..15 (stage1): stocks 0..1 are leaders
        amt_a = amt2.copy(); amt_a[:2, :] = 10000.0
        for d in range(15):
            evaluate_leadlag_day(f"2024-05-{d + 1:02d}", codes2, o2, h2, l2, c2, v2, amt_a, hist2, stage="warmup_stage1")
        # Stage 2 day 1 (2024-06-01): stocks 0..1 are STILL frozen leaders (from T-1).
        # Give stocks 0..1 ret=+3%, stocks 2..3 ret=-4% AND give stocks 2..3 huge turnover on 2024-06-01.
        o_s2 = o2.copy(); c_s2 = c2.copy(); amt_s2 = amt2.copy(); amt_s2[2:4, :] = 50000.0
        o_s2[:2, 5] = 10.0; c_s2[:2, 9] = 10.3
        o_s2[2:4, 5] = 10.0; c_s2[2:4, 9] = 9.6
        evaluate_leadlag_day("2024-06-01", codes2, o_s2, h2, l2, c_s2, v2, amt_s2, hist2, stage="warmup_stage2")
        # Stored leader_ret_buf[0, 0] MUST be +0.03 (from 0..1), NOT -0.04 (from 2..3)!
        self.assertAlmostEqual(float(hist2.leader_ret_buf[0, 0]), 0.03, places=12)

    def test_03_ols_slope_with_intercept_and_variance_degeneracy(self):
        hist = LeadLagHistory()
        codes = ["300001.XSHE", "300002.XSHE"]
        ids = hist.map_codes(codes)
        xs = np.linspace(-0.02, 0.03, 15)
        # Clock 0: non-zero variance, y0 = 0.005 + 1.75 * x; y1 = -0.003 - 0.5 * x
        # Clock 1: CONSTANT leader return x = 0.01 (variance degeneracy -> beta MUST be NaN!)
        for x in xs:
            lr = np.array([x, 0.01, np.nan, x, x])
            sr = np.array([
                [0.005 + 1.75 * x, 0.02, 0.01, 0.01, 0.01],
                [-0.003 - 0.50 * x, 0.02, 0.01, 0.01, 0.01],
            ])
            hist.update_regression_pairs(ids, sr, lr)
        betas, cnt, degen = hist.query_ols_betas(ids)
        self.assertAlmostEqual(float(betas[0, 0]), 1.75, places=11)
        self.assertAlmostEqual(float(betas[1, 0]), -0.50, places=11)
        self.assertEqual(int(cnt[0, 0]), 15)
        # Clock 1 is variance-degenerate -> NaN and flagged!
        self.assertTrue(np.isnan(betas[0, 1]))
        self.assertTrue(bool(degen[0, 1]))
        # Clock 2 has 0 valid pairs -> NaN and NOT flagged as variance-degenerate
        self.assertTrue(np.isnan(betas[0, 2]))
        self.assertFalse(bool(degen[0, 2]))

    def test_04_cold_start_denominator_and_untriggered_clocks(self):
        # Empty history (cold start): 0 leaders, 0 qualified candidates, 50 cash slots, day retained!
        hist = LeadLagHistory()
        codes, o, h, l, c, v, amt = _make_day(20)
        rec, ev = evaluate_leadlag_day("2024-07-01", codes, o, h, l, c, v, amt, hist, stage="dev")
        self.assertEqual(rec["cold_start_limited"], 1)
        self.assertEqual(rec["zero_trigger_day"], 1)
        self.assertEqual(rec["arms"]["arm_a_reversal"]["intents"], 0)
        self.assertEqual(rec["arms"]["arm_a_reversal"]["cash_slots"], TOP_BUDGET)
        self.assertEqual(rec["arms"]["arm_b_leadlag"]["intents"], 0)
        self.assertEqual(rec["arms"]["arm_b_leadlag"]["cash_slots"], TOP_BUDGET)

        # Warm history, but R_L <= 0 at ALL 5 clocks -> MUST NOT trigger (0 intents, 50 cash)
        hist2, codes2 = _seed_two_stage(30, 3, np.ones(30))
        _, o2, h2, l2, c2, v2, amt2 = _make_day(30)
        for idx in CLOCK_END_IDX:
            o2[:3, idx - 4] = 10.0
            c2[:3, idx] = 9.90  # negative leader return (-1%)
        rec2, ev2 = evaluate_leadlag_day("2024-07-02", codes2, o2, h2, l2, c2, v2, amt2, hist2, stage="dev")
        self.assertEqual(rec2["triggered_clocks"], 0)
        self.assertEqual(rec2["arms"]["arm_b_leadlag"]["cash_slots"], TOP_BUDGET)
        trk = LeadLagStockTracker()
        trk.add_day(ev["pool_ids"], ev["arm_events"])
        trk.add_day(ev2["pool_ids"], ev2["arm_events"])
        sl = summarize_leadlag_slice([rec, rec2], trk.summary())
        self.assertEqual(sl["n_days"], 2)
        self.assertEqual(sl["global_denominators"]["cold_start_limited_days"], 1)
        self.assertEqual(sl["global_denominators"]["zero_trigger_days"], 2)

    def test_05_independent_per_arm_dedup_and_no_cross_clock_rollover(self):
        # 25 stocks: 3 leaders (0..2), 22 candidates (3..24).
        # Candidates 3..12 have high beta=3.0; candidates 13..24 have beta=0.0.
        beta_vec = np.zeros(25, dtype=np.float64)
        beta_vec[3:13] = 3.0
        hist, codes = _seed_two_stage(25, 3, beta_vec)
        _, o, h, l, c, v, amt = _make_day(25)
        # Clock 0 (09:40): leaders +2%. Candidates 13..22 drop -1% (Arm A picks 13..22);
        #   Candidates 3..12 stay 0% (beta*R_L - ret5 = +6% -> Arm B picks 3..12!).
        # Clock 1 (10:10): leaders +2%. NOW candidates 3..12 drop -2% and 13..22 stay 0%!
        #   Because per-arm dedup is INDEPENDENT:
        #   - Arm A has NOT selected 3..12 yet -> Arm A CAN pick 3..12 at Clock 1!
        #   - Arm B ALREADY selected 3..12 at Clock 0 -> Arm B MUST exclude 3..12 (dup_excluded_b=10)
        #     and pick from remaining 13..24!
        # Clocks 2..4: leaders -1% (untriggered -> cash, no rollover!)
        o[:3, 5] = 10.0; c[:3, 9] = 10.20
        o[13:23, 5] = 10.0; c[13:23, 9] = 9.90
        o[:3, 35] = 10.0; c[:3, 39] = 10.20
        o[3:13, 35] = 10.0; c[3:13, 39] = 9.80
        for idx in CLOCK_END_IDX[2:]:
            o[:3, idx - 4] = 10.0; c[:3, idx] = 9.90

        rec, _ = evaluate_leadlag_day("2024-07-01", codes, o, h, l, c, v, amt, hist, stage="dev")
        self.assertEqual(rec["clocks"]["c0"]["arm_a_reversal"]["intents"], 10)
        self.assertEqual(rec["clocks"]["c0"]["arm_b_leadlag"]["intents"], 10)
        self.assertEqual(rec["clocks"]["c0"]["pair_b_minus_a"]["common_trade_count"], 0)
        # At clock 1, each arm excludes its OWN 10 previously selected stocks (out of 22 qualified)
        self.assertEqual(rec["clocks"]["c1"]["dup_excluded_a"], 10)
        self.assertEqual(rec["clocks"]["c1"]["dup_excluded_b"], 10)
        self.assertEqual(rec["clocks"]["c1"]["arm_a_reversal"]["intents"], 10)
        self.assertEqual(rec["clocks"]["c1"]["arm_b_leadlag"]["intents"], 10)
        # Total intents = 20, cash = 30 (clocks 2..4 untriggered -> no rollover)
        self.assertEqual(rec["arms"]["arm_a_reversal"]["intents"], 20)
        self.assertEqual(rec["arms"]["arm_a_reversal"]["cash_slots"], 30)
        self.assertEqual(rec["arms"]["arm_b_leadlag"]["intents"], 20)
        self.assertEqual(rec["arms"]["arm_b_leadlag"]["cash_slots"], 30)

    def test_06_arm_b_beats_arm_a_when_beta_catchup_holds(self):
        beta_vec = np.zeros(25, dtype=np.float64)
        beta_vec[3:13] = 3.0   # high-beta laggards that catch up (+5% at exit)
        beta_vec[13:25] = 0.0  # low-beta losers that keep falling (-5% at exit)
        hist, codes = _seed_two_stage(25, 3, beta_vec)
        _, o, h, l, c, v, amt = _make_day(25)
        # Trigger clock 0 only (leaders +2%)
        o[:3, 5] = 10.0; c[:3, 9] = 10.20
        o[13:23, 5] = 10.0; c[13:23, 9] = 9.90  # -1% -> Arm A picks 13..22
        o[3:13, 5] = 10.0; c[3:13, 9] = 10.00   # 0%, beta*R_L = +6% -> Arm B picks 3..12
        # Exit at bar 26 (09:57): 3..12 rise to 10.50 (+500bp), 13..22 fall to 9.50 (-500bp)
        v[3:13, 11] = 1000.0; amt[3:13, 11] = 10000.0
        v[3:13, 26] = 1000.0; amt[3:13, 26] = 10500.0
        v[13:23, 11] = 1000.0; amt[13:23, 11] = 10000.0
        v[13:23, 26] = 1000.0; amt[13:23, 26] = 9500.0
        for idx in CLOCK_END_IDX[1:]:
            o[:3, idx - 4] = 10.0; c[:3, idx] = 9.90

        rec, _ = evaluate_leadlag_day("2024-07-01", codes, o, h, l, c, v, amt, hist, stage="dev")
        p = rec["pair_b_minus_a"]
        self.assertEqual(p["common_trade_count"], 0)
        self.assertEqual(p["b_only_trade_count"], 10)
        self.assertEqual(p["a_only_trade_count"], 10)
        # 10 slots x (+500 - (-500))bp / 50 = ~+200bp B - A advantage
        self.assertGreater(p["diff_net_bp_closed"], 195.0)
        self.assertAlmostEqual(p["diff_net_bp_closed"], p["b_only_net_bp_closed"] - p["a_only_net_bp_closed"], places=11)

    def test_07_truncation_and_future_poisoning_causality(self):
        rng = np.random.default_rng(314)
        beta_vec = rng.uniform(0.2, 2.5, size=40)
        hist1, codes = _seed_two_stage(40, 4, beta_vec)
        hist2 = _clone_hist(hist1)
        hist3 = _clone_hist(hist1)
        _, o, h, l, c, v, amt = _make_day(40)
        for idx in CLOCK_END_IDX:
            o[:4, idx - 4] = 10.0; c[:4, idx] = 10.15
            o[4:, idx - 4] = 10.0; c[4:, idx] = 10.0 * (1.0 + rng.normal(0.0, 0.01, size=36))

        rec_clean, ev_clean = evaluate_leadlag_day("2024-07-01", codes, o, h, l, c, v, amt, hist1, stage="dev")

        # Poison 1: destroy ALL execution bars (b7, b22) at all 5 clocks -> selected IDs MUST stay identical!
        v2, amt2 = v.copy(), amt.copy()
        for idx in CLOCK_END_IDX:
            v2[:, idx + 2] = 0.0; amt2[:, idx + 2] = 0.0
            v2[:, idx + 17] = np.nan
        _, ev_p2 = evaluate_leadlag_day("2024-07-01", codes, o, h, l, c, v2, amt2, hist2, stage="dev")
        for arm in ("arm_a_reversal", "arm_b_leadlag"):
            np.testing.assert_array_equal(ev_clean["arm_events"][arm]["global_ids"],
                                          ev_p2["arm_events"][arm]["global_ids"])

        # Poison 2: wildly mutate ALL bars strictly AFTER clock 0 ends (bar > 9) -> clock 0's R_L, qualified pool,
        # and first 10 selected stocks in BOTH arms MUST be bit-for-bit identical!
        o3, h3, l3, c3, v3, amt3 = o.copy(), h.copy(), l.copy(), c.copy(), v.copy(), amt.copy()
        o3[:, 10:] = 99.0; c3[:, 10:] = 1.0; amt3[:, 10:] = 1e11
        rec_p3, ev_p3 = evaluate_leadlag_day("2024-07-01", codes, o3, h3, l3, c3, v3, amt3, hist3, stage="dev")
        self.assertAlmostEqual(rec_clean["clocks"]["c0"]["leader_ret5"], rec_p3["clocks"]["c0"]["leader_ret5"], places=12)
        self.assertEqual(rec_clean["clocks"]["c0"]["qualified_pool"], rec_p3["clocks"]["c0"]["qualified_pool"])
        for arm in ("arm_a_reversal", "arm_b_leadlag"):
            np.testing.assert_array_equal(ev_clean["arm_events"][arm]["global_ids"][:10],
                                          ev_p3["arm_events"][arm]["global_ids"][:10])

    def test_08_cost_decomposition_unbought_unclosed_and_breakeven(self):
        # 5 stocks: 1 leader (0), 4 candidates (1..4) -> all 4 selected at clock 0
        beta_vec = np.array([1.0, 2.0, 2.0, 2.0, 2.0])
        hist, codes = _seed_two_stage(5, 1, beta_vec)
        _, o, h, l, c, v, amt = _make_day(5)
        o[0, 5] = 10.0; c[0, 9] = 10.20
        for idx in CLOCK_END_IDX[1:]:
            o[0, idx - 4] = 10.0; c[0, idx] = 9.90
        # s=1: priced (10.00 -> 10.20)
        v[1, 11] = 1000.0; amt[1, 11] = 10000.0
        v[1, 26] = 1000.0; amt[1, 26] = 10200.0
        # s=2: unbought (b7 vol=0)
        v[2, 11] = 0.0; amt[2, 11] = 0.0
        # s=3: unclosed (b7 bought at 10.00, b22 vol=0, close=9.80)
        v[3, 11] = 1000.0; amt[3, 11] = 10000.0
        v[3, 26] = 0.0; amt[3, 26] = 0.0; c[3, 26] = 9.80
        # s=4: missing (NaN vol at b22)
        v[4, 26] = np.nan

        rec, _ = evaluate_leadlag_day("2024-07-01", codes, o, h, l, c, v, amt, hist, stage="dev")
        b = rec["arms"]["arm_b_leadlag"]
        self.assertEqual((b["intents"], b["cash_slots"], b["priced"], b["unbought"], b["unclosed"], b["missing"]),
                         (4, 46, 1, 1, 1, 1))
        g1 = (10.20 / 10.00 - 1.0) * 1e4
        t1 = (TICK_CNY * 20.20 / (10.00 * 10.01)) * 1e4
        n1 = (((10.20 - 0.01) / 10.01 - 1.0) - FEE_TAX_DEC) * 1e4
        self.assertAlmostEqual(b["gross_bp_closed"], g1 / TOP_BUDGET, places=11)
        self.assertAlmostEqual(b["fee_bp_closed"], FEE_TAX_BP / TOP_BUDGET, places=11)
        self.assertAlmostEqual(b["tick_bp_closed"], t1 / TOP_BUDGET, places=11)
        self.assertAlmostEqual(b["net_bp_closed"], n1 / TOP_BUDGET, places=11)
        self.assertAlmostEqual(b["gross_bp_closed"] - b["fee_bp_closed"] - b["tick_bp_closed"], b["net_bp_closed"], places=11)
        self.assertAlmostEqual(b["gross_bp_mark"] - b["fee_bp_mark"] - b["tick_bp_mark"], b["net_bp_mark"], places=11)

    def test_09_unique_and_cumulative_profitable_stock_tracking(self):
        beta_vec = np.zeros(25, dtype=np.float64)
        beta_vec[3:13] = 3.0
        hist, codes = _seed_two_stage(25, 3, beta_vec)
        _, o, h, l, c, v, amt = _make_day(25)
        o[:3, 5] = 10.0; c[:3, 9] = 10.20
        o[13:23, 5] = 10.0; c[13:23, 9] = 9.90
        v[3:13, 11] = 1000.0; amt[3:13, 11] = 10000.0; v[3:13, 26] = 1000.0; amt[3:13, 26] = 10500.0
        v[13:23, 11] = 1000.0; amt[13:23, 11] = 10000.0; v[13:23, 26] = 1000.0; amt[13:23, 26] = 9500.0
        for idx in CLOCK_END_IDX[1:]:
            o[:3, idx - 4] = 10.0; c[:3, idx] = 9.90

        rec, ev = evaluate_leadlag_day("2024-07-01", codes, o, h, l, c, v, amt, hist, stage="dev")
        trk = LeadLagStockTracker()
        trk.add_day(ev["pool_ids"], ev["arm_events"])
        sc = trk.summary()
        self.assertEqual(sc["by_arm"]["arm_b_leadlag"]["unique_cum_net_pos_stocks_closed"], 10)
        self.assertEqual(sc["by_arm"]["arm_a_reversal"]["unique_cum_net_pos_stocks_closed"], 0)
        self.assertEqual(sc["b_minus_a_deltas"]["net_delta_unique_cum_net_pos_closed"], 10)

    def test_10_non_security_export_and_holdout_cutoff_guard(self):
        hist, codes = _seed_two_stage(10, 1, np.ones(10))
        _, o, h, l, c, v, amt = _make_day(10)
        o[0, 5] = 10.0; c[0, 9] = 10.20
        rec, _ = evaluate_leadlag_day("2024-07-01", codes, o, h, l, c, v, amt, hist, stage="dev")
        blob = json.dumps(rec, allow_nan=False) + json.dumps(flatten_leadlag_day(rec), allow_nan=False)
        self.assertIsNone(re.search(r"\b[036]\d{5}\.(?:XSHE|XSHG)\b", blob))
        for code in codes:
            self.assertNotIn(code[:6], blob)
        with self.assertRaises(ValueError):
            evaluate_leadlag_day("2025-10-01", codes, o, h, l, c, v, amt, hist, stage="dev")


if __name__ == "__main__":
    unittest.main(verbosity=2)
