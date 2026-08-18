"""Fine-grained immutable task inventories for predictive Development work.

The legacy predictive graph used one task for an entire family/context.  This
module freezes the executable v2 shape before dispatch: fit work is keyed by
family, context, inner fold, half-life and a cache-sharing configuration group;
selection and OOF reducers are explicit DAG barriers.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any, Mapping, Sequence

from .contracts import ContractError, logical_hash
from .execution_contracts import (
    ResourceRequest, family_resource_policy, make_task_spec,
)
from .model_adapters import PredictiveCandidate
from .splits import inner_walk_forward
from .task_graph import TaskGraph


BROAD_SEED = 20260804
PROMOTION_SEEDS = (20260817, 20260831)
STOCHASTIC_FAMILIES = frozenset({
    "lightgbm", "xgboost", "ae_ridge", "raw_plus_ae_ridge",
})
BOOSTING_FAMILIES = frozenset({
    "regression_tree", "adaboost", "hist_gbrt", "lightgbm", "xgboost",
})
COARSE_SCREEN_FAMILIES = frozenset({
    "hist_gbrt", "lightgbm", "xgboost",
})
AE_FAMILIES = frozenset({"ae_ridge", "raw_plus_ae_ridge"})


def _configuration_group_key(candidate: PredictiveCandidate) -> tuple[object, ...]:
    """Return the smallest group that retains a real fitted-state cache."""

    hp = candidate.hyperparameters
    family = candidate.family
    if family == "lightgbm":
        # One GPU token serializes these fits.  Keeping all base configs for a
        # fold in one task lets every H/base/checkpoint group reuse one binned X.
        return family, "shared_all_half_lives_binned_dataset"
    if family == "xgboost":
        # Weighted QuantileDMatrix cuts differ by H, so XGBoost may share only
        # within an exact fold/H.
        return family, candidate.half_life, "shared_binned_dataset"
    if family in BOOSTING_FAMILIES:
        return family, candidate.half_life, candidate.base_id
    if family == "pspline_gam":
        return family, candidate.half_life, int(hp["interior_knots"])
    if family == "pcr_ridge":
        # One weighted PCA decomposition supplies every dimension/lambda.
        return family, candidate.half_life, "shared_weighted_pca"
    if family == "weighted_pls":
        return family, candidate.half_life, "shared_deflation_path"
    if family in AE_FAMILIES:
        return "autoencoder_shared_heads", candidate.half_life, int(hp["dimension"])
    if family == "adaptive_lasso":
        # All gamma paths share one preliminary ridge and one weighted Gram.
        return family, candidate.half_life, "shared_sparse_statistics"
    if family == "sparse_group_lasso":
        # All l1 mixes share the same weighted Gram/eigenspectrum.
        return family, candidate.half_life, "shared_sparse_statistics"
    return family, candidate.half_life, candidate.base_id


def group_predictive_candidates_v2(
    candidates: Sequence[PredictiveCandidate],
) -> tuple[tuple[PredictiveCandidate, ...], ...]:
    """Group candidates in frozen order at their smallest cache-sharing scope."""

    if not candidates:
        raise ContractError("fine predictive candidate inventory is empty")
    groups: dict[tuple[object, ...], list[PredictiveCandidate]] = {}
    ids: set[str] = set()
    for candidate in candidates:
        if candidate.candidate_id in ids:
            raise ContractError("fine predictive candidate ID is duplicated")
        ids.add(candidate.candidate_id)
        groups.setdefault(_configuration_group_key(candidate), []).append(candidate)
    output = tuple(tuple(group) for group in groups.values())
    if any(
        (
            group[0].family != "lightgbm"
            and len({item.half_life for item in group}) != 1
        )
        or [item.order for item in group] != sorted(item.order for item in group)
        for group in output
    ):
        raise ContractError("fine predictive configuration group is unaligned")
    return output


def _full_development_inner_folds(
    dataset_manifest: Mapping[str, Any],
) -> tuple[dict[str, Any], ...]:
    raw_dates = dataset_manifest.get("development_dates")
    if not isinstance(raw_dates, Sequence) or isinstance(raw_dates, (str, bytes)):
        raise ContractError("Development date inventory is absent")
    parsed = tuple(date.fromisoformat(str(item)) for item in raw_dates)
    return tuple({
        "fold_id": item.fold_id,
        "train_dates": [value.isoformat() for value in item.train_dates],
        "validation_dates": [value.isoformat() for value in item.validation_dates],
    } for item in inner_walk_forward(parsed))


def _contexts(
    dataset_manifest: Mapping[str, Any], fold_manifest: Mapping[str, Any],
) -> tuple[tuple[str, tuple[Mapping[str, Any], ...], bool], ...]:
    outers = fold_manifest.get("outer_folds")
    inners = fold_manifest.get("inner_folds")
    if not isinstance(outers, Sequence) or not isinstance(inners, Sequence):
        raise ContractError("nested fold inventory is absent")
    rows: list[tuple[str, tuple[Mapping[str, Any], ...], bool]] = []
    for outer in outers:
        context_id = str(outer["fold_id"])
        context_inners = tuple(
            item for item in inners if str(item.get("outer_fold_id")) == context_id
        )
        if not context_inners:
            raise ContractError(f"outer context has no inner folds: {context_id}")
        rows.append((context_id, context_inners, False))
    rows.append((
        "full_development_final_config",
        _full_development_inner_folds(dataset_manifest), True,
    ))
    return tuple(rows)


def _fit_cost(
    candidate_group: Sequence[PredictiveCandidate], train_date_count: int,
) -> float:
    """Scale the measured heaviest real unit by this task's actual work axes."""

    representative = candidate_group[0]
    policy = family_resource_policy(representative.family)
    baseline = policy.estimated_cost
    row_scale = max(train_date_count / 260.0, 0.25)
    family = representative.family
    hp = representative.hyperparameters
    if family in {"lightgbm", "xgboost"}:
        # Checkpoints share one fitted booster; each base ID is one fit and all
        # bases share one binned matrix inside the task.  A calibrated shared
        # group therefore pays matrix construction once, not once per base.
        base_count = len({
            (item.half_life, item.base_id) for item in candidate_group
        })
        if base_count > 1 and policy.shared_group_base_count:
            return float(row_scale * (
                (
                    policy.shared_binary_load_seconds
                    if family == "lightgbm" and policy.shared_binary_load_seconds
                    else policy.shared_matrix_seconds
                )
                + policy.shared_incremental_seconds_per_base * base_count
            ))
        work_scale = 1.0
    elif family == "regression_tree":
        work_scale = max(float(hp["max_depth"]) / 6.0, 0.25)
    elif family == "adaboost":
        work_scale = max(float(hp["base_depth"]) / 2.0, 0.5)
    elif family == "hist_gbrt":
        depth = hp.get("max_depth")
        leaves = hp.get("max_leaf_nodes")
        work_scale = min(
            max((float(depth) / 10.0) if depth is not None else 1.0,
                (float(leaves) / 63.0) if leaves is not None else 0.25),
            1.0,
        )
    elif family == "pspline_gam":
        work_scale = max(float(hp["interior_knots"]) / 20.0, 0.25)
    elif family in AE_FAMILIES:
        # Real largest-fold measurements show that all four frozen latent
        # dimensions have essentially the same 100-epoch CUDA wall time.  The
        # encoder's 127x64 layers dominate, so dimension-linear scaling would
        # understate K5/K10/K20 work.  Resource calibration conservatively
        # supplies the slowest measured dimension for every AE fit unit.
        measured_by_dimension = dict(policy.ae_dimension_seconds)
        dimension = int(hp["dimension"])
        if measured_by_dimension:
            if dimension not in measured_by_dimension:
                raise ContractError("AE dimension has no real-fold unit cost")
            return float(measured_by_dimension[dimension] * row_scale)
        work_scale = 1.0
    elif family == "weighted_pls":
        work_scale = max(float(hp["dimension"]) / 40.0, 0.125)
    else:
        # The calibrated unit for sparse paths and PCR already includes the
        # complete cache-sharing path, so candidate count must not multiply it.
        work_scale = 1.0
    return float(baseline * row_scale * work_scale)


def build_fine_predictive_task_graph_v2(
    *,
    stage: str,
    dataset_manifest: Mapping[str, Any],
    fold_manifest: Mapping[str, Any],
    candidates: Sequence[PredictiveCandidate],
    input_hashes: Mapping[str, str],
    producer_revision: str,
    base_config_path: str,
) -> TaskGraph:
    """Build broad, promotion, selection and OOF tasks as one static DAG."""

    if (
        not stage or not producer_revision or not base_config_path
        or not input_hashes or not candidates
    ):
        raise ContractError("fine predictive task graph inputs are incomplete")
    families = tuple(dict.fromkeys(item.family for item in candidates))
    if set(families) & AE_FAMILIES and not AE_FAMILIES.issubset(families):
        raise ContractError("autoencoder ridge heads must share one inventory")
    order = 0
    tasks = []
    reducer_request = ResourceRequest(1, 64 * 1024**2, 0)
    coarse_reducers: dict[str, str] = {}
    outer_train_date_counts = {
        str(item["fold_id"]): len(tuple(item["train_dates"]))
        for item in fold_manifest["outer_folds"]
    }
    outer_folds_by_id = {
        str(item["fold_id"]): item for item in fold_manifest["outer_folds"]
    }

    full_inner_folds = _full_development_inner_folds(dataset_manifest)
    largest_inner = max(
        full_inner_folds, key=lambda item: len(tuple(item["train_dates"])),
    )
    for family in families:
        if family not in COARSE_SCREEN_FAMILIES:
            continue
        screen_candidates = tuple(
            item for item in candidates
            if item.family == family and item.half_life == 120
        )
        if not screen_candidates:
            raise ContractError(f"boosting coarse screen has no H=120 candidates: {family}")
        policy = family_resource_policy(family)
        screen_ids: list[str] = []
        for group in group_predictive_candidates_v2(screen_candidates):
            group_id = logical_hash([
                "boosting_coarse_screen", family, largest_inner["fold_id"],
                [_configuration_group_key(item) for item in group],
            ])
            spec = make_task_spec(
                order=order, stage=stage, family=family,
                selection_context={
                    "phase": "coarse_screen_fit",
                    "context_fold": "full_development_selection_context",
                    "candidate_ids": [item.candidate_id for item in group],
                    "candidate_orders": [item.order for item in group],
                    "configuration_group": group_id,
                    "promotion_signature_fields": ["base_id", "checkpoint"],
                    "exact_fold_dates": {
                        "fold_identity": logical_hash({
                            "train_dates": list(largest_inner["train_dates"]),
                            "validation_dates": list(largest_inner["validation_dates"]),
                        }),
                        "train_dates": list(largest_inner["train_dates"]),
                        "validation_dates": list(largest_inner["validation_dates"]),
                    },
                },
                outer_fold=None, inner_fold=str(largest_inner["fold_id"]), H=120,
                base_config={"configuration_group": group_id},
                base_config_path=base_config_path, seed=BROAD_SEED,
                checkpoint_group=group_id, input_hashes=input_hashes,
                dependencies=(), resource_request=policy.request,
                estimated_cost=_fit_cost(
                    group, len(tuple(largest_inner["train_dates"])),
                ),
                producer_revision=producer_revision,
                candidate="|".join(item.candidate_id for item in group),
                max_concurrency=policy.max_concurrency,
            )
            tasks.append(spec)
            screen_ids.append(spec.task_id)
            order += 1
        reducer = make_task_spec(
            order=order, stage=stage, family=family,
            selection_context={
                "phase": "coarse_screen_reducer",
                "context_fold": "full_development_selection_context",
                "promotion_signature_fields": ["base_id", "checkpoint"],
                "selector": "existing_paired_one_se_multiplier_1",
                "audit_only": True,
            },
            outer_fold=None, inner_fold=None, H=120,
            base_config={"reducer": "paired_one_se"},
            base_config_path=base_config_path, seed=BROAD_SEED,
            checkpoint_group=None, input_hashes=input_hashes,
            dependencies=tuple(screen_ids), resource_request=reducer_request,
            estimated_cost=max(len(screen_ids) / 100.0, 0.01),
            producer_revision=producer_revision, candidate="coarse_screen_reducer",
            max_concurrency=12,
        )
        tasks.append(reducer)
        coarse_reducers[family] = reducer.task_id
        order += 1

    shared_broad_tasks: dict[
        tuple[tuple[str, ...], str, tuple[object, ...]], TaskSpec
    ] = {}
    shared_promotion_tasks: dict[
        tuple[tuple[str, ...], str, tuple[object, ...], int], TaskSpec
    ] = {}
    promotion_reducer_dependencies: dict[str, set[str]] = {}
    for context_id, inner_folds, is_final in _contexts(dataset_manifest, fold_manifest):
        for family in families:
            if family in AE_FAMILIES and family == "raw_plus_ae_ridge":
                continue
            task_families = (
                tuple(item for item in families if item in AE_FAMILIES)
                if family == "ae_ridge" else (family,)
            )
            family_candidates = tuple(
                item for item in candidates if item.family in task_families
            )
            groups = group_predictive_candidates_v2(family_candidates)
            policy = max(
                (family_resource_policy(item) for item in task_families),
                key=lambda item: item.request.memory_bytes,
            )
            broad_ids: list[str] = []
            group_records: list[
                tuple[
                    tuple[PredictiveCandidate, ...], str, tuple[str, ...],
                    tuple[str, ...], str,
                ]
            ] = []
            for inner in inner_folds:
                inner_id = str(inner["fold_id"])
                train_dates = tuple(str(item) for item in inner["train_dates"])
                validation_dates = tuple(
                    str(item) for item in inner["validation_dates"]
                )
                exact_fold_identity = logical_hash({
                    "train_dates": train_dates,
                    "validation_dates": validation_dates,
                })
                for group in groups:
                    representative = group[0]
                    configuration_key = tuple(
                        _configuration_group_key(item) for item in group
                    )
                    shared_key = (
                        tuple(task_families), exact_fold_identity, configuration_key,
                    )
                    spec = shared_broad_tasks.get(shared_key)
                    if spec is None:
                        group_id = logical_hash([
                            "shared_exact_inner_fold", exact_fold_identity,
                            configuration_key,
                        ])
                        spec = make_task_spec(
                            order=order, stage=stage, family=representative.family,
                            selection_context={
                                "phase": "inner_broad_fit",
                                "context_fold": "shared_exact_inner_fold",
                                "exact_fold_dates": {
                                    "fold_identity": exact_fold_identity,
                                    "train_dates": list(train_dates),
                                    "validation_dates": list(validation_dates),
                                },
                                "candidate_ids": [item.candidate_id for item in group],
                                "candidate_orders": [item.order for item in group],
                                "configuration_group": group_id,
                                "shared_head_families": list(task_families),
                                "execute_if_coarse_promoted": family in coarse_reducers,
                                "coarse_screen_artifact_dependency": coarse_reducers.get(family),
                            },
                            outer_fold=None,
                            inner_fold=f"shared_{exact_fold_identity[:16]}",
                            H=representative.half_life,
                            base_config={"configuration_group": group_id},
                            base_config_path=base_config_path, seed=BROAD_SEED,
                            checkpoint_group=group_id, input_hashes=input_hashes,
                            dependencies=(
                                (coarse_reducers[family],)
                                if family in coarse_reducers else ()
                            ), resource_request=policy.request,
                            estimated_cost=_fit_cost(group, len(train_dates)),
                            producer_revision=producer_revision,
                            candidate="|".join(item.candidate_id for item in group),
                            max_concurrency=policy.max_concurrency,
                        )
                        tasks.append(spec)
                        shared_broad_tasks[shared_key] = spec
                        order += 1
                    broad_ids.append(spec.task_id)
                    group_records.append((
                        group, inner_id, train_dates, validation_dates,
                        exact_fold_identity,
                    ))

            reducer = make_task_spec(
                order=order, stage=stage, family=family,
                selection_context={
                    "phase": "broad_selection_reducer",
                    "context_fold": context_id,
                    "shared_head_families": list(task_families),
                },
                outer_fold=None if is_final else context_id, inner_fold=None, H=None,
                base_config={"reducer": "paired_one_se_and_top_five"},
                base_config_path=base_config_path, seed=BROAD_SEED,
                checkpoint_group=None, input_hashes=input_hashes,
                dependencies=tuple(broad_ids), resource_request=reducer_request,
                estimated_cost=max(len(broad_ids) / 100.0, 0.01),
                producer_revision=producer_revision, candidate="broad_reducer",
                max_concurrency=12,
            )
            tasks.append(reducer)
            order += 1

            promotion_ids: list[str] = []
            if any(item in STOCHASTIC_FAMILIES for item in task_families):
                for (
                    group, inner_id, train_dates, validation_dates,
                    exact_fold_identity,
                ) in group_records:
                    representative = group[0]
                    for seed in PROMOTION_SEEDS:
                        configuration_key = tuple(
                            _configuration_group_key(item) for item in group
                        )
                        shared_key = (
                            tuple(task_families), exact_fold_identity,
                            configuration_key, seed,
                        )
                        spec = shared_promotion_tasks.get(shared_key)
                        if spec is None:
                            group_id = logical_hash([
                                "shared_exact_inner_fold_seed", exact_fold_identity,
                                configuration_key, seed,
                            ])
                            coarse_dependency = coarse_reducers.get(family)
                            spec = make_task_spec(
                                order=order, stage=stage,
                                family=representative.family,
                                selection_context={
                                    "phase": "promoted_seed_fit",
                                    "context_fold": "shared_exact_inner_fold",
                                    "exact_fold_dates": {
                                        "fold_identity": exact_fold_identity,
                                        "train_dates": list(train_dates),
                                        "validation_dates": list(validation_dates),
                                    },
                                    "candidate_ids": [
                                        item.candidate_id for item in group
                                    ],
                                    "execute_if_coarse_promoted": (
                                        coarse_dependency is not None
                                    ),
                                    "coarse_screen_artifact_dependency": (
                                        coarse_dependency
                                    ),
                                    "promotion_artifact_dependencies": [],
                                    "shared_head_families": list(task_families),
                                },
                                outer_fold=None,
                                inner_fold=f"shared_{exact_fold_identity[:16]}",
                                H=representative.half_life,
                                base_config={"configuration_group": group_id},
                                base_config_path=base_config_path, seed=seed,
                                checkpoint_group=group_id,
                                input_hashes=input_hashes,
                                dependencies=(
                                    (coarse_dependency,)
                                    if coarse_dependency is not None else ()
                                ),
                                resource_request=policy.request,
                                estimated_cost=_fit_cost(group, len(train_dates)),
                                producer_revision=producer_revision,
                                candidate="|".join(
                                    item.candidate_id for item in group
                                ),
                                max_concurrency=policy.max_concurrency,
                            )
                            tasks.append(spec)
                            shared_promotion_tasks[shared_key] = spec
                            order += 1
                        promotion_reducer_dependencies.setdefault(
                            spec.task_id, set()
                        ).add(reducer.task_id)
                        promotion_ids.append(spec.task_id)

            selector = make_task_spec(
                order=order, stage=stage, family=family,
                selection_context={
                    "phase": "final_selection_reducer",
                    "context_fold": context_id,
                    "shared_head_families": list(task_families),
                },
                outer_fold=None if is_final else context_id, inner_fold=None, H=None,
                base_config={"reducer": "paired_one_se"},
                base_config_path=base_config_path, seed=BROAD_SEED,
                checkpoint_group=None, input_hashes=input_hashes,
                dependencies=(reducer.task_id, *promotion_ids),
                resource_request=reducer_request,
                estimated_cost=max((len(broad_ids) + len(promotion_ids)) / 100.0, 0.01),
                producer_revision=producer_revision, candidate="selection_reducer",
                max_concurrency=12,
            )
            tasks.append(selector)
            order += 1

            if not is_final:
                refit_ids: list[str] = []
                seeds = (
                    (BROAD_SEED, *PROMOTION_SEEDS)
                    if any(item in STOCHASTIC_FAMILIES for item in task_families)
                    else (BROAD_SEED,)
                )
                for seed in seeds:
                    refit = make_task_spec(
                        order=order, stage=stage, family=family,
                        selection_context={
                            "phase": "outer_refit",
                            "context_fold": context_id,
                            "selected_candidate_artifact_dependency": selector.task_id,
                            "shared_head_families": list(task_families),
                            "exact_fold_dates": {
                                "fold_identity": logical_hash({
                                    "train_dates": list(
                                        outer_folds_by_id[context_id]["train_dates"]
                                    ),
                                    "validation_dates": list(
                                        outer_folds_by_id[context_id]["validation_dates"]
                                    ),
                                }),
                                "train_dates": list(
                                    outer_folds_by_id[context_id]["train_dates"]
                                ),
                                "validation_dates": list(
                                    outer_folds_by_id[context_id]["validation_dates"]
                                ),
                            },
                        },
                        outer_fold=context_id, inner_fold=None, H=None,
                        base_config={"candidate": "selected_at_runtime"},
                        base_config_path=base_config_path, seed=seed,
                        checkpoint_group=None, input_hashes=input_hashes,
                        dependencies=(selector.task_id,), resource_request=policy.request,
                        estimated_cost=float(
                            policy.estimated_cost
                            * max(outer_train_date_counts[context_id] / 260.0, 0.25)
                        ),
                        producer_revision=producer_revision,
                        candidate="selected_at_runtime",
                        max_concurrency=policy.max_concurrency,
                    )
                    tasks.append(refit)
                    refit_ids.append(refit.task_id)
                    order += 1
                oof = make_task_spec(
                    order=order, stage=stage, family=family,
                    selection_context={
                        "phase": "outer_oof_reducer", "context_fold": context_id,
                        "shared_head_families": list(task_families),
                    },
                    outer_fold=context_id, inner_fold=None, H=None,
                    base_config={"reducer": "seed_mean_and_publish"},
                    base_config_path=base_config_path, seed=BROAD_SEED,
                    checkpoint_group=None, input_hashes=input_hashes,
                    dependencies=tuple(refit_ids), resource_request=reducer_request,
                    estimated_cost=max(len(refit_ids) / 10.0, 0.01),
                    producer_revision=producer_revision, candidate="outer_oof_reducer",
                    max_concurrency=12,
                )
                tasks.append(oof)
                order += 1

    # A promoted-seed fit may be shared by several outer selection contexts
    # that contain the same exact inner fold.  Bind it to every corresponding
    # broad reducer and execute the union of their promoted candidates.  This
    # retains exact-fold fit reuse without running the whole static promotion
    # inventory before the registered top-five/paired-one-SE decision exists.
    promotion_dependencies = {
        task_id: tuple(sorted(values))
        for task_id, values in promotion_reducer_dependencies.items()
    }
    rebound_tasks = []
    for task in tasks:
        reducers = promotion_dependencies.get(task.task_id)
        if reducers is None:
            rebound_tasks.append(task)
            continue
        selection_context = dict(task.selection_context)
        selection_context["promotion_artifact_dependencies"] = list(reducers)
        rebound_tasks.append(replace(
            task,
            selection_context=selection_context,
            dependencies=tuple(dict.fromkeys((*task.dependencies, *reducers))),
        ))
    return TaskGraph(tuple(rebound_tasks))
