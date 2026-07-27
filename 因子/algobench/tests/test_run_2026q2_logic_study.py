from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import sys

import pandas as pd
import pytest
import yaml

from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_engine import EngineConfig, FormalFactorEngine, PreregisterCatalog
from algobench.formal_scorers import build_formal_scorer_registry
from algobench.paths import formal_panel_root


REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER = REPO_ROOT / "scripts" / "run_2026q2_logic_study.sh"
STUDY_CONFIG = (
    REPO_ROOT / "因子" / "algobench" / "configs" / "formal_logic_eval_2026q2.yaml"
)
EVALUATION_CONFIG = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_evaluation_windows_v1.yaml"
)
INTRADAY_FEASIBILITY_STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v2.yaml"
)


def _load_control():
    path = REPO_ROOT / "scripts" / "formal_study_control.py"
    spec = importlib.util.spec_from_file_location("formal_study_control_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_runner_is_continuous_and_has_no_human_gate_tokens():
    text = RUNNER.read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in text
    for token in (
        "read",
        "approval",
        "user-input",
        "passed_ic",
        "failed_logic",
        "retain_by_return",
        "reject_by_return",
    ):
        assert re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", text) is None
    assert "step7a_preflight.sh" not in text
    assert "step7a_canary.sh" not in text
    assert "step7a_formal.sh" not in text


def test_intraday_feasibility_study_freezes_open3m_candidate_contract():
    study = yaml.safe_load(
        INTRADAY_FEASIBILITY_STUDY.read_text(encoding="utf-8")
    )

    assert study["evaluation_ids"] == [
        "intraday_open3m_vwap0944_0945_v1"
    ]
    assert study["candidate_pairing"]["pair_candidate_window_seconds"] == 3.0
    assert study["candidate_pairing"]["pair_candidate_window_events"] is None
    assert study["candidate_pairing"]["sequence"] == "seq_both"
    assert study["response"]["response_lookback_seconds"] == 1.0
    assert study["calibration"]["return_labels_read"] is False
    assert study["calibration"]["placebo_enabled"] is False
    assert study["evaluation"]["evaluation_ids"] == [
        "intraday_open3m_vwap0944_0945_v1"
    ]


def test_runner_contains_the_frozen_dual_window_sequence():
    text = RUNNER.read_text(encoding="utf-8")
    ordered = (
        "formal_study_control.py preflight",
        "python -u scripts/fetch_l1_turnover.py",
        "python -u scripts/build_liquidity_groups.py",
        "--phase calibration",
        "scripts/build_hist_observations.py",
        "scripts/calibrate_kernel_scales.py",
        "scripts/build_hist_baselines.py",
        "--phase evaluation",
        "scripts/evaluate_formal_factors.py",
        "formal_study_control.py prepare",
        "scripts/build_formal_notebooks.py",
        "formal_study_control.py complete",
    )
    position = 0
    for value in ordered:
        position = text.index(value, position) + len(value)
    assert "for WINDOW_ID in open1h_v1 open3m_v1" in text
    assert text.count("python -u scripts/build_liquidity_groups.py") == 1
    assert text.count("python -u scripts/fetch_l1_turnover.py") == 1
    assert text.count("python -u scripts/build_hist_observations.py") == 1
    assert "SIRUI_LIQUIDITY_MEMBERSHIP_HASH" in text
    assert "liquidity_group_2026q2_dates_v1.parquet" in text
    assert "interday_open1h_formal9_v1" in text
    assert "intraday_open3m_vwap0944_0945_v1" in text
    assert "--train-artifact-mode sufficient" in text
    assert "--pair-scoring-mode stream" in text
    assert text.count("--train-artifact-mode sufficient") == 2
    assert text.count("--pair-scoring-mode stream") == 2
    assert "--event-replay-mode fused" in text
    assert 'WINDOW_CALIBRATION_ROOT="$ROOT/calibration/$WINDOW_ID"' in text
    assert 'chmod -R a-w "$WINDOW_CALIBRATION_ROOT/historical"' in text
    assert "/parameters" in text
    assert "--no-build-labels" in text
    assert "--build-labels" in text
    assert "scripts/run_guarded.py" in text
    assert "--memory-max 100G" in text
    assert "--lock-name heavy_task" in text
    assert "--watchdog-timeout 7200" in text
    assert "--resume" not in text
    assert "STUDY_COMPLETE.json" not in text
    assert text.count("FORMAL_STUDY_RESULT.json") >= 2
    assert "FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json" in text
    assert 'SIRUI_STUDY_OUTPUT_ROOT:?' in text
    assert 'SIRUI_STUDY_SCRATCH_ROOT:?' in text
    assert 'SIRUI_EXPECTED_REVISION:?' in text
    assert 'SIRUI_NOTEBOOK_TARGET_ROOT:?' in text
    assert 'SIRUI_NOTEBOOK_STAGING_ROOT:?' in text
    assert 'test ! -e "$STUDY_BASE"' in text
    assert 'export SIRUI_OUTPUT_ROOT="$STUDY_BASE"' in text
    assert 'export SIRUI_SCRATCH_ROOT="$SCRATCH_ROOT"' in text
    assert 'guarded "q2_notebooks_$SHORT_REVISION"' in text
    assert '--execute' in text
    assert 'NOTEBOOK_EXECUTION_MANIFEST.json' in text
    assert "scripts/build_nonrandom_placebo.py" not in text
    assert "scripts/build_idio_decomposition.py" not in text
    assert "nonrandom_placebo_v1" not in text
    assert "idiosyncratic_active_v1" not in text
    assert "q2_idio_" not in text
    assert "panel_stage2_nonrandom" not in text
    assert "pair_candidates" not in text
    assert '--turnover-manifest "$TURNOVER_MANIFEST"' in text
    assert "l1_turnover_rate_2026q2_calibweek_v1.parquet" in text
    assert '--registry "$REGISTRY"' in text
    assert "for OMITTED_KIND in cancel_intensity lifetime response_latency" in text
    assert (
        "for OMITTED_FRAGMENT in hist_cancel_observations "
        "hist_lifetime_observations hist_response_observations"
    ) in text
    assert "${OMITTED_KIND}_size_references.parquet" in text


def test_q2_evaluation_streams_pairs_and_applies_current_record_inventory():
    window = load_formal_evaluation_specs(EVALUATION_CONFIG).factor_windows[
        "open3m_v1"
    ]
    catalog = PreregisterCatalog.from_path(
        REPO_ROOT / "PLAN" / "factor_preregister_2026q2_logic.yaml",
        frozen_parameters_path=None,
        window_spec=window,
    )
    engine = FormalFactorEngine(
        catalog=catalog,
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            phase="score",
            train_artifact_mode="sufficient",
            pair_scoring_mode="stream",
            event_replay_mode="fused",
            window_spec=window,
        ),
    )

    execution = engine.pair_execution_plan().require_valid()
    assert execution.create_parquet_sink is False
    assert execution.persist_full_pairs is False
    assert not any(
        specification.specification_id.startswith(
            ("f08_", "f09_", "f48_", "f49_", "f50_", "f53_")
        )
        for specification in catalog.specifications
    )
    assert not any(
        any(
            token in column
            for token in (
                "__base_f08__", "__base_f09__", "__base_f48__",
                "__base_f49__", "__base_f50__", "__base_f53__",
            )
        )
        for column in engine.formal_columns
    )
    assert len(engine.formal_columns) == 165
    assert engine.historical_baseline_kinds == ("activity",)
    retained = {item.base_logic for item in engine.specifications}
    assert {"cancel_urgency", "soft_repost"}.issubset(retained)
    assert {
        "best_quote_response",
        "queue_dilution_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
    }.issubset(retained)


def test_control_enumerates_only_complete_frozen_q2_window_shards(tmp_path: Path):
    control = _load_control()
    specs = load_formal_evaluation_specs(EVALUATION_CONFIG)
    days = ("2026-04-01", "2026-04-02")
    for binding in specs.evaluations:
        window = specs.factor_windows[binding.factor_window_id]
        shard_root = formal_panel_root(
            tmp_path, window_token=window.output_token
        ) / "shards"
        shard_root.mkdir(parents=True, exist_ok=True)
        for day in days:
            (shard_root / f"date={day}.parquet").write_bytes(b"fixture")
    mapping = (
        tmp_path
        / "calibration"
        / "liquidity"
        / "liquidity_group_2026q2_dates_v1.parquet"
    )
    mapping.parent.mkdir(parents=True)
    pd.DataFrame({"date": days}).to_parquet(mapping, index=False)

    assert control.completed_panel_dates(STUDY_CONFIG, tmp_path) == days

    pd.DataFrame({"date": [*days, "2026-04-03"]}).to_parquet(
        mapping, index=False
    )
    with pytest.raises(ValueError, match="frozen Q2 calendar"):
        control.completed_panel_dates(STUDY_CONFIG, tmp_path)
