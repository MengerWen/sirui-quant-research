"""对称边界（4%-6% ceil）局部重排单元测试：守恒、边界隔离、无未来信息、逐日表对账。"""
import csv
import json
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts/tests"))
sys.path.insert(0, str(ROOT / "因子/algobench/native/d5_twoway_ledger"))

import dev_window_boundary as dwb  # noqa: E402
from dev_window_inputs import signed, write  # noqa: E402
from dev_window_value import labels  # noqa: E402
from test_dev_window_whole import _make_synthetic_cache  # noqa: E402


def test_boundary_selftest():
    dwb.selftest_boundary()


def test_boundary_conservation_causal_poisoning_and_csv_parity(tmp_path):
    days = _make_synthetic_cache(tmp_path, n_days=88, n_stocks=200, seed=321)
    frame, picks, geom, folds = dwb.forecast_boundary(tmp_path, days, initial=60, step=20)
    assert len(folds) == 2 and folds[0]["eval_days"] == 20 and folds[1]["eval_days"] == 8

    # Verify strict 2%-4% protection and 4%-6% fence on every eval day
    for t in range(60, 88):
        g = geom[t]
        p_slots = g["protected_slots"]
        b_end = p_slots + g["boundary_candidates"]
        for loc_arm in dwb.LOCAL_ARMS:
            idx = picks[t][loc_arm]
            assert len(idx) == g["tail_slots"]
            assert np.array_equal(idx[:p_slots], np.arange(p_slots))
            assert int(idx.max()) < b_end
            # Max swaps vs D4b cannot exceed min(fillable, boundary_candidates - fillable)
            d4b_set = set(picks[t]["D4b"].tolist())
            loc_set = set(idx.tolist())
            swaps = len(loc_set - d4b_set)
            assert swaps <= min(g["fillable_slots"], g["boundary_candidates"] - g["fillable_slots"])

    land = labels(tmp_path, days, final=True)
    full, daily = dwb.describe_boundary_slice(frame, picks, geom, land, days, 60, 88, block_ranges=[(0, 20), (20, 28)])
    sub1, _ = dwb.describe_boundary_slice(frame, picks, geom, land, days, 60, 76)
    sub2, _ = dwb.describe_boundary_slice(frame, picks, geom, land, days, 76, 88)
    for l, r in dwb.BOUNDARY_PAIRS:
        k = f"{l}-{r}"
        wmean = (16 * sub1["paired"][k]["mean_bp"] + 12 * sub2["paired"][k]["mean_bp"]) / 28.0
        assert abs(wmean - full["paired"][k]["mean_bp"]) < 1e-11

    # Write daily-diffs.csv and independently recompute every mean & changed slot sum from CSV!
    csv_path = tmp_path / "daily-diffs.csv"
    dwb.write_daily_diffs_csv(csv_path, days, geom, daily, 60, 76)
    with csv_path.open("r", encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 28
    assert sum(int(r["tail_slots"]) for r in rows) == full["boundary_geometry"]["tail_slots"]
    for k in ("C_loc-D4b", "C_loc-B_loc", "T_loc-B_loc", "C_loc-C", "B_loc-B", "T_loc-T"):
        csv_mean = float(np.mean([float(r[f"diff_{k}_bp"]) for r in rows]))
        assert abs(csv_mean - full["paired"][k]["mean_bp"]) < 1e-12
        csv_incomp = float(np.mean([float(r[f"incomp_delta_{k}_bp"]) for r in rows]))
        cf_recomp = csv_mean - csv_incomp
        assert abs(cf_recomp - full["counterfactual_incomplete_zero_same_denominator"][k]) < 1e-12
        csv_chg = sum(int(r[f"changed_{k}"]) for r in rows)
        assert csv_chg == full["paired"][k]["changed"]["slots"]

    # Causal poisoning on day 60 outcomes MUST NOT alter fold 0 fit_sha256 or local_prediction_sha256!
    day60 = days[60]
    out60 = tmp_path / "days" / f"{day60}.outcomes.npz"
    with np.load(out60, allow_pickle=False) as d:
        poisoned = dict(d)
    poisoned["exit"] = poisoned["exit"] * 50.0
    np.savez(out60, **poisoned)
    rec = json.loads((tmp_path / "days" / f"{day60}.receipt.json").read_bytes())
    rec["outcomes"] = signed(out60)
    write(tmp_path / "days" / f"{day60}.receipt.json", rec)

    _, _, _, folds_p = dwb.forecast_boundary(tmp_path, days, initial=60, step=20)
    assert folds_p[0]["fit_sha256"] == folds[0]["fit_sha256"]
    assert folds_p[0]["prediction_sha256"] == folds[0]["prediction_sha256"]
    assert folds_p[0]["local_prediction_sha256"] == folds[0]["local_prediction_sha256"]
    assert folds_p[1]["fit_sha256"] != folds[1]["fit_sha256"]


if __name__ == "__main__":
    test_boundary_selftest()
    with tempfile.TemporaryDirectory() as td:
        test_boundary_conservation_causal_poisoning_and_csv_parity(Path(td))
    print("ALL BOUNDARY TESTS PASSED")
