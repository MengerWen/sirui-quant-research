"""Contract tests for the 330-factor Open5m LightGBM study."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_contract import (
    CONTRACT_SCHEMA_VERSION,
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
    max_boost_round_for_learning_rate,
    monthly_expanding_folds,
    monthly_test_refit_schedule,
)


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def contract():
    return load_open5m_330_contract(DEFAULT_CONFIG_PATH)


def _synthetic_trading_days(start: date, end: date) -> tuple[date, ...]:
    """Weekday calendar used only to exercise fold arithmetic."""

    days: list[date] = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return tuple(days)


def test_default_config_is_shipped_and_named() -> None:
    assert DEFAULT_CONFIG_PATH.is_file()
    payload = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    assert payload["schema_version"] == CONTRACT_SCHEMA_VERSION


def test_date_boundaries_are_frozen(contract) -> None:
    dates = contract.dates
    assert (dates.full_sample_start, dates.full_sample_end) == (
        date(2024, 1, 2), date(2026, 6, 30),
    )
    assert dates.full_sample_trading_days == 601
    assert (dates.initial_train_start, dates.initial_train_end) == (
        date(2024, 1, 2), date(2024, 6, 30),
    )
    assert dates.initial_train_trading_days == 117
    assert (dates.development_start, dates.development_end) == (
        date(2024, 1, 2), date(2025, 9, 30),
    )
    assert dates.development_trading_days == 425
    assert dates.development_oof_trading_days == 308
    assert dates.development_fold_count == 15
    assert (dates.test_start, dates.test_end) == (
        date(2025, 10, 9), date(2026, 6, 30),
    )
    assert dates.test_trading_days == 176
    assert dates.test_month_count == 9
    assert (
        dates.development_trading_days - dates.initial_train_trading_days
        == dates.development_oof_trading_days
    )


def test_monthly_expanding_folds_are_forward_and_exhaustive() -> None:
    development = _synthetic_trading_days(date(2024, 1, 2), date(2025, 9, 30))
    folds = monthly_expanding_folds(development, initial_train_end=date(2024, 6, 30))
    assert len(folds) == 15
    assert [fold.fold_id for fold in folds][:2] == ["fold_2024-07", "fold_2024-08"]
    assert folds[-1].fold_id == "fold_2025-09"
    covered: list[date] = []
    for fold in folds:
        assert max(fold.train_dates) < min(fold.validation_dates)
        assert fold.train_dates == tuple(
            day for day in development if day < min(fold.validation_dates)
        )
        covered.extend(fold.validation_dates)
    assert tuple(covered) == tuple(day for day in development if day > date(2024, 6, 30))
    assert len(set(covered)) == len(covered)
    assert folds[0].train_dates[-1] <= date(2024, 6, 30)


def test_monthly_expanding_folds_reject_unsorted_or_duplicated_dates() -> None:
    development = list(_synthetic_trading_days(date(2024, 1, 2), date(2025, 9, 30)))
    with pytest.raises(ContractError):
        monthly_expanding_folds(
            tuple(reversed(development)), initial_train_end=date(2024, 6, 30),
        )
    with pytest.raises(ContractError):
        monthly_expanding_folds(
            tuple(development + development[-1:]), initial_train_end=date(2024, 6, 30),
        )


def test_monthly_refit_schedule_covers_nine_natural_months() -> None:
    test_days = _synthetic_trading_days(date(2025, 10, 9), date(2026, 6, 30))
    months = monthly_test_refit_schedule(test_days)
    assert len(months) == 9
    assert [month.month_id for month in months][0] == "2025-10"
    assert [month.month_id for month in months][-1] == "2026-06"
    assert sum(len(month.prediction_dates) for month in months) == len(test_days)
    for month in months:
        assert month.refit_cutoff < min(month.prediction_dates)


def test_three_sources_and_330_columns(contract) -> None:
    features = contract.features
    assert features.expected_column_count == 330
    assert [source.source_id for source in features.sources] == [
        "old_factor_bank", "cancel_phase_buy", "cancel_phase_sell", "depth_match",
    ]
    assert sum(source.expected_column_count for source in features.sources) == 330
    assert features.sources[0].expected_column_count == 258
    assert {source.direction_namespace for source in features.sources} == {
        None, "buy", "sell",
    }
    for source in features.sources:
        assert "{date}" in source.path_template


def test_exclusion_table_is_exact(contract) -> None:
    exclusions = contract.features.exclusions
    assert exclusions.both_directions == (
        "f87", "f88", "f89", "f90", "f93", "f94", "f95", "f129", "f130", "f135",
    )
    assert len(exclusions.both_directions) * 2 == 20
    assert exclusions.single_direction == (
        ("f110", "sell"), ("f111", "buy"), ("f112", "sell"), ("f113", "buy"),
        ("f114", "sell"), ("f115", "buy"),
    )
    assert exclusions.diagnostic == ("f22", "f23", "f24", "f25")
    assert exclusions.cancel_phase_total_excluded is True
    assert exclusions.retained_despite_similar_names == ("f96", "f97")


def test_label_windows_and_tradability(contract) -> None:
    label = contract.label
    assert label.entry_window == ("09:35:00", "09:36:00", "left")
    assert label.exit_window == ("09:45:00", "09:46:00", "left")
    assert label.substitute_price_allowed is False
    assert label.limit_band_tolerance == pytest.approx(0.005)
    assert label.exit_trade_affects_selection is False
    assert label.long_ranker_excludes == "no_long"
    assert label.short_ranker_excludes == "no_short"
    assert label.valid_label_floor_absolute == 1000
    assert label.valid_label_floor_fraction == pytest.approx(0.5)
    assert label.minimum_valid_labels(1200) == 1000
    assert label.minimum_valid_labels(4000) == 2000
    assert label.minimum_valid_labels(4001) == 2001


def test_preprocessing_uses_soft_compression_not_clip10(contract) -> None:
    pre = contract.preprocessing
    assert pre.hard_clip is False
    assert pre.soft_compression_threshold == pytest.approx(6.0)
    assert pre.mad_normalizer == pytest.approx(1.4826)
    assert pre.iqr_normalizer == pytest.approx(1.349)
    assert pre.quantile_interpolation == "linear"
    assert pre.ranking_label_from_raw_return is True
    assert pre.feature_scaling_independent_of_label_validity is True


def test_method_count_is_exactly_133(contract) -> None:
    methods = contract.methods
    assert len(methods.regression_targets) == 5
    assert len(methods.ranking_targets) == 4
    assert len(methods.histories) == 7
    assert methods.regression_date_weight_alphas == (0.0, 0.5, 1.0)
    assert methods.expected_regression_method_count == 5 * 3 * 7 == 105
    assert methods.expected_ranking_method_count == 4 * 7 == 28
    assert methods.expected_method_count == 133
    rows = methods.method_candidates()
    assert len(rows) == 133
    assert len({row["method_id"] for row in rows}) == 133
    regression = [row for row in rows if row["family"] == "regression"]
    ranking = [row for row in rows if row["family"] == "ranking"]
    assert len(regression) == 105 and len(ranking) == 28
    assert {row["date_weight_alpha"] for row in ranking} == {0.0}
    assert {row["objective"] for row in ranking} == {"lambdarank"}
    assert {row["objective"] for row in regression} == {"regression_l2", "huber"}
    huber = sorted(
        {row["objective_alpha"] for row in regression if row["objective"] == "huber"}
    )
    assert huber == [1.0, 1.5, 2.0]


def test_history_policies_are_unambiguous(contract) -> None:
    histories = {policy.history_id: policy for policy in contract.methods.histories}
    assert set(histories) == {
        "full_no_decay", "full_hl20", "full_hl60", "full_hl120", "full_hl252",
        "rolling_120", "rolling_252",
    }
    assert histories["full_no_decay"].half_life is None
    assert histories["full_hl60"].mode == "full" and histories["full_hl60"].half_life == 60
    assert histories["rolling_252"].mode == "rolling"
    assert histories["rolling_252"].window == 252
    assert histories["rolling_252"].half_life is None


def test_ranking_contract_freezes_lambdarank_shape(contract) -> None:
    ranking = contract.methods.ranking
    assert ranking.group_unit == "trading_day"
    assert ranking.relevance_levels == 100
    assert ranking.nonzero_tail_levels == 10
    assert ranking.tail_label_gain == (1, 2, 3, 4, 5, 6, 7, 8, 9, 10)
    assert ranking.lambdarank_norm is True
    assert ranking.rank_xendcg_forbidden is True
    gain = ranking.label_gain()
    assert len(gain) == 100
    assert gain[:90] == [0.0] * 90
    assert gain[90] == pytest.approx(1.0)
    assert gain[99] > gain[98] > gain[91]
    assert ranking.truncation_level(0.10, 4000) == 403
    assert ranking.truncation_level(0.20, 4001) == 804


def test_backend_identity_is_cpu(contract) -> None:
    backend = contract.backend_identity
    assert backend.device_type == "cpu"
    assert backend.use_quantized_grad is False
    assert backend.deterministic is True
    assert backend.force_col_wise is True
    assert backend.force_row_wise is False
    assert backend.boosting_type == "gbdt"
    assert backend.effective_parameters_read_back_from_booster is True
    assert "cuda" in contract.tree_constraints.forbidden_features


def test_round_paths_follow_the_learning_rate_table(contract) -> None:
    rounds = contract.rounds
    assert rounds.automatic_early_stopping is False
    assert rounds.refit_per_round_forbidden is True
    assert max_boost_round_for_learning_rate(0.10, rounds) == 1000
    assert max_boost_round_for_learning_rate(0.05, rounds) == 2000
    assert max_boost_round_for_learning_rate(0.03, rounds) == 4000
    assert max_boost_round_for_learning_rate(0.01, rounds) == 10000
    # Legacy anchors carry off-axis learning rates; the derived rule keeps the
    # tabled ceiling rather than inventing an untabled round count.
    assert max_boost_round_for_learning_rate(0.02, rounds) == 10000
    with pytest.raises(ContractError):
        max_boost_round_for_learning_rate(0.0, rounds)


def test_evaluation_rules_are_frozen(contract) -> None:
    evaluation = contract.evaluation
    assert evaluation.selection_size_formula == "ceil(q * N)"
    assert evaluation.boundary_ties_all_included is True
    assert evaluation.backfill_after_exclusion is False
    assert evaluation.overlap_netting is True
    assert evaluation.costs_included is False
    assert evaluation.short20_ranker_portfolio == "highest_score_group"
    assert evaluation.proportional_ndcg == (0.10, 0.20)
    assert evaluation.report_mean_std_effective_days is True
    assert evaluation.sharpe_formula == "sqrt(252) * mean / std(ddof=1)"
    assert [item.portfolio_id for item in evaluation.portfolios] == [
        "pure_long_top20", "pure_short_bottom20", "long_short_top10_bottom10",
    ]


def test_development_selector_is_per_candidate(contract) -> None:
    selection = contract.selection
    assert selection.scope == "per_formal_candidate"
    assert selection.cross_candidate_elimination is False
    assert selection.regression_primary_metric == "mean_daily_rankic"
    assert selection.metric_source == "development_oof"
    assert selection.tie_tolerance == pytest.approx(1e-12)
    assert selection.tie_break_order == (
        "worst_fold_metric_desc", "fold_std_asc", "iteration_asc",
    )
    assert selection.automatic_continue_to_test is True
    assert selection.primary_metric_for("R1") == "mean_daily_rankic"
    assert selection.primary_metric_for("R5") == "mean_daily_rankic"
    assert selection.primary_metric_for("LONG20") == "mean_ndcg_at_20"
    assert selection.primary_metric_for("LONG10") == "mean_ndcg_at_10"
    assert selection.primary_metric_for("SHORT20") == "mean_ndcg_at_20_short"
    assert selection.primary_metric_for("SHORT10") == "mean_ndcg_at_10_short"
    with pytest.raises(ContractError):
        selection.primary_metric_for("R9")


def test_test_stage_is_monthly_expanding_and_is_the_selection_set(contract) -> None:
    test = contract.test
    assert test.mode == "monthly_expanding_refit"
    assert test.refit_boundary == "first_trading_day_of_each_test_month"
    assert test.rolling_history_window_preserved is True
    assert test.is_final_model_selection_set is True
    assert test.is_untouched_confirmatory_holdout is False
    assert test.automatic_winner_declaration is False
    assert test.composite_score_forbidden is True
    assert "rank_long_short" in test.ranking_columns


def test_execution_forbids_runtime_pruning(contract) -> None:
    execution = contract.execution
    assert execution.seed == 20260918
    assert execution.seeds_per_candidate == 1
    assert execution.successive_halving_forbidden is True
    assert execution.runtime_early_stopping_forbidden is True
    assert execution.runtime_candidate_elimination_forbidden is True
    assert execution.guard_memory_max == "100G"
    assert [item.topology_id for item in execution.resource_topologies] == [
        "1x16", "2x8", "4x4", "8x2",
    ]
    assert "candidates" in execution.runtime_config_may_not_change
    assert "threads_per_task" in execution.runtime_config_may_change


def test_unapproved_defaults_are_declared(contract) -> None:
    keys = {row.key for row in contract.unapproved_defaults}
    assert {
        "candidate_generator", "max_boost_round_path", "seed",
        "seeds_per_candidate", "ranker_subsampling", "test_refit_schedule",
    } <= keys
    for row in contract.unapproved_defaults:
        assert row.status.endswith("not_user_approved")
        assert row.source


def test_contract_hash_is_stable_and_content_bound(contract, tmp_path) -> None:
    digest = contract.contract_hash()
    assert len(digest) == 64
    assert load_open5m_330_contract(DEFAULT_CONFIG_PATH).contract_hash() == digest
    payload = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    payload["dates"]["development_trading_days"] = 424
    altered = tmp_path / "altered.yaml"
    altered.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ContractError):
        load_open5m_330_contract(altered)


def test_unknown_fields_and_old_schema_are_rejected(tmp_path) -> None:
    payload = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    unknown = dict(payload)
    unknown["surprise_section"] = {"a": 1}
    path = tmp_path / "unknown.yaml"
    path.write_text(yaml.safe_dump(unknown, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ContractError):
        load_open5m_330_contract(path)

    nested = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    nested["label"]["clip"] = 10.0
    nested_path = tmp_path / "nested.yaml"
    nested_path.write_text(yaml.safe_dump(nested, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ContractError):
        load_open5m_330_contract(nested_path)

    legacy = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    legacy["schema_version"] = "intraday_ml_no_rf_v2"
    legacy_path = tmp_path / "legacy.yaml"
    legacy_path.write_text(yaml.safe_dump(legacy, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ContractError):
        load_open5m_330_contract(legacy_path)


def test_contract_does_not_reuse_the_old_127_factor_identity(contract) -> None:
    normalized = contract.normalized_payload()
    assert normalized["study_id"] == "open5m_330_v1"
    assert normalized["storage"]["output_prefix"] == "open5m-330-lightgbm"
    text = repr(normalized)
    assert "clip10" not in text
    assert "no_rf" not in text
