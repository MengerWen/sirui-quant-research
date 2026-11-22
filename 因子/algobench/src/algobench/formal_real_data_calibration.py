"""Weighted primitives for formal Open5m real-data calibration."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
import json
import time
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from .formal_calibration_quantiles import WeightedSupportRun
from .formal_structural_calibration import (
    StockMetadata,
    StructuralCalibrationParameters,
    collect_structural_calibration_observations,
)


STRUCTURAL_EVENT_PRESTATE_COLUMNS = (
    "date",
    "code",
    "channel_no",
    "seq",
    "ts",
    "event_pos",
    "etype",
    "event_leg",
    "action_order_id",
    "action_side",
    "ord_type",
    "price_tick",
    "qty",
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "best_bid_qty_pre",
    "best_ask_qty_pre",
    "bid_depth_topn_pre",
    "ask_depth_topn_pre",
    "spread_ticks_pre",
    "microprice_tick_pre",
    "bid_topn_count_pre",
    "ask_topn_count_pre",
    "bid_topn_boundary_pre",
    "ask_topn_boundary_pre",
    "book_imbalance_pre",
    "last_trade_direction_pre",
    "recent_trade_count_pre",
    "recent_trade_qty_pre",
    "qty_ahead_pre",
    "amount_reference_price_tick_pre",
    "amount_reference_reason_pre",
    "count_eligible_pre",
    "qty_eligible_pre",
    "amount_eligible_pre",
)
STRUCTURAL_EVENT_PRESTATE_LEGS = ("order", "trade_bid", "cancel")

_STRUCTURAL_WORKER_CONSUMER = None


def _prepare_structural_numeric_kernels():
    from .formal_bbo_matching import prepare_bbo_calibration_kernels
    from .formal_simple_paths import prepare_simple_path_support_kernel
    from .formal_pairing import prepare_pair_window_kernel
    from .formal_recovery import _recovery_kernel
    from numba import types
    prepare_bbo_calibration_kernels()
    prepare_simple_path_support_kernel()
    prepare_pair_window_kernel()
    integer = types.Array(types.int64, 1, "A", readonly=True)
    floating = types.Array(types.float64, 1, "A", readonly=True)
    matrix = types.Array(types.float64, 2, "A", readonly=True)
    signature = (integer, integer, matrix, matrix, integer, integer, floating,
                 types.int64, types.float64, types.float64)
    if signature not in _recovery_kernel.overloads:
        _recovery_kernel.compile(signature)
    _recovery_kernel.disable_compile()


def prepare_structural_calibration_kernels():
    from run_open5m_kernel_calibration_szse_history import _prepare_calibration_kernels
    _prepare_calibration_kernels(extra_preparer=_prepare_structural_numeric_kernels)


def initialize_structural_calibration_worker(consumer):
    """每个计算进程只接收一次冻结配置和股票元数据。"""
    global _STRUCTURAL_WORKER_CONSUMER
    _STRUCTURAL_WORKER_CONSUMER = consumer
    if isinstance(consumer, StructuralCalibrationConsumer):
        from run_open5m_kernel_calibration_szse_history import _initialize_calibration_worker
        _initialize_calibration_worker(prepare_kernels=prepare_structural_calibration_kernels)


@dataclass(frozen=True)
class StructuralCalibrationWorker:
    """逐股任务只传输输入，完整消费者由进程初始化器持有。"""

    def __call__(self, item):
        if _STRUCTURAL_WORKER_CONSUMER is None:
            raise RuntimeError("structural calibration worker is not initialized")
        if isinstance(_STRUCTURAL_WORKER_CONSUMER, StructuralCalibrationConsumer):
            from run_open5m_kernel_calibration_szse_history import _wait_calibration_kernels
            from snapshot.scheduler import update_worker_progress
            usage = _wait_calibration_kernels()
            if usage["wall_seconds"]:
                update_worker_progress(event_type="consumer_progress", immediate=True,
                    phase="structural_kernel_startup", **usage)
        return _STRUCTURAL_WORKER_CONSUMER(item)


def _structural_pair_reducer_sink(parameters: StructuralCalibrationParameters, *, whole_day_actions=False, record_action_diagnostics=False):
    from .formal_pair_reducers import (
        PairReducerSink,
        PairReductionPlan,
        PairScoreSignature,
    )

    signature = PairScoreSignature(
        sequence="both",
        theta_wall_seconds=parameters.theta_wall_seconds,
        theta_events=parameters.theta_events,
        theta_qty=parameters.theta_qty,
        theta_price=parameters.theta_price_ticks,
        theta_marketability_ticks=parameters.theta_marketability_ticks,
        p=parameters.p,
        w_t=1.0,
        w_q=1.0,
        w_p=1.0,
        quantity_component="best_of_cancelled_or_residual",
        include_price=True,
    )
    from .formal_engine import ScoreParameters
    params = ScoreParameters(theta_wall_seconds=parameters.theta_wall_seconds,
        theta_events=parameters.theta_events, theta_qty=parameters.theta_qty,
        theta_price=parameters.theta_price_ticks, c_price=parameters.theta_price_ticks,
        theta_bbo_ticks=parameters.theta_bbo_ticks, theta_marketability_ticks=parameters.theta_marketability_ticks,
        p=parameters.p, contract_version=2, sequence="seq_both", matching="match_global1to1")
    plan = PairReductionPlan.from_parameter_specs(("best_quote_response", replace(params, registered_logic=logic))
        for logic in ("best_quote_response_own_bbo", "best_quote_response_opposite_bbo"))
    return PairReducerSink(replace(plan, signatures=tuple(sorted({signature, *plan.signatures})), bbo_support_only=True,
                                  bbo_whole_day_actions=whole_day_actions, bbo_record_action_diagnostics=record_action_diagnostics),
        response_execution_mode="optimized")


def _structural_pair_execution_plan():
    from .formal_pair_execution import plan_pair_execution

    return plan_pair_execution(
        phase="score",
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        has_active_pair_specs=True,
    ).require_valid()


@dataclass(frozen=True)
class CalibrationCoverage:
    date_count: int
    stock_day_count: int
    observation_count: int
    positive_observation_count: int
    total_weight: float
    positive_weight: float


@dataclass(frozen=True)
class WeightedCalibrationMeasure:
    values: np.ndarray
    weights: np.ndarray
    dates: tuple[str, ...]
    codes: tuple[str, ...]
    coverage: CalibrationCoverage
    input_identity: Mapping[str, object]

    @classmethod
    def from_observations(
        cls,
        *,
        dates: Sequence[str],
        codes: Sequence[str],
        values: Sequence[float],
        input_identity: Mapping[str, object],
    ) -> "WeightedCalibrationMeasure":
        if not (len(dates) == len(codes) == len(values)):
            raise ValueError("dates, codes, and values must have equal length")
        if not values:
            raise ValueError("calibration observations must not be empty")
        value_array = np.asarray(values, dtype=np.float64)
        if not np.isfinite(value_array).all():
            raise ValueError("calibration values must be finite")
        date_values = tuple(str(value) for value in dates)
        code_values = tuple(str(value) for value in codes)
        unique_dates = tuple(sorted(set(date_values)))
        weights = np.empty(len(value_array), dtype=np.float64)
        stock_day_count = 0
        for date in unique_dates:
            date_positions = [
                index for index, value in enumerate(date_values) if value == date
            ]
            date_codes = sorted({code_values[index] for index in date_positions})
            stock_day_count += len(date_codes)
            for code in date_codes:
                positions = [
                    index
                    for index in date_positions
                    if code_values[index] == code
                ]
                order_weight = 1.0 / (
                    len(unique_dates) * len(date_codes) * len(positions)
                )
                weights[positions] = order_weight
        positive = value_array > 0.0
        coverage = CalibrationCoverage(
            date_count=len(unique_dates),
            stock_day_count=stock_day_count,
            observation_count=len(value_array),
            positive_observation_count=int(positive.sum()),
            total_weight=float(weights.sum()),
            positive_weight=float(weights[positive].sum()),
        )
        value_array.setflags(write=False)
        weights.setflags(write=False)
        return cls(
            values=value_array,
            weights=weights,
            dates=date_values,
            codes=code_values,
            coverage=coverage,
            input_identity=MappingProxyType(dict(input_identity)),
        )


@dataclass(frozen=True)
class WeightedEmpiricalCdf:
    method_id: str
    support: tuple[float, ...]
    cumulative_weight: tuple[float, ...]
    zero_mass: float
    positive_mass: float
    coverage: CalibrationCoverage
    input_identity: Mapping[str, object]

    @classmethod
    def fit_positive_conditional(
        cls,
        *,
        values: Sequence[float],
        weights: Sequence[float],
        coverage: CalibrationCoverage,
        input_identity: Mapping[str, object],
    ) -> "WeightedEmpiricalCdf":
        value_array, weight_array = _validated_weighted_sample(values, weights)
        if np.any(value_array < 0.0):
            raise ValueError("calibration values must be non-negative")
        total_weight = float(weight_array.sum())
        positive = value_array > 0.0
        positive_weight = float(weight_array[positive].sum())
        if positive_weight <= 0.0:
            raise ValueError("positive-conditional CDF requires positive samples")
        support, cumulative = _right_continuous_support(
            value_array[positive], weight_array[positive] / positive_weight
        )
        return cls(
            method_id="weighted_positive_conditional_right_continuous_v1",
            support=tuple(float(value) for value in support),
            cumulative_weight=tuple(float(value) for value in cumulative),
            zero_mass=float(weight_array[value_array == 0.0].sum() / total_weight),
            positive_mass=positive_weight / total_weight,
            coverage=coverage,
            input_identity=MappingProxyType(dict(input_identity)),
        )

    @classmethod
    def fit_full_distribution(
        cls,
        *,
        values: Sequence[float],
        weights: Sequence[float],
        coverage: CalibrationCoverage,
        input_identity: Mapping[str, object],
    ) -> "WeightedEmpiricalCdf":
        value_array, weight_array = _validated_weighted_sample(values, weights)
        if np.any(value_array < 0.0):
            raise ValueError("calibration values must be non-negative")
        total_weight = float(weight_array.sum())
        positive = value_array > 0.0
        positive_weight = float(weight_array[positive].sum())
        if positive_weight <= 0.0:
            raise ValueError("full-distribution CDF requires positive samples")
        support, positive_cumulative = _right_continuous_support(
            value_array[positive], weight_array[positive] / positive_weight
        )
        zero_mass = float(weight_array[value_array == 0.0].sum() / total_weight)
        positive_mass = positive_weight / total_weight
        cumulative = zero_mass + positive_mass * positive_cumulative
        cumulative[-1] = zero_mass + positive_mass
        return cls(
            method_id="weighted_full_distribution_right_continuous_v1",
            support=tuple(float(value) for value in support),
            cumulative_weight=tuple(float(value) for value in cumulative),
            zero_mass=zero_mass,
            positive_mass=positive_mass,
            coverage=coverage,
            input_identity=MappingProxyType(dict(input_identity)),
        )

    def transform(self, values: Sequence[float]) -> np.ndarray:
        query = np.asarray(values, dtype=np.float64)
        if not np.isfinite(query).all():
            raise ValueError("CDF queries must be finite")
        if np.any(query < 0.0):
            raise ValueError("CDF queries must be non-negative")
        support = np.asarray(self.support, dtype=np.float64)
        cumulative = np.asarray(self.cumulative_weight, dtype=np.float64)
        positions = np.searchsorted(support, query, side="right") - 1
        result = np.zeros(query.shape, dtype=np.float64)
        present = positions >= 0
        result[present] = cumulative[positions[present]]
        result[query == 0.0] = 0.0
        return result

    def to_artifact(self) -> dict[str, object]:
        return {
            "method_id": self.method_id,
            "support": list(self.support),
            "cumulative_weight": list(self.cumulative_weight),
            "zero_mass": self.zero_mass,
            "positive_mass": self.positive_mass,
            "coverage": asdict(self.coverage),
            "input_identity": dict(self.input_identity),
        }


@dataclass(frozen=True)
class WeightedQuantile:
    method_id: str
    probabilities: tuple[float, ...]
    values: tuple[float, ...]
    sample_weight: float
    input_identity: Mapping[str, object]

    @classmethod
    def from_sample(
        cls,
        *,
        values: Sequence[float],
        weights: Sequence[float],
        probabilities: Sequence[float],
        input_identity: Mapping[str, object],
    ) -> "WeightedQuantile":
        value_array, weight_array = _validated_weighted_sample(values, weights)
        probability_array = np.asarray(probabilities, dtype=np.float64)
        if probability_array.ndim != 1 or len(probability_array) == 0:
            raise ValueError("quantile probabilities must be one-dimensional and non-empty")
        if not np.isfinite(probability_array).all():
            raise ValueError("quantile probabilities must be finite")
        if np.any((probability_array < 0.0) | (probability_array > 1.0)):
            raise ValueError("quantile probabilities must be in [0, 1]")
        support, cumulative = _right_continuous_support(
            value_array, weight_array / float(weight_array.sum())
        )
        positions = np.searchsorted(cumulative, probability_array, side="left")
        positions = np.minimum(positions, len(support) - 1)
        return cls(
            method_id="weighted_right_continuous_generalized_inverse_v1",
            probabilities=tuple(float(value) for value in probability_array),
            values=tuple(float(value) for value in support[positions]),
            sample_weight=float(weight_array.sum()),
            input_identity=MappingProxyType(dict(input_identity)),
        )


def _validated_weighted_sample(
    values: Sequence[float], weights: Sequence[float]
) -> tuple[np.ndarray, np.ndarray]:
    value_array = np.asarray(values, dtype=np.float64)
    weight_array = np.asarray(weights, dtype=np.float64)
    if value_array.ndim != 1 or weight_array.ndim != 1:
        raise ValueError("values and weights must be one-dimensional")
    if len(value_array) == 0 or len(value_array) != len(weight_array):
        raise ValueError("values and weights must have equal non-zero length")
    if not np.isfinite(value_array).all():
        raise ValueError("calibration values must be finite")
    if not np.isfinite(weight_array).all():
        raise ValueError("calibration weights must be finite")
    if np.any(weight_array < 0.0):
        raise ValueError("calibration weights must be non-negative")
    if float(weight_array.sum()) <= 0.0:
        raise ValueError("calibration weight sum must be positive")
    return value_array, weight_array


def _right_continuous_support(
    values: np.ndarray, weights: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    order = np.argsort(values, kind="mergesort")
    ordered_values = values[order]
    ordered_weights = weights[order]
    support, first_positions = np.unique(ordered_values, return_index=True)
    grouped_weight = np.add.reduceat(ordered_weights, first_positions)
    cumulative = np.cumsum(grouped_weight, dtype=np.float64)
    cumulative[-1] = 1.0
    return support, cumulative


_FORBIDDEN_CALIBRATION_KEYS = frozenset(
    {"placebo", "permutation", "time_shift", "resample"}
)


def reject_forbidden_calibration_config(config: Mapping[str, object]) -> None:
    """Reject randomization and synthetic-sample controls at any nesting depth."""

    def visit(value: object, path: tuple[str, ...]) -> None:
        if isinstance(value, Mapping):
            for raw_key, child in value.items():
                key = str(raw_key).lower()
                child_path = (*path, str(raw_key))
                if key in _FORBIDDEN_CALIBRATION_KEYS:
                    raise ValueError(
                        "forbidden real-data calibration config key: "
                        + ".".join(child_path)
                    )
                visit(child, child_path)
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                visit(child, (*path, str(index)))

    visit(config, ())


def collect_stock_day_calibration_primitives(
    artifacts: object,
    *,
    scorer_scores: Mapping[str, np.ndarray],
    scorer_observable: Mapping[str, np.ndarray],
    include_f16: bool = True,
) -> Mapping[str, np.ndarray]:
    """Collect the parameter-estimation samples already implied by one replay."""

    lifecycle = artifacts.lifecycle
    event_prestate = artifacts.event_prestate
    order_prestate = artifacts.order_prestate
    result: dict[str, np.ndarray] = {}

    def observed_score(name: str) -> np.ndarray:
        values = np.asarray(scorer_scores[name], dtype=np.float64)
        observed = np.asarray(scorer_observable[name], dtype=bool)
        return values[observed & np.isfinite(values)]

    result["f31.bottleneck_quality"] = observed_score("f31_hcrun_c")
    f40_score = observed_score("f40_iceberg_c")
    result["f40.best_candidate_weight"] = f40_score[f40_score > 0.0]
    response = np.maximum(
        np.asarray(scorer_scores["f42_bq_own_c"], dtype=np.float64),
        np.asarray(scorer_scores["f42_bq_opp_c"], dtype=np.float64),
    )
    response_observed = np.asarray(
        scorer_observable["f42_bq_own_c"], dtype=bool
    ) & np.asarray(scorer_observable["f42_bq_opp_c"], dtype=bool)
    result["f42.best_candidate_response"] = response[
        response_observed & np.isfinite(response) & (response > 0.0)
    ]

    pair_frames: list[pd.DataFrame] = []
    if include_f16:
        reduction = getattr(artifacts.pair_candidates, "_pair_reduction_result", None)
        local_best = getattr(reduction, "local_best", {})
        if isinstance(local_best, Mapping):
            pair_frames.extend(
                value
                for value in local_best.values()
                if isinstance(value, pd.DataFrame) and not value.empty
            )
    if include_f16 and pair_frames:
        pairs = pd.concat(pair_frames, ignore_index=True).drop_duplicates(
            ["cancel_order_id", "cancel_seq", "replacement_order_id"],
            keep="first",
        )
        cancel_rows = event_prestate.loc[
            event_prestate["event_leg"].astype(str).eq("cancel"),
            ["action_order_id", "seq", "qty_ahead_pre"],
        ].copy()
        old_ahead = {
            (int(row.action_order_id), int(row.seq)): float(row.qty_ahead_pre)
            for row in cancel_rows.itertuples(index=False)
            if pd.notna(row.qty_ahead_pre) and float(row.qty_ahead_pre) >= 0.0
        }
        submit_rows = order_prestate.loc[
            order_prestate["event_leg"].astype(str).eq("order"),
            ["action_order_id", "qty_ahead_pre"],
        ]
        new_ahead = {
            int(row.action_order_id): float(row.qty_ahead_pre)
            for row in submit_rows.itertuples(index=False)
            if pd.notna(row.qty_ahead_pre) and float(row.qty_ahead_pre) >= 0.0
        }
        queue: list[float] = []
        price: list[float] = []
        for row in pairs.itertuples(index=False):
            old = old_ahead.get((int(row.cancel_order_id), int(row.cancel_seq)))
            new = new_ahead.get(int(row.replacement_order_id))
            directed = float(getattr(row, "directed_price_change_ticks", np.nan))
            if old is not None and new is not None and old > 0.0 and new < old:
                queue.append((old - new) / old)
            if np.isfinite(directed) and directed > 0.0:
                price.append(directed)
        result["f16.queue_improvement"] = np.asarray(queue, dtype=np.float64)
        result["f16.price_priority_ticks"] = np.asarray(price, dtype=np.float64)
    elif include_f16:
        result["f16.queue_improvement"] = np.asarray([], dtype=np.float64)
        result["f16.price_priority_ticks"] = np.asarray([], dtype=np.float64)

    ordered = lifecycle.sort_values(["side", "submit_seq"], kind="mergesort")
    old = ordered.iloc[:-1]
    new = ordered.iloc[1:]
    if len(old):
        old_trade_ts = pd.to_datetime(old["last_trade_ts"], errors="coerce")
        new_submit_ts = pd.to_datetime(new["submit_ts"], errors="coerce")
        old_price = pd.to_numeric(old["submit_price_tick"], errors="coerce").to_numpy(dtype=np.float64)
        new_price = pd.to_numeric(new["submit_price_tick"], errors="coerce").to_numpy(dtype=np.float64)
        old_seq = pd.to_numeric(old["last_trade_seq"], errors="coerce").to_numpy(dtype=np.float64)
        new_seq = pd.to_numeric(new["submit_seq"], errors="coerce").to_numpy(dtype=np.float64)
        valid = (
            old["side"].astype(str).to_numpy() == new["side"].astype(str).to_numpy()
        ) & old["ord_type"].astype(str).str.upper().eq("L").to_numpy() & new[
            "ord_type"
        ].astype(str).str.upper().eq("L").to_numpy() & ~old_trade_ts.isna().to_numpy() & (
            new_submit_ts.to_numpy() >= old_trade_ts.to_numpy()
        ) & np.isfinite(old_price) & np.isfinite(new_price) & np.isfinite(old_seq) & np.isfinite(new_seq)
        positions = np.flatnonzero(valid)
        gaps = (
            new_submit_ts.iloc[positions].to_numpy(dtype="datetime64[ns]")
            - old_trade_ts.iloc[positions].to_numpy(dtype="datetime64[ns]")
        ).astype("timedelta64[ns]").astype(np.float64) / 1_000_000_000.0
        events = np.maximum(new_seq[positions] - old_seq[positions], 0.0)
        raw_units_per_tick = float(
            getattr(getattr(artifacts, "quote_tick_metadata", None), "raw_units_per_tick", 1.0)
        )
        prices = np.abs(new_price[positions] - old_price[positions]) / max(raw_units_per_tick, 1.0)
        result["f40.episode_gap_seconds"] = gaps
        result["f40.episode_gap_events"] = events
        result["f40.search_gap_seconds"] = gaps
        result["f40.search_gap_events"] = events
        result["f40.price_distance_ticks"] = prices
        run_lengths: list[float] = []
        current = 0
        previous = -2
        for position in positions:
            if position == previous + 1:
                current += 1
            else:
                if current:
                    run_lengths.append(float(current))
                current = 1
            previous = int(position)
        if current:
            run_lengths.append(float(current))
        result["f40.path_transitions"] = np.asarray(run_lengths, dtype=np.float64)

    order_rows = order_prestate.loc[
        order_prestate["event_leg"].astype(str).eq("order")
    ].copy()
    result["f85.best_opponent_depth.global"] = pd.to_numeric(
        order_rows["opponent_best_qty_pre"], errors="coerce"
    ).to_numpy(dtype=np.float64)
    result["z12.bid_depth.global"] = pd.to_numeric(
        order_rows["bid_depth_topn_pre"], errors="coerce"
    ).to_numpy(dtype=np.float64)
    result["z12.ask_depth.global"] = pd.to_numeric(
        order_rows["ask_depth_topn_pre"], errors="coerce"
    ).to_numpy(dtype=np.float64)

    event_rows = event_prestate.sort_values("event_pos", kind="mergesort")
    bid_depth = pd.to_numeric(event_rows["bid_depth_topn_pre"], errors="coerce").to_numpy(dtype=np.float64)
    ask_depth = pd.to_numeric(event_rows["ask_depth_topn_pre"], errors="coerce").to_numpy(dtype=np.float64)
    depletion = np.concatenate(
        [
            np.maximum(bid_depth[:-1] - bid_depth[1:], 0.0),
            np.maximum(ask_depth[:-1] - ask_depth[1:], 0.0),
        ]
    ) if len(event_rows) > 1 else np.asarray([], dtype=np.float64)
    result["p03.depletion"] = depletion[depletion > 0.0]
    microprice = pd.to_numeric(
        event_rows["microprice_tick_pre"], errors="coerce"
    )
    timestamps = pd.to_datetime(event_rows["ts"], errors="coerce")
    valid_time = ~timestamps.isna()
    if valid_time.any():
        series = pd.Series(
            microprice[valid_time].to_numpy(dtype=np.float64),
            index=pd.DatetimeIndex(timestamps[valid_time]),
        )
        variance = series.rolling("32s", min_periods=2).var(ddof=0)
        elapsed = variance.index - variance.index[0]
        complete = elapsed >= pd.Timedelta(seconds=32)
        result["z09.v32"] = variance.to_numpy(dtype=np.float64)[complete]
    else:
        result["z09.v32"] = np.asarray([], dtype=np.float64)
    return MappingProxyType(
        {
            name: np.asarray(values, dtype=np.float64)[
                np.isfinite(np.asarray(values, dtype=np.float64))
                & (np.asarray(values, dtype=np.float64) >= 0.0)
            ]
            for name, values in result.items()
        }
    )


@dataclass(frozen=True)
class CalibrationStageAConsumer:
    """Compute and atomically publish one final scorer-code fragment per stock-day."""

    cfg: object
    engine_output_root: Path
    scratch_root: Path
    preregister_path: Path
    frozen_parameters_path: Path
    codebook: object
    identity: Mapping[str, object]
    window_spec: object
    event_replay_mode: str = "fused"
    response_execution_mode: str = "optimized"
    pair_scoring_mode: str = "stream"

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput, update_worker_progress

        from .data import events_from_tables
        from .formal_calibration_scratch import encode_stage_a_stock
        from .formal_panel import (
            _cached_engine,
            assert_szse_codes,
            assert_szse_extracted_frame,
        )
        from .historical_baselines import load_hist_baseline_bundle

        started = time.perf_counter()
        assert_szse_codes((item.code,), label="calibration scheduler task")
        for table_name, frame in (
            ("order", item.order),
            ("trade", item.trade),
            ("cancel", item.cancel),
        ):
            assert_szse_extracted_frame(
                frame, expected_code=item.code, table=table_name
            )
        event_started = time.perf_counter()
        events = events_from_tables(
            item.order,
            item.trade,
            item.cancel,
            self.cfg,
            continuous_only=False,
            passthrough_vendor_side=True,
        )
        event_seconds = time.perf_counter() - event_started
        engine = _cached_engine(
            output_root=str(Path(self.engine_output_root).resolve()),
            preregister_path=str(Path(self.preregister_path).resolve()),
            frozen_parameters_path=str(
                Path(self.frozen_parameters_path).resolve()
            ),
            phase="score",
            train_artifact_mode="full",
            pair_scoring_mode=self.pair_scoring_mode,
            event_replay_mode=self.event_replay_mode,
            response_execution_mode=self.response_execution_mode,
            window_spec=self.window_spec,
            capture_exactness_evidence=False,
            pair_candidate_window_seconds=3.11,
            pair_candidate_window_events=None,
            quantity_gate_fraction=0.10,
            limit_price_gate_ticks=None,
            response_lookback_seconds=1.0,
            frozen_gate_bundle_hash="",
            frozen_calibration_replay_through_date="",
            capture_order_scores=True,
        )
        baseline_started = time.perf_counter()
        baselines = load_hist_baseline_bundle(
            self.engine_output_root,
            date=item.date,
            code=item.code,
            window_spec=self.window_spec,
            required_kinds=engine.historical_baseline_kinds,
        )
        baseline_seconds = time.perf_counter() - baseline_started
        result = engine.run_stock_day(
            events,
            code=item.code,
            date=item.date,
            historical_baselines=baselines,
        )
        if result.order_ids is None:
            raise RuntimeError("calibration engine did not return order scores")
        primitive_samples = {
            name: (
                np.ceil(np.asarray(values, dtype=np.float64) * self.codebook.bins)
                / self.codebook.bins
                if name
                in {
                    "f31.bottleneck_quality",
                    "f40.best_candidate_weight",
                    "f42.best_candidate_response",
                    "f16.queue_improvement",
                }
                else values
            )
            for name, values in result.calibration_primitives.items()
        }
        serialization_started = time.perf_counter()
        encoded_stage_a = encode_stage_a_stock(
            date=item.date,
            code=item.code,
            order_ids=result.order_ids,
            scorer_scores=result.order_scores,
            scorer_observable=result.order_observable,
            codebook=self.codebook,
            primitive_samples=primitive_samples,
            identity={
                **dict(self.identity),
                "input_rows": {
                    "order": int(len(item.order)),
                    "trade": int(len(item.trade)),
                    "cancel": int(len(item.cancel)),
                },
            },
        )
        serialization_seconds = time.perf_counter() - serialization_started
        if result.pair_candidates is not None:
            result.pair_candidates.close(remove_owned_staging=True)
        update_worker_progress(
            event_type="consumer_progress",
            immediate=True,
            phase="calibration_stage_a_complete",
            date=item.date,
            code=item.code,
            order_rows=int(len(result.order_ids)),
            phase_seconds={
                name: float(value) for name, value in result.phase_seconds.items()
            },
            scorer_phase_seconds={
                name: float(value)
                for name, value in result.scorer_phase_seconds.items()
            },
        )
        return ConsumerOutput(
            artifact_paths=(),
            payload={
                "encoded_stage_a": encoded_stage_a,
                "date": str(item.date),
                "code": str(item.code).zfill(6),
                "rows": {
                    "order": int(len(item.order)),
                    "trade": int(len(item.trade)),
                    "cancel": int(len(item.cancel)),
                    "scored_order": int(len(result.order_ids)),
                },
                "event_seconds": event_seconds,
                "baseline_seconds": baseline_seconds,
                "serialization_seconds": serialization_seconds,
                "worker_seconds": time.perf_counter() - started,
                "phase_seconds": dict(result.phase_seconds),
                "scorer_phase_seconds": dict(result.scorer_phase_seconds),
            },
        )


@dataclass(frozen=True)
class StructuralCalibrationConsumer:
    """Build one causal replay and return only compact structural supports."""

    cfg: object
    window_spec: object
    metadata_by_code: Mapping[str, StockMetadata]
    parameters: StructuralCalibrationParameters = StructuralCalibrationParameters()
    f40_source_root: Path | None = None
    reuse_depth_supports: bool = False
    skip_r19_only_supports: bool = False
    bbo_whole_day_actions: bool = False
    bbo_record_action_diagnostics: bool = False
    pair_cancel_workers: int = 1
    pair_parallel_min_rows: int = 1_000_000
    pair_overlap_min_rows: int = 0
    pair_cpu_slot_root: Path | None = None
    kernel_parameter_table: Mapping[str, object] | None = None
    active_groups: tuple[str, ...] | None = None
    pair_native_build: str | None = None
    scope_identity_items: tuple[tuple[str, str], ...] = field(init=False, default=())

    def __post_init__(self):
        from .formal_calibration_scope import validated_parameter_groups
        if self.active_groups is not None:
            validated_parameter_groups(self.active_groups)
            if self.skip_r19_only_supports or self.reuse_depth_supports or self.kernel_parameter_table is not None:
                raise ValueError("active groups require current global kernels and fresh supports")
            from .formal_runtime_corrected344 import scope_identity
            from .formal_calibration_scope import corrected344_scope_identity, configured_parameter_groups, T1_STRUCTURAL_GROUPS
            raw = getattr(self.cfg, "raw", {})
            if raw.get("structural_calibration") and configured_parameter_groups(raw) != tuple(self.active_groups):
                raise ValueError("structural consumer active groups differ from its configuration")
            configured = corrected344_scope_identity(raw) if raw.get("structural_calibration") else None
            if tuple(self.active_groups) == T1_STRUCTURAL_GROUPS and configured is None:
                raise ValueError("T1 structural consumer requires an explicit v8 configuration")
            object.__setattr__(self, "scope_identity_items", tuple((configured or scope_identity()).items()))
        if (not 1 <= self.pair_cancel_workers <= 16 or self.pair_parallel_min_rows < 0
                or self.pair_overlap_min_rows < 0):
            raise ValueError("structural pair worker budget or long-stock threshold is invalid")

    def stock_day_parameters(self, date, code):
        if self.kernel_parameter_table is None:
            return self.parameters
        from .formal_grouped_kernel_parameters import resolve_stock_day_kernels
        kernels = resolve_stock_day_kernels(self.kernel_parameter_table, date, code)
        names = ("theta_wall_seconds", "theta_events", "theta_qty", "theta_price_ticks", "theta_bbo_ticks", "theta_marketability_ticks")
        return replace(self.parameters, **{name: kernels[name] for name in names})

    def __call__(self, item):
        from .formal_parallel_structural_pairs import structural_cpu_slot
        with structural_cpu_slot(self.pair_cpu_slot_root):
            try:
                if self.pair_native_build is not None:
                    from .formal_pair_native import PairNativeExecution, pair_native_execution
                    # Equal-valued supports are coalesced by their float64 representation.
                    execution = PairNativeExecution(enabled=True, production_algorithms=True,
                        build_manifest=self.pair_native_build, maximum_state_bytes=512 * 1024**2)
                    with pair_native_execution(execution):
                        return self._consume(item)
                return self._consume(item)
            except ValueError as error:
                from .formal_calibration_source_gaps import classify_source_failure
                from .formal_calibration_lineage import scientific_code_identity
                from snapshot.scheduler import ConsumerOutput
                _, registry = self._replay_context()
                gap = classify_source_failure(item, error, registry)
                return ConsumerOutput(artifact_paths=(), payload=dict(date=str(item.date),
                    code=str(item.code).zfill(6), status='data_source_gap_unavailable', source_gap=gap,
                    f40_source=None, worker_seconds=0., normalize_replay_seconds=0., collect_seconds=0.,
                    calibration_lineage=dict(status='data_source_gap', source_gap=gap,
                        scientific_code_sha256=scientific_code_identity()['content_sha256'],
                        feature_scope_identity=dict(self.scope_identity_items))))

    def _replay_context(self):
        from .formal_calibration_source_gaps import calibration_replay_context
        return calibration_replay_context(json.dumps(getattr(self.cfg, 'raw', {}), sort_keys=True))

    def _consume(self, item):
        from snapshot.scheduler import ConsumerOutput, update_worker_progress

        from .data import build_event_stream_from_tables
        from .formal_artifact_graph import Artifact
        from .formal_engine import build_shared_artifacts
        from .formal_impacts import build_market_impacts
        from .formal_panel import assert_szse_codes, assert_szse_extracted_frame
        from .formal_pair_reducers import PAIR_REDUCER_STREAM_COLUMNS

        started = time.perf_counter()
        replay_options, source_gap_registry = self._replay_context()
        assert_szse_codes((item.code,), label="structural calibration scheduler task")
        for table_name, frame in (
            ("order", item.order),
            ("trade", item.trade),
            ("cancel", item.cancel),
        ):
            assert_szse_extracted_frame(frame, expected_code=item.code, table=table_name)
        normalize_started = time.perf_counter()
        events = build_event_stream_from_tables(
            item.order,
            item.trade,
            item.cancel,
            self.cfg,
        )
        event_stream_seconds = time.perf_counter() - normalize_started
        pair_plan_started = time.perf_counter()
        parameters = self.stock_day_parameters(item.date, item.code)
        pair_reducer = _structural_pair_reducer_sink(parameters, whole_day_actions=self.bbo_whole_day_actions,
            record_action_diagnostics=self.bbo_record_action_diagnostics)
        from .event_windows import canonicalize_event_block, attach_numeric_events
        from snapshot.replay.inputs import replay_plan_for_input
        pair_plan_seconds = time.perf_counter() - pair_plan_started
        canonical_started = time.perf_counter()
        canonical = attach_numeric_events(canonicalize_event_block(events, window_spec=self.window_spec))
        canonical_seconds = time.perf_counter() - canonical_started
        replay_plan_started = time.perf_counter()
        input_plan = replay_plan_for_input(canonical, item, replay_options=replay_options,
            project_source_tables=True) if self.active_groups is not None else None
        if input_plan is None:
            from .szse_replay import ReplayPlan
            input_plan = ReplayPlan.from_events(canonical.frame,
                cancel_classification=replay_options.cancel_classification,
                terminal_closure=replay_options.terminal_closure,
                project_source_tables=self.active_groups is not None)
        replay_plan_seconds = time.perf_counter() - replay_plan_started
        from .formal_parallel_structural_pairs import structural_pair_workers
        pair_workers = 1 if self.pair_native_build is not None else structural_pair_workers(sum(len(frame) for frame in (item.order, item.trade, item.cancel)),
            workers=self.pair_cancel_workers, min_rows=self.pair_parallel_min_rows,
            overlap_min_rows=self.pair_overlap_min_rows, cpu_slots=self.pair_cpu_slot_root)
        artifacts = build_shared_artifacts(
            canonical,
            replay_options=replay_options,
            replay_plan=input_plan,
            prestate_top_n=5,
            event_replay_mode="legacy",
            pair_candidate_window_seconds=3.11,
            pair_candidate_window_events=None,
            quantity_gate_fraction=0.10,
            limit_price_gate_ticks=None,
            response_lookback_seconds=3.11,
            pair_candidate_sinks=(pair_reducer,),
            pair_execution_plan=_structural_pair_execution_plan(),
            pair_scoring_mode="stream",
            required_artifacts={
                Artifact.PRESTATE,
                Artifact.LIFECYCLE,
                Artifact.ORDER_PRESTATE,
                Artifact.PAIRS,
            },
            window_spec=self.window_spec,
            event_prestate_projected_columns=(
                STRUCTURAL_EVENT_PRESTATE_COLUMNS
            ),
            event_prestate_emitted_legs=STRUCTURAL_EVENT_PRESTATE_LEGS,
            retain_market_impacts_dataframe=True,
            capture_exactness_evidence=False,
            compute_pair_logical_fingerprint=False,
            collect_pair_replacement_order_ids=False,
            full_pair_enumeration_audit=False,
            build_pair_stock_context_on_return=False,
            pair_lifecycle_projection=True,
            pair_direct_preparation=True,
            pair_candidate_projected_columns=PAIR_REDUCER_STREAM_COLUMNS,
            pair_cancel_workers=pair_workers,
            pair_cpu_slot_root=self.pair_cpu_slot_root,
        )
        market_impacts_seconds = 0.0
        if self.active_groups is None or "p03_depletion_scale" in self.active_groups:
            impact_started = time.perf_counter()
            artifacts = replace(
                artifacts,
                market_impacts=build_market_impacts(
                    artifacts.event_prestate, liquidity_only=True, replay_plan=input_plan
                ),
            )
            market_impacts_seconds = time.perf_counter() - impact_started
        normalize_replay_seconds = time.perf_counter() - normalize_started
        collect_started = time.perf_counter()
        metadata = self.metadata_by_code.get(
            str(item.code).zfill(6), StockMetadata("XSHE", "unknown", "global")
        )
        observations = collect_structural_calibration_observations(
            events, artifacts, metadata, parameters=parameters, staged_f40=self.f40_source_root is not None,
            reuse_depth=self.reuse_depth_supports, skip_r19_only_supports=self.skip_r19_only_supports,
            active_groups=self.active_groups,
        )
        f40_source = None
        gap_supports = {}
        if self.f40_source_root is not None:
            from .formal_f40_stages import write_f40_source
            f40_source = write_f40_source(Path(self.f40_source_root) / f"{str(item.code).zfill(6)}.parquet",
                artifacts, date=str(item.date), code=str(item.code).zfill(6), gap_supports_out=gap_supports)
            if self.kernel_parameter_table is not None:
                from .formal_grouped_kernel_parameters import resolve_stock_day_kernels
                f40_source.update(kernel_parameters=dict(resolve_stock_day_kernels(self.kernel_parameter_table, item.date, item.code)),
                                  kernel_table_manifest_sha256=self.kernel_parameter_table["manifest_sha256"])
        collect_seconds = time.perf_counter() - collect_started
        bbo_telemetry = {result.telemetry["registered_logic"]: dict(result.telemetry) for result in
            getattr(artifacts.pair_candidates, "_pair_reduction_result").bbo_results.values()}
        if artifacts.pair_candidates is not None:
            close = getattr(artifacts.pair_candidates, "close", None)
            if callable(close):
                close(remove_owned_staging=True)

        payload = {
            "f40_source": f40_source,
            "date": str(item.date),
            "code": str(item.code).zfill(6),
            "metadata": {
                "exchange": metadata.exchange,
                "board": metadata.board,
                "liquidity": metadata.liquidity,
            },
            "supports": {**observations.supports, **gap_supports},
            "grouped_supports": {
                name: dict(groups)
                for name, groups in observations.grouped_supports.items()
            },
            "coverage": {
                name: asdict(value) for name, value in observations.coverage.items()
            },
            "rows": {
                "order": int(len(item.order)),
                "trade": int(len(item.trade)),
                "cancel": int(len(item.cancel)),
                "events": int(len(events)),
            },
            "normalize_replay_seconds": normalize_replay_seconds,
            "collect_seconds": collect_seconds,
            "worker_seconds": time.perf_counter() - started,
            "artifact_phase_seconds": dict(artifacts.phase_seconds),
            "bbo_telemetry": bbo_telemetry,
        }
        if self.active_groups is not None:
            from .formal_calibration_lineage import observed_replay_lineage
            attrs = artifacts.event_prestate.attrs
            payload["calibration_lineage"] = {
                **observed_replay_lineage(artifacts.event_prestate, replay_options=replay_options),
                "feature_scope_identity": dict(self.scope_identity_items),
                "active_groups": list(self.active_groups),
                "closure_diagnostics": dict(attrs.get("szse_closure_diagnostics", {})),
                "evidence_window": "[09:30:00,09:35:00)",
            }
            from .formal_calibration_source_gaps import registered_source_candidate
            if registered_source_candidate(source_gap_registry, item.date, item.code):
                payload['registered_source_gap_strict_validation'] = dict(status='passed',
                    date=str(item.date), code=str(item.code), source_identity=input_plan.source_identity)
        update_worker_progress(
            event_type="consumer_progress",
            immediate=True,
            phase="structural_calibration_stock_complete",
            date=item.date,
            code=item.code,
            support_observations=sum(
                run.eligible_observations for run in {**observations.supports, **gap_supports}.values()
            ),
            normalize_replay_seconds=normalize_replay_seconds,
            collect_seconds=collect_seconds,
            collector_phase_seconds=dict(observations.telemetry.collector_seconds),
            artifact_phase_seconds=dict(artifacts.phase_seconds),
            event_stream_seconds=event_stream_seconds,
            pair_plan_seconds=pair_plan_seconds,
            canonical_seconds=canonical_seconds,
            replay_plan_seconds=replay_plan_seconds,
            pair_cancel_workers=pair_workers,
            market_impacts_seconds=market_impacts_seconds,
            bbo_telemetry=bbo_telemetry,
        )
        return ConsumerOutput(artifact_paths=(), payload=payload)
