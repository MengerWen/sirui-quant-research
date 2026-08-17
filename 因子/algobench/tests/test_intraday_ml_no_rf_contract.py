from __future__ import annotations

from pathlib import Path
from datetime import date, timedelta
import json
import sys

import numpy as np
import pytest

from algobench.ml.artifacts import create_no_rf_study_manifest
from algobench.ml.contracts import ContractError, load_contract_bundle, load_no_rf_contract_bundle
from algobench.ml.development import no_rf_predictive_batch_families
from algobench.ml.freeze import CapabilityError, authorize_label_role
from algobench.ml.freeze import build_design_freeze
from algobench.ml.model_adapters import render_predictive_candidates
from algobench.ml.no_rf_contract import (
    NO_RF_FAMILY,
    no_rf_parent_eligibility,
    validate_no_rf_artifacts,
    validate_no_rf_family_universe,
    validate_no_rf_resume_records,
    validate_no_rf_task_inventory,
)
from algobench.ml.pbo import compute_pbo
from algobench.ml.resource_scheduler import ResourceScheduler, ScheduledTask
from algobench.ml.execution_contracts import ResourceRequest
from algobench.ml.selection import (
    FAMILY_PRIORITY, automatic_final_set, build_no_rf_freeze_payload,
)


REPO = Path(__file__).resolve().parents[3]
CONFIGS = REPO / "因子/algobench/configs"


def _identity() -> dict[str, str]:
    bundle = load_no_rf_contract_bundle(CONFIGS)
    return dict(bundle.identity)


def _square(value: int) -> int:
    return value * value


def test_no_rf_bundle_changes_identity_and_only_removes_random_forest() -> None:
    old = load_contract_bundle(CONFIGS)
    new = load_no_rf_contract_bundle(CONFIGS)
    assert NO_RF_FAMILY == "random_forest"
    assert NO_RF_FAMILY not in new.required_families
    assert new.excluded_families == (NO_RF_FAMILY,)
    assert [item["family_slug"] for item in new.candidates["families"]] == [
        item["family_slug"] for item in old.candidates["families"]
        if item["family_slug"] != NO_RF_FAMILY
    ]
    assert new.numerical == old.numerical
    assert new.logical_hashes["candidate_table"] != old.logical_hashes[
        "intraday_ml_candidate_tables_v2"
    ]
    assert new.logical_hashes["protocol"] != old.logical_hashes[
        "intraday_ml_stage_contracts_v2"
    ]
    assert len(set(new.identity.values())) == len(new.identity)
    assert all(len(value) == 64 for value in new.identity.values())


def test_renderer_and_batch_inventory_contain_no_rf_but_preserve_non_rf_candidates() -> None:
    old = load_contract_bundle(CONFIGS)
    new = load_no_rf_contract_bundle(CONFIGS)
    rendered = render_predictive_candidates(
        new.candidates, new.required_families, feature_hash="f" * 64,
    )
    assert rendered and not any(item.family == NO_RF_FAMILY for item in rendered)
    batches = no_rf_predictive_batch_families(new.required_families)
    assert not any(NO_RF_FAMILY in families for families in batches.values())
    for family in new.required_families:
        assert render_predictive_candidates(
            new.candidates, (family,), feature_hash="f" * 64,
        ) == render_predictive_candidates(old.candidates, (family,), feature_hash="f" * 64)


def test_task_resume_artifact_and_parent_paths_fail_closed_on_rf() -> None:
    contract = load_no_rf_contract_bundle(CONFIGS).no_rf
    clean = ({"task_id": "tree", "family": "regression_tree"},)
    assert validate_no_rf_task_inventory(clean, contract)["rf_task_inventory_count"] == 0
    assert validate_no_rf_resume_records(clean, contract)["rf_resume_count"] == 0
    assert validate_no_rf_artifacts(clean, contract)["rf_artifact_count"] == 0
    for validator in (
        validate_no_rf_task_inventory,
        validate_no_rf_resume_records,
        validate_no_rf_artifacts,
    ):
        with pytest.raises(ContractError, match="random_forest"):
            validator(({"task_id": "rf", "family": NO_RF_FAMILY},), contract)
    decision = no_rf_parent_eligibility(
        {"status": "complete", "validator_passed": True, "eligible_as_parent": True,
         "study_identity": _identity()["study_identity"], "family": "regression_tree"},
        contract=contract, expected_identity=_identity(),
    )
    assert decision["eligible_as_parent"] is True
    rejected = no_rf_parent_eligibility(
        {"status": "complete", "validator_passed": True, "eligible_as_parent": True,
         "study_identity": "0" * 64, "family": NO_RF_FAMILY},
        contract=contract, expected_identity=_identity(),
    )
    assert rejected["eligible_as_parent"] is False
    assert "random_forest_parent_forbidden" in rejected["failures"]


def test_scheduler_rejects_rf_before_starting_executor() -> None:
    bundle = load_no_rf_contract_bundle(CONFIGS)
    scheduler = ResourceScheduler(bundle.stages, memory_reader=lambda: 0)
    task = ScheduledTask(
        "rf-task", NO_RF_FAMILY, ResourceRequest(1, 1024**2), _square, (2,),
    )
    with pytest.raises(ContractError, match="random_forest"):
        scheduler.run((task,))
    assert not any(item.get("event") == "dispatch" for item in scheduler.events)


def test_cross_family_selection_and_pbo_use_no_rf_universe() -> None:
    bundle = load_no_rf_contract_bundle(CONFIGS)
    families = bundle.required_families
    daily = {family: 0.01 + np.sin(np.arange(80)) * 1e-4 for family in families}
    selections = {
        family: {
            "candidate_id": f"{family}__abc", "base_id": "B01", "half_life_H": 120,
            "hyperparameters": {}, "checkpoint": None, "candidate_order": index,
            "base_config": {"id": "B01"},
        }
        for index, family in enumerate(families)
    }
    selected = automatic_final_set(
        daily, selections, representation_gates={name: False for name in (
            "pcr_ridge", "weighted_pls", "ae_ridge", "raw_plus_ae_ridge",
        )}, reporting_replicates=100, family_priority=families,
        no_rf_identity=bundle.identity,
    )
    assert selected["rf_contract_status"] == "excluded_by_user_approved_contract"
    assert not any(item["family"] == NO_RF_FAMILY for item in selected["pipelines"])
    assert validate_no_rf_family_universe(
        families, bundle.no_rf, purpose="cross_family_selection",
    )["rf_count"] == 0
    pbo = compute_pbo(
        np.ones((80, len(families))), tuple(f"p{index}" for index in range(len(families))),
        pipeline_families=families, no_rf_contract=bundle.no_rf,
    )
    assert pbo["status"] == "complete" and NO_RF_FAMILY not in pbo["selected_frequency"]
    with pytest.raises(ContractError, match="random_forest"):
        compute_pbo(
            np.ones((80, 10)), tuple(f"p{index}" for index in range(10)),
            pipeline_families=(*families[:9], NO_RF_FAMILY), no_rf_contract=bundle.no_rf,
        )


def test_manifest_declares_incompatibility_and_rejects_rf_parent(tmp_path: Path) -> None:
    bundle = load_no_rf_contract_bundle(CONFIGS)
    manifest = create_no_rf_study_manifest(
        tmp_path / "study", "study", "b" * 40,
        no_rf_contract=bundle.no_rf, identity=bundle.identity,
        required_families=bundle.required_families,
        excluded_families=bundle.excluded_families,
    )
    assert manifest["compatible_with_intraday_ml_exact_contract_v1"] is False
    assert manifest["compatible_with_intraday_ml_rf_screening_contract_v1"] is False
    assert manifest["random_forest_missing_semantics"] == "excluded_not_failed"
    assert manifest["old_random_forest_artifacts_parent_eligible"] is False


def test_required_inventory_is_exact_and_final_capability_stays_closed() -> None:
    bundle = load_no_rf_contract_bundle(CONFIGS)
    expected = tuple(family for family in FAMILY_PRIORITY if family != NO_RF_FAMILY)
    assert bundle.required_families == expected
    with pytest.raises(CapabilityError, match="Final"):
        authorize_label_role("final")


def test_no_rf_predictive_dag_is_deterministic_and_has_zero_rf_nodes(tmp_path: Path) -> None:
    from algobench.ml.development import build_predictive_task_graph

    bundle = load_no_rf_contract_bundle(CONFIGS)
    dataset = tmp_path / "dataset.json"
    folds = tmp_path / "folds.json"
    dates = [
        (date(2025, 1, 2) + timedelta(days=index)).isoformat()
        for index in range(292)
    ]
    dataset.write_text(json.dumps({
        "development_dates": dates,
        "feature_inventory_logical_hash": "a" * 64,
    }), encoding="utf-8")
    folds.write_text(json.dumps({
        "outer_folds": [{
            "fold_id": "outer_1", "train_dates": dates[:180],
            "validation_dates": dates[180:200],
        }],
        "inner_folds": [{
            "fold_id": f"inner_{index + 1:02d}", "outer_fold_id": "outer_1",
            "train_dates": dates[:120 + 20 * index],
            "validation_dates": dates[120 + 20 * index:140 + 20 * index],
        } for index in range(3)],
    }), encoding="utf-8")
    family_map = no_rf_predictive_batch_families(bundle.required_families)
    first = build_predictive_task_graph(
        "nonlinear", dataset, folds, bundle.candidates,
        numerical_contract=bundle.numerical["numerical_contract"],
        runtime_compute=bundle.stages["runtime_compute"], producer_revision="b" * 40,
        batch_families=family_map, no_rf_contract=bundle.no_rf,
    )
    second = build_predictive_task_graph(
        "nonlinear", dataset, folds, bundle.candidates,
        numerical_contract=bundle.numerical["numerical_contract"],
        runtime_compute=bundle.stages["runtime_compute"], producer_revision="b" * 40,
        batch_families=family_map, no_rf_contract=bundle.no_rf,
    )
    assert first.inventory_record() == second.inventory_record()
    assert not any(task.family == NO_RF_FAMILY for task in first.tasks)
    assert {task.family for task in first.tasks} == set(family_map["nonlinear"])
    assert all(task.candidate != "family_cohort" for task in first.tasks)
    assert any(
        task.selection_context["phase"] == "coarse_screen_reducer"
        for task in first.tasks
    )


def test_no_rf_design_freeze_binds_new_identity_and_rejects_rf() -> None:
    bundle = load_no_rf_contract_bundle(CONFIGS)
    families = bundle.required_families
    daily = {family: 0.01 + np.sin(np.arange(80)) * 1e-4 for family in families}
    selections = {
        family: {
            "candidate_id": f"{family}__abc", "base_id": "B01", "half_life_H": 120,
            "hyperparameters": {}, "checkpoint": None, "candidate_order": index,
            "base_config": {"id": "B01"},
        } for index, family in enumerate(families)
    }
    selection = automatic_final_set(
        daily, selections, representation_gates={name: False for name in (
            "pcr_ridge", "weighted_pls", "ae_ridge", "raw_plus_ae_ridge",
        )}, reporting_replicates=100, family_priority=families,
        no_rf_identity=bundle.identity,
    )
    payload = build_no_rf_freeze_payload(
        selection, study_id="study", feature_hash="f", data_hash="d",
        candidate_table_hash=bundle.identity["candidate_table_logical_hash"],
        identity=bundle.identity,
        no_rf_contract_hash=bundle.logical_hashes["no_rf_contract"],
        code_revision="b" * 40, environment_hash="e", selection_rules={},
        weight_rules={}, cv_rules={}, metric_rules={},
        factor_signs={f"f{i}": 1 for i in range(127)},
        factor_order=[f"f{i}" for i in range(127)],
    )
    frozen = build_design_freeze(payload)
    assert frozen["schema_version"] == "intraday_ml_design_freeze_v3_no_rf"
    assert frozen["compatible_with_intraday_ml_rf_screening_contract_v1"] is False
    assert not any(
        item["family"] == NO_RF_FAMILY for item in frozen["pipeline_specs"].values()
    )


def test_no_rf_entrypoints_do_not_import_or_call_rf_training() -> None:
    for relative in (
        "scripts/run_intraday_ml_development.py",
        "scripts/build_intraday_ml_design_selection.py",
        "scripts/run_intraday_ml_no_rf_contract_canary.py",
    ):
        source = (REPO / relative).read_text(encoding="utf-8")
        assert "fit_random_forest" not in source
        assert "build_random_forest_task_graph" not in source
        assert "load_contract_bundle" not in source


def test_mixed_canary_freezes_a_zero_rf_task_inventory(tmp_path: Path) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    from benchmark_intraday_ml_mixed_scheduler import _freeze_no_rf_task_inventory

    tasks = []
    for index, family in enumerate((
        "random_forest", "xgboost", "pspline_gam", "xgboost", "xgboost",
        "random_forest", "xgboost", "adaboost",
    )):
        path = tmp_path / f"task_{index}.json"
        path.write_text(json.dumps({"family": family}), encoding="utf-8")
        tasks.append({"path": str(path)})
    source = tmp_path / "source.json"
    source.write_text(json.dumps({"tasks": tasks}), encoding="utf-8")
    target = _freeze_no_rf_task_inventory(source, tmp_path / "no_rf.json")
    frozen = json.loads(target.read_text(encoding="utf-8"))
    assert [item["family"] for item in frozen["tasks"]] == [
        "pspline_gam", "xgboost", "xgboost", "xgboost", "xgboost",
    ]
    assert frozen["source_random_forest_records_rejected"] == 2
    assert frozen["random_forest_task_inventory_count"] == 0
