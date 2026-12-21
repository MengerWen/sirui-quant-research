"""全开发期窗口状态输入、扩窗模型（含3成交态臂）及直接截面相关性的本地单元测试。"""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "因子/algobench/native/d5_twoway_ledger"))

import dev_window_value as dwv  # noqa: E402
from dev_window_inputs import STATE_NAMES, TRADE_STATE_IDX, signed, write  # noqa: E402


def _make_synthetic_cache(tmp_path: Path, n_days: int = 88, n_stocks: int = 200, seed: int = 1221):
    """构造含延期退出、缺失状态、低活跃分组的合成逐日签收缓存。"""
    rng = np.random.default_rng(seed)
    cache = tmp_path / "days"
    cache.mkdir(parents=True, exist_ok=True)
    days = []
    # Build synthetic monotonic ISO dates across 4 months
    month, dom = 1, 1
    for _ in range(n_days):
        days.append(f"2025-{month:02d}-{dom:02d}")
        dom += 1
        if dom > 25:
            dom = 1
            month += 1
    for t, day in enumerate(days):
        score = rng.normal(size=n_stocks)
        raw = np.full((n_stocks, 35), np.nan)
        # F54 buy/sell strength in (0.05, 0.5)
        raw[:, 0] = rng.uniform(0.05, 0.5, size=n_stocks)
        raw[:, 1] = rng.uniform(0.05, 0.5, size=n_stocks)
        # 11 states, some missing on non-trade states
        states = rng.normal(size=(n_stocks, 11))
        for j in range(11):
            if j not in TRADE_STATE_IDX:
                miss = rng.random(n_stocks) < 0.4
                states[miss, j] = np.nan
            else:
                miss = rng.random(n_stocks) < 0.02
                states[miss, j] = np.nan
        # Raw projections = strength * state
        for j in range(11):
            raw[:, 2 + 2 * j] = raw[:, 0] * states[:, j]
            raw[:, 3 + 2 * j] = raw[:, 1] * states[:, j]
        raw[:, 24:35] = states
        eligible = np.ones(n_stocks, dtype=bool)
        known = np.ones(n_stocks, dtype=bool)
        member = np.zeros(n_stocks, dtype=bool)
        member[:160] = True
        turnover = rng.uniform(1e6, 1e8, size=n_stocks)
        entry = rng.uniform(10.0, 20.0, size=n_stocks)
        # True return has mild signal in D4b + trade state F91 (idx 4)
        ret = 0.001 * score + 0.002 * np.nan_to_num(states[:, 4], nan=0.0) + rng.normal(scale=0.01, size=n_stocks)
        exit_px = entry * (1.0 + ret)
        mark = entry * (1.0 + 0.5 * ret)
        complete = np.ones(n_stocks, dtype=bool)
        # Inject one no_buy and one carried trade crossing fold boundary t=59 -> t=60
        entry[10] = np.nan
        if t == 59:
            exit_px[25] = np.nan  # Bought on day 59, only exits on day 60 -> pending at fold cut 60!
        if t == 70:
            complete[30] = False
        fx = cache / f"{day}.features.npz"
        out = cache / f"{day}.outcomes.npz"
        np.savez(fx, score=score, raw=raw, eligible=eligible, known=known)
        np.savez(out, entry=entry, exit=exit_px, complete=complete, mark=mark, member=member, turnover=turnover)
        write(cache / f"{day}.receipt.json", dict(day=day, features=signed(fx), outcomes=signed(out)))
    return days


def test_selftest_passes():
    dwv.selftest()


def test_trade3_arm_exact_columns_and_isolation():
    assert dwv.TRADE_STATE_NAMES == ("F91", "F92", "F95")
    assert dwv.ARM_COLS["A"] == tuple(range(25))
    assert dwv.ARM_COLS["B"] == tuple(range(36))
    assert dwv.ARM_COLS["T"] == tuple(range(36)) + (40, 41, 44)
    assert dwv.ARM_COLS["C"] == tuple(range(47))

    rng = np.random.default_rng(7)
    x = rng.normal(size=(150, 47))
    y = 0.3 * x[:, 0] + 0.8 * x[:, 40] - 0.4 * x[:, 41] + 0.5 * x[:, 44] + 0.6 * x[:, 36] + rng.normal(0, 0.2, 150)
    m1 = dwv.fit(x, y)

    # Perturbing all 8 non-trade states must leave A, B, T bit-for-bit identical, while changing C
    x_other = x.copy()
    for col in range(36, 47):
        if col not in (40, 41, 44):
            x_other[:, col] += 10.0 * rng.normal(size=150)
    m2 = dwv.fit(x_other, y)
    for arm in ("A", "B", "T"):
        assert np.array_equal(m1[2][arm], m2[2][arm])
    assert not np.allclose(m1[2]["C"], m2[2]["C"])

    # Perturbing F91 (col 40) must change T and C, while leaving A and B identical
    x_trade = x.copy()
    x_trade[:, 40] += 5.0 * rng.normal(size=150)
    m3 = dwv.fit(x_trade, y)
    for arm in ("A", "B"):
        assert np.array_equal(m1[2][arm], m3[2][arm])
    for arm in ("T", "C"):
        assert not np.allclose(m1[2][arm], m3[2][arm])


def test_expanding_short_block_pending_exclusion_and_causal_poisoning(tmp_path):
    days = _make_synthetic_cache(tmp_path, n_days=88, n_stocks=200)
    frame, picks, folds = dwv.forecast(tmp_path, days, initial=60, step=20)
    assert len(folds) == 2
    assert folds[0]["eval_days"] == 20 and folds[1]["eval_days"] == 8
    assert folds[0]["training_days"] == 59 and folds[1]["training_days"] == 79
    # Stock 25 bought on day 59 only exits on day 60 -> MUST be excluded from fold 0 if in non-head!
    if 25 in frame[59]["other"]:
        assert folds[0]["pending_excluded"] >= 1
    assert len(picks) == 28

    # Causal poisoning check: poison ALL future labels and features on days[60:] after fold 0 cut
    # Fold 0 fit_sha256 must be 100% invariant to poisoning days[60:]!
    day60 = days[60]
    out60_path = tmp_path / "days" / f"{day60}.outcomes.npz"
    with np.load(out60_path, allow_pickle=False) as d:
        poisoned = dict(d)
    poisoned["exit"] = poisoned["exit"] * 100.0
    np.savez(out60_path, **poisoned)
    rec = json.loads((tmp_path / "days" / f"{day60}.receipt.json").read_bytes())
    rec["outcomes"] = signed(out60_path)
    write(tmp_path / "days" / f"{day60}.receipt.json", rec)

    _, _, folds_poisoned = dwv.forecast(tmp_path, days, initial=60, step=20)
    assert folds_poisoned[0]["fit_sha256"] == folds[0]["fit_sha256"]
    assert folds_poisoned[0]["legacy_fit_sha256"] == folds[0]["legacy_fit_sha256"]
    assert folds_poisoned[0]["prediction_sha256"] == folds[0]["prediction_sha256"]
    # Fold 1 trains on day 60, so its fit MUST change (proving the poisoning is non-trivial!)
    assert folds_poisoned[1]["fit_sha256"] != folds[1]["fit_sha256"]

    # Deliberate lookahead counterexample: if day 59 pending trade is falsely filled with future exit,
    # fold 0 pending_excluded drops and fit_sha256 changes (gate detects premature maturation!)
    if 25 in frame[59]["other"]:
        day59 = days[59]
        out59_path = tmp_path / "days" / f"{day59}.outcomes.npz"
        with np.load(out59_path, allow_pickle=False) as d:
            leaked = dict(d)
        leaked["exit"][25] = leaked["entry"][25] * 1.05
        np.savez(out59_path, **leaked)
        rec59 = json.loads((tmp_path / "days" / f"{day59}.receipt.json").read_bytes())
        rec59["outcomes"] = signed(out59_path)
        write(tmp_path / "days" / f"{day59}.receipt.json", rec59)
        _, _, folds_leaked = dwv.forecast(tmp_path, days, initial=60, step=20)
        assert folds_leaked[0]["pending_excluded"] < folds[0]["pending_excluded"]
        assert folds_leaked[0]["fit_sha256"] != folds[0]["fit_sha256"]


def test_describe_subperiod_additivity_and_state_correlations(tmp_path):
    days = _make_synthetic_cache(tmp_path, n_days=88, n_stocks=200, seed=99)
    frame, picks, folds = dwv.forecast(tmp_path, days, initial=60, step=20)
    land = dwv.labels(tmp_path, days, final=True)
    block_ranges = [(0, 20), (20, 28)]
    full = dwv.describe_slice(frame, picks, land, days, 60, 88, block_ranges=block_ranges)
    part1 = dwv.describe_slice(frame, picks, land, days, 60, 76)
    part2 = dwv.describe_slice(frame, picks, land, days, 76, 88)

    # Exact additivity of slots and weighted daily means across disjoint subperiods
    assert part1["eligible"]["slots"] + part2["eligible"]["slots"] == full["eligible"]["slots"]
    for pair in dwv.PAIRS:
        key = f"{pair[0]}-{pair[1]}"
        w_mean = (16 * part1["paired"][key]["mean_bp"] + 12 * part2["paired"][key]["mean_bp"]) / 28
        assert abs(w_mean - full["paired"][key]["mean_bp"]) < 1e-11
        # Counterfactual identity: total - quote_incomplete_delta == counterfactual_zero
        cf_expected = (
            full["paired"][key]["mean_bp"]
            - full["paired"][key]["group_effects"]["quote_incomplete"]["delta_per_slot_bp"]
        )
        assert abs(cf_expected - full["counterfactual_incomplete_zero_same_denominator"][key]) < 1e-11

    # D4b all-evaluable & direct state correlations separate train_init from eval
    periods = {"all_87": (1, 88), "train_init_59": (1, 60), "eval_28": (60, 88)}
    d4b_all = {k: dwv.describe_d4b_slice(frame, land, days, a, b) for k, (a, b) in periods.items()}
    assert d4b_all["train_init_59"]["sessions"] + d4b_all["eval_28"]["sessions"] == d4b_all["all_87"]["sessions"] == 87

    corr = dwv.state_correlations(frame, land, days, periods)
    assert set(corr["periods"]) == {"all_87", "train_init_59", "eval_28"}
    f91_nh = corr["periods"]["eval_28"]["sections"]["nonhead"]["signals"]["F91"]
    assert f91_nh["spearman"]["valid_days"] == 28
    assert f91_nh["spearman"]["mean"] > 0.05  # Synthetic F91 has true positive signal
    assert f91_nh["pearson_resid_d4b"]["mean"] > 0.05
    f91_la = corr["periods"]["eval_28"]["sections"]["low_activity"]["signals"]["F91"]
    assert f91_la["spearman"]["valid_days"] == 28


def test_parity_checker_detects_mismatch():
    # Minimal mock comparison & reference to verify parity checker passes exact and flags any drift
    ref = {
        "folds": [{
            "start": "2025-07-09", "end": "2025-08-05", "training_days": 59,
            "mature_rows": 100, "pending_excluded": 0,
            "prediction_sha256": "aa", "fit_sha256": "bb",
        }],
        "paired": {
            p: {
                "mean_bp": 1.0, "hac95_bp": [-1.0, 3.0], "blocks_bp": [1.0],
                "positive_days": 10, "changed": {"slots": 5}, "replaced": {"slots": 5},
                "combined": {"mean_bp": 0.5}, "months_bp": {"2025-07": 1.0},
                "omit_month_bp": {"2025-07": 0.0}, "omit_one_as_cash_bp": [0.8, 1.2],
            }
            for p in ("C-B", "B-A", "C-A", "A-D4b", "B-D4b", "C-D4b")
        },
        "counterfactual_incomplete_zero_same_denominator": {
            p: 0.9 for p in ("C-B", "B-A", "C-A", "A-D4b", "B-D4b", "C-D4b")
        },
        "tail": {a: {"total": {"slots": 20, "distinct": 10, "mean_bp": 2.0}} for a in ("D4b", "A", "B", "C")},
        "top5": {a: {"slots": 30, "distinct": 15, "mean_bp": 3.0} for a in ("D4b", "A", "B", "C")},
        "head": {"slots": 10, "distinct": 8},
        "eligible": {"slots": 100, "distinct": 50},
    }
    comp = {
        "folds": [{
            "start": "2025-07-09", "end": "2025-08-05", "training_days": 59,
            "mature_rows": 100, "pending_excluded": 0,
            "legacy_prediction_sha256": "aa", "legacy_fit_sha256": "bb",
        }],
        "paired": ref["paired"],
        "counterfactual_incomplete_zero_same_denominator": ref["counterfactual_incomplete_zero_same_denominator"],
        "arms": {
            a: {"tail": {"total": ref["tail"][a]["total"]}, "combined": ref["top5"][a]}
            for a in ("D4b", "A", "B", "C")
        },
        "head": ref["head"],
        "eligible": ref["eligible"],
    }
    ok = dwv.verify_legacy120_parity(comp, ref)
    assert ok["matched"] and ok["fold_sha_exact"] and ok["max_abs_diff"] == 0.0

    # Deliberately break C-B mean_bp and verify parity checker fails
    comp_bad = json.loads(json.dumps(comp))
    comp_bad["paired"]["C-B"]["mean_bp"] = 1.0001
    bad = dwv.verify_legacy120_parity(comp_bad, ref)
    assert not bad["matched"] and any("C-B.mean_bp" in m["field"] for m in bad["mismatches"])


if __name__ == "__main__":
    test_selftest_passes()
    test_trade3_arm_exact_columns_and_isolation()
    with tempfile.TemporaryDirectory() as d1:
        test_expanding_short_block_pending_exclusion_and_causal_poisoning(Path(d1))
    with tempfile.TemporaryDirectory() as d2:
        test_describe_subperiod_additivity_and_state_correlations(Path(d2))
    test_parity_checker_detects_mismatch()
    print("ALL 5 TESTS PASSED")
