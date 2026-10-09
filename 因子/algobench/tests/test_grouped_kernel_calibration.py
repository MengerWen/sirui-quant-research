from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from algobench.grouped_calibration_precheck import assign_buckets, bucket_boundaries, hierarchical_centers
from algobench.grouped_kernel_calibration import (
    LEVELS, fit_full_model, kernel_buckets, level_centers, load_config, market_boundaries,
    predict, resolve_parameters, tracking_error,
)

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "因子/algobench/configs/grouped_kernel_calibration_szse_v1.yaml"


@pytest.fixture
def config():
    return load_config(CONFIG, ROOT)


def test_raw_scale_predictions_match_standardized_fit_and_missing_target(config):
    rng = np.random.default_rng(17)
    x = rng.normal(size=(50, 4))
    rule = config["models"]["activity_slim"]
    f = pd.DataFrame(x, columns=rule["features"])
    f["code"] = np.repeat(["000001", "000002", "000003", "000004", "000005"], 10)
    f[rule["target"]] = .7 + x @ [1., -.3, .1, .9] + rng.normal(size=50) * .1
    f.loc[0, rule["target"]] = np.nan
    f.loc[1, rule["features"][0]] = np.nan
    model = fit_full_model(f, rule, config["models"]["fit"])
    expected = model["standardized_intercept"] + ((x - model["train_mean"]) / model["train_std"]) @ model["standardized_coefficients"]
    actual = predict(f, model)
    np.testing.assert_allclose(actual[np.isfinite(actual)], expected[np.isfinite(actual)], atol=1e-9, rtol=0)
    assert np.isfinite(actual[0]) and np.isnan(actual[1])
    assert model["train_stock_days"] == 48


@pytest.mark.parametrize("mode,k", [("equal_frequency", 3), ("equal_frequency", 6), ("prediction_equal_width", 12)])
def test_boundaries_and_assignment_match_precheck_including_missing_target(config, mode, k):
    config["kernels"]["theta_qty"]["stock_layer"].update(mode=mode, k=k)
    f = pd.DataFrame({"code": ["a"] * 7 + ["b"] * 4,
                      "log_lots_per_trade_20d": [0, 0, 1, 1, 2, 2, np.nan, 0, 1, 2, 2],
                      "theta_qty__median": [np.nan] * 11})
    sb, mb, boundary = kernel_buckets(f, "theta_qty", config, {}, {})
    edges = bucket_boundaries(f.log_lots_per_trade_20d, f.code, k, mode)
    np.testing.assert_array_equal(boundary["stock_edges"], edges)
    np.testing.assert_array_equal(sb, assign_buckets(f.log_lots_per_trade_20d, edges))
    assert np.all(mb == 0)
    assert assign_buckets(edges, edges).tolist() == list(range(len(edges)))


def test_duplicate_boundaries_merge(config):
    f = pd.DataFrame({"code": ["a", "b", "a"], "log_lots_per_trade_20d": [2, 2, 2]})
    sb, _, boundary = kernel_buckets(f, "theta_qty", config, {}, {})
    assert boundary["stock_edges"] == [2.] and boundary["stock_actual_k"] == 2
    assert sb.tolist() == [0, 0, 0]


def test_market_edges_are_day_equal_and_nested(config):
    f = pd.DataFrame({"date": ["2024-01-02"] * 30 + ["2024-01-03", "2024-01-04", "2024-01-05"],
                      "log_trades_t1": [1.] * 30 + [2., 3., 4.]})
    edges = market_boundaries(f, config)
    assert edges[2].tolist() == [2.] and edges[4].tolist() == [1., 2., 3.]
    assert edges[2][0] == edges[4][1]
    f.loc[0, "log_trades_t1"] = 9.
    with pytest.raises(ValueError, match="one value"):
        market_boundaries(f, config)


def fallback_cells():
    return pd.DataFrame([
        ("cell", 0, 0, 1.), ("cell", 0, 1, np.nan), ("cell", 1, 0, np.nan), ("cell", 1, 1, 4.),
        ("stock_only", 0, -1, 2.), ("stock_only", 1, -1, np.nan),
        ("market_only", -1, 0, 3.), ("market_only", -1, 1, np.nan),
        ("shared", -1, -1, 5.),
    ], columns=["level", "stock_bucket", "market_bucket", "m"])


def test_four_level_fallback_and_conservation(config):
    resolved = resolve_parameters([0, -1, 0, -1, 1, 0, 1], [0, 0, -1, -1, 0, 1, -1],
                                  fallback_cells(), config["fallback"])
    assert resolved.level.tolist() == ["cell", "market_only", "stock_only", "shared", "market_only", "shared", "shared"]
    assert resolved.m.tolist() == [1., 3., 2., 5., 3., 5., 5.]
    assert resolved.reason.tolist() == ["cell", "missing_stock_feature", "missing_market_feature", "missing_both", "empty_cell", "empty_cell", "empty_stock_only"]
    assert resolved.groupby("level").size().sum() == 7
    np.testing.assert_allclose(resolved.theta, resolved.m / np.log(2))


def test_no_market_layer_missing_stock_uses_shared(config):
    result = resolve_parameters([-1], [0], fallback_cells(), config["fallback"], has_market_layer=False)
    assert result.level.tolist() == ["shared"] and result.m.tolist() == [5.]


def test_hierarchical_half_integer_centers_and_annual_support():
    f = pd.DataFrame({"date": ["2024-01-02", "2024-01-02", "2025-01-02", "2025-01-02"],
                      "code": ["a", "b", "a", "b"], "theta_events__median": [1., 2., 3., 4.],
                      "theta_events__positive_count": [2, 3, 4, 5]})
    cells = level_centers(f, "theta_events", [0] * 4, [0] * 4, 2, 1)
    shared = cells[cells.level == "shared"].iloc[0]
    assert shared.m == 2.5 and shared.center_2024 == 1.5 and shared.center_2025 == 3.5
    assert shared.positive_pairs == 14 and shared.stock_days == 4 and shared.days == 2
    assert shared.stocks_per_day_median == 2 and shared.stocks_per_day_min == 2
    assert cells[(cells.level == "cell") & (cells.stock_bucket == 1)].iloc[0].days == 0
    expected, _ = hierarchical_centers(f.rename(columns={"theta_events__median": "median"}).assign(group=0), leave_one=False)
    assert shared.m == expected.center.iloc[0]


def test_tracking_error_averages_days_then_equal_stocks():
    result = tracking_error(["a", "a", "b", "b"], [1., 1., np.exp(3), 0.], [1., np.exp(2), 1., 1.])
    assert result["stock_equal_mean_abs_log_error"] == pytest.approx(2.)
    assert result["positive_stock_days"] == 3 and result["stocks"] == 2


def test_configuration_hash_contract(tmp_path):
    with pytest.raises(ValueError, match="configuration hash"):
        load_config(CONFIG, ROOT, "0" * 64)
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    for field in ["dates", "precheck_config"]:
        changed = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        changed["input"][field]["sha256"] = "0" * 64
        path = tmp_path / "bad.yaml"
        path.write_text(yaml.safe_dump(changed), encoding="utf-8")
        with pytest.raises(ValueError, match=field + " hash"):
            load_config(path, ROOT)
    assert config["models"]["fit"]["subsample"] == "none"


def synthetic_inputs(tmp_path, config):
    import copy
    import json
    from algobench.grouped_kernel_calibration import file_sha256
    conf = copy.deepcopy(config)
    days = ["2024-01-02", "2024-01-03", "2025-01-02", "2026-01-02"]
    rng = np.random.default_rng(99)
    f = pd.DataFrame({"date": np.repeat(days, 16), "code": np.tile([f"{i:06}" for i in range(16)], 4),
                      "log_trades_t1": np.repeat([1., 2., 3., 4.], 16)})
    features = set()
    for name, rule in conf["models"].items():
        if name != "fit":
            features.update(rule["features"])
    features.update(["log_trades_20d", "log_lots_per_trade_20d"])
    for feature in sorted(features):
        f[feature] = rng.normal(size=len(f))
    refs = []
    from algobench.grouped_calibration_precheck import KERNELS
    for j, kernel in enumerate(KERNELS):
        f[kernel + "__median"] = np.exp(.3 * f.log_prev_close + .1 * f.rq_size + j / 10)
        f[kernel + "__positive_count"] = 2
        f["y_" + kernel] = np.log(f[kernel + "__median"])
        shared, _ = hierarchical_centers(f[["date", "code", kernel + "__median"]].rename(columns={kernel + "__median": "median"}).assign(group=0), leave_one=False)
        conf["acceptance"]["shared_centers"][kernel] = float(shared.center.iloc[0])
        key = "stock_only_centers_equal_precheck" if kernel in conf["acceptance"]["stock_only_centers_equal_precheck"] else "stock_only_centers_compare_precheck"
        rule = conf["acceptance"][key][kernel]
        values = f[conf["kernels"][kernel]["stock_layer"]["feature"]] if key.endswith("equal_precheck") else f.log_prev_close
        edges = bucket_boundaries(values, f.code, rule["requested_k"], rule["mode"])
        ref, _ = hierarchical_centers(f[["date", "code", kernel + "__median"]].rename(columns={kernel + "__median": "median"}).assign(group=assign_buckets(values, edges)), leave_one=False)
        refs.append(ref.assign(kernel=kernel, **rule))
    precheck = tmp_path / "precheck"
    (precheck / "panel").mkdir(parents=True)
    (precheck / "tables").mkdir()
    panel = precheck / conf["input"]["panel"]
    f.to_parquet(panel, index=False)
    pd.concat(refs).to_parquet(precheck / conf["input"]["precheck_tables"]["group_support"], index=False)
    coefs = []
    for name, model in conf["models"].items():
        if name != "fit":
            kernel = next(k for k, rule in conf["kernels"].items() if rule["stock_layer"]["feature"] == "model." + name)
            coefs.extend({"kernel": kernel, "model": "slim", "alpha": 0, "fold": fold,
                          "feature": feature, "coefficient": 0.} for fold in range(5) for feature in [*model["features"], "intercept"])
    pd.DataFrame(coefs).to_parquet(precheck / conf["input"]["precheck_tables"]["coefficients"], index=False)
    calendar = tmp_path / "dates.txt"
    calendar.write_text("\n".join(days) + "\n", encoding="utf-8")
    conf["input"]["dates"] = {"path": str(calendar), "sha256": file_sha256(calendar), "count": 4}
    conf["input"].update(panel_sha256=file_sha256(panel), stock_days=len(f))
    (precheck / "SEALED.json").write_text(json.dumps({"sealed": True, "status": "complete", "panel_sha256": file_sha256(panel),
                                                    "revision": conf["input"]["science_revision"],
                                                    "config_sha256": conf["input"]["precheck_config"]["sha256"]}))
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(conf, allow_unicode=True), encoding="utf-8")
    return path, precheck, f


@pytest.mark.parametrize("canary", [False, True])
def test_end_to_end_outputs_acceptance_and_guard_sealing(tmp_path, config, canary):
    import json
    import subprocess
    import sys
    from types import SimpleNamespace
    sys.path.insert(0, str(ROOT / "scripts"))
    from run_grouped_kernel_calibration import run, write_json
    from seal_grouped_kernel_calibration import finalize
    path, precheck, frame = synthetic_inputs(tmp_path, config)
    output = tmp_path / "output"
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    args = SimpleNamespace(config=path, precheck_run_root=precheck, output_root=output, expected_revision=revision,
                           progress_path=None, dates=["2024-01-02", "2024-01-03"] if canary else None)
    result = run(args, workers=1)
    assert result["calculation_passed"] and result["status"] == "awaiting_guard_acceptance"
    assert result["acceptance"]["A9"] == "pending_guard_exit"
    for file in ["pack/cells.parquet", "pack/cells.csv", "pack/fallback_usage.csv", "models/coefficients.csv",
                 "models/coefficients_vs_precheck.csv", "acceptance/shared_centers.csv", "acceptance/stock_only_vs_precheck.csv",
                 "acceptance/conservation.json", "acceptance/support.csv", "acceptance/tracking_error.csv", "acceptance/annual_centers.csv"]:
        assert (output / file).is_file()
    cells = pd.read_parquet(output / "pack/cells.parquet")
    from algobench.grouped_kernel_calibration import CELL_COLUMNS
    assert list(cells.columns) == CELL_COLUMNS and set(cells.level) == set(LEVELS)
    assert len(pd.read_csv(output / "acceptance/tracking_error.csv")) == 24
    usage = pd.read_csv(output / "pack/fallback_usage.csv")
    assert usage.groupby("kernel")["level"].nunique().eq(4).all()
    pack = json.loads((output / "pack/grouped_kernel_scales_szse_v1.json").read_text(encoding="utf-8"))
    assert pack["canary"] == canary and "definitions" in pack["feature_definitions"]
    for name in ["launcher.sh", "launcher.log", "formal.log"]:
        (output / name).write_text("test\n")
    (output / "launcher.pid").write_text("999999999\n")
    guard = {"exit_code": 0, "sentinel_exit_code": 0, "end_ts": "2026-10-09", "scope_memory_peak_bytes": 123,
             "scope": {"events_delta": {"oom": 0, "oom_kill": 0}},
             "parent_slice": {"events_delta": {"oom": 0, "oom_kill": 0}}}
    write_json(output / "guard_manifest.json", {**guard, "exit_code": 124})
    with pytest.raises(ValueError, match="guard or scientific"):
        finalize(output, check_processes=False)
    assert not (output / "SEALED.json").exists()
    guard_source = tmp_path / "actual_guard.json"
    write_json(guard_source, guard)
    (output / "guard_manifest.json").write_text(str(guard_source) + "\n", encoding="utf-8")
    accepted = finalize(output, check_processes=False)
    assert accepted["status"] == ("canary_complete" if canary else "complete")
    assert (output / "SEALED.json").exists() and (output / "evidence/SHA256SUMS").exists()
    assert (output / "evidence/guard_manifest.actual.json").is_file()
    with pytest.raises(ValueError, match="already sealed"):
        finalize(output, check_processes=False)
    # The full run shares a root with the sealed, same-revision canary children.
    if not canary:
        nested = tmp_path / "parent"
        (nested / "canary-2d").mkdir(parents=True)
        write_json(nested / "canary-2d/SEALED.json", {"status": "canary_complete", "execution_revision": revision})
        args.output_root = nested
        assert run(args, workers=1)["calculation_passed"]


def test_acceptance_detects_modified_shared_and_stock_reference(tmp_path, config):
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    from run_grouped_kernel_calibration import acceptance_tables
    _, precheck, frame = synthetic_inputs(tmp_path, config)
    cells = pd.concat([level_centers(frame, k, [0] * len(frame), [0] * len(frame), 1, 1) for k in config["kernels"]])
    # Use the computed synthetic references as the fixed acceptance identity.
    conf = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    reference = pd.read_parquet(precheck / conf["input"]["precheck_tables"]["group_support"])
    conf["acceptance"]["shared_centers"]["theta_events"] += 1
    reference.loc[reference.kernel == "theta_events", "center"] += 1
    checks, shared, stock = acceptance_tables(cells, reference, conf, {2: np.array([2.]), 4: np.array([1., 2., 3.])}, {"kernel": {"passed": True}})
    assert checks["A2"] is False and checks["A3"] is False
    assert not shared[shared.kernel == "theta_events"].passed.iloc[0]
