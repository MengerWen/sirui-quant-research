"""Frozen research contract for the 330-factor Open5m LightGBM study.

The study is isolated from the 127-factor research line: it owns its schema,
its configuration file, its output prefix and its formal-results links.  Every
field a run depends on is loaded through the strict schema below, so a run
identity is a hash of this contract rather than of an ad-hoc dictionary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

from .contracts import ContractError, logical_hash


CONTRACT_SCHEMA_VERSION = "intraday_ml_open5m_330_lightgbm_v1"
CONFIG_DIR = Path(__file__).resolve().parents[3] / "configs"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "intraday_ml_open5m_330_lightgbm_v1.yaml"

REGRESSION_TARGET_IDS = ("R1", "R2", "R3", "R4", "R5")
RANKING_TARGET_IDS = ("LONG20", "SHORT20", "LONG10", "SHORT10")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(message)


def _exact_keys(payload: Mapping[str, Any], expected: Iterable[str], where: str) -> None:
    expected_set = set(expected)
    actual = set(payload)
    if actual != expected_set:
        missing = sorted(expected_set - actual)
        unknown = sorted(actual - expected_set)
        raise ContractError(
            f"{where} schema drift: missing={missing}, unknown={unknown}"
        )


def _parse_date(value: Any, where: str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ContractError(f"{where} is not an ISO date: {value!r}") from exc
    raise ContractError(f"{where} is not a date: {value!r}")


def _positive_int(value: Any, where: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ContractError(f"{where} must be a positive integer: {value!r}")
    return int(value)


def _float(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractError(f"{where} must be a number: {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise ContractError(f"{where} must be finite")
    return result


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ContractError(f"{where} must be a boolean: {value!r}")
    return value


def _str(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise ContractError(f"{where} must be a nonempty string: {value!r}")
    return value


def _str_tuple(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(item, str) and item for item in value
    ):
        raise ContractError(f"{where} must be a list of nonempty strings")
    return tuple(value)


@dataclass(frozen=True)
class DateBoundaries:
    full_sample_start: date
    full_sample_end: date
    full_sample_trading_days: int
    initial_train_start: date
    initial_train_end: date
    initial_train_trading_days: int
    development_start: date
    development_end: date
    development_trading_days: int
    development_oof_start: date
    development_oof_end: date
    development_oof_trading_days: int
    development_fold_count: int
    test_start: date
    test_end: date
    test_trading_days: int
    test_month_count: int

    def __post_init__(self) -> None:
        _require(
            self.full_sample_start
            == self.initial_train_start
            == self.development_start,
            "full sample, initial train and development must share a start date",
        )
        _require(
            self.initial_train_end < self.development_oof_start
            <= self.development_oof_end == self.development_end,
            "development OOF must be the suffix of development after initial train",
        )
        _require(
            self.development_end < self.test_start <= self.test_end
            == self.full_sample_end,
            "test must follow development and end the full sample",
        )
        _require(
            self.development_trading_days - self.initial_train_trading_days
            == self.development_oof_trading_days,
            "development OOF day count must equal development minus initial train",
        )
        _require(
            self.development_trading_days + self.test_trading_days
            == self.full_sample_trading_days,
            "development and test day counts must close on the full sample",
        )
        _require(
            self.development_fold_count == self.development_oof_month_count(),
            "development fold count must equal the OOF natural-month count",
        )
        _require(
            self.test_month_count == _month_span(self.test_start, self.test_end),
            "test month count must equal the test natural-month span",
        )

    def development_oof_month_count(self) -> int:
        return _month_span(self.development_oof_start, self.development_oof_end)


def _month_span(start: date, end: date) -> int:
    return (end.year - start.year) * 12 + (end.month - start.month) + 1


@dataclass(frozen=True)
class FeatureSource:
    source_id: str
    expected_column_count: int
    path_template: str
    direction_namespace: str | None


@dataclass(frozen=True)
class FeatureExclusions:
    both_directions: tuple[str, ...]
    both_directions_column_count: int
    single_direction: tuple[tuple[str, str], ...]
    single_direction_column_count: int
    diagnostic: tuple[str, ...]
    cancel_phase_total_excluded: bool
    retained_despite_similar_names: tuple[str, ...]

    def __post_init__(self) -> None:
        _require(
            len(self.both_directions) * 2 == self.both_directions_column_count,
            "both-direction exclusion count must be twice the factor count",
        )
        _require(
            len(self.single_direction) == self.single_direction_column_count,
            "single-direction exclusion count must match the listed rows",
        )
        _require(
            not set(self.both_directions) & {name for name, _ in self.single_direction},
            "a factor cannot be both a two-sided and a one-sided exclusion",
        )
        _require(
            not set(self.retained_despite_similar_names) & set(self.both_directions),
            "retained factors must not appear in the exclusion table",
        )


@dataclass(frozen=True)
class FeatureContract:
    expected_column_count: int
    sources: tuple[FeatureSource, ...]
    exclusions: FeatureExclusions
    key_columns: tuple[str, ...]
    preserve_legal_nan: bool
    rescale_factors: bool

    def __post_init__(self) -> None:
        _require(
            sum(source.expected_column_count for source in self.sources)
            == self.expected_column_count,
            "source column counts must close on the expected feature count",
        )
        _require(
            len({source.source_id for source in self.sources}) == len(self.sources),
            "feature source ids must be unique",
        )
        _require(self.rescale_factors is False, "the study must not rescale factors")


@dataclass(frozen=True)
class LabelContract:
    raw_return_formula: str
    entry_window: tuple[str, str, str]
    exit_window: tuple[str, str, str]
    substitute_price_allowed: bool
    full_day_halt_excluded: bool
    keep_st: bool
    keep_new_listing: bool
    keep_delisting_arrangement: bool
    new_listing_marker: str
    limit_band_tolerance: float
    no_long_rule: str
    no_short_rule: str
    regression_keeps_untradable: bool
    long_ranker_excludes: str
    short_ranker_excludes: str
    selection_universe_requires: tuple[str, ...]
    exit_trade_affects_selection: bool
    valid_label_floor_absolute: int
    valid_label_floor_fraction: float

    def __post_init__(self) -> None:
        _require(
            self.substitute_price_allowed is False,
            "substitute entry/exit prices are forbidden",
        )
        _require(
            self.exit_trade_affects_selection is False,
            "a missing exit trade must not change the 09:35 selection set",
        )
        _require(
            self.entry_window[1] <= self.exit_window[0],
            "entry window must close before the exit window opens",
        )
        _require(
            self.entry_window[2] == self.exit_window[2] == "left",
            "VWAP windows are half-open on the left",
        )

    def minimum_valid_labels(self, universe_size: int) -> int:
        """Daily valid-label floor measured on the pre-filter common universe."""

        if universe_size < 0:
            raise ContractError("universe size must be nonnegative")
        return max(
            self.valid_label_floor_absolute,
            math.ceil(self.valid_label_floor_fraction * universe_size),
        )


@dataclass(frozen=True)
class LabelSource:
    """Where the VWAP label and the tradability reference actually come from.

    The shape is the one already proven against the server by
    ``scripts/diagnose_label_soft_compression.py`` over the same 601 days.
    """

    engine: str
    trade_table: str
    instrument_table: str
    daily_bar_table: str
    calendar_table: str
    exchange: str
    code_prefixes: tuple[str, ...]
    code_length: int
    new_listing_sessions: int
    limit_tolerance_is_half_tick: bool
    prior_art: str


@dataclass(frozen=True)
class PreprocessingContract:
    center: str
    scale_primary: str
    mad_normalizer: float
    scale_fallback_1: str
    iqr_normalizer: float
    scale_fallback_2: str
    quantile_interpolation: str
    hard_clip: bool
    soft_compression_threshold: float
    soft_compression_formula: str
    all_equal_finite_sets_to_zero: bool
    nan_preserved: bool
    label_uses_same_robust_rule: bool
    label_all_equal_fails_day: bool
    ranking_label_from_raw_return: bool
    feature_scaling_independent_of_label_validity: bool

    def __post_init__(self) -> None:
        _require(self.hard_clip is False, "hard clipping is not part of this contract")
        _require(
            self.soft_compression_threshold > 0,
            "soft compression threshold must be positive",
        )
        _require(
            self.quantile_interpolation == "linear",
            "quantiles use linear interpolation",
        )


@dataclass(frozen=True)
class RegressionTarget:
    target_id: str
    label: str
    objective: str
    objective_params: Mapping[str, Any]

    @property
    def objective_alpha(self) -> float | None:
        alpha = self.objective_params.get("alpha")
        return None if alpha is None else float(alpha)


@dataclass(frozen=True)
class RankingTarget:
    target_id: str
    objective: str
    side: str
    quantile: float


@dataclass(frozen=True)
class HistoryPolicy:
    history_id: str
    mode: str
    half_life: int | None
    window: int | None

    def __post_init__(self) -> None:
        if self.mode == "full":
            _require(self.window is None, f"{self.history_id}: full history has no window")
        elif self.mode == "rolling":
            _require(
                self.half_life is None and isinstance(self.window, int),
                f"{self.history_id}: rolling history has a window and no half-life",
            )
        else:
            raise ContractError(f"unknown history mode: {self.mode}")


@dataclass(frozen=True)
class RankingContract:
    group_unit: str
    contiguous_groups_required: bool
    relevance_levels: int
    nonzero_tail_levels: int
    tail_label_gain: tuple[int, ...]
    label_gain_transform: str
    lambdarank_norm: bool
    truncation_level_formula: str
    rank_xendcg_forbidden: bool

    def __post_init__(self) -> None:
        _require(
            len(self.tail_label_gain) == self.nonzero_tail_levels,
            "tail label gain must have one entry per nonzero relevance level",
        )
        _require(
            self.nonzero_tail_levels < self.relevance_levels,
            "nonzero tail must be a strict subset of the relevance levels",
        )
        _require(
            self.rank_xendcg_forbidden is True,
            "rank_xendcg must not replace lambdarank",
        )

    def label_gain(self) -> list[float]:
        """LightGBM ``label_gain``: zero except on the target tail."""

        gain = [0.0] * self.relevance_levels
        for offset, value in enumerate(self.tail_label_gain):
            level = self.relevance_levels - self.nonzero_tail_levels + offset
            gain[level] = math.log2(1.0 + float(value))
        # Normalize so the lowest nonzero level is exactly 1.0; LightGBM only
        # requires a nondecreasing positive tail, and this keeps the printed
        # gains readable while preserving the frozen logarithmic shape.
        base = gain[self.relevance_levels - self.nonzero_tail_levels]
        return [value / base for value in gain]

    def truncation_level(self, quantile: float, max_daily_cross_section: int) -> int:
        if not 0 < quantile < 1 or max_daily_cross_section <= 0:
            raise ContractError("lambdarank truncation inputs are invalid")
        return math.ceil(quantile * max_daily_cross_section) + 3


@dataclass(frozen=True)
class MethodContract:
    regression_targets: tuple[RegressionTarget, ...]
    ranking_targets: tuple[RankingTarget, ...]
    ranking: RankingContract
    histories: tuple[HistoryPolicy, ...]
    age_basis: str
    regression_date_weight_alphas: tuple[float, ...]
    ranking_date_weight_alpha: float
    weight_formula: str
    cross_section_count_after_eligibility: bool
    training_weight_mean: float
    expected_regression_method_count: int
    expected_ranking_method_count: int
    expected_method_count: int

    def __post_init__(self) -> None:
        _require(
            tuple(item.target_id for item in self.regression_targets)
            == REGRESSION_TARGET_IDS,
            "regression targets must be exactly R1..R5 in order",
        )
        _require(
            tuple(item.target_id for item in self.ranking_targets)
            == RANKING_TARGET_IDS,
            "ranking targets must be exactly the four preregistered rankers",
        )
        _require(
            len(self.regression_targets)
            * len(self.regression_date_weight_alphas)
            * len(self.histories)
            == self.expected_regression_method_count,
            "regression method count must equal targets x alphas x histories",
        )
        _require(
            len(self.ranking_targets) * len(self.histories)
            == self.expected_ranking_method_count,
            "ranking method count must equal rankers x histories",
        )
        _require(
            self.expected_regression_method_count + self.expected_ranking_method_count
            == self.expected_method_count,
            "method counts must close on the frozen total",
        )
        _require(
            self.ranking_date_weight_alpha == 0.0,
            "rankers weight each day's rows equally inside the day",
        )
        _require(
            self.training_weight_mean == 1.0,
            "training weights normalize to mean one",
        )

    def method_candidates(self) -> tuple[dict[str, Any], ...]:
        """Expand the frozen 133 target/date-weight/history rows."""

        rows: list[dict[str, Any]] = []
        for target in self.regression_targets:
            for alpha in self.regression_date_weight_alphas:
                for history in self.histories:
                    rows.append({
                        "method_id": (
                            f"{target.target_id}-a{_alpha_slug(alpha)}-{history.history_id}"
                        ),
                        "family": "regression",
                        "target_id": target.target_id,
                        "label": target.label,
                        "objective": target.objective,
                        "objective_alpha": target.objective_alpha,
                        "side": None,
                        "quantile": None,
                        "date_weight_alpha": alpha,
                        "history_id": history.history_id,
                        "history_mode": history.mode,
                        "history_half_life": history.half_life,
                        "history_window": history.window,
                    })
        for ranker in self.ranking_targets:
            for history in self.histories:
                rows.append({
                    "method_id": f"{ranker.target_id}-{history.history_id}",
                    "family": "ranking",
                    "target_id": ranker.target_id,
                    "label": "raw_return_percentile",
                    "objective": ranker.objective,
                    "objective_alpha": None,
                    "side": ranker.side,
                    "quantile": ranker.quantile,
                    "date_weight_alpha": self.ranking_date_weight_alpha,
                    "history_id": history.history_id,
                    "history_mode": history.mode,
                    "history_half_life": history.half_life,
                    "history_window": history.window,
                })
        if len(rows) != self.expected_method_count:
            raise ContractError("expanded method rows differ from the frozen count")
        if len({row["method_id"] for row in rows}) != len(rows):
            raise ContractError("method ids are not unique")
        return tuple(rows)


def _alpha_slug(alpha: float) -> str:
    return f"{alpha:g}".replace(".", "p")


@dataclass(frozen=True)
class TreeAxes:
    learning_rate: tuple[float, ...]
    num_leaves: tuple[int, ...]
    max_depth: tuple[int, ...]
    min_data_in_leaf: tuple[int, ...]
    max_bin: tuple[int, ...]
    feature_fraction: tuple[float, ...]
    bagging_fraction: tuple[float, ...]
    lambda_l1: tuple[float, ...]
    lambda_l2: tuple[float, ...]

    AXIS_ORDER = (
        "learning_rate", "num_leaves", "max_depth", "min_data_in_leaf",
        "max_bin", "feature_fraction", "bagging_fraction", "lambda_l1", "lambda_l2",
    )

    def as_mapping(self) -> dict[str, tuple[Any, ...]]:
        return {name: getattr(self, name) for name in self.AXIS_ORDER}


@dataclass(frozen=True)
class TreeConstraints:
    num_leaves_bounded_by_depth: bool
    bagging_freq_when_full: int
    bagging_freq_when_subsampled: int
    ranker_query_level_bagging_required: bool
    max_bin_is_dataset_identity: bool
    forbidden_boosting_types: tuple[str, ...]
    forbidden_features: tuple[str, ...]

    def is_legal(self, row: Mapping[str, Any]) -> bool:
        if self.num_leaves_bounded_by_depth:
            depth = int(row["max_depth"])
            if depth > 0 and int(row["num_leaves"]) > 2 ** depth:
                return False
        return True

    def bagging_freq(self, bagging_fraction: float) -> int:
        return (
            self.bagging_freq_when_full
            if bagging_fraction >= 1.0
            else self.bagging_freq_when_subsampled
        )


@dataclass(frozen=True)
class TreeGeneration:
    algorithm: str
    algorithm_version: int
    seed: int
    full_cartesian_product_forbidden: bool
    legacy_anchor_source: str
    legacy_anchor_family: str
    legacy_anchor_count: int
    legacy_anchor_values_preserved: bool
    naive_baseline: Mapping[str, Any]


@dataclass(frozen=True)
class RoundContract:
    automatic_early_stopping: bool
    max_boost_round_by_learning_rate: Mapping[float, int]
    off_axis_learning_rate_rule: str
    per_round_metrics_recorded: bool
    per_round_full_predictions_persisted: bool
    refit_per_round_forbidden: bool

    def __post_init__(self) -> None:
        _require(
            self.automatic_early_stopping is False,
            "LightGBM automatic early stopping is forbidden",
        )
        _require(
            self.refit_per_round_forbidden is True,
            "per-round metrics must come from one booster path, not refits",
        )


def max_boost_round_for_learning_rate(
    learning_rate: float, rounds: RoundContract,
) -> int:
    """Round ceiling for one learning rate.

    Axis learning rates read the frozen table directly.  Legacy anchors carry
    off-axis learning rates; they take the smallest tabled ceiling that is not
    below ``100 / learning_rate``, which reproduces every tabled entry exactly.
    """

    rate = _float(learning_rate, "learning_rate")
    if rate <= 0:
        raise ContractError("learning rate must be positive")
    table = rounds.max_boost_round_by_learning_rate
    for tabled_rate, ceiling in table.items():
        if math.isclose(tabled_rate, rate, rel_tol=0.0, abs_tol=1e-12):
            return int(ceiling)
    required = 100.0 / rate
    feasible = sorted(value for value in table.values() if value >= required)
    if not feasible:
        raise ContractError(
            f"no tabled round ceiling admits learning_rate={rate}"
        )
    return int(feasible[0])


@dataclass(frozen=True)
class BackendIdentity:
    device_type: str
    use_quantized_grad: bool
    deterministic: bool
    force_col_wise: bool
    force_row_wise: bool
    boosting_type: str
    verbosity: int
    feature_pre_filter: bool
    boost_from_average: bool
    metric: str
    effective_parameters_read_back_from_booster: bool

    def __post_init__(self) -> None:
        _require(self.device_type == "cpu", "the study is CPU-only")
        _require(
            self.use_quantized_grad is False,
            "quantized gradients belong to the CUDA identity, not this study",
        )
        _require(self.deterministic is True, "deterministic training is required")
        _require(
            self.force_col_wise is True and self.force_row_wise is False,
            "CPU identity fixes column-wise histogram construction",
        )

    def as_parameters(self) -> dict[str, Any]:
        return {
            "device_type": self.device_type,
            "use_quantized_grad": self.use_quantized_grad,
            "deterministic": self.deterministic,
            "force_col_wise": self.force_col_wise,
            "force_row_wise": self.force_row_wise,
            "boosting_type": self.boosting_type,
            "verbosity": self.verbosity,
            "feature_pre_filter": self.feature_pre_filter,
            "boost_from_average": self.boost_from_average,
            "metric": self.metric,
        }


@dataclass(frozen=True)
class PortfolioSpec:
    portfolio_id: str
    side: str
    quantile: float


@dataclass(frozen=True)
class EvaluationContract:
    daily_rankic: bool
    short_rankic_uses_negated_return: bool
    proportional_ndcg: tuple[float, ...]
    portfolios: tuple[PortfolioSpec, ...]
    long20_ranker_portfolio: str
    short20_ranker_portfolio: str
    ranker_pair_requires_identical: tuple[str, ...]
    pairing_is_derived: bool
    allocation: str
    costs_included: bool
    impact_included: bool
    hedge_included: bool
    turnover_penalty_included: bool
    selection_rule: str
    selection_size_formula: str
    boundary_ties_all_included: bool
    backfill_after_exclusion: bool
    empty_portfolio_return: float
    empty_portfolio_marker: str
    overlap_netting: bool
    constant_score_rankic: str
    constant_score_marker: str
    all_dates_constant_fails_candidate: bool
    all_equal_raw_return_fails_day: bool
    sharpe_formula: str
    report_mean_std_effective_days: bool

    def __post_init__(self) -> None:
        _require(
            self.short20_ranker_portfolio == "highest_score_group",
            "the Short-20 ranker's high scores are the short leg",
        )
        _require(
            self.backfill_after_exclusion is False,
            "direction exclusion must not backfill the portfolio",
        )
        _require(
            not (self.costs_included or self.impact_included or self.hedge_included
                 or self.turnover_penalty_included),
            "no cost, impact, hedge or turnover term is defined for this study",
        )


@dataclass(frozen=True)
class SelectionContract:
    scope: str
    cross_candidate_elimination: bool
    regression_primary_metric: str
    long20_primary_metric: str
    long10_primary_metric: str
    short20_primary_metric: str
    short10_primary_metric: str
    metric_source: str
    tie_tolerance: float
    tie_break_order: tuple[str, ...]
    outputs: tuple[str, ...]
    automatic_continue_to_test: bool

    def __post_init__(self) -> None:
        _require(
            self.cross_candidate_elimination is False,
            "Development must not eliminate candidates",
        )
        _require(
            self.metric_source == "development_oof",
            "selection metrics come from the full Development OOF",
        )

    def primary_metric_for(self, target_id: str) -> str:
        if target_id in REGRESSION_TARGET_IDS:
            return self.regression_primary_metric
        mapping = {
            "LONG20": self.long20_primary_metric,
            "LONG10": self.long10_primary_metric,
            "SHORT20": self.short20_primary_metric,
            "SHORT10": self.short10_primary_metric,
        }
        if target_id not in mapping:
            raise ContractError(f"unknown target id: {target_id}")
        return mapping[target_id]


@dataclass(frozen=True)
class TestContract:
    mode: str
    refit_boundary: str
    refit_uses_selected_iteration: bool
    rolling_history_window_preserved: bool
    first_refit_uses_full_development_history: bool
    later_refits_include_elapsed_test_history: bool
    is_final_model_selection_set: bool
    is_untouched_confirmatory_holdout: bool
    automatic_winner_declaration: bool
    ranking_columns: tuple[str, ...]
    composite_score_forbidden: bool

    def __post_init__(self) -> None:
        _require(
            self.mode == "monthly_expanding_refit",
            "the frozen Test schedule is monthly expanding refit",
        )
        _require(
            self.is_untouched_confirmatory_holdout is False
            and self.is_final_model_selection_set is True,
            "Test is this study's final selection set, not a clean holdout",
        )
        _require(
            self.automatic_winner_declaration is False
            and self.composite_score_forbidden is True,
            "the study must not declare an overall champion",
        )


@dataclass(frozen=True)
class ResourceTopology:
    topology_id: str
    tasks: int
    threads_per_task: int

    @property
    def total_threads(self) -> int:
        return self.tasks * self.threads_per_task


@dataclass(frozen=True)
class ExecutionContract:
    seed: int
    seeds_per_candidate: int
    automatic_seed_expansion: bool
    successive_halving_forbidden: bool
    runtime_early_stopping_forbidden: bool
    runtime_candidate_elimination_forbidden: bool
    guard_memory_max: str
    parent_cgroup_reserve_gib: int
    resource_topologies: tuple[ResourceTopology, ...]
    runtime_config_may_change: tuple[str, ...]
    runtime_config_may_not_change: tuple[str, ...]

    def __post_init__(self) -> None:
        _require(
            self.successive_halving_forbidden
            and self.runtime_early_stopping_forbidden
            and self.runtime_candidate_elimination_forbidden,
            "runtime pruning of candidates is forbidden",
        )
        _require(
            not set(self.runtime_config_may_change)
            & set(self.runtime_config_may_not_change),
            "a field cannot be both runtime-tunable and research-frozen",
        )
        _require(
            len({item.total_threads for item in self.resource_topologies}) == 1,
            "resource topologies must hold total threads constant",
        )


@dataclass(frozen=True)
class StorageContract:
    checkout: str
    output_root: str
    scratch_root: str
    formal_links: str
    archive: str
    output_prefix: str
    hot_root_template: str
    run_id_template: str


@dataclass(frozen=True)
class UnapprovedDefault:
    key: str
    value: Any
    status: str
    source: str

    def __post_init__(self) -> None:
        _require(
            self.status.endswith("not_user_approved"),
            f"{self.key}: unapproved defaults must be labelled as such",
        )


@dataclass(frozen=True)
class Open5m330Contract:
    schema_version: str
    study_id: str
    study_title: str
    dates: DateBoundaries
    features: FeatureContract
    label: LabelContract
    label_source: LabelSource
    preprocessing: PreprocessingContract
    methods: MethodContract
    tree_axes: TreeAxes
    tree_constraints: TreeConstraints
    tree_generation: TreeGeneration
    rounds: RoundContract
    backend_identity: BackendIdentity
    evaluation: EvaluationContract
    selection: SelectionContract
    test: TestContract
    execution: ExecutionContract
    storage: StorageContract
    unapproved_defaults: tuple[UnapprovedDefault, ...]
    raw_payload: Mapping[str, Any] = field(repr=False, default_factory=dict)

    def normalized_payload(self) -> dict[str, Any]:
        return _normalize(self.raw_payload)

    def contract_hash(self) -> str:
        return logical_hash(self.normalized_payload())


def _normalize(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _normalize(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ContractError("contract values must be finite")
        return value
    raise ContractError(f"contract value is not normalizable: {value!r}")


_ROOT_SECTIONS = (
    "schema_version", "study_id", "study_title", "dates", "features", "label",
    "label_source", "preprocessing", "methods", "tree_axes", "tree_constraints",
    "tree_generation",
    "rounds", "backend_identity", "evaluation", "selection", "test", "execution",
    "storage", "unapproved_defaults",
)


def load_open5m_330_contract(path: str | Path) -> Open5m330Contract:
    """Load and fully validate the study contract."""

    config_path = Path(path)
    if not config_path.is_file():
        raise ContractError(f"study contract is missing: {config_path}")
    try:
        payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ContractError(f"study contract is not valid YAML: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ContractError("study contract must be a mapping")
    if payload.get("schema_version") != CONTRACT_SCHEMA_VERSION:
        raise ContractError(
            "study contract schema is not "
            f"{CONTRACT_SCHEMA_VERSION}: {payload.get('schema_version')!r}"
        )
    _exact_keys(payload, _ROOT_SECTIONS, "study contract root")

    dates = _load_dates(payload["dates"])
    features = _load_features(payload["features"])
    label = _load_label(payload["label"])
    label_source = _load_label_source(payload["label_source"])
    preprocessing = _load_preprocessing(payload["preprocessing"])
    methods = _load_methods(payload["methods"])
    tree_axes = _load_tree_axes(payload["tree_axes"])
    tree_constraints = _load_tree_constraints(payload["tree_constraints"])
    tree_generation = _load_tree_generation(payload["tree_generation"], tree_axes)
    rounds = _load_rounds(payload["rounds"], tree_axes)
    backend_identity = _load_backend(payload["backend_identity"])
    evaluation = _load_evaluation(payload["evaluation"])
    selection = _load_selection(payload["selection"])
    test = _load_test(payload["test"])
    execution = _load_execution(payload["execution"])
    storage = _load_storage(payload["storage"])
    unapproved = _load_unapproved(payload["unapproved_defaults"])

    return Open5m330Contract(
        schema_version=CONTRACT_SCHEMA_VERSION,
        study_id=_str(payload["study_id"], "study_id"),
        study_title=_str(payload["study_title"], "study_title"),
        dates=dates, features=features, label=label, label_source=label_source,
        preprocessing=preprocessing,
        methods=methods, tree_axes=tree_axes, tree_constraints=tree_constraints,
        tree_generation=tree_generation, rounds=rounds,
        backend_identity=backend_identity, evaluation=evaluation,
        selection=selection, test=test, execution=execution, storage=storage,
        unapproved_defaults=unapproved, raw_payload=_normalize(payload),
    )


def _load_dates(payload: Any) -> DateBoundaries:
    _require(isinstance(payload, Mapping), "dates section must be a mapping")
    fields = tuple(DateBoundaries.__dataclass_fields__)
    _exact_keys(payload, fields, "dates")
    values: dict[str, Any] = {}
    for name in fields:
        if name.endswith(("_start", "_end")):
            values[name] = _parse_date(payload[name], f"dates.{name}")
        else:
            values[name] = _positive_int(payload[name], f"dates.{name}")
    return DateBoundaries(**values)


def _load_features(payload: Any) -> FeatureContract:
    _require(isinstance(payload, Mapping), "features section must be a mapping")
    _exact_keys(
        payload,
        ("expected_column_count", "sources", "exclusions", "key_columns",
         "preserve_legal_nan", "rescale_factors"),
        "features",
    )
    sources = []
    for row in payload["sources"]:
        _exact_keys(
            row,
            ("source_id", "expected_column_count", "path_template",
             "direction_namespace"),
            "features.sources[]",
        )
        namespace = row["direction_namespace"]
        _require(
            namespace is None or namespace in {"buy", "sell"},
            "direction namespace must be null, buy or sell",
        )
        sources.append(FeatureSource(
            source_id=_str(row["source_id"], "source_id"),
            expected_column_count=_positive_int(
                row["expected_column_count"], "source column count"
            ),
            path_template=_str(row["path_template"], "path_template"),
            direction_namespace=namespace,
        ))
    exclusion_payload = payload["exclusions"]
    _exact_keys(
        exclusion_payload,
        ("both_directions", "both_directions_column_count", "single_direction",
         "single_direction_column_count", "diagnostic",
         "cancel_phase_total_excluded", "retained_despite_similar_names"),
        "features.exclusions",
    )
    single = []
    for row in exclusion_payload["single_direction"]:
        _exact_keys(row, ("factor", "direction"), "features.exclusions.single_direction[]")
        _require(
            row["direction"] in {"buy", "sell"},
            "single-direction exclusion needs a buy/sell direction",
        )
        single.append((_str(row["factor"], "factor"), str(row["direction"])))
    exclusions = FeatureExclusions(
        both_directions=_str_tuple(
            exclusion_payload["both_directions"], "exclusions.both_directions"
        ),
        both_directions_column_count=_positive_int(
            exclusion_payload["both_directions_column_count"], "both-direction count"
        ),
        single_direction=tuple(single),
        single_direction_column_count=_positive_int(
            exclusion_payload["single_direction_column_count"], "single-direction count"
        ),
        diagnostic=_str_tuple(exclusion_payload["diagnostic"], "exclusions.diagnostic"),
        cancel_phase_total_excluded=_bool(
            exclusion_payload["cancel_phase_total_excluded"], "cancel_phase_total_excluded"
        ),
        retained_despite_similar_names=_str_tuple(
            exclusion_payload["retained_despite_similar_names"], "retained factors"
        ),
    )
    return FeatureContract(
        expected_column_count=_positive_int(
            payload["expected_column_count"], "features.expected_column_count"
        ),
        sources=tuple(sources),
        exclusions=exclusions,
        key_columns=_str_tuple(payload["key_columns"], "features.key_columns"),
        preserve_legal_nan=_bool(payload["preserve_legal_nan"], "preserve_legal_nan"),
        rescale_factors=_bool(payload["rescale_factors"], "rescale_factors"),
    )


def _load_label(payload: Any) -> LabelContract:
    _require(isinstance(payload, Mapping), "label section must be a mapping")
    fields = tuple(LabelContract.__dataclass_fields__)
    _exact_keys(payload, fields, "label")
    windows = {}
    for name in ("entry_window", "exit_window"):
        row = payload[name]
        _exact_keys(row, ("start", "end", "closed"), f"label.{name}")
        _require(row["closed"] == "left", f"label.{name} must be left-closed")
        windows[name] = (str(row["start"]), str(row["end"]), str(row["closed"]))
    return LabelContract(
        raw_return_formula=_str(payload["raw_return_formula"], "raw_return_formula"),
        entry_window=windows["entry_window"],
        exit_window=windows["exit_window"],
        substitute_price_allowed=_bool(
            payload["substitute_price_allowed"], "substitute_price_allowed"
        ),
        full_day_halt_excluded=_bool(
            payload["full_day_halt_excluded"], "full_day_halt_excluded"
        ),
        keep_st=_bool(payload["keep_st"], "keep_st"),
        keep_new_listing=_bool(payload["keep_new_listing"], "keep_new_listing"),
        keep_delisting_arrangement=_bool(
            payload["keep_delisting_arrangement"], "keep_delisting_arrangement"
        ),
        new_listing_marker=_str(payload["new_listing_marker"], "new_listing_marker"),
        limit_band_tolerance=_float(
            payload["limit_band_tolerance"], "limit_band_tolerance"
        ),
        no_long_rule=_str(payload["no_long_rule"], "no_long_rule"),
        no_short_rule=_str(payload["no_short_rule"], "no_short_rule"),
        regression_keeps_untradable=_bool(
            payload["regression_keeps_untradable"], "regression_keeps_untradable"
        ),
        long_ranker_excludes=_str(
            payload["long_ranker_excludes"], "long_ranker_excludes"
        ),
        short_ranker_excludes=_str(
            payload["short_ranker_excludes"], "short_ranker_excludes"
        ),
        selection_universe_requires=_str_tuple(
            payload["selection_universe_requires"], "selection_universe_requires"
        ),
        exit_trade_affects_selection=_bool(
            payload["exit_trade_affects_selection"], "exit_trade_affects_selection"
        ),
        valid_label_floor_absolute=_positive_int(
            payload["valid_label_floor_absolute"], "valid_label_floor_absolute"
        ),
        valid_label_floor_fraction=_float(
            payload["valid_label_floor_fraction"], "valid_label_floor_fraction"
        ),
    )


def _load_label_source(payload: Any) -> LabelSource:
    _require(isinstance(payload, Mapping), "label_source must be a mapping")
    _exact_keys(payload, tuple(LabelSource.__dataclass_fields__), "label_source")
    return LabelSource(
        engine=_str(payload["engine"], "label_source.engine"),
        trade_table=_str(payload["trade_table"], "trade_table"),
        instrument_table=_str(payload["instrument_table"], "instrument_table"),
        daily_bar_table=_str(payload["daily_bar_table"], "daily_bar_table"),
        calendar_table=_str(payload["calendar_table"], "calendar_table"),
        exchange=_str(payload["exchange"], "exchange"),
        code_prefixes=_str_tuple(payload["code_prefixes"], "code_prefixes"),
        code_length=_positive_int(payload["code_length"], "code_length"),
        new_listing_sessions=_positive_int(
            payload["new_listing_sessions"], "new_listing_sessions"
        ),
        limit_tolerance_is_half_tick=_bool(
            payload["limit_tolerance_is_half_tick"], "limit_tolerance_is_half_tick"
        ),
        prior_art=_str(payload["prior_art"], "prior_art"),
    )


def _load_preprocessing(payload: Any) -> PreprocessingContract:
    _require(isinstance(payload, Mapping), "preprocessing section must be a mapping")
    fields = tuple(PreprocessingContract.__dataclass_fields__)
    _exact_keys(payload, fields, "preprocessing")
    values: dict[str, Any] = {}
    for name in fields:
        raw = payload[name]
        annotation = PreprocessingContract.__dataclass_fields__[name].type
        if annotation == "bool":
            values[name] = _bool(raw, f"preprocessing.{name}")
        elif annotation == "float":
            values[name] = _float(raw, f"preprocessing.{name}")
        else:
            values[name] = _str(raw, f"preprocessing.{name}")
    return PreprocessingContract(**values)


def _load_methods(payload: Any) -> MethodContract:
    _require(isinstance(payload, Mapping), "methods section must be a mapping")
    _exact_keys(
        payload,
        ("regression_targets", "ranking_targets", "ranking", "histories",
         "age_basis", "regression_date_weight_alphas", "ranking_date_weight_alpha",
         "weight_formula", "cross_section_count_after_eligibility",
         "training_weight_mean", "expected_regression_method_count",
         "expected_ranking_method_count", "expected_method_count"),
        "methods",
    )
    regression = []
    for row in payload["regression_targets"]:
        _exact_keys(
            row, ("target_id", "label", "objective", "objective_params"),
            "methods.regression_targets[]",
        )
        _require(
            row["objective"] in {"regression_l2", "huber"},
            "regression objectives are regression_l2 and huber only",
        )
        params = dict(row["objective_params"] or {})
        if row["objective"] == "huber":
            _exact_keys(params, ("alpha",), "huber objective_params")
            _require(_float(params["alpha"], "huber alpha") > 0, "huber alpha must be positive")
        else:
            _require(not params, "regression_l2 takes no objective parameters")
        regression.append(RegressionTarget(
            target_id=_str(row["target_id"], "target_id"),
            label=_str(row["label"], "label"),
            objective=str(row["objective"]),
            objective_params=params,
        ))
    ranking = []
    for row in payload["ranking_targets"]:
        _exact_keys(
            row, ("target_id", "objective", "side", "quantile"),
            "methods.ranking_targets[]",
        )
        _require(row["objective"] == "lambdarank", "rankers must use lambdarank")
        _require(row["side"] in {"long", "short"}, "ranker side must be long or short")
        ranking.append(RankingTarget(
            target_id=_str(row["target_id"], "target_id"),
            objective=str(row["objective"]),
            side=str(row["side"]),
            quantile=_float(row["quantile"], "ranker quantile"),
        ))
    ranking_payload = payload["ranking"]
    _exact_keys(
        ranking_payload, tuple(RankingContract.__dataclass_fields__), "methods.ranking",
    )
    ranking_contract = RankingContract(
        group_unit=_str(ranking_payload["group_unit"], "group_unit"),
        contiguous_groups_required=_bool(
            ranking_payload["contiguous_groups_required"], "contiguous_groups_required"
        ),
        relevance_levels=_positive_int(
            ranking_payload["relevance_levels"], "relevance_levels"
        ),
        nonzero_tail_levels=_positive_int(
            ranking_payload["nonzero_tail_levels"], "nonzero_tail_levels"
        ),
        tail_label_gain=tuple(
            _positive_int(item, "tail_label_gain") for item in ranking_payload["tail_label_gain"]
        ),
        label_gain_transform=_str(
            ranking_payload["label_gain_transform"], "label_gain_transform"
        ),
        lambdarank_norm=_bool(ranking_payload["lambdarank_norm"], "lambdarank_norm"),
        truncation_level_formula=_str(
            ranking_payload["truncation_level_formula"], "truncation_level_formula"
        ),
        rank_xendcg_forbidden=_bool(
            ranking_payload["rank_xendcg_forbidden"], "rank_xendcg_forbidden"
        ),
    )
    histories = []
    for row in payload["histories"]:
        _exact_keys(row, ("history_id", "mode", "half_life", "window"), "methods.histories[]")
        histories.append(HistoryPolicy(
            history_id=_str(row["history_id"], "history_id"),
            mode=str(row["mode"]),
            half_life=None if row["half_life"] is None else _positive_int(
                row["half_life"], "half_life"
            ),
            window=None if row["window"] is None else _positive_int(row["window"], "window"),
        ))
    _require(
        len({item.history_id for item in histories}) == len(histories),
        "history ids must be unique",
    )
    return MethodContract(
        regression_targets=tuple(regression),
        ranking_targets=tuple(ranking),
        ranking=ranking_contract,
        histories=tuple(histories),
        age_basis=_str(payload["age_basis"], "age_basis"),
        regression_date_weight_alphas=tuple(
            _float(item, "date_weight_alpha")
            for item in payload["regression_date_weight_alphas"]
        ),
        ranking_date_weight_alpha=_float(
            payload["ranking_date_weight_alpha"], "ranking_date_weight_alpha"
        ),
        weight_formula=_str(payload["weight_formula"], "weight_formula"),
        cross_section_count_after_eligibility=_bool(
            payload["cross_section_count_after_eligibility"],
            "cross_section_count_after_eligibility",
        ),
        training_weight_mean=_float(
            payload["training_weight_mean"], "training_weight_mean"
        ),
        expected_regression_method_count=_positive_int(
            payload["expected_regression_method_count"], "expected_regression_method_count"
        ),
        expected_ranking_method_count=_positive_int(
            payload["expected_ranking_method_count"], "expected_ranking_method_count"
        ),
        expected_method_count=_positive_int(
            payload["expected_method_count"], "expected_method_count"
        ),
    )


def _load_tree_axes(payload: Any) -> TreeAxes:
    _require(isinstance(payload, Mapping), "tree_axes must be a mapping")
    _exact_keys(payload, TreeAxes.AXIS_ORDER, "tree_axes")
    values: dict[str, Any] = {}
    for name in TreeAxes.AXIS_ORDER:
        row = payload[name]
        _require(
            isinstance(row, (list, tuple)) and len(row) >= 2,
            f"tree_axes.{name} must list at least two values",
        )
        if name in {"num_leaves", "max_depth", "min_data_in_leaf", "max_bin"}:
            parsed = tuple(int(item) for item in row)
        else:
            parsed = tuple(_float(item, f"tree_axes.{name}") for item in row)
        _require(len(set(parsed)) == len(parsed), f"tree_axes.{name} has duplicates")
        values[name] = parsed
    return TreeAxes(**values)


def _load_tree_constraints(payload: Any) -> TreeConstraints:
    _require(isinstance(payload, Mapping), "tree_constraints must be a mapping")
    _exact_keys(payload, tuple(TreeConstraints.__dataclass_fields__), "tree_constraints")
    return TreeConstraints(
        num_leaves_bounded_by_depth=_bool(
            payload["num_leaves_bounded_by_depth"], "num_leaves_bounded_by_depth"
        ),
        bagging_freq_when_full=int(payload["bagging_freq_when_full"]),
        bagging_freq_when_subsampled=_positive_int(
            payload["bagging_freq_when_subsampled"], "bagging_freq_when_subsampled"
        ),
        ranker_query_level_bagging_required=_bool(
            payload["ranker_query_level_bagging_required"],
            "ranker_query_level_bagging_required",
        ),
        max_bin_is_dataset_identity=_bool(
            payload["max_bin_is_dataset_identity"], "max_bin_is_dataset_identity"
        ),
        forbidden_boosting_types=_str_tuple(
            payload["forbidden_boosting_types"], "forbidden_boosting_types"
        ),
        forbidden_features=_str_tuple(
            payload["forbidden_features"], "forbidden_features"
        ),
    )


def _load_tree_generation(payload: Any, axes: TreeAxes) -> TreeGeneration:
    _require(isinstance(payload, Mapping), "tree_generation must be a mapping")
    _exact_keys(payload, tuple(TreeGeneration.__dataclass_fields__), "tree_generation")
    baseline = dict(payload["naive_baseline"])
    _exact_keys(baseline, TreeAxes.AXIS_ORDER, "tree_generation.naive_baseline")
    axis_map = axes.as_mapping()
    for name, value in baseline.items():
        _require(
            any(math.isclose(float(value), float(candidate), abs_tol=1e-12)
                for candidate in axis_map[name]),
            f"naive baseline {name}={value} is off-axis",
        )
    return TreeGeneration(
        algorithm=_str(payload["algorithm"], "algorithm"),
        algorithm_version=_positive_int(payload["algorithm_version"], "algorithm_version"),
        seed=_positive_int(payload["seed"], "tree_generation.seed"),
        full_cartesian_product_forbidden=_bool(
            payload["full_cartesian_product_forbidden"], "full_cartesian_product_forbidden"
        ),
        legacy_anchor_source=_str(payload["legacy_anchor_source"], "legacy_anchor_source"),
        legacy_anchor_family=_str(payload["legacy_anchor_family"], "legacy_anchor_family"),
        legacy_anchor_count=_positive_int(
            payload["legacy_anchor_count"], "legacy_anchor_count"
        ),
        legacy_anchor_values_preserved=_bool(
            payload["legacy_anchor_values_preserved"], "legacy_anchor_values_preserved"
        ),
        naive_baseline=baseline,
    )


def _load_rounds(payload: Any, axes: TreeAxes) -> RoundContract:
    _require(isinstance(payload, Mapping), "rounds must be a mapping")
    _exact_keys(payload, tuple(RoundContract.__dataclass_fields__), "rounds")
    table: dict[float, int] = {}
    for key, value in payload["max_boost_round_by_learning_rate"].items():
        rate = _float(float(key), "max_boost_round_by_learning_rate key")
        table[rate] = _positive_int(value, "max_boost_round")
    for rate in axes.learning_rate:
        _require(
            any(math.isclose(rate, tabled, abs_tol=1e-12) for tabled in table),
            f"axis learning_rate={rate} has no tabled round ceiling",
        )
    return RoundContract(
        automatic_early_stopping=_bool(
            payload["automatic_early_stopping"], "automatic_early_stopping"
        ),
        max_boost_round_by_learning_rate=table,
        off_axis_learning_rate_rule=_str(
            payload["off_axis_learning_rate_rule"], "off_axis_learning_rate_rule"
        ),
        per_round_metrics_recorded=_bool(
            payload["per_round_metrics_recorded"], "per_round_metrics_recorded"
        ),
        per_round_full_predictions_persisted=_bool(
            payload["per_round_full_predictions_persisted"],
            "per_round_full_predictions_persisted",
        ),
        refit_per_round_forbidden=_bool(
            payload["refit_per_round_forbidden"], "refit_per_round_forbidden"
        ),
    )


def _load_backend(payload: Any) -> BackendIdentity:
    _require(isinstance(payload, Mapping), "backend_identity must be a mapping")
    _exact_keys(payload, tuple(BackendIdentity.__dataclass_fields__), "backend_identity")
    return BackendIdentity(
        device_type=_str(payload["device_type"], "device_type"),
        use_quantized_grad=_bool(payload["use_quantized_grad"], "use_quantized_grad"),
        deterministic=_bool(payload["deterministic"], "deterministic"),
        force_col_wise=_bool(payload["force_col_wise"], "force_col_wise"),
        force_row_wise=_bool(payload["force_row_wise"], "force_row_wise"),
        boosting_type=_str(payload["boosting_type"], "boosting_type"),
        verbosity=int(payload["verbosity"]),
        feature_pre_filter=_bool(payload["feature_pre_filter"], "feature_pre_filter"),
        boost_from_average=_bool(payload["boost_from_average"], "boost_from_average"),
        metric=_str(payload["metric"], "metric"),
        effective_parameters_read_back_from_booster=_bool(
            payload["effective_parameters_read_back_from_booster"],
            "effective_parameters_read_back_from_booster",
        ),
    )


def _load_evaluation(payload: Any) -> EvaluationContract:
    _require(isinstance(payload, Mapping), "evaluation must be a mapping")
    _exact_keys(payload, tuple(EvaluationContract.__dataclass_fields__), "evaluation")
    portfolios = []
    for row in payload["portfolios"]:
        _exact_keys(row, ("portfolio_id", "side", "quantile"), "evaluation.portfolios[]")
        _require(
            row["side"] in {"long", "short", "long_short"},
            "portfolio side must be long, short or long_short",
        )
        portfolios.append(PortfolioSpec(
            portfolio_id=_str(row["portfolio_id"], "portfolio_id"),
            side=str(row["side"]),
            quantile=_float(row["quantile"], "portfolio quantile"),
        ))
    return EvaluationContract(
        daily_rankic=_bool(payload["daily_rankic"], "daily_rankic"),
        short_rankic_uses_negated_return=_bool(
            payload["short_rankic_uses_negated_return"], "short_rankic_uses_negated_return"
        ),
        proportional_ndcg=tuple(
            _float(item, "proportional_ndcg") for item in payload["proportional_ndcg"]
        ),
        portfolios=tuple(portfolios),
        long20_ranker_portfolio=_str(
            payload["long20_ranker_portfolio"], "long20_ranker_portfolio"
        ),
        short20_ranker_portfolio=_str(
            payload["short20_ranker_portfolio"], "short20_ranker_portfolio"
        ),
        ranker_pair_requires_identical=_str_tuple(
            payload["ranker_pair_requires_identical"], "ranker_pair_requires_identical"
        ),
        pairing_is_derived=_bool(payload["pairing_is_derived"], "pairing_is_derived"),
        allocation=_str(payload["allocation"], "allocation"),
        costs_included=_bool(payload["costs_included"], "costs_included"),
        impact_included=_bool(payload["impact_included"], "impact_included"),
        hedge_included=_bool(payload["hedge_included"], "hedge_included"),
        turnover_penalty_included=_bool(
            payload["turnover_penalty_included"], "turnover_penalty_included"
        ),
        selection_rule=_str(payload["selection_rule"], "selection_rule"),
        selection_size_formula=_str(
            payload["selection_size_formula"], "selection_size_formula"
        ),
        boundary_ties_all_included=_bool(
            payload["boundary_ties_all_included"], "boundary_ties_all_included"
        ),
        backfill_after_exclusion=_bool(
            payload["backfill_after_exclusion"], "backfill_after_exclusion"
        ),
        empty_portfolio_return=_float(
            payload["empty_portfolio_return"], "empty_portfolio_return"
        ),
        empty_portfolio_marker=_str(
            payload["empty_portfolio_marker"], "empty_portfolio_marker"
        ),
        overlap_netting=_bool(payload["overlap_netting"], "overlap_netting"),
        constant_score_rankic=_str(
            payload["constant_score_rankic"], "constant_score_rankic"
        ),
        constant_score_marker=_str(
            payload["constant_score_marker"], "constant_score_marker"
        ),
        all_dates_constant_fails_candidate=_bool(
            payload["all_dates_constant_fails_candidate"],
            "all_dates_constant_fails_candidate",
        ),
        all_equal_raw_return_fails_day=_bool(
            payload["all_equal_raw_return_fails_day"], "all_equal_raw_return_fails_day"
        ),
        sharpe_formula=_str(payload["sharpe_formula"], "sharpe_formula"),
        report_mean_std_effective_days=_bool(
            payload["report_mean_std_effective_days"], "report_mean_std_effective_days"
        ),
    )


def _load_selection(payload: Any) -> SelectionContract:
    _require(isinstance(payload, Mapping), "selection must be a mapping")
    _exact_keys(payload, tuple(SelectionContract.__dataclass_fields__), "selection")
    return SelectionContract(
        scope=_str(payload["scope"], "selection.scope"),
        cross_candidate_elimination=_bool(
            payload["cross_candidate_elimination"], "cross_candidate_elimination"
        ),
        regression_primary_metric=_str(
            payload["regression_primary_metric"], "regression_primary_metric"
        ),
        long20_primary_metric=_str(
            payload["long20_primary_metric"], "long20_primary_metric"
        ),
        long10_primary_metric=_str(
            payload["long10_primary_metric"], "long10_primary_metric"
        ),
        short20_primary_metric=_str(
            payload["short20_primary_metric"], "short20_primary_metric"
        ),
        short10_primary_metric=_str(
            payload["short10_primary_metric"], "short10_primary_metric"
        ),
        metric_source=_str(payload["metric_source"], "metric_source"),
        tie_tolerance=_float(payload["tie_tolerance"], "tie_tolerance"),
        tie_break_order=_str_tuple(payload["tie_break_order"], "tie_break_order"),
        outputs=_str_tuple(payload["outputs"], "selection.outputs"),
        automatic_continue_to_test=_bool(
            payload["automatic_continue_to_test"], "automatic_continue_to_test"
        ),
    )


def _load_test(payload: Any) -> TestContract:
    _require(isinstance(payload, Mapping), "test must be a mapping")
    _exact_keys(payload, tuple(TestContract.__dataclass_fields__), "test")
    return TestContract(
        mode=_str(payload["mode"], "test.mode"),
        refit_boundary=_str(payload["refit_boundary"], "refit_boundary"),
        refit_uses_selected_iteration=_bool(
            payload["refit_uses_selected_iteration"], "refit_uses_selected_iteration"
        ),
        rolling_history_window_preserved=_bool(
            payload["rolling_history_window_preserved"], "rolling_history_window_preserved"
        ),
        first_refit_uses_full_development_history=_bool(
            payload["first_refit_uses_full_development_history"],
            "first_refit_uses_full_development_history",
        ),
        later_refits_include_elapsed_test_history=_bool(
            payload["later_refits_include_elapsed_test_history"],
            "later_refits_include_elapsed_test_history",
        ),
        is_final_model_selection_set=_bool(
            payload["is_final_model_selection_set"], "is_final_model_selection_set"
        ),
        is_untouched_confirmatory_holdout=_bool(
            payload["is_untouched_confirmatory_holdout"],
            "is_untouched_confirmatory_holdout",
        ),
        automatic_winner_declaration=_bool(
            payload["automatic_winner_declaration"], "automatic_winner_declaration"
        ),
        ranking_columns=_str_tuple(payload["ranking_columns"], "ranking_columns"),
        composite_score_forbidden=_bool(
            payload["composite_score_forbidden"], "composite_score_forbidden"
        ),
    )


def _load_execution(payload: Any) -> ExecutionContract:
    _require(isinstance(payload, Mapping), "execution must be a mapping")
    _exact_keys(payload, tuple(ExecutionContract.__dataclass_fields__), "execution")
    topologies = []
    for row in payload["resource_topologies"]:
        _exact_keys(row, ("topology_id", "tasks", "threads_per_task"), "resource_topologies[]")
        topologies.append(ResourceTopology(
            topology_id=_str(str(row["topology_id"]), "topology_id"),
            tasks=_positive_int(row["tasks"], "tasks"),
            threads_per_task=_positive_int(row["threads_per_task"], "threads_per_task"),
        ))
    return ExecutionContract(
        seed=_positive_int(payload["seed"], "execution.seed"),
        seeds_per_candidate=_positive_int(
            payload["seeds_per_candidate"], "seeds_per_candidate"
        ),
        automatic_seed_expansion=_bool(
            payload["automatic_seed_expansion"], "automatic_seed_expansion"
        ),
        successive_halving_forbidden=_bool(
            payload["successive_halving_forbidden"], "successive_halving_forbidden"
        ),
        runtime_early_stopping_forbidden=_bool(
            payload["runtime_early_stopping_forbidden"], "runtime_early_stopping_forbidden"
        ),
        runtime_candidate_elimination_forbidden=_bool(
            payload["runtime_candidate_elimination_forbidden"],
            "runtime_candidate_elimination_forbidden",
        ),
        guard_memory_max=_str(payload["guard_memory_max"], "guard_memory_max"),
        parent_cgroup_reserve_gib=_positive_int(
            payload["parent_cgroup_reserve_gib"], "parent_cgroup_reserve_gib"
        ),
        resource_topologies=tuple(topologies),
        runtime_config_may_change=_str_tuple(
            payload["runtime_config_may_change"], "runtime_config_may_change"
        ),
        runtime_config_may_not_change=_str_tuple(
            payload["runtime_config_may_not_change"], "runtime_config_may_not_change"
        ),
    )


def _load_storage(payload: Any) -> StorageContract:
    _require(isinstance(payload, Mapping), "storage must be a mapping")
    _exact_keys(payload, tuple(StorageContract.__dataclass_fields__), "storage")
    return StorageContract(**{
        name: _str(payload[name], f"storage.{name}")
        for name in StorageContract.__dataclass_fields__
    })


def _load_unapproved(payload: Any) -> tuple[UnapprovedDefault, ...]:
    _require(isinstance(payload, (list, tuple)) and payload, "unapproved_defaults must be a nonempty list")
    rows = []
    for row in payload:
        _exact_keys(row, ("key", "value", "status", "source"), "unapproved_defaults[]")
        rows.append(UnapprovedDefault(
            key=_str(row["key"], "unapproved default key"),
            value=row["value"],
            status=_str(row["status"], "unapproved default status"),
            source=_str(row["source"], "unapproved default source"),
        ))
    _require(
        len({row.key for row in rows}) == len(rows),
        "unapproved default keys must be unique",
    )
    return tuple(rows)


@dataclass(frozen=True)
class ExpandingFold:
    fold_id: str
    month_id: str
    train_dates: tuple[date, ...]
    validation_dates: tuple[date, ...]

    def manifest(self) -> dict[str, Any]:
        return {
            "fold_id": self.fold_id,
            "month_id": self.month_id,
            "train_start": self.train_dates[0].isoformat(),
            "train_end": self.train_dates[-1].isoformat(),
            "n_train_dates": len(self.train_dates),
            "validation_start": self.validation_dates[0].isoformat(),
            "validation_end": self.validation_dates[-1].isoformat(),
            "n_validation_dates": len(self.validation_dates),
        }


@dataclass(frozen=True)
class TestMonth:
    month_id: str
    refit_cutoff: date
    prediction_dates: tuple[date, ...]

    def manifest(self) -> dict[str, Any]:
        return {
            "month_id": self.month_id,
            "refit_cutoff": self.refit_cutoff.isoformat(),
            "prediction_start": self.prediction_dates[0].isoformat(),
            "prediction_end": self.prediction_dates[-1].isoformat(),
            "n_prediction_dates": len(self.prediction_dates),
        }


def canonical_trading_days(dates: Sequence[date]) -> tuple[date, ...]:
    days = tuple(dates)
    if not days:
        raise ContractError("trading-day sequence is empty")
    if any(isinstance(day, datetime) or not isinstance(day, date) for day in days):
        raise ContractError("trading days must be plain dates")
    if len(set(days)) != len(days):
        raise ContractError("trading days must be unique")
    if days != tuple(sorted(days)):
        raise ContractError("trading days must be strictly increasing")
    return days


def monthly_expanding_folds(
    development_dates: Sequence[date], *, initial_train_end: date,
) -> tuple[ExpandingFold, ...]:
    """One expanding fold per natural month after the initial training block."""

    days = canonical_trading_days(development_dates)
    # ``initial_train_end`` is the frozen calendar boundary; the last trading
    # day on or before it may be earlier (2024-06-30 falls on a weekend).
    if not days[0] <= initial_train_end < days[-1]:
        raise ContractError("initial train end must lie inside the development range")
    oof = tuple(day for day in days if day > initial_train_end)
    if not oof:
        raise ContractError("initial train block leaves no out-of-fold dates")
    folds: list[ExpandingFold] = []
    for month_id in _ordered_months(oof):
        validation = tuple(day for day in oof if _month_id(day) == month_id)
        train = tuple(day for day in days if day < validation[0])
        if not train:
            raise ContractError(f"fold {month_id} has no training history")
        folds.append(ExpandingFold(
            fold_id=f"fold_{month_id}", month_id=month_id,
            train_dates=train, validation_dates=validation,
        ))
    return tuple(folds)


def monthly_test_refit_schedule(test_dates: Sequence[date]) -> tuple[TestMonth, ...]:
    """One monthly expanding refit boundary per natural Test month."""

    days = canonical_trading_days(test_dates)
    months: list[TestMonth] = []
    for month_id in _ordered_months(days):
        prediction = tuple(day for day in days if _month_id(day) == month_id)
        year, month = (int(part) for part in month_id.split("-"))
        cutoff = date(year, month, 1) - _ONE_DAY
        months.append(TestMonth(
            month_id=month_id, refit_cutoff=cutoff, prediction_dates=prediction,
        ))
    return tuple(months)


_ONE_DAY = __import__("datetime").timedelta(days=1)


def _month_id(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _ordered_months(days: Sequence[date]) -> tuple[str, ...]:
    seen: list[str] = []
    for day in days:
        month = _month_id(day)
        if month not in seen:
            seen.append(month)
    return tuple(seen)
