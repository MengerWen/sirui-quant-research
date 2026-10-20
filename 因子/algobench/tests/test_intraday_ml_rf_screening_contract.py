from __future__ import annotations

from collections import Counter, defaultdict
import copy
import json
from pathlib import Path

import numpy as np
import pytest
import yaml

from algobench.ml import development
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.development import DevelopmentDay
from algobench.ml.model_adapters import (
    CheckpointGroupDiagnostics,
    CheckpointGroupResult,
)
from algobench.ml.random_forest_execution import (
    RandomForestTaskOutcome,
    random_forest_prediction_hash,
    random_forest_tree_structure_hash,
    rank_random_forest_screening,
    validate_random_forest_screening_outcomes,
)
from algobench.ml.random_forest_canary import (
    _expected_canary_task_counts,
    freeze_canary_workload,
)
from algobench.ml.random_forest_screening import (
    build_random_forest_study_identity,
    build_random_forest_design_contract_hash,
    load_random_forest_screening_contract,
    random_forest_parent_eligibility,
    random_forest_proxy_task_identity,
    random_forest_selection_universe_hash,
    random_forest_stage2_run_identity,
)
from algobench.ml.random_forest_tasks import (
    RF_BROAD_SEED,
    RF_N_ESTIMATORS,
    RF_SCREENING_ADVANCE_COUNT,
    RF_SCREENING_CANDIDATE_COUNT,
    RF_SCREENING_N_ESTIMATORS,
    RF_SEEDS,
    RandomForestSelectionContext,
    build_random_forest_task_graph,
    frozen_random_forest_candidates,
)


CONFIG_DIR = Path(__file__).parents[1] / "configs"
CANDIDATE_V1 = CONFIG_DIR / "intraday_ml_candidate_tables_v1.yaml"
CANDIDATE_V2 = CONFIG_DIR / "intraday_ml_candidate_tables_v2.yaml"
STAGE_V1 = CONFIG_DIR / "intraday_ml_stage_contracts_v1.yaml"
STAGE_V2 = CONFIG_DIR / "intraday_ml_stage_contracts_v2.yaml"
SCREENING = CONFIG_DIR / "RF_SCREENING_CONTRACT.json"
INPUT_HASHES = {
    "dataset_manifest": "a" * 64,
    "fold_manifest": "b" * 64,
    "candidate_table": "c" * 64,
}


def _candidates():
    table = yaml.safe_load(CANDIDATE_V2.read_text(encoding="utf-8"))
    return frozen_random_forest_candidates(table, feature_hash="f" * 64)


def _contexts():
    return (
        RandomForestSelectionContext(
            "outer_01", "outer_oof", ("outer_01_inner_01", "outer_01_inner_02"),
            "outer_01",
        ),
        RandomForestSelectionContext(
            "outer_02", "outer_oof", ("outer_02_inner_01", "outer_02_inner_02"),
            "outer_02",
        ),
        RandomForestSelectionContext(
            "full_development", "full_development",
            ("full_inner_01", "full_inner_02", "full_inner_03"), None,
        ),
    )


def _decision(context: RandomForestSelectionContext, candidates):
    order = tuple(item.candidate_id for item in candidates)
    daily = {
        candidate_id: [float(len(order) - index), float(len(order) - index)]
        for index, candidate_id in enumerate(order)
    }
    return rank_random_forest_screening(
        daily,
        order,
        selection_context=context.to_identity(),
        fold_inventory_hash=context.fold_inventory_hash,
        screening_contract_hash="d" * 64,
        input_hashes=INPUT_HASHES,
    )


def test_candidate_and_protocol_versions_change_only_the_approved_contract() -> None:
    old_candidates = yaml.safe_load(CANDIDATE_V1.read_text(encoding="utf-8"))
    new_candidates = yaml.safe_load(CANDIDATE_V2.read_text(encoding="utf-8"))
    assert new_candidates["schema_version"] == "intraday_ml_candidate_tables_v2"
    assert logical_hash(new_candidates) != logical_hash(old_candidates)
    assert new_candidates["rf_screening_contract"]["schema_version"] == (
        "intraday_ml_rf_screening_contract_v1"
    )
    old_by_family = {item["family_slug"]: item for item in old_candidates["families"]}
    new_by_family = {item["family_slug"]: item for item in new_candidates["families"]}
    assert set(old_by_family) == set(new_by_family)
    for family in old_by_family:
        assert new_by_family[family] == old_by_family[family]

    old_protocol = yaml.safe_load(STAGE_V1.read_text(encoding="utf-8"))
    new_protocol = yaml.safe_load(STAGE_V2.read_text(encoding="utf-8"))
    assert new_protocol["schema_version"] == "intraday_ml_stage_contracts_v2"
    assert logical_hash(new_protocol) != logical_hash(old_protocol)
    assert new_protocol["contract_compatibility"]["compatible_with_exact_v1"] is False


def test_screening_contract_is_exact_and_fail_closed() -> None:
    contract = load_random_forest_screening_contract(SCREENING)
    assert contract["stage1"] == {
        "candidate_count": 72,
        "n_estimators": 100,
        "seed": 20260804,
        "fold_policy": "all_frozen_inner_folds",
        "data_policy": "complete_frozen_development_context",
        "metric": "mean_daily_rankic",
        "n_jobs": 1,
        "library_threads": 1,
        "compute_oob_diagnostic": False,
    }
    assert contract["advancement"] == {
        "count": 18,
        "candidate_fraction": 0.25,
        "tie_break": ["candidate_table_order", "candidate_id_lexical"],
        "dynamic_thresholds": False,
        "fail_closed": True,
    }
    assert contract["stage2"]["n_estimators"] == 500
    assert contract["stage2"]["all_seeds"] == list(RF_SEEDS)
    assert contract["stage2"]["seed_promotion"] == {
        "top_n": 5,
        "paired_se_multiplier": 2.0,
    }
    assert contract["labels"] == {
        "allowed": ["development"], "forbidden": ["bridge", "final"],
    }
    assert contract["compatibility"]["exact_contract_v1"] == "incompatible"


def test_screening_ranking_is_deterministic_and_exactly_72_to_18() -> None:
    candidates = _candidates()
    order = tuple(item.candidate_id for item in candidates)
    assert len(order) == RF_SCREENING_CANDIDATE_COUNT == 72
    # Deliberately tie all scores. Candidate-table order must decide the first
    # tie-break; dictionary insertion/completion order must be irrelevant.
    daily = {candidate_id: [0.1, 0.1, 0.1] for candidate_id in reversed(order)}
    context = _contexts()[0]
    left = rank_random_forest_screening(
        daily, order,
        selection_context=context.to_identity(),
        fold_inventory_hash=context.fold_inventory_hash,
        screening_contract_hash="d" * 64,
        input_hashes=INPUT_HASHES,
    )
    right = rank_random_forest_screening(
        dict(reversed(tuple(daily.items()))), order,
        selection_context=context.to_identity(),
        fold_inventory_hash=context.fold_inventory_hash,
        screening_contract_hash="d" * 64,
        input_hashes=INPUT_HASHES,
    )
    assert left == right
    assert left["advanced_candidate_ids"] == list(order[:18])
    assert left["rejected_candidate_ids"] == list(order[18:])
    assert len(left["advanced_candidate_ids"]) == RF_SCREENING_ADVANCE_COUNT == 18
    assert len(left["rejected_candidate_ids"]) == 54
    assert left["screening_decision_hash"] == logical_hash(
        {key: value for key, value in left.items() if key != "screening_decision_hash"}
    )


@pytest.mark.parametrize("mutation", ["missing", "extra", "unaligned", "nonfinite"])
def test_screening_inventory_or_score_drift_fails_closed(mutation: str) -> None:
    candidates = _candidates()
    order = tuple(item.candidate_id for item in candidates)
    daily = {candidate_id: [0.1, 0.2] for candidate_id in order}
    if mutation == "missing":
        daily.pop(order[-1])
    elif mutation == "extra":
        daily["random_forest__unexpected"] = [0.1, 0.2]
    elif mutation == "unaligned":
        daily[order[-1]] = [0.1]
    else:
        daily[order[-1]] = [0.1, np.nan]
    context = _contexts()[0]
    with pytest.raises(ContractError):
        rank_random_forest_screening(
            daily, order,
            selection_context=context.to_identity(),
            fold_inventory_hash=context.fold_inventory_hash,
            screening_contract_hash="d" * 64,
            input_hashes=INPUT_HASHES,
        )


def test_proxy_and_stage2_identities_bind_the_new_contract() -> None:
    context = _contexts()[0]
    candidate_id = _candidates()[0].candidate_id
    proxy = random_forest_proxy_task_identity(
        candidate_id,
        selection_context=context.to_identity(),
        inner_fold=context.inner_folds[0],
        fold_inventory_hash=context.fold_inventory_hash,
        screening_contract_hash="d" * 64,
        input_hashes=INPUT_HASHES,
    )
    assert proxy["seed"] == RF_BROAD_SEED
    assert proxy["n_estimators"] == RF_SCREENING_N_ESTIMATORS == 100
    assert proxy["candidate_id"] == candidate_id
    assert proxy["task_id"] == logical_hash(
        {key: value for key, value in proxy.items() if key != "task_id"}
    )

    screened_design_hash = build_random_forest_design_contract_hash(
        base_design_hash="2" * 64,
        candidate_table_hash="1" * 64,
        protocol_contract_hash="3" * 64,
        screening_contract_hash="d" * 64,
    )
    assert screened_design_hash != "2" * 64
    study = build_random_forest_study_identity(
        candidate_table_hash="1" * 64,
        design_contract_hash=screened_design_hash,
        protocol_contract_hash="3" * 64,
        screening_contract_hash="d" * 64,
        numerical_contract_hash="4" * 64,
        producer_revision="5" * 40,
        input_hashes=INPUT_HASHES,
    )
    stage2 = random_forest_stage2_run_identity(
        candidate_id,
        selection_context=context.to_identity(),
        screening_decision_hash="6" * 64,
        study_identity=study["study_identity"],
        input_hashes=INPUT_HASHES,
    )
    changed = random_forest_stage2_run_identity(
        candidate_id,
        selection_context=context.to_identity(),
        screening_decision_hash="7" * 64,
        study_identity=study["study_identity"],
        input_hashes=INPUT_HASHES,
    )
    assert stage2["run_identity"] != changed["run_identity"]
    assert stage2["study_identity"] == study["study_identity"]


def test_graph_uses_all_context_folds_and_only_18_stage2_candidates() -> None:
    candidates = _candidates()
    contexts = _contexts()
    decisions = {context.context_id: _decision(context, candidates) for context in contexts}
    promoted = {
        context.context_id: tuple(decisions[context.context_id]["advanced_candidate_ids"][:6])
        for context in contexts
    }
    selected = {context.context_id: promoted[context.context_id][0] for context in contexts}
    graph = build_random_forest_task_graph(
        contexts, candidates,
        screening_decisions=decisions,
        promoted_candidate_ids=promoted,
        selected_candidate_ids=selected,
        input_hashes=INPUT_HASHES,
        screening_contract_hash="d" * 64,
        study_identity="e" * 64,
        producer_revision="5" * 40,
        base_config_path=str(CANDIDATE_V2),
    )
    counts = Counter(task.stage for task in graph.tasks)
    assert counts == {
        "rf_proxy_screening_fit": 504,
        "rf_screening_selection": 3,
        "rf_inner_broad_fit": 126,
        "rf_broad_selection": 3,
        "rf_promoted_seed_refit": 84,
        "rf_final_ensemble_selection": 2,
        "rf_outer_oof_refit": 6,
        "rf_full_development_selection": 1,
    }
    by_context_stage: dict[tuple[str, str], list] = defaultdict(list)
    for task in graph.tasks:
        by_context_stage[(task.selection_context["context_id"], task.stage)].append(task)
    for context in contexts:
        stage1 = by_context_stage[(context.context_id, "rf_proxy_screening_fit")]
        stage2 = by_context_stage[(context.context_id, "rf_inner_broad_fit")]
        assert {task.inner_fold for task in stage1} == set(context.inner_folds)
        assert {task.inner_fold for task in stage2} == set(context.inner_folds)
        assert len(stage1) == len(context.inner_folds) * 72
        assert len(stage2) == len(context.inner_folds) * 18
        assert {task.candidate_id for task in stage2} == set(
            decisions[context.context_id]["advanced_candidate_ids"]
        )
        assert {task.seed for task in stage1} == {RF_BROAD_SEED}
        assert {task.seed for task in stage2} == {RF_BROAD_SEED}
        assert {task.selection_context["n_estimators"] for task in stage1} == {100}
        assert {task.selection_context["n_estimators"] for task in stage2} == {RF_N_ESTIMATORS == 500 and 500}
        assert all(task.outer_fold == context.outer_fold for task in stage1 + stage2)
        assert not ({task.candidate_id for task in stage2} & set(
            decisions[context.context_id]["rejected_candidate_ids"]
        ))


def test_unexpected_proxy_failure_makes_case_ineligible() -> None:
    candidates = _candidates()
    context = _contexts()[0]
    decision = _decision(context, candidates)
    promoted = {context.context_id: tuple(decision["advanced_candidate_ids"][:5])}
    selected = {context.context_id: promoted[context.context_id][0]}
    graph = build_random_forest_task_graph(
        (context,), candidates,
        screening_decisions={context.context_id: decision},
        promoted_candidate_ids=promoted,
        selected_candidate_ids=selected,
        input_hashes=INPUT_HASHES,
        screening_contract_hash="d" * 64,
        study_identity="e" * 64,
        producer_revision="5" * 40,
        base_config_path=str(CANDIDATE_V2),
        require_full_development_context=False,
    )
    proxy = tuple(task for task in graph.tasks if task.stage == "rf_proxy_screening_fit")
    outcomes = [RandomForestTaskOutcome.success(task, {"daily_rankic": [0.1, 0.2]}) for task in proxy]
    outcomes[-1] = RandomForestTaskOutcome.failure(proxy[-1], RuntimeError("injected"))
    with pytest.raises(ContractError, match="screening.*failure"):
        validate_random_forest_screening_outcomes(proxy, outcomes)


def test_selection_universe_and_parent_eligibility_reject_legacy_identity() -> None:
    candidates = _candidates()
    contexts = _contexts()
    decisions = {context.context_id: _decision(context, candidates) for context in contexts}
    universe = random_forest_selection_universe_hash(decisions, study_identity="e" * 64)
    assert universe == random_forest_selection_universe_hash(
        dict(reversed(tuple(decisions.items()))), study_identity="e" * 64,
    )
    valid = {
        "schema_version": "intraday_ml_rf_screening_result_v1",
        "status": "complete",
        "business_run_revision": "5" * 40,
        "manifest_hash": "8" * 64,
        "study_identity": "e" * 64,
        "screening_contract_logical_hash": "d" * 64,
        "selection_universe_hash": universe,
        "validator_passed": True,
        "artifact_completeness_passed": True,
        "prediction_tolerance_passed": True,
        "tree_structure_validation_passed": True,
        "selection_validation_passed": True,
        "stage1_candidate_count": 72,
        "stage2_candidate_count": 18,
        "guard_exit_code": 0,
        "failures": [],
        "old_parent_reused": False,
        "compatible_with_intraday_ml_exact_contract_v1": False,
        "restricted_label_roles_opened": [],
    }
    assert random_forest_parent_eligibility(
        valid,
        expected_revision="5" * 40,
        expected_manifest_hash="8" * 64,
        expected_study_identity="e" * 64,
        expected_screening_contract_hash="d" * 64,
    )["eligible_as_parent"] is True
    legacy = copy.deepcopy(valid)
    legacy["business_run_revision"] = "c4cb821a39d181a277d908ebfd64e159963c6dce"
    legacy.pop("screening_contract_logical_hash")
    legacy["old_parent_reused"] = True
    rejected = random_forest_parent_eligibility(
        legacy,
        expected_revision="5" * 40,
        expected_manifest_hash="8" * 64,
        expected_study_identity="e" * 64,
        expected_screening_contract_hash="d" * 64,
    )
    assert rejected["eligible_as_parent"] is False
    assert "revision_mismatch" in rejected["failures"]
    assert "screening_contract_mismatch" in rejected["failures"]
    assert "legacy_parent_reused" in rejected["failures"]


def test_stage2_prediction_and_tree_hashes_detect_mutation() -> None:
    from sklearn.ensemble import RandomForestRegressor

    x = np.arange(80, dtype=np.float64).reshape(40, 2)
    y = np.sin(np.arange(40, dtype=np.float64))
    left = RandomForestRegressor(n_estimators=5, random_state=20260804, n_jobs=1).fit(x, y)
    right = RandomForestRegressor(n_estimators=5, random_state=20260804, n_jobs=1).fit(x, y)
    changed = RandomForestRegressor(n_estimators=5, random_state=20260817, n_jobs=1).fit(x, y)
    assert random_forest_tree_structure_hash(left) == random_forest_tree_structure_hash(right)
    assert random_forest_tree_structure_hash(left) != random_forest_tree_structure_hash(changed)
    prediction = left.predict(x)
    assert random_forest_prediction_hash(prediction) == random_forest_prediction_hash(prediction.copy())
    mutated = prediction.copy()
    mutated[0] += 1e-10
    assert random_forest_prediction_hash(prediction) != random_forest_prediction_hash(mutated)


def test_canary_screening_context_rejects_prompt10_sampled_performance_contexts(
    tmp_path: Path,
) -> None:
    from algobench.ml.artifacts import sha256_file
    import algobench.ml.random_forest_canary as canary

    prompt_root = tmp_path / "prompt10"
    prompt_root.mkdir()
    environment = prompt_root / "RESOURCE_ENVIRONMENT.json"
    environment.write_text(json.dumps({"host": "fixture"}), encoding="utf-8")
    subset = prompt_root / "BENCHMARK_SUBSET_MANIFEST.json"
    subset.write_text(json.dumps({
        "feature_inventory_logical_hash": "f" * 64,
    }), encoding="utf-8")
    dates = np.repeat(
        np.asarray([f"2025-01-{index:02d}" for index in range(1, 33)], dtype="U10"),
        128,
    )
    contexts = []
    for index in (1, 2):
        path = prompt_root / f"context_{index:02d}.npz"
        np.savez_compressed(
            path, x=np.zeros((4096, 127)), y=np.linspace(-1, 1, 4096),
            row_dates=dates,
        )
        contexts.append({
            "path": str(path), "sha256": sha256_file(path), "rows": 4096,
            "date_count": 32, "features": 127,
            "unique_dates": sorted(set(dates.tolist())),
        })
    with pytest.raises(
        ContractError, match="sampled performance context cannot be a screening fold"
    ):
        canary._context_record(contexts[0])


def test_canary_full_context_is_unsampled_hash_bound_and_weight_frozen(
    tmp_path: Path,
) -> None:
    import algobench.ml.random_forest_canary as canary

    dates = ("2025-01-02", "2025-01-03", "2025-01-06")
    days = {
        value: (
            np.full((1000, 127), float(index), dtype=np.float64),
            np.linspace(-1.0, 1.0, 1000, dtype=np.float64),
            np.linspace(-2.0, 2.0, 1000, dtype=np.float64),
        )
        for index, value in enumerate(dates)
    }
    record = canary._save_full_context(
        tmp_path, "outer_01_inner_01_train", dates, days,
        include_weights=True,
    )
    x, y, row_dates, raw_y = canary._load_context(record)
    assert x.shape == (3000, 127)
    assert y.shape == row_dates.shape == (3000,)
    assert raw_y.shape == (3000,)
    assert not np.array_equal(y, raw_y)
    assert record["minimum_rows_per_date"] == 1000
    assert record["row_or_date_sampling"] is False
    for half_life in (120, 60, 40, 20):
        weight = canary._load_weight(record, half_life, verify_hash=True)
        assert weight.shape == (3000,)
        assert weight.mean() == pytest.approx(1.0)

    with Path(record["y_path"]).open("ab") as handle:
        handle.write(b"mutation")
    with pytest.raises(ContractError, match="changed after workload freeze"):
        canary._load_context(record)


def test_canary_finalizer_derives_task_counts_from_all_three_frozen_folds() -> None:
    counts = _expected_canary_task_counts(
        {"folds": [{"fold_id": f"inner_{index:02d}"} for index in range(1, 4)]},
        promoted_count=5,
    )
    assert counts == {
        "inner_fold_count": 3,
        "stage1": 216,
        "stage2_broad": 54,
        "stage2_promotion": 30,
        "stage2_selected_refit": 3,
        "stage1_trees": 21_600,
        "stage2_trees": 43_500,
    }


class _ScreeningDataset:
    def metadata(self, value: str):
        from algobench.ml.development import DevelopmentDayMetadata
        day = self.day(value)
        return DevelopmentDayMetadata(value, day.codes, day.raw_return,
            day.prediction_mask, day.evaluation_mask, day.data_valid, day.alpha_feature_valid_count)

    def day(self, value: str) -> DevelopmentDay:
        raw = np.linspace(-1.0, 1.0, 1000)
        return DevelopmentDay(
            value=value,
            codes=np.arange(1000).astype(str),
            features=np.empty((1000, 0)),
            target=raw,
            raw_return=raw,
            prediction_mask=np.ones(1000, dtype=bool),
            evaluation_mask=np.ones(1000, dtype=bool),
            data_valid=True,
            alpha_feature_valid_count=np.zeros(1000, dtype=np.int16),
        )


def _development_identity(candidate_table, screening):
    inputs = {
        "dataset_manifest": "a" * 64,
        "fold_manifest": "b" * 64,
        "candidate_table": logical_hash(candidate_table),
        "numerical_contract": "c" * 64,
        "runtime_compute": "d" * 64,
    }
    study = build_random_forest_study_identity(
        candidate_table_hash=logical_hash(candidate_table),
        design_contract_hash="1" * 64,
        protocol_contract_hash="2" * 64,
        screening_contract_hash=logical_hash(screening),
        numerical_contract_hash="3" * 64,
        producer_revision="4" * 40,
        input_hashes=inputs,
    )
    return inputs, study


def test_development_runs_100_tree_screen_then_unchanged_500_tree_pipeline(
    monkeypatch,
) -> None:
    candidate_table = yaml.safe_load(CANDIDATE_V2.read_text(encoding="utf-8"))
    screening = load_random_forest_screening_contract(SCREENING)
    candidates = frozen_random_forest_candidates(candidate_table, feature_hash="f" * 64)
    inputs, study = _development_identity(candidate_table, screening)
    folds = (
        {
            "fold_id": "inner_01",
            "train_dates": ["train_01"],
            "validation_dates": ["valid_01a", "valid_01b", "valid_01c"],
        },
        {
            "fold_id": "inner_02",
            "train_dates": ["train_02"],
            "validation_dates": ["valid_02a", "valid_02b", "valid_02c"],
        },
    )
    calls = []

    def fake_fit(_dataset, _dates, group, _table, seed, **kwargs):
        calls.append({
            "candidate_ids": tuple(item.candidate_id for item in group),
            "candidate_orders": tuple(item.order for item in group),
            "seed": seed,
            "n_estimators": kwargs["rf_n_estimators"],
            "fit_context_id": kwargs["fit_context_id"],
            "task_identity": kwargs["task_identity"],
        })
        predictor = (group[0].order, seed, kwargs["rf_n_estimators"])
        return CheckpointGroupResult(
            {group[0].candidate_id: predictor}, (),
            CheckpointGroupDiagnostics(
                "random_forest", (), None, (), (), "not_checkpointed",
            ),
        )

    def fake_predictions(dataset, dates, predictor):
        order, seed, trees = predictor
        scores = {
            value: dataset.day(value).raw_return * (1.0 + order * 1.0e-6)
            for value in dates
        }
        # Ranking is deterministic but not tied; score maps retain valid exact
        # seed-ensemble inputs for the unchanged Stage 2 reducer.
        return [1.0 - order * 1.0e-3 for _ in dates], scores

    monkeypatch.setattr(development, "_fit_generic_groups", fake_fit)
    monkeypatch.setattr(development, "_daily_prediction_values", fake_predictions)
    chosen, record, failures = development._generic_inner_selection(
        _ScreeningDataset(), folds, candidates, candidate_table,
        outer_fold_id="outer_01",
        ae_representation_cache={}, pca_representation_cache={},
        pspline_design_cache={}, sparse_precompute_cache={},
        pspline_gram_row_block_size=50_000, ae_device="cpu",
        rf_screening_contract=screening,
        rf_study_identity=study,
        rf_input_hashes=inputs,
    )
    assert not failures
    assert chosen is not None
    assert record["stage1_candidate_count"] == 72
    assert record["stage2_candidate_count"] == 18
    assert record["stage2_candidate_ids"] == [item.candidate_id for item in candidates[:18]]
    assert set(record["rejected_candidate_ids"]) == {
        item.candidate_id for item in candidates[18:]
    }
    proxy = [item for item in calls if item["n_estimators"] == 100]
    exact = [item for item in calls if item["n_estimators"] == 500]
    assert len(proxy) == len(folds) * 72
    assert {item["seed"] for item in proxy} == {20260804}
    assert {item["candidate_orders"][0] for item in proxy} == set(range(72))
    assert all(item["task_identity"]["n_estimators"] == 100 for item in proxy)
    exact_candidate_ids = {
        item["candidate_ids"][0] for item in exact
        if "rf_inner_broad_fit" in item["task_identity"].get("stage", "")
    }
    assert exact_candidate_ids == {item.candidate_id for item in candidates[:18]}
    assert not exact_candidate_ids & {item.candidate_id for item in candidates[18:]}
    assert {
        item["seed"] for item in exact
        if item["seed"] != 20260804
    } <= {20260817, 20260831}
    assert record["study_identity"] == study["study_identity"]
    assert len(record["stage2_prediction_hash"]) == 64
    assert len(record["stage2_tree_structure_hash"]) == 64
    assert record["stage2_fit_success_count"] > 0
    # The tuple predictors in this unit harness deliberately are not sklearn
    # forests; a real canary must make this count equal fit_success_count.
    assert record["stage2_tree_structure_record_count"] == 0


def test_development_proxy_failure_is_not_silently_shrunk(monkeypatch) -> None:
    candidate_table = yaml.safe_load(CANDIDATE_V2.read_text(encoding="utf-8"))
    screening = load_random_forest_screening_contract(SCREENING)
    candidates = frozen_random_forest_candidates(candidate_table, feature_hash="f" * 64)
    inputs, study = _development_identity(candidate_table, screening)

    def failed_fit(_dataset, _dates, group, _table, _seed, **kwargs):
        if kwargs["rf_n_estimators"] == 100 and group[0] == candidates[-1]:
            return CheckpointGroupResult(
                {}, (),
                CheckpointGroupDiagnostics(
                    "random_forest", (), None, (), (), "injected_missing_predictor",
                ),
            )
        return CheckpointGroupResult(
            {group[0].candidate_id: (group[0].order, 20260804, kwargs["rf_n_estimators"])},
            (), CheckpointGroupDiagnostics(
                "random_forest", (), None, (), (), "not_checkpointed",
            ),
        )

    monkeypatch.setattr(development, "_fit_generic_groups", failed_fit)
    monkeypatch.setattr(
        development,
        "_daily_prediction_values",
        lambda dataset, dates, _predictor: (
            [0.1 for _ in dates],
            {value: dataset.day(value).raw_return for value in dates},
        ),
    )
    with pytest.raises(ContractError, match="screening candidate failure"):
        development._generic_inner_selection(
            _ScreeningDataset(), ({
                "fold_id": "inner_01", "train_dates": ["train"],
                "validation_dates": ["valid"],
            },), candidates, candidate_table, outer_fold_id="outer_01",
            ae_representation_cache={}, pca_representation_cache={},
            pspline_design_cache={}, sparse_precompute_cache={},
            pspline_gram_row_block_size=50_000, ae_device="cpu",
            rf_screening_contract=screening,
            rf_study_identity=study,
            rf_input_hashes=inputs,
        )
