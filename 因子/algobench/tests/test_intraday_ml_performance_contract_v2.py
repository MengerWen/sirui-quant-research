from __future__ import annotations

import hashlib
import json
from pathlib import Path


REPO = Path(__file__).resolve().parents[3]
CONFIGS = REPO / "因子/algobench/configs"
POLICY = {
    "extra_fields": "forbid",
    "missing_required_field": "fail",
    "unknown_enum": "fail",
    "nonfinite_number": "fail",
}


def _read(name: str) -> dict:
    payload = json.loads((CONFIGS / name).read_text(encoding="utf-8"))
    assert payload["validator_policy"] == POLICY
    return payload


def _logical_hash(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def test_numerical_v2_keeps_precision_and_fixes_convergence_semantics() -> None:
    numerical = _read("intraday_ml_numerical_algorithms_v2_no_rf.json")
    assert numerical["schema_version"] == "intraday_ml_numerical_algorithms_v2_no_rf"
    coordinate = numerical["coordinate_descent"]
    assert coordinate["solver_tolerance"] == 1.0e-8
    assert coordinate["convergence"]["dual_gap_threshold"] == 1.0e-7
    assert coordinate["convergence"]["dual_gap_unit"] == (
        "per_sample_after_sklearn_internal_dual_gap_divided_by_n_samples"
    )
    assert coordinate["convergence"]["n_iter_is_diagnostic_only"] is True
    assert coordinate["convergence"]["max_iter_reached_is_diagnostic_only"] is True
    assert coordinate["iteration_budget"]["initial_iterations"] >= 1_000_000
    assert coordinate["iteration_budget"]["maximum_total_iterations"] >= 20_000_000
    assert coordinate["iteration_budget"]["precision_relaxation_allowed"] is False
    assert coordinate["candidate_failure_policy"] == (
        "stop_failed_preserve_candidate_and_evidence_never_drop_and_continue"
    )
    statistics = numerical["sufficient_statistics"]
    assert statistics["activation"] == "required"
    assert statistics["full_transformed_design_prematerialization"] == "forbidden"
    assert statistics["shared_key"] == ["context_fold", "inner_fold", "half_life_H"]
    assert numerical["validation_prediction"]["path_coefficient_matrix_multiply"] == "required"
    assert numerical["large_array_identity"]["array_tobytes_allowed"] is False
    attribution = numerical["attribution"]
    assert attribution["hist_gbrt_attribution_inference_threads"] == 14
    assert attribution["pspline_additive_component_reuse"].startswith(
        "transform_each_feature_once"
    )
    assert attribution["mandatory_lofo_families"] == [
        "raw_ridge", "raw_elastic_net",
    ]
    assert attribution["boosted_refit_lofo"] == (
        "forbidden_as_redundant_and_conflated_with_refit_instability"
    )
    assert attribution["boosted_refit_lofo_removal_scope"].startswith(
        "attribution_outputs_only"
    )
    assert attribution["execution_lanes"].startswith(
        "deterministic_cpu_and_single_gpu"
    )
    assert attribution["cpu_lane_capacity_threads"] == 8
    assert attribution["gpu_lane_token_count"] == 1
    lightgbm = numerical["lightgbm_cuda"]
    assert lightgbm["use_quantized_grad"] is True
    assert lightgbm["bin_construct_sample_cnt"] == "all_fit_rows"
    assert lightgbm["largest_real_fold_failure_evidence_required"] is True
    assert lightgbm["cross_algorithm_equivalence_claim_allowed"] is False
    autoencoder = numerical["autoencoder_cuda"]
    assert autoencoder["full_batch_row_order"] == (
        "canonical_input_order_no_value_neutral_shuffle"
    )
    assert autoencoder["legacy_full_batch_shuffle_comparison"] == (
        "diagnostic_numeric_differences_retained_but_not_cross_trajectory_equivalence; "
        "exact_selected_candidate_equality_and_canonical_same_backend_bitwise_repeatability_required"
    )
    assert autoencoder["precision_relaxation"] is False
    pspline = numerical["pspline_gam"]
    assert pspline["lambda_path_solver"] == (
        "exact_dense_penalized_normal_equation_from_shared_small_matrices"
    )
    assert pspline["legacy_cyclic_backfitting"] == (
        "equivalence_reference_only_not_production"
    )
    assert pspline["real_data_equivalence_to_legacy_backfitting"] == "required"


def test_boosting_screen_is_explicit_auditable_and_not_oof() -> None:
    candidates = _read("intraday_ml_candidate_tables_v4_no_rf.json")
    screen = candidates["boosting_coarse_screen"]
    assert screen["families"] == ["hist_gbrt", "lightgbm", "xgboost"]
    assert candidates["excluded_families"] == ["random_forest", "adaboost"]
    assert screen["half_life_H"] == 120
    assert screen["inner_block"] == "largest_training_row_count_from_frozen_fold_inventory"
    assert screen["row_sampling"] == "forbidden_use_all_rows"
    assert screen["promotion_rule"] == {
        "kind": "existing_paired_one_se",
        "multiplier": 1.0,
        "selector_equality_atol": 1.0e-12,
        "new_rule_forbidden": True,
    }
    assert screen["audit"]["retain_complete_ranking"] is True
    assert screen["audit"]["retain_eliminated_candidates"] is True
    assert set(screen["prohibited_uses"]) == {
        "outer_oof_metric", "family_champion", "cross_family_champion", "report_metric",
    }


def test_stage_v5_requires_gpu_and_measured_resource_artifacts() -> None:
    stages = _read("intraday_ml_stage_contracts_v5_no_rf.json")
    dataset_reuse = stages["dataset_reuse_contract"]
    assert dataset_reuse["dataset_build_stage_retained"] is True
    assert dataset_reuse["source_preflight_repeated"] is True
    assert dataset_reuse["sampling_or_row_reduction"] == "forbidden"
    assert dataset_reuse["bridge_or_final_label_capability"] is False
    backends = stages["backend_contract"]
    assert backends["cross_backend_equivalence_required"] is False
    assert backends["same_backend_repeatability"] == "bitwise_identical"
    assert backends["gpu_required_families"] == [
        "xgboost", "ae_ridge", "raw_plus_ae_ridge", "lightgbm",
    ]
    assert "adaboost" not in backends["cpu_families"]
    assert backends["gpu_exclusive_token"] == {"name": "gpu0", "capacity": 1}
    assert "adaboost" not in backends
    assert backends["pspline_gam"]["formal_backend"] == (
        "freeze_once_from_real_data_cpu_vs_cuda_feasibility_artifact"
    )
    resources = stages["resource_contract"]
    assert resources["hard_coded_family_memory_tokens_forbidden"] is True
    assert resources["hard_coded_family_concurrency_forbidden"] is True
    assert resources["formal_launch_without_calibration"] == "forbidden"
    assert resources["smt_scaling_measurement_required"] is True
    assert resources["cpu_worker_counts_to_measure"] == [1, 4, 6, 8, 10, 12, 16]
    scheduler = stages["scheduler_contract"]
    assert scheduler["kind"] == "cross_stage_global_ready_queue"
    assert scheduler["cpu_gpu_overlap_required"] is True
    assert scheduler["task_phase_timing_required"] == [
        "assembly", "statistics", "solve", "predict", "evaluate", "serialize", "reduce",
    ]
    environment = stages["environment_contract"]
    exception = environment["source_build_exceptions"]
    assert list(exception) == ["lightgbm_cuda"]
    assert exception["lightgbm_cuda"]["cmake_flag"] == "-DUSE_CUDA=ON"
    assert exception["lightgbm_cuda"]["exact_source_commit_required"] is True
    assert exception["lightgbm_cuda"]["built_wheel_sha256_required"] is True
    lightgbm = stages["backend_contract"]["lightgbm"]
    assert lightgbm["dataset_construct_device_type_must_match_booster"] is True
    assert lightgbm["use_quantized_grad"] is True
    assert lightgbm["num_grad_quant_bins"] == 256
    assert lightgbm["bin_construct_sample_cnt"] == "all_fit_rows"
    threads = stages["thread_identity_contract"]
    assert threads["cpu_family_library_threads_per_task"] == 1
    assert threads["hist_gbrt_attribution_inference_threads"] == 14
    assert threads["gpu_booster_host_threads_per_task"] == 8
    assert threads["part_of_numerical_identity"] is True
    assert environment["all_other_source_builds"] == "forbidden"
    assert environment["execution_runtime_environment"] == (
        "immutable_hash_verified_local_stage"
    )
    assert environment["runtime_on_s3fs_or_network_filesystem"] == "forbidden"
    assert environment["hot_scratch_parent"] == "/tmp/sirui-ml-scratch"
    assert environment["hot_scratch_on_s3fs_fuse_or_network_filesystem"] == "forbidden"


def test_performance_admission_is_real_data_only_and_at_most_three_hours() -> None:
    gate = _read("intraday_ml_performance_admission_v1.json")
    assert gate["hard_wall_clock_seconds"] == 10_800
    assert gate["scope"] == {"development_stages": 17, "required_families": 14}
    assert gate["synthetic_data"]["performance_evidence_allowed"] is False
    assert gate["synthetic_data"]["formal_correctness_evidence_allowed"] is False
    unit = gate["unit_cost_benchmark"]
    assert unit["data"] == "frozen_real_development_data"
    assert unit["fold"] == "largest_inner_fold_by_training_row_count"
    assert unit["expected_training_rows"] == 777_192
    assert unit["row_count_source"] == (
        "current_frozen_real_dataset_manifest_and_fold_inventory_not_legacy_estimate"
    )
    assert unit["feature_count"] == 127
    assert unit["every_required_family"] is True
    assert unit["heaviest_configuration"] == "required"
    concurrency = gate["effective_concurrency_benchmark"]
    assert concurrency["cpu_gpu_overlap_measurement_required"] is True
    assert concurrency["cpu_gpu_overlap_artifact_hash_bound"] is True
    assert concurrency[
        "cpu_gpu_overlap_static_formula_without_observed_overlap"
    ] == "forbidden"
    formula = gate["admission_formula"]
    assert formula["per_family"] == (
        "measured_unit_seconds * frozen_task_count / measured_effective_concurrency"
    )
    assert formula["admit_when_seconds_lte"] == 10_800
    assert formula["stage_coverage"] == (
        "all_17_development_stages_required_no_fixed_reserve_allowed"
    )
    assert formula["gpu_booster_cpu_reservation"] == (
        "eight_host_cpu_tokens_removed_from_concurrent_cpu_lane_capacity"
    )
    assert gate["formal_development_launch_without_pass"] == "forbidden"
    assert gate["required_artifact"][
        "full_real_cpu_gpu_overlap_hash_bound"
    ] is True
    equivalence = gate["real_data_equivalence"]
    assert equivalence["gram_vs_design_matrix"]["selected_candidate"] == "exact_same_id"
    assert equivalence["gram_vs_design_matrix"]["nonzero_support"] == "exact_same_set"
    assert equivalence["gpu_same_backend_repeat"]["comparison"] == "bitwise_identical"


def test_no_rf_v2_activates_one_shot_identity_after_all_gates_pass() -> None:
    contract = _read("NO_RF_RESEARCH_CONTRACT_v2.json")
    assert contract["schema_version"] == "intraday_ml_no_rf_research_contract_v2"
    assert len(contract["required_family_inventory"]) == 14
    assert contract["random_forest"]["status"] == "excluded_by_user_approved_contract"
    assert contract["adaboost"]["status"] == "excluded_by_user_approved_contract"
    assert contract["excluded_family_inventory"] == ["random_forest", "adaboost"]
    identity = contract["identity_generation"]
    assert identity["mode"] == "one_shot"
    assert identity["generate_before_all_implementation_batches_complete"] is False
    assert identity["generate_before_performance_admission_pass"] is False
    assert identity["terminated_study_parent_eligible"] is False
    assert contract["status"] == "approved_active_after_real_data_admission"
    assert contract["authorization"]["formal_development"] is True
    assert contract["authorization"]["bridge"] is False
    assert contract["authorization"]["final"] is False


def test_contract_package_binds_exact_component_hashes() -> None:
    package = _read("intraday_ml_contract_package_v2_no_rf.json")
    assert package["schema_version"] == "intraday_ml_contract_package_v2_no_rf"
    assert package["status"] == "approved_active_after_real_data_admission"
    assert package["formal_identity_status"] == "active_one_shot"
    assert package["activation"]["formal_run_authorized"] is True
    assert package["activation"]["formal_identity_generation_authorized"] is True
    for item in package["components"]:
        payload = _read(item["path"])
        raw = (CONFIGS / item["path"]).read_bytes()
        assert item["sha256"] == hashlib.sha256(raw).hexdigest()
        assert item["logical_hash"] == _logical_hash(payload)
