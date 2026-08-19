from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from algobench.ml.contracts import (
    ContractError, load_no_rf_contract_bundle, logical_hash, validate_source_review,
)
from algobench.ml.development_controller import (
    DEVELOPMENT_ARTIFACT_PATHS,
    bind_formal_development_authorization, build_controller_plan,
    render_global_launcher,
    validate_controller_plan, validate_formal_development_authorization,
)
from algobench.ml.development_dag import (
    build_no_rf_development_dag, validate_no_rf_study_manifest_identity,
)
from algobench.ml.no_rf_contract import NO_RF_FAMILY
from algobench.ml.orchestration import render_stage_business_launcher


REQUIRED_FAMILIES = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "pcr_ridge", "weighted_pls",
    "regression_tree", "pspline_gam", "adaboost", "hist_gbrt", "lightgbm",
    "xgboost", "adaptive_lasso", "sparse_group_lasso", "ae_ridge",
    "raw_plus_ae_ridge",
)


def _controller_script_module() -> object:
    script = Path(__file__).resolve().parents[3] / "scripts/run_intraday_ml_development_controller.py"
    spec = importlib.util.spec_from_file_location("formal_development_controller_script", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _study_preparer_module() -> object:
    script = Path(__file__).resolve().parents[3] / "scripts/prepare_intraday_ml_development_study.py"
    spec = importlib.util.spec_from_file_location("formal_development_study_preparer", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_formal_run_decision_preserves_initial_and_actual_revision_lineage() -> None:
    module = _study_preparer_module()
    initial = "a" * 40
    actual = "b" * 40
    decision = module._formal_run_decision(
        initial_approved_revision=initial,
        business_revision=actual,
        study_identity="c" * 64,
    )

    assert decision["INITIAL_APPROVED_REVISION"] == initial
    assert decision["BUSINESS_RUN_REVISION"] == actual
    assert decision["REVISION_CHANGED_DURING_RUN"] is True
    assert decision["AUTHORIZATION_SCOPE"] == "complete_no_rf_development_only"
    assert decision["BRIDGE_AUTHORIZED"] is False
    assert decision["FINAL_AUTHORIZED"] is False
    assert decision["FINAL_LABEL_CAPABILITY_OPEN"] is False


def test_formal_preparer_rejects_network_runtime_and_scratch_filesystems() -> None:
    module = _study_preparer_module()

    for filesystem in ("s3fs", "fuse.s3fs", "nfs4", "cifs", "sshfs"):
        with pytest.raises(ContractError, match="must use a local filesystem"):
            module._require_local_execution_filesystem(
                Path("/execution/path"), role="execution runtime",
                filesystem_resolver=lambda _path, value=filesystem: value,
            )

    assert module._require_local_execution_filesystem(
        Path("/tmp/sirui-ml-scratch"), role="hot scratch",
        filesystem_resolver=lambda _path: "tmpfs",
    ) == "tmpfs"


def test_formal_controller_plan_closes_every_typed_stage_and_artifact_role() -> None:
    dag = build_no_rf_development_dag(REQUIRED_FAMILIES)
    plan = build_controller_plan(dag, business_revision="a" * 40)
    review = validate_controller_plan(plan, dag)

    assert tuple(item["stage"] for item in plan["stages"]) == dag.topological_stages
    assert set(DEVELOPMENT_ARTIFACT_PATHS) == {
        role for spec in dag.specs for role in spec.produced_artifact_roles
    }
    assert review == {
        "DAG_TOPOLOGICAL_SORT_COMPLETE": True,
        "DANGLING_PARENT_ROLE_COUNT": 0,
        "CYCLIC_DEPENDENCY_COUNT": 0,
        "RF_CANDIDATE_COUNT": 0,
        "RF_TASK_COUNT": 0,
        "RF_DEPENDENCY_COUNT": 0,
        "RF_PARENT_COUNT": 0,
        "RF_OUTPUT_TARGET_COUNT": 0,
        "RF_DISPATCHED_COUNT": 0,
        "RF_ARTIFACT_COUNT": 0,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
    }
    assert not ({"freeze", "bridge", "final_prediction", "final_evaluation"} & set(dag.topological_stages))
    assert NO_RF_FAMILY not in json.dumps(plan, sort_keys=True)


def test_dataset_and_protocol_roles_match_the_files_the_business_stages_publish() -> None:
    dag = build_no_rf_development_dag(REQUIRED_FAMILIES)
    assert dag.stage("dataset_build").produced_artifact_roles == (
        "dataset_manifest", "dataset_build_result",
    )
    assert dag.stage("protocol_core").produced_artifact_roles == (
        "nested_fold_manifest", "protocol_core_result",
    )
    assert DEVELOPMENT_ARTIFACT_PATHS["dataset_manifest"] == "dataset/MANIFEST.json"
    assert DEVELOPMENT_ARTIFACT_PATHS["dataset_build_result"] == "DATASET_BUILD_RESULT.json"
    assert DEVELOPMENT_ARTIFACT_PATHS["nested_fold_manifest"] == "NESTED_FOLDS.json"


def test_dataset_capability_uses_admitted_payload_not_stage_rebuild(
    tmp_path: Path,
) -> None:
    module = _controller_script_module()
    study = tmp_path / "study"
    run = study / "runs/dataset_run"
    output = run / "output/dataset"
    output.mkdir(parents=True)
    manifest = {
        "final_label_values_materialized": False,
        "development_dates": [f"d{index:03d}" for index in range(292)],
    }
    (output / "MANIFEST.json").write_text(
        json.dumps(manifest), encoding="utf-8",
    )
    frozen = tmp_path / "frozen"
    (frozen / "dataset/features_same_day_robust_z_clip10").mkdir(
        parents=True,
    )
    (frozen / "dataset/labels_development").mkdir()
    path = module._dataset_capability_manifest(run, study, frozen)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["storage_mode"] == (
        "hash_verified_frozen_full_real_dataset_adoption"
    )
    assert payload["feature_root"].startswith(str(frozen.resolve()))
    assert payload["label_root"].startswith(str(frozen.resolve()))
    assert payload["bridge_labels_open"] is False
    assert payload["final_labels_open"] is False


def test_global_launcher_has_one_guard_and_no_stage_level_guard(tmp_path: Path) -> None:
    launcher = render_global_launcher(
        run_id="mlnorf_controller_20260817T030000Z_aaaaaaaa",
        run_root=Path("/outputs/study/runs/controller"),
        progress_path=Path("/outputs/study/runtime/DEVELOPMENT_PROGRESS.json"),
        controller_contract=Path("/outputs/study/runtime/CONTROLLER_CONTRACT.json"),
        repo_root=Path("/home/wenjie/src/sirui-quant-research"),
        runtime_venv=Path("/home/wenjie/hdd-store/.venvs/sirui"),
        revision="a" * 40,
    )
    assert launcher.count("scripts/run_guarded.py") == 1
    assert "scripts/run_intraday_ml_development_controller.py" in launcher
    assert "--memory-max 100G" in launcher
    assert "--memory-high 92G" in launcher
    assert "--memory-swap-max 0" in launcher
    assert "--cpu-quota 1600%" in launcher
    assert "--watchdog-timeout 7200" in launcher
    assert "--watchdog-check-interval 30" in launcher
    assert "--watchdog-cpu-progress" in launcher
    assert "--watchdog-cpu-min-delta-seconds 1" in launcher
    assert "PROGRESS_PATH=/outputs/study/runtime/DEVELOPMENT_PROGRESS.json" in launcher
    assert '--watchdog-path "$PROGRESS_PATH"' in launcher
    assert "--lock-name heavy_task" in launcher


def test_controller_binds_the_approved_transient_retry_policy_into_every_stage() -> None:
    module = _controller_script_module()
    contract = {
        "max_transient_retries_per_task": 2,
        "transient_retry_backoff_seconds": 30,
    }
    assert module._execution_policy(contract) == {
        "schema_version": "intraday_ml_stage_execution_policy_v1",
        "transient_retry": {
            "max_retries_per_task": 2,
            "backoff_seconds": 30,
            "retryable_failures": "operational_only",
            "task_identity_preserved": True,
        },
    }
    for key, value in (
        ("max_transient_retries_per_task", 1),
        ("transient_retry_backoff_seconds", 0),
    ):
        bad = dict(contract)
        bad[key] = value
        with pytest.raises(ContractError, match="retry contract"):
            module._execution_policy(bad)


def test_controller_keeps_one_persistent_cuda_stage_process() -> None:
    module = _controller_script_module()

    assert module._stage_launch_admissible("nonlinear", set()) is True
    assert module._stage_launch_admissible(
        "raw_linear", {"autoencoder"},
    ) is True
    assert module._stage_launch_admissible(
        "autoencoder", {"nonlinear", "raw_linear"},
    ) is False
    assert module._stage_launch_admissible(
        "attribution", {"structural_diagnosis"},
    ) is False
    assert module._stage_launch_admissible(
        "autoencoder", {"raw_linear", "advanced_sparse"},
    ) is True


def test_controller_records_early_stage_context_failure_as_ineligible(tmp_path: Path) -> None:
    module = _controller_script_module()
    study = tmp_path / "study"
    runtime = study / "runtime"
    runtime.mkdir(parents=True)
    progress = runtime / "DEVELOPMENT_PROGRESS.json"
    progress.write_text(json.dumps({
        "schema_version": "intraday_ml_global_development_progress_v1",
        "status": "running", "progress_seq": 4,
        "completed_units": 0, "total_units": 17,
        "active_units": [], "failed_units": [], "retry_queue": [],
        "rf_dispatched_count": 0,
    }), encoding="utf-8")
    contract = runtime / "CONTROLLER_CONTRACT.json"
    contract.write_text(json.dumps({
        "study_id": "study", "study_root": str(study),
        "global_run_id": "controller-run", "progress_path": str(progress),
        "business_revision": "a" * 40,
    }), encoding="utf-8")
    review = module._record_controller_failure(
        contract, ContractError("typed context rejected"),
    )
    recorded_progress = json.loads(progress.read_text(encoding="utf-8"))
    recorded_review = json.loads(review.read_text(encoding="utf-8"))
    assert recorded_progress["status"] == "failed"
    assert recorded_progress["progress_seq"] == 5
    assert recorded_progress["failed_units"] == ["controller"]
    assert recorded_review["validator_passed"] is False
    assert recorded_review["eligible_as_parent"] is False
    assert recorded_review["final_label_capability_open"] is False


def test_wall_clock_target_breach_uses_the_global_controller_run_id() -> None:
    module = _controller_script_module()
    payload = module._wall_clock_target_breach(
        {"study_id": "study", "global_run_id": "controller-run"},
        revision="a" * 40,
        elapsed_wall_seconds=10_801.0,
    )

    assert payload["run_id"] == "controller-run"
    assert payload["hard_performance_target_seconds"] == 10_800
    assert payload["scientific_execution_terminated"] is False


def test_controller_wall_clock_survives_process_restart() -> None:
    module = _controller_script_module()
    real_datetime = module.datetime
    now = module.datetime(2026, 8, 19, 6, 0, 0, tzinfo=module.timezone.utc)
    with patch.object(module, "datetime") as mocked_datetime:
        mocked_datetime.now.return_value = now
        mocked_datetime.strptime.side_effect = real_datetime.strptime
        assert module._global_run_elapsed_seconds(
            "mlnorf_controller_20260819T025951Z_9145ecae",
        ) == 10_809.0
    with pytest.raises(ContractError, match="UTC start time"):
        module._global_run_elapsed_seconds("controller-without-time")


def test_controller_recovers_only_registered_hash_valid_stages(
    tmp_path: Path,
) -> None:
    module = _controller_script_module()
    result = tmp_path / "PREFLIGHT_PROPOSAL.json"
    result.write_text(json.dumps({
        "schema_version": "intraday_ml_preflight_proposal_v1",
        "verdict_proposal": "advance",
        "bridge_final_label_values_opened": False,
    }), encoding="utf-8")
    digest = module.sha256_file(result)
    manifest = {
        "runs": [{
            "run_id": "source_run", "stage": "source_preflight",
            "status": "complete",
        }],
        "active_artifacts": {
            "source_preflight_proposal": {
                "producer_run_id": "source_run", "path": str(result),
                "sha256": digest,
            },
        },
    }

    assert module._completed_stages_from_manifest(
        manifest, ("source_preflight",),
    ) == ["source_preflight"]
    manifest["active_artifacts"]["source_preflight_proposal"]["sha256"] = "0" * 64
    with pytest.raises(ContractError, match="result hash differs"):
        module._completed_stages_from_manifest(
            manifest, ("source_preflight",),
        )


def test_controller_reconciles_failed_attempts_to_active_validated_producer(
    tmp_path: Path,
) -> None:
    module = _controller_script_module()
    manifest_path = tmp_path / "STUDY_MANIFEST.json"
    manifest_path.write_text(json.dumps({
        "runs": [{
            "run_id": "old_failed", "stage": "attribution", "status": "failed",
            "validator_passed": False,
        }, {
            "run_id": "active_complete", "stage": "attribution",
            "status": "complete", "validator_passed": True,
        }, {
            "run_id": "unreplaced_failure", "stage": "development_review",
            "status": "failed", "validator_passed": False,
        }],
        "active_artifacts": {
            "attribution_result": {"producer_run_id": "active_complete"},
        },
    }), encoding="utf-8")

    assert module._reconcile_superseded_stage_attempts(
        manifest_path, ("attribution", "development_review"),
    ) == 1
    reconciled = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert reconciled["runs"][0]["superseded_by_run_id"] == "active_complete"
    assert "superseded_by_run_id" not in reconciled["runs"][2]
    assert module._reconcile_superseded_stage_attempts(
        manifest_path, ("attribution", "development_review"),
    ) == 0


def test_controller_refuses_to_choose_between_two_validated_producers(
    tmp_path: Path,
) -> None:
    module = _controller_script_module()
    manifest_path = tmp_path / "STUDY_MANIFEST.json"
    manifest_path.write_text(json.dumps({
        "runs": [{
            "run_id": "old_complete", "stage": "attribution",
            "status": "complete", "validator_passed": True,
        }, {
            "run_id": "active_complete", "stage": "attribution",
            "status": "complete", "validator_passed": True,
        }],
        "active_artifacts": {
            "attribution_result": {"producer_run_id": "active_complete"},
        },
    }), encoding="utf-8")

    with pytest.raises(ContractError, match="multiple validated stage producers"):
        module._reconcile_superseded_stage_attempts(
            manifest_path, ("attribution",),
        )


def test_controller_finds_exact_unregistered_interrupted_stage_run(
    tmp_path: Path,
) -> None:
    module = _controller_script_module()
    revision = "a" * 40
    study = tmp_path / "study"
    scratch = tmp_path / "scratch"
    run_id = f"nonlinear_20260819T030119Z_{revision[:8]}"
    run_root = study / "runs" / run_id
    stage_scratch = scratch / run_id
    run_root.mkdir(parents=True)
    stage_scratch.mkdir(parents=True)
    (run_root / "business_launcher.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    parent = {
        "role": "protocol_core_result", "producer_run_id": "protocol_run",
        "path": "/parent", "sha256": "b" * 64,
    }
    context = {
        "stage": "nonlinear", "study_id": "study", "run_id": run_id,
        "run_root": str(run_root), "scratch_root": str(stage_scratch),
        "expected_revision": revision,
        "parents": [{
            "role": parent["role"],
            "producer_run_id": parent["producer_run_id"],
            "sha256": parent["sha256"],
        }],
    }
    (run_root / "STAGE_CONTEXT.json").write_text(
        json.dumps(context), encoding="utf-8",
    )

    found = module._resumable_stage_run(
        study_root=study, scratch_root=scratch, stage="nonlinear",
        study_id="study", revision=revision, parents=[parent],
        completed_run_ids=set(),
    )
    assert found is not None and found[0] == run_id
    assert module._resumable_stage_run(
        study_root=study, scratch_root=scratch, stage="nonlinear",
        study_id="study", revision=revision, parents=[parent],
        completed_run_ids={run_id},
    ) is None


def test_controller_adopts_only_sealed_revision_matched_shards(
    tmp_path: Path,
) -> None:
    module = _controller_script_module()
    revision = "a" * 40
    source = tmp_path / "source/predictive_v2_shards"
    target = tmp_path / "target"
    valid = source / ("1" * 64)
    invalid = source / ("2" * 64)
    valid.mkdir(parents=True)
    invalid.mkdir()
    for shard, producer_revision in ((valid, revision), (invalid, "b" * 40)):
        task_id = shard.name
        result = shard / "TASK_RESULT.json"
        result.write_text(json.dumps({
            "schema_version": "intraday_ml_fine_fit_task_v2",
            "status": "complete", "task_id": task_id,
        }), encoding="utf-8")
        (shard / "SHARD_COMPLETE.json").write_text(json.dumps({
            "schema_version": "intraday_ml_task_shard_v1",
            "status": "complete", "eligible_for_reduction": True,
            "producer_revision": producer_revision, "task_id": task_id,
            "task_spec_logical_hash": "c" * 64,
            "files": {"TASK_RESULT.json": module.sha256_file(result)},
        }), encoding="utf-8")
    target.mkdir()

    adopted = module._adopt_completed_task_shards(
        source_scratch=source.parent, target_scratch=target,
        revision=revision,
    )
    adopted_result = target / "predictive_v2_shards" / valid.name / "TASK_RESULT.json"
    assert [item["task_id"] for item in adopted] == [valid.name]
    assert adopted_result.is_file()
    assert adopted_result.stat().st_ino == (valid / "TASK_RESULT.json").stat().st_ino
    assert not (target / "predictive_v2_shards" / invalid.name).exists()


def test_controller_plan_fails_closed_on_forbidden_or_unmapped_stage() -> None:
    dag = build_no_rf_development_dag(REQUIRED_FAMILIES)
    plan = build_controller_plan(dag, business_revision="a" * 40)
    bad = json.loads(json.dumps(plan))
    bad["stages"].append({"stage": "final_evaluation", "parents": [], "artifacts": []})
    with pytest.raises(ContractError, match="stage inventory"):
        validate_controller_plan(bad, dag)


def test_stage_business_launcher_is_sandboxed_but_never_nests_the_heavy_guard(tmp_path: Path) -> None:
    digest = "b" * 64
    context = {
        "schema_version": "intraday_ml_stage_context_v2", "stage": "source_preflight",
        "study_id": "study", "study_root": "/study", "run_id": "source_run",
        "run_root": "/study/runs/source_run", "output_root": "/study/runs/source_run/output",
        "scratch_root": "/scratch/source_run", "runtime_venv": "/runtime/venv",
        "expected_revision": "a" * 40,
        "study_manifest": {"path": "/study/STUDY_MANIFEST.json", "sha256": digest},
        "environment_manifest": {"path": "/study/runtime/ENVIRONMENT_MANIFEST.json", "sha256": digest},
        "config_dir": "/repo/config",
        "config": {"path": "/repo/config/intraday_ml_open5m_total127_v1.yaml", "sha256": digest},
        "previous_step_review": {"path": "/study/reviews/STEP_REVIEW.json", "sha256": digest},
        "source_review": None, "parents": [], "capability_mounts": [],
        "stage_parameters": {},
        "execution_policy": {
            "schema_version": "intraday_ml_stage_execution_policy_v1",
            "transient_retry": {
                "max_retries_per_task": 2,
                "backoff_seconds": 30,
                "retryable_failures": "operational_only",
                "task_identity_preserved": True,
            },
        },
    }
    context_path = tmp_path / "STAGE_CONTEXT.json"
    context_path.write_text(json.dumps(context) + "\n", encoding="utf-8")
    rendered = render_stage_business_launcher(context, context_path=context_path)
    assert "/usr/bin/bwrap" in rendered
    assert "validate_intraday_ml_stage_context.py" in rendered
    assert "scripts/run_guarded.py" not in rendered
    assert "--lock-name" not in rendered

    gpu_context = dict(context)
    gpu_context.update({
        "stage": "autoencoder", "run_id": "autoencoder_run",
        "run_root": "/study/runs/autoencoder_run",
        "output_root": "/study/runs/autoencoder_run/output",
        "scratch_root": "/scratch/autoencoder_run",
        "source_review": {
            "path": "/study/reviews/SOURCE_REVIEW.json", "sha256": digest,
            "sidecar_path": "/study/reviews/SOURCE_REVIEW.sha256",
            "sidecar_sha256": digest,
        },
    })
    gpu_rendered = render_stage_business_launcher(
        gpu_context, context_path=context_path,
    )
    assert "test -x /usr/bin/nvidia-smi" in gpu_rendered
    assert "--query-compute-apps=pid" not in gpu_rendered


def test_execution_identity_can_change_without_changing_frozen_scientific_identity() -> None:
    config = Path(__file__).parents[1] / "configs"
    bundle = load_no_rf_contract_bundle(config)
    execution_identity = dict(bundle.identity)
    execution_identity["manifest_hash"] = "f" * 64
    execution_identity["study_identity"] = logical_hash({
        key: value for key, value in execution_identity.items() if key != "study_identity"
    })
    manifest = {
        "schema_version": "intraday_ml_no_rf_study_manifest_v1",
        "identities": execution_identity,
        "required_family_inventory": list(bundle.required_families),
        "excluded_family_inventory": [NO_RF_FAMILY],
        "final_label_capability_open": False,
        "runs": [],
    }
    validate_no_rf_study_manifest_identity(
        manifest, identity=bundle.identity, required_families=bundle.required_families,
    )


def test_study_manifest_repeats_the_exact_formal_development_authorization_boundary() -> None:
    manifest = {
        "schema_version": "intraday_ml_no_rf_study_manifest_v1",
        "producer_revision": "a" * 40,
        "final_label_capability_open": False,
    }
    bind_formal_development_authorization(
        manifest,
        business_revision="a" * 40,
        dag_logical_hash="b" * 64,
        controller_plan_sha256="c" * 64,
        formal_run_decision_sha256="d" * 64,
    )
    assert manifest["research_contract"] == "no_rf"
    assert manifest["random_forest"] == "excluded_by_user_approved_contract"
    assert manifest["rf_required"] is False
    assert manifest["rf_parent_allowed"] is False
    assert manifest["rf_task_dispatch_allowed"] is False
    assert manifest["formal_development_authorized"] is True
    assert manifest["authorization_scope"] == "complete_no_rf_development_only"
    assert manifest["design_freeze_authorized"] is False
    assert manifest["bridge_authorized"] is False
    assert manifest["final_authorized"] is False
    assert manifest["final_label_capability_open"] is False
    assert manifest["dag_logical_hash"] == "b" * 64
    validate_formal_development_authorization(
        manifest,
        business_revision="a" * 40,
        dag_logical_hash="b" * 64,
        controller_plan_sha256="c" * 64,
        formal_run_decision_sha256="d" * 64,
    )
    del manifest["formal_development_authorized"]
    with pytest.raises(ContractError, match="authorization boundary"):
        validate_formal_development_authorization(
            manifest,
            business_revision="a" * 40,
            dag_logical_hash="b" * 64,
            controller_plan_sha256="c" * 64,
            formal_run_decision_sha256="d" * 64,
        )


def test_controller_accepts_the_real_source_preflight_proposal_schema(tmp_path: Path) -> None:
    result = tmp_path / "PREFLIGHT_PROPOSAL.json"
    result.write_text(json.dumps({
        "schema_version": "intraday_ml_preflight_proposal_v1",
        "verdict_proposal": "advance",
        "bridge_final_label_values_opened": False,
    }), encoding="utf-8")
    module = _controller_script_module()
    module._validate_result("source_preflight", result)
    payload = json.loads(result.read_text(encoding="utf-8"))
    payload["bridge_final_label_values_opened"] = True
    result.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ContractError, match="status differs"):
        module._validate_result("source_preflight", result)


def test_controller_builds_source_review_from_the_real_typed_proposal(tmp_path: Path) -> None:
    proposal = tmp_path / "PREFLIGHT_PROPOSAL.json"
    proposal.write_text(json.dumps({
        "schema_version": "intraday_ml_preflight_proposal_v1",
        "source_run_root": "/cap/x/source",
        "formal_study_result_sha256": "a" * 64,
        "interval_contract_sha256": "b" * 64,
        "source_business_revision": "c" * 40,
        "source_schema_version": "open5m_factor_blocks_v2",
        "registry_sha256": "8e801248ca9fc013e2afa2c0902051bc1c038356f549e51a7a06c6e6dd2e0f01",
        "registry_file_sha256": "d" * 64,
        "accepted_date_count": 354,
        "accepted_dates_logical_hash": "e" * 64,
        "factor_manifest_logical_hash": "f" * 64,
        "label_manifest_logical_hashes": {
            "development": "1" * 64, "bridge": "2" * 64, "final": "3" * 64,
        },
        "selected_factor_count": 127,
        "selected_factor_inventory_logical_hash": "4" * 64,
        "development_label_values_opened": True,
        "bridge_final_label_values_opened": False,
        "verdict_proposal": "advance",
    }), encoding="utf-8")
    study = tmp_path / "study"
    (study / "reviews").mkdir(parents=True)
    module = _controller_script_module()
    review, sidecar = module._source_review(proposal, study)
    validated = validate_source_review(review, sidecar)
    assert validated["registry_sha256"] == "8e801248ca9fc013e2afa2c0902051bc1c038356f549e51a7a06c6e6dd2e0f01"
    assert validated["source_schema_version"] == "open5m_factor_blocks_v2"
