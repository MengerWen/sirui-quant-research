"""End-to-end entry-point tests for the 330-factor study.

The study is exercised on a miniature calendar with synthetic sources: the
scientific rules, the stage machine and the validator are what is under test,
not the scale of the real run.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"

from algobench.ml.contracts import ContractError  # noqa: E402
from algobench.ml.open5m_330_contract import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)


# --------------------------------------------------------------------------
# A miniature study: 4 initial-train months, 2 OOF months, 2 Test months.
# --------------------------------------------------------------------------

def _weekdays(start: date, end: date) -> list[date]:
    days: list[date] = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


DEV_DAYS = _weekdays(date(2024, 1, 1), date(2024, 6, 28))
OOF_MONTHS = ("2024-05", "2024-06")
TEST_DAYS = _weekdays(date(2024, 7, 1), date(2024, 8, 30))
ALL_DAYS = DEV_DAYS + TEST_DAYS
CODES = [f"{index:06d}" for index in range(1, 61)]


# One work unit of each lane type, so the miniature run exercises the two
# regression lanes, both single rankers and the joint Long-10/Short-10 pair.
MINI_GROUPS = (
    "R1-a0-full_no_decay",
    "LONG20-full_no_decay",
    "SHORT20-full_no_decay",
    "rank10_pair_long_short-full_no_decay",
)
MINI_RESULTS = (
    "regression_pure_long-R1-a0-full_no_decay",
    "regression_long_short-R1-a0-full_no_decay",
    "long20_pure_long-LONG20-full_no_decay",
    "short20_pure_short-SHORT20-full_no_decay",
    "rank10_pair_long_short-full_no_decay",
)
MINI_TREES = 2
MINI_MODELS = 6   # five results, and the pair freezes two models


def _mini_config(tmp_path: Path) -> Path:
    payload = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    dates = payload["dates"]
    dates.update({
        "full_sample_start": "2024-01-01", "full_sample_end": "2024-08-30",
        "full_sample_trading_days": len(ALL_DAYS),
        "initial_train_start": "2024-01-01", "initial_train_end": "2024-04-30",
        "initial_train_trading_days": sum(1 for day in DEV_DAYS if day.month <= 4),
        "development_start": "2024-01-01", "development_end": "2024-06-28",
        "development_trading_days": len(DEV_DAYS),
        "development_oof_start": "2024-05-01", "development_oof_end": "2024-06-28",
        "development_oof_trading_days": sum(1 for day in DEV_DAYS if day.month >= 5),
        "development_fold_count": 2,
        "test_start": "2024-07-01", "test_end": "2024-08-30",
        "test_trading_days": len(TEST_DAYS), "test_month_count": 2,
    })
    # A single small tree axis keeps the miniature manifest to one row.
    payload["tree_axes"] = {
        "learning_rate": [0.05, 0.10], "num_leaves": [7, 15],
        "max_depth": [5, -1], "min_data_in_leaf": [20, 40],
        "max_bin": [63, 127], "feature_fraction": [0.8, 1.0],
        "bagging_fraction": [0.7, 1.0], "lambda_l1": [0, 1], "lambda_l2": [0, 1],
    }
    # 60 synthetic names over 13 features run out of usable splits long before
    # the production round ceilings, so the miniature contract caps the rounds
    # it can actually reach. The production table is untouched.
    payload["rounds"]["max_boost_round_by_learning_rate"] = {
        "0.10": 20, "0.05": 30, "0.03": 40, "0.02": 35, "0.01": 60,
    }
    payload["tree_generation"]["legacy_anchor_count"] = 16
    payload["tree_generation"]["naive_baseline"] = {
        "num_leaves": 15, "max_depth": -1, "min_data_in_leaf": 20, "max_bin": 127,
        "feature_fraction": 1.0, "bagging_fraction": 1.0, "lambda_l1": 0,
        "lambda_l2": 0, "learning_rate": 0.05,
    }
    payload["features"]["expected_column_count"] = 13
    payload["features"]["sources"] = [
        {"source_id": "old_factor_bank", "expected_column_count": 7,
         "path_template": str(tmp_path / "src/old/{date}.parquet"),
         "direction_namespace": None},
        {"source_id": "cancel_phase_buy", "expected_column_count": 2,
         "path_template": str(tmp_path / "src/cph_buy/{date}.parquet"),
         "direction_namespace": "buy"},
        {"source_id": "cancel_phase_sell", "expected_column_count": 2,
         "path_template": str(tmp_path / "src/cph_sell/{date}.parquet"),
         "direction_namespace": "sell"},
        {"source_id": "depth_match", "expected_column_count": 2,
         "path_template": str(tmp_path / "src/dm/{date}.parquet"),
         "direction_namespace": None},
    ]
    payload["label"]["valid_label_floor_absolute"] = 10
    path = tmp_path / "mini_contract.yaml"
    path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    return path


OLD_BANK_COLUMNS = (
    [f"f{index:02d}_x__side_{side}__den_all__win_0930_0935"
     for index in (1, 2, 3) for side in ("buy", "sell")]
    + [f"f{index}_x__side_{side}__den_all__win_0930_0935"
       for index in (87,) for side in ("buy", "sell")]
    + ["f110_x__side_buy__den_all__win_0930_0935",
       "f110_x__side_sell__den_all__win_0930_0935"]
    + [f"f{index}_x__status_diagnostic__den_all__win_0930_0935"
       for index in (22, 23, 24, 25)]
)


def _mini_exclusions(payload: dict) -> None:
    payload["features"]["exclusions"].update({
        "both_directions": ["f87"], "both_directions_column_count": 2,
        "single_direction": [{"factor": "f110", "direction": "sell"}],
        "single_direction_column_count": 1,
        "diagnostic": ["f22", "f23", "f24", "f25"],
    })


@pytest.fixture(scope="module")
def mini_study(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("m")
    config_path = _mini_config(tmp_path)
    payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    _mini_exclusions(payload)
    # 14 raw columns minus 7 excluded leaves 7 old-bank features.
    payload["features"]["sources"][0]["expected_column_count"] = 7
    config_path.write_text(
        yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8",
    )

    rng = np.random.default_rng(20260918)
    for source, columns in (
        ("old", OLD_BANK_COLUMNS),
        ("cph_buy", ["cph01", "cph02"]),
        ("cph_sell", ["cph01", "cph02"]),
        ("dm", ["dm01_buy", "dm01_sell"]),
    ):
        folder = tmp_path / "src" / source
        folder.mkdir(parents=True, exist_ok=True)
        for day in ALL_DAYS:
            frame = pd.DataFrame({"trade_date": [day] * len(CODES), "stock_code": CODES})
            for column in columns:
                frame[column] = rng.normal(size=len(CODES))
            frame.to_parquet(folder / f"{day.isoformat()}.parquet", index=False)

    labels_root = tmp_path / "labels"
    labels_root.mkdir()
    hot_root = tmp_path / "hot"
    for day in ALL_DAYS:
        signal = rng.normal(size=len(CODES))
        frame = pd.DataFrame({
            "stock_code": CODES,
            "common_universe": True,
            "halted": False,
            "new_listing": False,
            "entry_trade_present": True,
            "exit_trade_present": True,
            "entry_vwap": 10.0,
            "exit_vwap": 10.0 * (1.0 + signal * 0.002),
            "raw_return": signal * 0.002,
            "no_long": [False] * len(CODES),
            "no_short": [False] * len(CODES),
            "label_valid": True,
            "exclusion_reason": "",
        })
        frame.loc[0, "no_long"] = True
        frame.loc[1, "no_short"] = True
        frame.to_parquet(labels_root / f"date={day.isoformat()}.parquet", index=False)

    inputs = tmp_path / "inputs"
    days_file = tmp_path / "trading_days.json"
    days_file.write_text(
        json.dumps([day.isoformat() for day in ALL_DAYS]), encoding="utf-8",
    )
    code = _script(
        "build_intraday_ml_open5m_330_inputs.py",
        "--config", str(config_path), "--trading-days", str(days_file),
        "--out", str(inputs), "--hot-root", str(hot_root), "--materialize",
    )
    assert code == 0
    return {
        "root": tmp_path, "config": config_path, "inputs": inputs,
        "hot_root": hot_root, "labels_root": labels_root,
    }


def _script(name: str, *args: str) -> int:
    environment = {
        **dict(__import__("os").environ),
        "PYTHONPATH": str(REPO_ROOT / "因子/algobench/src"),
        "PYTHONIOENCODING": "utf-8",
    }
    completed = subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        cwd=REPO_ROOT, env=environment, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    if completed.returncode != 0:
        print(completed.stdout)
        print(completed.stderr)
    return completed.returncode


def _common(mini, output: Path, run_root: Path) -> list[str]:
    return [
        "--config", str(mini["config"]), "--inputs", str(mini["inputs"]),
        "--hot-root", str(mini["hot_root"]), "--labels-root", str(mini["labels_root"]),
        "--run-root", str(run_root), "--output", str(output),
        "--topology", "1x16", "--cache-budget-gib", "1",
    ]


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------

def test_inputs_are_audited_and_materialized(mini_study) -> None:
    manifest = json.loads(
        (mini_study["inputs"] / "input_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["trade_date_count"] == len(ALL_DAYS)
    assert len(manifest["input_hash"]) == 64
    plan = json.loads(
        (mini_study["inputs"] / "feature_mapping_330.json").read_text(encoding="utf-8")
    )
    assert plan["expected_column_count"] == 13
    marker = (
        mini_study["hot_root"] / "panel"
        / f"date={ALL_DAYS[0].isoformat()}" / "_COMPLETE.json"
    )
    assert marker.is_file()


# --------------------------------------------------------------------------
# The whole state machine
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def completed_study(mini_study):
    output = mini_study["root"] / "out"
    run_root = mini_study["root"] / "run"
    run_root.mkdir(parents=True, exist_ok=True)
    code = _script(
        "run_intraday_ml_open5m_330_study.py",
        *_common(mini_study, output, run_root),
        "--progress", str(run_root / "progress.json"),
        "--limit-trees", str(MINI_TREES), "--peak-task-gib", "1",
        *[arg for group in MINI_GROUPS for arg in ("--group-id", group)],
        *[arg for name in MINI_RESULTS for arg in ("--strategy-result-id", name)],
    )
    return {"code": code, "output": output, "run_root": run_root}


def test_study_runs_every_stage_without_stopping(completed_study) -> None:
    progress = json.loads(
        (completed_study["run_root"] / "progress.json").read_text(encoding="utf-8")
    )
    assert progress["stages"]["development"] == "complete"
    assert progress["stages"]["development_validation"] == "complete"
    assert progress["stages"]["strategy_selection"] == "complete"
    assert progress["stages"]["final_refit"] == "complete"
    assert progress["stages"]["frozen_test_prediction"] == "complete"
    assert progress["stages"]["review"] == "complete"
    assert progress["strategy_result_count"] == len(MINI_RESULTS)
    assert progress["model_count"] == MINI_MODELS
    assert completed_study["code"] == 0


def test_whole_study_resume_preserves_every_test_result(mini_study, completed_study):
    output = completed_study['output']
    summary_path = output / 'test/metrics/test_result_summary.parquet'
    before = pd.read_parquet(summary_path)
    refit = json.loads((output / 'final_refit/final_refit_result.json').read_text(encoding='utf-8'))
    paths = [row['model_path'] for row in refit['models']]
    assert len(paths) == len(set(paths)) == MINI_MODELS
    code = _script('run_intraday_ml_open5m_330_study.py',
        *_common(mini_study, output, completed_study['run_root']),
        '--progress', str(completed_study['run_root'] / 'progress.json'),
        '--limit-trees', str(MINI_TREES), '--peak-task-gib', '1',
        *[arg for group in MINI_GROUPS for arg in ('--group-id', group)],
        *[arg for name in MINI_RESULTS for arg in ('--strategy-result-id', name)])
    assert code == 0
    pd.testing.assert_frame_equal(before, pd.read_parquet(summary_path))
    result = json.loads((output / 'test/test_result.json').read_text(encoding='utf-8'))
    assert result['reused_task_count'] == result['completed_task_count'] == len(MINI_RESULTS)


def test_development_covers_every_unit_and_fold(completed_study) -> None:
    result = json.loads(
        (completed_study["output"] / "development" / "development_result.json")
        .read_text(encoding="utf-8")
    )
    assert result["work_unit_count"] == len(MINI_GROUPS) * MINI_TREES
    assert result["pair_unit_count"] == MINI_TREES
    # A pair unit holds two candidates, so candidates outnumber units.
    assert result["candidate_count"] == (len(MINI_GROUPS) + 1) * MINI_TREES
    assert result["fold_count"] == 2
    assert result["expected_task_count"] == len(MINI_GROUPS) * MINI_TREES * 2
    assert result["completed_task_count"] == result["expected_task_count"]
    assert result["failed_task_count"] == 0
    assert result["correctness_passed"] is True
    assert result["scratch_orphans"] == []


def test_per_round_metrics_carry_sharpe_accumulators(completed_study) -> None:
    metrics = pd.read_parquet(
        completed_study["output"] / "development" / "metrics"
        / "per_round_metrics.parquet"
    )
    for prefix in ("long", "short", "long_short"):
        for suffix in ("n", "sum", "sum_sq"):
            assert f"{prefix}_{suffix}" in metrics.columns
    # Diagnostics survive alongside them.
    for name in ("mean_daily_rankic", "mean_ndcg_at_10", "mean_ndcg_at_20"):
        assert name in metrics.columns
    # The joint pair wrote rows under the joined method id.
    joined = [
        value for value in metrics["method_id"].unique() if "+" in str(value)
    ]
    assert joined


def test_every_method_keeps_its_lanes(completed_study) -> None:
    selection = pd.read_parquet(
        completed_study["output"] / "development" / "development_selection.parquet"
    )
    assert len(selection) == len(MINI_RESULTS)
    assert set(selection["strategy_result_id"]) == set(MINI_RESULTS)
    assert (selection["selected_iteration"] >= 1).all()
    assert (selection["fold_count"] == 2).all()
    assert set(selection["sharpe_metric"]) <= {
        "long_sharpe", "short_sharpe", "long_short_sharpe",
    }
    # The regression method produced two rows that were chosen independently.
    regression = selection[selection["family"] == "regression"]
    assert len(regression) == 2
    assert set(regression["result_id"]) == {
        "regression_pure_long", "regression_long_short",
    }
    receipt = json.loads(
        (completed_study["output"] / "development" / "development_selection.json")
        .read_text(encoding="utf-8")
    )
    assert receipt["status"] == "pass"
    assert receipt["strategy_result_count"] == len(MINI_RESULTS)
    assert receipt["model_count"] == MINI_MODELS
    assert receipt["sharpe_formula"] == "sqrt(252) * mean / std(ddof=1)"
    assert receipt["sharpe_source"] == "concatenated_development_oof_daily_returns"
    assert receipt["diagnostics_may_not_select"] is True


def test_joint_pair_is_one_row_naming_two_models(completed_study) -> None:
    selection = pd.read_parquet(
        completed_study["output"] / "development" / "development_selection.parquet"
    )
    joint = selection[selection["is_joint"]]
    assert len(joint) == 1
    row = joint.iloc[0]
    assert row["sharpe_metric"] == "long_short_sharpe"
    assert len(str(row["method_id"]).split("+")) == 2
    assert "LONG10" in row["target_id"] and "SHORT10" in row["target_id"]


def test_one_refit_per_selected_model(completed_study) -> None:
    refit = json.loads(
        (completed_study["output"] / "final_refit" / "final_refit_result.json")
        .read_text(encoding="utf-8")
    )
    assert refit["status"] == "pass"
    assert refit["scope"] == "every_selected_strategy_result"
    assert refit["refit_count_rule"] == "one_per_selected_model"
    assert refit["strategy_result_count"] == len(MINI_RESULTS)
    assert refit["model_count"] == MINI_MODELS
    assert refit["failed_task_count"] == 0
    assert refit["reads_test"] is False
    models = refit["models"]
    assert len(models) == MINI_MODELS
    for model in models:
        assert model["history_ends_at_development_end"] is True
        assert model["reads_test"] is False
        for field in (
            "objective", "history_policy", "tree_params", "seed",
            "backend_identity", "selected_iteration", "preprocessing",
        ):
            assert field in model["frozen"]
    # The joint pair's two models share one tree and one round.
    pair = [
        model for model in models
        if model["strategy_result_id"] == "rank10_pair_long_short-full_no_decay"
    ]
    assert len(pair) == 2
    assert len({model["tree_id"] for model in pair}) == 1
    assert len({model["selected_iteration"] for model in pair}) == 1


def test_test_scores_every_result_and_never_retrains(completed_study) -> None:
    result = json.loads(
        (completed_study["output"] / "test" / "test_result.json")
        .read_text(encoding="utf-8")
    )
    assert result["mode"] == "frozen_model_prediction"
    assert result["strategy_result_count"] == len(MINI_RESULTS)
    assert result["model_count"] == MINI_MODELS
    assert result["test_refit_count"] == 0
    assert result["retraining_in_test"] is False
    assert result["expected_task_count"] == len(MINI_RESULTS)
    assert result["completed_task_count"] == len(MINI_RESULTS)
    assert result["failed_task_count"] == 0
    assert result["test_informs_any_selection"] is False
    assert result["is_final_model_selection_set"] is False
    assert result["is_untouched_confirmatory_holdout"] is False
    assert result["holdout_caveat"].strip()
    assert result["test_date_count"] == len(TEST_DAYS)


def test_frozen_model_history_ends_before_every_test_day(completed_study) -> None:
    receipts = sorted(
        (completed_study["output"] / "test" / "tasks")
        .rglob("prediction_receipt.json")
    )
    assert len(receipts) == len(MINI_RESULTS)
    for path in receipts:
        receipt = json.loads(path.read_text(encoding="utf-8"))
        assert receipt["retraining_in_test"] is False
        assert all(count >= 1 for count in receipt["frozen_tree_counts"])
        assert receipt["model_history_end"] < receipt["prediction_start"]
        assert receipt["prediction_date_count"] == len(TEST_DAYS)
    # The joint result loaded both legs.
    joint = [
        json.loads(path.read_text(encoding="utf-8")) for path in receipts
        if json.loads(path.read_text(encoding="utf-8"))["model_count"] == 2
    ]
    assert len(joint) == 1


def test_review_reports_every_result_and_ranks_nothing(completed_study) -> None:
    report = json.loads(
        (completed_study["output"] / "test" / "review" / "test_report.json")
        .read_text(encoding="utf-8")
    )
    assert report["strategy_result_count"] == len(MINI_RESULTS)
    assert report["model_count"] == MINI_MODELS
    assert report["retraining_in_test"] is False
    assert report["test_refit_count"] == 0
    assert report["diagnostics_did_not_select"] is True
    review = (
        completed_study["output"] / "test" / "review" / "review.html"
    ).read_text(encoding="utf-8")
    assert "one-shot out-of-sample" in review
    assert "selected" in review
    assert (
        completed_study["output"] / "test" / "review" / "review_tables.csv"
    ).is_file()


def test_final_validation_passes_on_a_complete_run(completed_study) -> None:
    report = json.loads(
        (completed_study["output"] / "final_validation.json").read_text(encoding="utf-8")
    )
    assert report["failed_checks"] == []
    assert report["status"] == "pass"
    names = {row["check"] for row in report["checks"]}
    assert {
        "selection_one_row_per_strategy_result",
        "all_method_configurations_preserved",
        "sharpe_came_from_the_concatenated_oof",
        "sharpe_formula_is_frozen",
        "diagnostics_did_not_select",
        "every_regression_method_has_two_independent_lanes",
        "joint_results_name_two_models_on_one_tree_and_round",
        "one_refit_per_selected_model",
        "every_frozen_model_stopped_at_development_end",
        "joint_pairs_share_tree_and_round",
        "test_scored_every_strategy_result",
        "test_did_not_retrain",
        "test_informs_no_selection",
        "test_covered_every_test_date",
    } <= names
    assert report["expected_strategy_result_count"] == len(MINI_RESULTS)
    assert report["expected_model_count"] == MINI_MODELS
    assert report["unapproved_defaults"] == []


def test_resuming_reuses_only_identity_matching_work(mini_study, completed_study) -> None:
    output = mini_study["root"] / "resume"
    run_root = mini_study["root"] / "resume-run"
    run_root.mkdir(parents=True, exist_ok=True)
    import shutil

    shutil.copytree(completed_study["output"] / "development", output / "development")
    code = _script(
        "run_intraday_ml_open5m_330_development.py",
        *_common(mini_study, output / "development", run_root),
        "--limit-trees", str(MINI_TREES), "--peak-task-gib", "1",
        *[arg for group in MINI_GROUPS for arg in ("--group-id", group)],
    )
    assert code == 0
    result = json.loads(
        (output / "development" / "development_result.json").read_text(encoding="utf-8")
    )
    assert result["reused_task_count"] == len(MINI_GROUPS) * MINI_TREES * 2
    assert result["newly_completed_task_count"] == 0


def test_final_refit_refuses_to_start_without_a_validated_selection(
    mini_study, completed_study,
) -> None:
    import shutil

    output = mini_study["root"] / "nosel"
    run_root = mini_study["root"] / "nosel-run"
    run_root.mkdir(parents=True, exist_ok=True)
    development = output / "development"
    shutil.copytree(completed_study["output"] / "development", development)
    receipt_path = development / "development_selection.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["status"] = "fail"
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    code = _script(
        "run_intraday_ml_open5m_330_final_refit.py",
        *_common(mini_study, output / "final_refit", run_root),
        "--development-output", str(development),
    )
    assert code != 0


def test_test_refuses_to_start_without_a_frozen_model(
    mini_study, completed_study,
) -> None:
    import shutil

    output = mini_study["root"] / "nomodel"
    run_root = mini_study["root"] / "nomodel-run"
    run_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        completed_study["output"] / "development", output / "development",
    )
    shutil.copytree(
        completed_study["output"] / "final_refit", output / "final_refit",
    )
    (output / "final_refit" / "final_refit_result.json").unlink()
    code = _script(
        "run_intraday_ml_open5m_330_test.py",
        *_common(mini_study, output / "test", run_root),
        "--development-output", str(output / "development"),
        "--final-refit-output", str(output / "final_refit"),
    )
    assert code != 0


def test_validator_fails_an_incomplete_run(mini_study, completed_study) -> None:
    import shutil

    output = mini_study["root"] / "partial"
    run_root = mini_study["root"] / "partial-run"
    run_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(completed_study["output"], output)
    result_path = output / "test" / "test_result.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["retraining_in_test"] = True
    result["test_refit_count"] = 2
    result_path.write_text(json.dumps(result), encoding="utf-8")
    code = _script(
        "validate_intraday_ml_open5m_330_study.py",
        *_common(mini_study, output, run_root),
        "--development-output", str(output / "development"),
        "--final-refit-output", str(output / "final_refit"),
        "--test-output", str(output / "test"),
    )
    assert code != 0
    report = json.loads(
        (output / "final_validation.json").read_text(encoding="utf-8")
    )
    assert "test_did_not_retrain" in report["failed_checks"]
    assert report["status"] == "fail"


# --------------------------------------------------------------------------
# Launcher
# --------------------------------------------------------------------------

def test_launcher_is_plain_bash_with_no_leaked_substitution(tmp_path) -> None:
    out = tmp_path / "launcher.sh"
    code = _script(
        "render_intraday_ml_open5m_330_launcher.py",
        "--run-id", "open5m-330-lgbm-development-20260920T000000Z-abcdef1",
        "--run-root", "/home/wenjie/hdd-store/scratch/sirui/run",
        "--hot-root", "/tmp/sirui-open5m-330/run",
        "--output", "/home/wenjie/hdd-store/outputs/sirui/open5m-330-lightgbm/run",
        "--inputs", "/home/wenjie/hdd-store/outputs/sirui/open5m-330-inputs",
        "--labels-root", "/home/wenjie/hdd-store/outputs/sirui/open5m-330-labels",
        "--revision", "0" * 40, "--out", str(out),
    )
    assert code == 0
    script = out.read_text(encoding="utf-8")
    assert script.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in script
    assert "--memory-max 100G" in script
    assert "--lock-name heavy_task" in script
    assert "$!" not in script
    assert "\r" not in script
    # The only command substitutions are the two deliberate git guards.
    assert script.count("$(") == 2
    assert '"$(git rev-parse HEAD)"' in script
    assert '"$(git status --porcelain=v1)"' in script


def test_launcher_requires_a_full_revision(tmp_path) -> None:
    code = _script(
        "render_intraday_ml_open5m_330_launcher.py",
        "--run-id", "run", "--run-root", "/r", "--hot-root", "/h",
        "--output", "/o", "--inputs", "/i", "--labels-root", "/l",
        "--revision", "abc1234", "--out", str(tmp_path / "launcher.sh"),
    )
    assert code != 0


# --------------------------------------------------------------------------
# Candidate manifest entry point
# --------------------------------------------------------------------------

def test_candidate_manifest_entry_point(tmp_path) -> None:
    out = tmp_path / "manifest"
    code = _script(
        "build_intraday_ml_open5m_330_candidate_manifest.py",
        "--config", str(DEFAULT_CONFIG_PATH), "--out", str(out),
    )
    assert code == 0
    manifest = json.loads(
        (out / "tree_candidate_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["counts"]["formal_candidate_count"] == (
        manifest["counts"]["tree_candidate_count"] * 133
    )
    assert manifest["counts"]["fold_fit_count"] == (
        manifest["counts"]["formal_candidate_count"] * 15
    )
    assert len(manifest["sha256"]) == 64
