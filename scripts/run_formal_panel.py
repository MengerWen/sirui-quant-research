#!/usr/bin/env python3
"""Build resumable full-SZSE formal-factor daily shards."""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import date
import os
from pathlib import Path
import sys
from typing import Callable, Mapping, Sequence

import pandas as pd


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return (
        Path(configured).expanduser().resolve()
        if configured
        else Path(__file__).resolve().parents[1]
    )


REPO_ROOT = _repo_root()
SCRIPTS_ROOT = Path(__file__).resolve().parent
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SRC = ALGOBENCH_ROOT / "src"
for value in (SCRIPTS_ROOT, SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from algobench.config import load_config  # noqa: E402
from algobench.formal_panel import (  # noqa: E402
    PHASE_BOUNDS,
    RESEARCH_END,
    RESEARCH_START,
    TRAIN_ARTIFACT_MODES,
    PAIR_SCORING_MODES,
    assert_szse_codes,
)
from algobench.formal import (  # noqa: E402
    FormalDependencies, FormalExecution, FormalPanelSpec, FormalResources,
    FormalRunSpec, FormalScope, run_panel, run_windows,
)
from algobench.formal_day_buckets import (  # noqa: E402
    DEFAULT_DERIVED_BUCKET_COUNT,
)
from algobench.formal_event_replay import EVENT_REPLAY_MODES  # noqa: E402
from algobench.formal_engine import PreregisterCatalog  # noqa: E402
from algobench.formal_engine import load_frozen_gate_bundle  # noqa: E402
from algobench.formal_candidate_gates import CandidateGateConfig  # noqa: E402
from algobench.formal_response_engine import (  # noqa: E402
    RESPONSE_EXECUTION_MODES,
)
from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)
from algobench.formal_study import load_formal_study  # noqa: E402
from algobench.formal_preregister_loader import (  # noqa: E402
    load_count_proxy_registry,
    load_preregister_document,
    require_approved_formal_registry,
)
from algobench.formal_reference import load_formal_universe  # noqa: E402
from algobench.paths import (  # noqa: E402
    DEFAULT_FORMAL_EVALUATION_CONFIG,
    DEFAULT_FORMAL_FACTOR_PREREGISTER,
    DEFAULT_FORMAL_LABEL_CONFIG,
)
from intraday_interval_contract import load_interval_contract  # noqa: E402
from import_intraday_interval_panel_seed import (  # noqa: E402
    SeededLabelResumeCompatibilityGuard,
)


STOCK_DAY_ABSENCE_REASON = "suspended_no_l1_events"


def _build_interval_universe_loader(
    interval: Mapping[str, object] | None,
    *,
    base_loader: Callable[[object, Sequence[str]], pd.DataFrame] = (
        load_formal_universe
    ),
) -> Callable[[object, Sequence[str]], pd.DataFrame] | None:
    """Annotate exact contract-bound no-event identities without filtering rows."""

    if interval is None:
        return None
    binding = interval.get("stock_day_absence_evidence")
    if binding is None:
        return None
    if not isinstance(binding, Mapping):
        raise ValueError("interval stock-day absence binding is invalid")
    payload = binding.get("payload")
    identities = payload.get("identities") if isinstance(payload, Mapping) else None
    if not isinstance(identities, list):
        raise ValueError("interval stock-day absence identities are invalid")
    reasons: dict[tuple[str, str], str] = {}
    for value in identities:
        if not isinstance(value, Mapping):
            raise ValueError("interval stock-day absence identity is invalid")
        day = str(value.get("date", ""))
        code = str(value.get("code", ""))
        reason = str(value.get("reason", ""))
        identity = (day, code)
        if (
            reason != STOCK_DAY_ABSENCE_REASON
            or identity in reasons
            or not day
            or len(code) != 6
            or not code.isdigit()
        ):
            raise ValueError("interval stock-day absence identity is invalid")
        reasons[identity] = reason

    def loader(cfg: object, dates: Sequence[str]) -> pd.DataFrame:
        requested_dates = {str(value) for value in dates}
        universe = base_loader(cfg, dates).copy()
        if not {"date", "code"}.issubset(universe.columns):
            raise ValueError("formal universe is missing date/code identity")
        universe["date"] = pd.to_datetime(
            universe["date"], errors="raise"
        ).dt.date.astype(str)
        universe["code"] = (
            universe["code"].astype(str).str.split(".", n=1).str[0].str.zfill(6)
        )
        available = set(
            universe[["date", "code"]].itertuples(index=False, name=None)
        )
        scoped_reasons = {
            identity: reason
            for identity, reason in reasons.items()
            if identity[0] in requested_dates
        }
        missing = sorted(set(scoped_reasons).difference(available))
        if missing:
            raise ValueError(
                f"stock-day absence evidence is outside formal universe: {missing}"
            )
        universe["daily_bar_absence_reason"] = [
            scoped_reasons.get(identity, "")
            for identity in universe[["date", "code"]].itertuples(
                index=False, name=None
            )
        ]
        return universe

    return loader


def _parse_codes(value: str) -> tuple[str, ...]:
    raw = tuple(part.strip() for part in str(value).split(",") if part.strip())
    if not raw:
        raise argparse.ArgumentTypeError("--codes requires at least one code")
    try:
        return assert_szse_codes(raw, label="--codes canary")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _parse_excluded_dates(value: str) -> tuple[str, ...]:
    raw = tuple(part.strip() for part in str(value).split(",") if part.strip())
    if not raw:
        raise argparse.ArgumentTypeError("--exclude-dates requires at least one date")
    try:
        parsed = tuple(date.fromisoformat(item).isoformat() for item in raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "--exclude-dates must contain comma-separated YYYY-MM-DD values"
        ) from exc
    if len(parsed) != len(set(parsed)):
        raise argparse.ArgumentTypeError("--exclude-dates values must be unique")
    return parsed


def _parse_profile_code(value: str) -> str:
    try:
        return assert_szse_codes((value,), label="--profile-code")[0]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _validate_selected_frozen_parameters(
    *,
    phase: str,
    frozen_parameters_root: Path | None,
    preregister_path: Path,
    specs,
    selected_window_ids: set[str],
) -> dict[str, Path] | None:
    strict_phase = str(phase).strip().lower() in {
        "evaluation",
        "validation",
        "holdout",
    }
    if frozen_parameters_root is None:
        if strict_phase:
            raise ValueError(
                f"{phase} requires --frozen-parameters-root"
            )
        return None
    if frozen_parameters_root.is_file():
        if len(selected_window_ids) != 1:
            raise ValueError(
                "a single frozen parameter file can bind only one factor window"
            )
        frozen_by_window = {
            next(iter(selected_window_ids)): frozen_parameters_root.resolve()
        }
    else:
        frozen_by_window = {}
        for window_id in selected_window_ids:
            legacy = (
                frozen_parameters_root
                / "calibration"
                / window_id
                / "parameters"
                / "params_frozen.yaml"
            )
            candidates = (
                frozen_parameters_root / "parameters.yaml",
                frozen_parameters_root / window_id / "parameters.yaml",
                legacy,
            )
            existing = tuple(path.resolve() for path in candidates if path.is_file())
            if len(existing) > 1:
                raise ValueError(
                    f"ambiguous frozen parameter bundles for {window_id}: {existing}"
                )
            frozen_by_window[window_id] = existing[0] if existing else legacy
    if not strict_phase:
        return frozen_by_window
    for window_id, parameter_path in sorted(frozen_by_window.items()):
        if not parameter_path.is_file():
            raise ValueError(
                "missing frozen parameters for "
                f"{window_id}: {parameter_path.name} at {parameter_path}"
            )
        PreregisterCatalog.from_path(
            preregister_path,
            frozen_parameters_path=parameter_path,
            window_spec=specs.factor_windows[window_id],
        )
    return frozen_by_window


def _multiwindow_outcome(result) -> tuple[int, int, tuple[str, ...]]:
    processed_count = sum(
        len(run.processed_dates) for run in result.window_runs.values()
    )
    skipped_count = sum(
        len(run.skipped_dates) for run in result.window_runs.values()
    )
    failed_dates = tuple(
        sorted(
            {
                day
                for run in (
                    *result.window_runs.values(),
                    *getattr(result, "label_runs", {}).values(),
                )
                for day in run.failed_dates
            }
        )
    )
    return processed_count, skipped_count, failed_dates


def _print_multiwindow_summary(result) -> tuple[int, int, tuple[str, ...]]:
    processed_count, skipped_count, failed_dates = _multiwindow_outcome(result)
    print(
        "formal-multiwindow "
        f"dates={len(result.dates)} windows={len(result.window_runs)} "
        f"processed={processed_count} skipped={skipped_count} "
        f"failed={len(failed_dates)}"
    )
    return processed_count, skipped_count, failed_dates


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default=RESEARCH_START)
    parser.add_argument("--end", default=RESEARCH_END)
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help=(
            "extraction executor pool size; complete RawDaySlice residency "
            "is independently fixed at two"
        ),
    )
    parser.add_argument(
        "--compute-workers",
        type=int,
        default=16,
        help="bounded concurrent compute tasks",
    )
    parser.add_argument(
        "--compute-queue-depth",
        type=int,
        default=None,
        help=(
            "maximum submitted compute tasks; defaults to compute workers + 2"
        ),
    )
    parser.add_argument(
        "--parser-threads",
        type=int,
        default=4,
        help="Arrow parser thread-pool size",
    )
    parser.add_argument("--materialized-day-limit", type=int, default=2)
    parser.add_argument("--worker-internal-threads", type=int, default=1)
    parser.add_argument(
        "--stock-day-progress",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="emit one progress line after each completed stock-day",
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--panel-seed-import-manifest",
        type=Path,
        help=(
            "strict immutable panel seed manifest whose legacy successful "
            "label fingerprints may be accepted during recovery resume"
        ),
    )
    parser.add_argument(
        "--panel-seed-label-resume-audit",
        type=Path,
        help="new audit manifest for exact seeded label resume acceptance",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        help=(
            "derived output root override; use a fresh independent root for "
            "canaries"
        ),
    )
    parser.add_argument(
        "--derived-scratch-root",
        type=Path,
        default=(
            Path(os.environ["SIRUI_DERIVED_SCRATCH_ROOT"])
            if os.environ.get("SIRUI_DERIVED_SCRATCH_ROOT")
            else None
        ),
        help=(
            "required local scratch root for owned derived calibration "
            "fragments; may also be set with SIRUI_DERIVED_SCRATCH_ROOT"
        ),
    )
    parser.add_argument(
        "--derived-bucket-count",
        type=int,
        default=DEFAULT_DERIVED_BUCKET_COUNT,
    )
    parser.add_argument("--phase", choices=tuple(PHASE_BOUNDS), default="all")
    parser.add_argument(
        "--train-artifact-mode",
        choices=TRAIN_ARTIFACT_MODES,
        default="full",
        help="training pair artifact contract; full remains the safe default",
    )
    parser.add_argument(
        "--pair-scoring-mode",
        choices=PAIR_SCORING_MODES,
        default="store",
        help="pair reduction path; store remains the safe default",
    )
    parser.add_argument(
        "--event-replay-mode",
        choices=EVENT_REPLAY_MODES,
        default="legacy",
        help="prestate/lifecycle replay path; legacy remains the safe default",
    )
    parser.add_argument(
        "--response-execution-mode",
        choices=tuple(sorted(RESPONSE_EXECUTION_MODES)),
        default="legacy",
        help="response evaluator path; legacy remains the safe default",
    )
    parser.add_argument(
        "--capture-exactness-evidence",
        action=argparse.BooleanOptionalAction,
        default=False,
        help=(
            "hash raw inputs, shared artifacts, and response winners for "
            "small real-stock legacy/optimized canaries"
        ),
    )
    parser.add_argument(
        "--study-date-subset",
        action="store_true",
        help=(
            "allow an explicit contiguous subset of the frozen study phase; "
            "intended for guarded acceptance runs"
        ),
    )
    parser.add_argument(
        "--allow-unapproved-research-canary",
        action="store_true",
        help=(
            "permit an explicitly unapproved count-proxy registry only for "
            "a one-day, no-label study subset"
        ),
    )
    parser.add_argument(
        "--frozen-calibration-replay",
        action="store_true",
        help=(
            "allow one no-label evaluation-semantics replay day inside the "
            "calibration interval using an explicit frozen parameter bundle"
        ),
    )
    parser.add_argument(
        "--canary-bounded-debug",
        action="store_true",
        help=(
            "permit full/store artifacts only for one guarded calibration day "
            "and at most three explicit canary codes"
        ),
    )
    parser.add_argument("--canary-debug-max-rows", type=int)
    parser.add_argument("--canary-debug-max-bytes", type=int)
    parser.add_argument(
        "--codes",
        type=_parse_codes,
        help="audited canary codes, comma-separated (for example 000725,300059)",
    )
    parser.add_argument(
        "--exclude-dates",
        type=_parse_excluded_dates,
        default=(),
        help="comma-separated trading dates to exclude from this fresh run",
    )
    parser.add_argument(
        "--profile-code",
        type=_parse_profile_code,
        help="single SZSE code to profile inside its factor worker",
    )
    parser.add_argument(
        "--profile-date",
        help="single YYYY-MM-DD stock-day to profile inside its factor worker",
    )
    parser.add_argument(
        "--profile-output",
        type=Path,
        help=(
            "new .pstats file or directory for worker-native cProfile output; "
            "requires --profile-code and --profile-date"
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=ALGOBENCH_ROOT / "configs" / "attention_ic_1d3d.yaml",
    )
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
        help="frozen factor-window and label-family configuration",
    )
    parser.add_argument(
        "--study-config",
        type=Path,
        default=None,
        help="optional frozen study contract for dates, bindings, and resources",
    )
    parser.add_argument(
        "--interval-contract",
        type=Path,
        default=None,
        help=(
            "audited date-only extension contract; all factor, panel, label, "
            "binding, parameter, and resource semantics remain frozen by "
            "--study-config"
        ),
    )
    parser.add_argument(
        "--evaluation-id",
        action="append",
        dest="evaluation_ids",
        help=(
            "activate a configured evaluation; repeat to share one extraction "
            "across multiple formal windows"
        ),
    )
    parser.add_argument(
        "--registry",
        type=Path,
        default=DEFAULT_FORMAL_FACTOR_PREREGISTER,
    )
    parser.add_argument(
        "--frozen-parameters-root",
        type=Path,
        default=None,
        help="study root containing calibration/<window-id>/parameters bundles",
    )
    parser.add_argument("--formal-label-config", type=Path, default=None)
    parser.add_argument(
        "--build-labels",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    registry_document = load_preregister_document(args.registry)
    count_proxy_mode = registry_document.get("count_proxy_registry") is not None
    if count_proxy_mode and args.study_config is None:
        raise ValueError("count proxy registry requires --study-config")
    if count_proxy_mode:
        research_canary = bool(
            args.allow_unapproved_research_canary
            and args.start == args.end
            and args.study_date_subset
            and not args.build_labels
            and args.interval_contract is None
        )
        require_approved_formal_registry(
            load_count_proxy_registry(args.registry),
            allow_unapproved_research_canary=research_canary,
        )
    study = None
    interval = None
    interval_dates = False
    frozen_calibration_replay = False
    label_resume_guard = None
    profiler_fields = (
        args.profile_code is not None,
        args.profile_date is not None,
        args.profile_output is not None,
    )
    if any(profiler_fields) and not all(profiler_fields):
        raise ValueError(
            "--profile-code, --profile-date, and --profile-output must be "
            "provided together"
        )
    if args.interval_contract is not None and args.study_config is None:
        raise ValueError("--interval-contract requires --study-config")
    if args.study_config is not None:
        study = load_formal_study(args.study_config)
        interval = (
            load_interval_contract(
                args.interval_contract,
                study_config=args.study_config,
                evaluation_config=args.evaluation_config,
                registry=args.registry,
            )
            if args.interval_contract is not None
            else None
        )
        selected_phase = getattr(study, args.phase, None)
        if selected_phase is None:
            raise ValueError("--study-config requires --phase calibration or evaluation")
        exact_phase_dates = (args.start, args.end) == (
            selected_phase.start,
            selected_phase.end,
        )
        subset_dates = (
            args.study_date_subset
            and date.fromisoformat(selected_phase.start)
            <= date.fromisoformat(args.start)
            <= date.fromisoformat(args.end)
            <= date.fromisoformat(selected_phase.end)
        )
        interval_dates = bool(
            interval is not None
            and args.phase == "evaluation"
            and args.start == interval["actual_start"]
            and args.end == interval["actual_end"]
            and not args.study_date_subset
            and not args.frozen_calibration_replay
        )
        frozen_calibration_replay = (
            args.frozen_calibration_replay
            and args.phase == "evaluation"
            and args.start == args.end
            and not args.build_labels
            and args.frozen_parameters_root is not None
            and date.fromisoformat(study.calibration.start)
            <= date.fromisoformat(args.start)
            <= date.fromisoformat(study.calibration.end)
        )
        if args.frozen_calibration_replay and not frozen_calibration_replay:
            raise ValueError(
                "frozen calibration replay requires one no-label calibration "
                "day, evaluation semantics, and a frozen parameter bundle"
            )
        if not (
            exact_phase_dates
            or subset_dates
            or frozen_calibration_replay
            or interval_dates
        ):
            raise ValueError("panel date range differs from the frozen study phase")
        exact_phase_modes = (
            args.train_artifact_mode,
            args.pair_scoring_mode,
            args.event_replay_mode,
        ) == (
            selected_phase.train_artifact_mode,
            selected_phase.pair_scoring_mode,
            selected_phase.event_replay_mode,
        )
        bounded_canary_modes = (
            args.canary_bounded_debug
            and args.phase == "calibration"
            and args.start == args.end
            and args.train_artifact_mode == "full"
            and args.pair_scoring_mode == "store"
            and args.event_replay_mode == selected_phase.event_replay_mode
            and args.capture_exactness_evidence
            and not args.build_labels
            and args.codes is not None
            and 1 <= len(args.codes) <= 3
            and args.canary_debug_max_rows is not None
            and args.canary_debug_max_rows > 0
            and args.canary_debug_max_bytes is not None
            and args.canary_debug_max_bytes > 0
        )
        if not (exact_phase_modes or bounded_canary_modes):
            raise ValueError("panel execution modes differ from the frozen study phase")
        resource_args = {
            "workers": args.workers,
            "compute_workers": args.compute_workers,
            "compute_queue_depth": args.compute_queue_depth,
            "parser_threads": args.parser_threads,
            "materialized_day_limit": args.materialized_day_limit,
            "worker_internal_threads": args.worker_internal_threads,
        }
        if any(study.resources[key] != value for key, value in resource_args.items()):
            raise ValueError("panel resources differ from the frozen study config")
        if tuple(args.evaluation_ids or ()) != study.evaluation_ids:
            raise ValueError("panel evaluation bindings differ from the frozen study config")
        if args.evaluation_config.resolve() != study.evaluation_config:
            raise ValueError("--evaluation-config differs from --study-config")
        if args.registry.resolve() != study.registry:
            raise ValueError("--registry differs from --study-config")
        if args.formal_label_config is None:
            args.formal_label_config = study.formal_label_config
        elif (
            study.formal_label_config is None
            or args.formal_label_config.resolve() != study.formal_label_config
        ):
            raise ValueError("--formal-label-config differs from --study-config")
        if args.phase == "calibration" and args.build_labels:
            raise ValueError("calibration cannot build outcome labels")
        if (
            args.phase == "evaluation"
            and study.frozen_parameter_binding.get("status")
            != "frozen"
        ):
            raise ValueError(
                "evaluation cannot start while frozen_parameter_binding "
                "is pending_calibration"
            )
        if args.phase == "evaluation" and args.frozen_parameters_root is None:
            raise ValueError("evaluation requires --frozen-parameters-root")
    if args.panel_seed_import_manifest is not None:
        if (
            not args.resume
            or not interval_dates
            or args.output_root is None
            or args.panel_seed_label_resume_audit is None
        ):
            raise ValueError(
                "panel seed label resume compatibility requires exact "
                "fixed-history interval resume and an audit output"
            )
        label_resume_guard = SeededLabelResumeCompatibilityGuard(
            seed_manifest=args.panel_seed_import_manifest,
            target_output_root=args.output_root,
        )
        label_resume_guard.install()
    elif args.panel_seed_label_resume_audit is not None:
        raise ValueError(
            "--panel-seed-label-resume-audit requires "
            "--panel-seed-import-manifest"
        )
    cfg = load_config(args.config)
    interval_universe_loader = _build_interval_universe_loader(interval)
    common = dict(
        resources=FormalResources(
            workers=args.workers,
            compute_workers=args.compute_workers,
            compute_queue_depth=args.compute_queue_depth,
            parser_threads_per_stream=args.parser_threads,
            materialized_day_limit=args.materialized_day_limit,
            worker_internal_threads=args.worker_internal_threads,
        ),
        scope=FormalScope(
            start=args.start,
            end=args.end,
            phase=args.phase,
            codes=args.codes,
            dates=(
                tuple(str(value) for value in interval["trading_dates"])
                if interval is not None
                else None
            ),
            excluded_dates=tuple(args.exclude_dates),
        ),
        execution=FormalExecution(
            emit_stock_day_progress=args.stock_day_progress,
            train_artifact_mode=args.train_artifact_mode,
            pair_scoring_mode=args.pair_scoring_mode,
            event_replay_mode=args.event_replay_mode,
            response_execution_mode=args.response_execution_mode,
            capture_exactness_evidence=args.capture_exactness_evidence,
            derived_scratch_root=args.derived_scratch_root,
            derived_bucket_count=args.derived_bucket_count,
            profile_code=args.profile_code or "",
            profile_date=args.profile_date or "",
            profile_output=args.profile_output,
            require_quote_tick_daily_validation=bool(
                study is not None
                and study.frozen_parameter_schema
                in {
                    "formal_kernel_params_intraday_gate_v3",
                    "formal_kernel_params_intraday_fixed_policy_v1",
                }
            ),
        ),
        dependencies=FormalDependencies(universe_loader=interval_universe_loader),
        resume=args.resume,
        output_root=args.output_root,
        frozen_calibration_replay_through_date=(
            study.calibration.end
            if frozen_calibration_replay and study is not None
            else ""
        ),
    )
    if args.evaluation_ids:
        specs = load_formal_evaluation_specs(args.evaluation_config)
        selected_window_ids = {
            specs.evaluation(evaluation_id).factor_window_id
            for evaluation_id in args.evaluation_ids
        }
        frozen_by_window = _validate_selected_frozen_parameters(
            phase=args.phase,
            frozen_parameters_root=args.frozen_parameters_root,
            preregister_path=args.registry,
            specs=specs,
            selected_window_ids=selected_window_ids,
        )
        candidate_gates_by_window = None
        frozen_gate_hashes_by_window = None
        if study is not None and study.frozen_parameter_schema in {
            "formal_kernel_params_intraday_gate_v3",
            "formal_kernel_params_intraday_fixed_policy_v1",
        }:
            candidate_gates_by_window = {}
            frozen_gate_hashes_by_window = {}
            if args.phase == "calibration":
                fixed_policy = (
                    study.frozen_parameter_schema
                    == "formal_kernel_params_intraday_fixed_policy_v1"
                )
                if fixed_policy:
                    if (
                        study.calibration.gate_sweep_mode
                        or study.calibration.candidate_policy_search
                    ):
                        raise ValueError(
                            "v4 calibration forbids candidate-policy search"
                        )
                    gate = CandidateGateConfig(
                        pair_horizon_seconds=study.candidate_pairing[
                            "pair_candidate_window_seconds"
                        ],
                        event_horizon=study.candidate_pairing[
                            "pair_candidate_window_events"
                        ],
                        quantity_gate_fraction=0.10,
                        limit_price_gate_ticks=None,
                        response_lookback_seconds=(
                            study.response_lookback_seconds
                        ),
                    )
                else:
                    if not study.calibration.gate_sweep_mode:
                        raise ValueError(
                            "pending candidate gates are allowed only in "
                            "gate-sweep mode"
                        )
                    gate = CandidateGateConfig(
                        pair_horizon_seconds=study.candidate_pairing[
                            "pair_candidate_window_seconds"
                        ],
                        event_horizon=study.candidate_pairing[
                            "pair_candidate_window_events"
                        ],
                        quantity_gate_fraction=(
                            study.calibration.gate_sweep_quantity_gate_fraction
                        ),
                        limit_price_gate_ticks=(
                            study.calibration.gate_sweep_limit_price_gate_ticks
                        ),
                        response_lookback_seconds=(
                            study.response_lookback_seconds
                        ),
                    )
                for window_id in selected_window_ids:
                    candidate_gates_by_window[window_id] = gate
                    frozen_gate_hashes_by_window[window_id] = ""
            elif args.phase == "evaluation":
                if frozen_by_window is None:
                    raise ValueError("evaluation requires a frozen gate bundle")
                for window_id in selected_window_ids:
                    bundle = load_frozen_gate_bundle(
                        frozen_by_window[window_id],
                        window_spec=specs.factor_windows[window_id],
                    )
                    candidate_gates_by_window[window_id] = bundle.gate
                    frozen_gate_hashes_by_window[
                        window_id
                    ] = bundle.bundle_sha256
        if count_proxy_mode:
            if args.phase != "evaluation":
                raise ValueError("count proxy execution requires evaluation semantics")
            if candidate_gates_by_window is None or frozen_gate_hashes_by_window is None:
                raise ValueError("count proxy execution requires a frozen candidate gate")
            expected_bundle_hash = str(
                study.frozen_parameter_binding.get("bundle_sha256", "")
            ).strip()
            for window_id in sorted(selected_window_ids):
                gate = candidate_gates_by_window.get(window_id)
                bundle_hash = frozen_gate_hashes_by_window.get(window_id, "")
                if (
                    gate is None
                    or gate.pair_horizon_seconds != 3.0
                    or gate.event_horizon is not None
                    or gate.quantity_gate_fraction != 0.10
                    or gate.limit_price_gate_ticks is not None
                    or gate.response_lookback_seconds != 1.0
                ):
                    raise ValueError(
                        "count proxy execution requires the exact 10% fixed candidate gate"
                    )
                if not expected_bundle_hash or bundle_hash != expected_bundle_hash:
                    raise ValueError(
                        "count proxy frozen gate bundle differs from the study binding"
                    )
        multiwindow_common = dict(
            evaluation_config=args.evaluation_config,
            evaluation_ids=tuple(args.evaluation_ids),
            build_labels=args.build_labels,
            formal_label_config_path=(
                args.formal_label_config
                if args.formal_label_config is not None
                else DEFAULT_FORMAL_LABEL_CONFIG
            ),
            preregister_path=args.registry,
            frozen_parameters_by_window=frozen_by_window,
            candidate_gate_configs_by_window=candidate_gates_by_window,
            frozen_gate_bundle_hashes_by_window=(
                frozen_gate_hashes_by_window
            ),
        )
        fixed_history = bool(
            interval is not None
            and interval.get("evaluation_mode")
            == "fixed_parameter_historical"
        )
        if fixed_history:
            if study is None:
                raise ValueError("fixed history requires a frozen study")
            all_dates = tuple(
                str(value) for value in interval["trading_dates"]
            )
            precalibration_dates = tuple(
                day for day in all_dates if day < study.calibration.start
            )
            postcalibration_dates = tuple(
                day for day in all_dates if day > study.calibration.end
            )
            if (
                len(precalibration_dates) + len(postcalibration_dates)
                != len(all_dates)
                or set(precalibration_dates).intersection(postcalibration_dates)
                or tuple(sorted((*precalibration_dates, *postcalibration_dates)))
                != all_dates
            ):
                raise ValueError(
                    "fixed-history segments do not exactly partition the contract"
                )
            segments = tuple(
                (segment_dates, replay_through)
                for segment_dates, replay_through in (
                    (precalibration_dates, study.calibration.end),
                    (postcalibration_dates, ""),
                )
                if segment_dates
            )
            segment_results = []
            total_processed = 0
            total_skipped = 0
            fixed_failed_dates: set[str] = set()
            for segment_dates, replay_through in segments:
                segment_common = {
                    **common,
                    "scope": replace(
                        common["scope"], start=segment_dates[0],
                        end=segment_dates[-1], dates=segment_dates,
                    ),
                    "frozen_calibration_replay_through_date": replay_through,
                }
                segment_result = run_windows(FormalRunSpec(
                    cfg=cfg,
                    **multiwindow_common,
                    **segment_common,
                ))
                segment_results.append(segment_result)
                processed, skipped, segment_failed = (
                    _print_multiwindow_summary(segment_result)
                )
                total_processed += processed
                total_skipped += skipped
                fixed_failed_dates.update(segment_failed)
                if segment_failed:
                    break
            result = segment_results[-1]
            failed_dates = tuple(sorted(fixed_failed_dates))
            if not failed_dates and len(segment_results) == len(segments):
                print(
                    "formal-fixed-history "
                    f"dates={len(all_dates)} segments={len(segments)} "
                    f"windows={len(result.window_runs)} "
                    f"processed={total_processed} skipped={total_skipped} "
                    "failed=0"
                )
        else:
            result = run_windows(FormalRunSpec(
                cfg=cfg,
                **multiwindow_common,
                **common,
            ))
            _, _, failed_dates = _print_multiwindow_summary(result)
    else:
        result = run_panel(FormalPanelSpec(cfg=cfg, **common))
        failed_dates = result.failed_dates
        print(
            "formal-panel "
            f"dates={len(result.dates)} processed={len(result.processed_dates)} "
            f"skipped={len(result.skipped_dates)} failed={len(result.failed_dates)}"
        )
    scheduler_run = getattr(result, "scheduler_run", None)
    if scheduler_run is not None:
        settings = scheduler_run.settings
        print(
            "formal-panel-resources "
            f"cpu_quota={settings.quota.cpu_cores} "
            f"extract_workers={settings.extract_workers} "
            f"compute_workers={settings.compute_workers} "
            f"compute_queue_depth={settings.compute_queue_depth} "
            f"parser_threads_per_stream={settings.parser_threads_per_stream} "
            f"materialized_day_limit={settings.materialized_day_limit} "
            f"worker_internal_threads={settings.worker_internal_threads}"
        )
    for day in failed_dates:
        print(f"FAILED {day}", file=sys.stderr)
    if args.canary_bounded_debug and not failed_dates:
        import pyarrow.parquet as pq

        pair_root = args.output_root / "pair_candidates"
        files = tuple(sorted(pair_root.rglob("components.parquet")))
        rows = sum(pq.ParquetFile(path).metadata.num_rows for path in files)
        byte_size = sum(path.stat().st_size for path in files)
        if rows > int(args.canary_debug_max_rows):
            raise RuntimeError(
                f"canary pair row cap exceeded: {rows} > "
                f"{args.canary_debug_max_rows}"
            )
        if byte_size > int(args.canary_debug_max_bytes):
            raise RuntimeError(
                f"canary pair byte cap exceeded: {byte_size} > "
                f"{args.canary_debug_max_bytes}"
            )
        print(
            "canary-bounded-debug "
            f"rows={rows}/{args.canary_debug_max_rows} "
            f"bytes={byte_size}/{args.canary_debug_max_bytes}"
        )
    if label_resume_guard is not None:
        if failed_dates:
            raise RuntimeError(
                "panel seed label resume cannot finalize with failed dates"
            )
        label_resume_guard.finalize(args.panel_seed_label_resume_audit)
    return int(bool(failed_dates))


if __name__ == "__main__":
    raise SystemExit(main())
