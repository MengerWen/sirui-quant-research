"""Pure execution planning for formal pair artifacts and scorers."""

from __future__ import annotations

from dataclasses import dataclass


TRAIN_ARTIFACT_MODES = ("full", "shadow", "sufficient")
PAIR_SCORING_MODES = ("store", "shadow", "stream")
PAIR_EXECUTION_PHASES = ("train", "all", "score", "validation", "holdout")
ACTIVE_PAIR_SCHEMA_VERSION = "pair_candidates_v5"


@dataclass(frozen=True)
class PairExecutionPlan:
    create_parquet_sink: bool
    create_calibration_sink: bool
    create_reducer_sink: bool
    persist_full_pairs: bool
    require_exact_shadow_compare: bool
    required_pair_schema_version: str = ACTIVE_PAIR_SCHEMA_VERSION
    failure_reason: str | None = None

    @property
    def is_valid(self) -> bool:
        return self.failure_reason is None

    def require_valid(self) -> "PairExecutionPlan":
        if self.failure_reason is not None:
            raise ValueError(f"invalid pair execution plan: {self.failure_reason}")
        return self


def plan_pair_execution(
    *,
    phase: str,
    train_artifact_mode: str,
    pair_scoring_mode: str,
    has_active_pair_specs: bool,
    stream_coverage_complete: bool = True,
) -> PairExecutionPlan:
    """Return an immutable, side-effect-free pair execution decision."""

    resolved_phase = _mode_token(phase, "phase", PAIR_EXECUTION_PHASES)
    train_mode = _mode_token(
        train_artifact_mode,
        "train_artifact_mode",
        TRAIN_ARTIFACT_MODES,
    )
    scoring_mode = _mode_token(
        pair_scoring_mode,
        "pair_scoring_mode",
        PAIR_SCORING_MODES,
    )
    active = bool(has_active_pair_specs)
    training_phase = resolved_phase in {"train", "all"}
    persist_full_pairs = training_phase and train_mode in {"full", "shadow"}
    create_calibration_sink = training_phase and train_mode in {
        "shadow",
        "sufficient",
    }
    create_reducer_sink = active and scoring_mode in {"shadow", "stream"}
    create_parquet_sink = bool(
        persist_full_pairs
        or (active and scoring_mode == "shadow")
        or (
            active
            and scoring_mode == "store"
            and train_mode != "sufficient"
        )
    )
    require_exact_shadow_compare = bool(
        (training_phase and train_mode == "shadow")
        or (active and scoring_mode == "shadow")
    )

    failure_reason: str | None = None
    if active and scoring_mode == "stream" and not stream_coverage_complete:
        failure_reason = "stream_reducer_coverage_incomplete"
    elif active and scoring_mode == "store" and not create_parquet_sink:
        failure_reason = "store_requires_materialized_pair_source"
    elif training_phase and train_mode == "sufficient" and not create_calibration_sink:
        failure_reason = "sufficient_requires_calibration_sink"
    elif require_exact_shadow_compare and not (
        create_reducer_sink or create_calibration_sink
    ):
        failure_reason = "shadow_requires_reference_and_new_paths"

    return PairExecutionPlan(
        create_parquet_sink=create_parquet_sink,
        create_calibration_sink=create_calibration_sink,
        create_reducer_sink=create_reducer_sink,
        persist_full_pairs=persist_full_pairs,
        require_exact_shadow_compare=require_exact_shadow_compare,
        failure_reason=failure_reason,
    )


def _mode_token(value: str, name: str, allowed: tuple[str, ...]) -> str:
    resolved = str(value).strip().lower()
    if resolved not in allowed:
        raise ValueError(f"{name} must be one of: {', '.join(allowed)}")
    return resolved
