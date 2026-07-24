from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd
import pyarrow as pa

from algobench.formal_calibration_sufficient import CalibrationSufficientResult
from algobench.formal_day_buckets import merge_day_fragments
from algobench.formal_derived_fragments import (
    write_calibration_fragment,
    write_hist_observation_fragments,
    write_placebo_fragments,
)
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_placebo import empty_placebo_sufficient
from algobench.formal_study import EXPECTED_EVALUATIONS
from algobench.historical_baselines import empty_hist_observation_primitives
from algobench.paths import hist_baseline_frozen_root


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = (
    REPO_ROOT
    / "scripts"
    / "prepare_intraday_response_acceptance_runtime.py"
)
STUDY_CONFIG = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_2026q2.yaml"
)
EVALUATION_CONFIG = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_evaluation_intraday_2026q2_v1.yaml"
)
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_2026q2_intraday.yaml"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "prepare_intraday_response_acceptance_runtime_test",
        SCRIPT,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_source(
    root: Path,
    *,
    source_run_id: str,
    source_revision: str,
) -> None:
    window = load_formal_evaluation_specs(
        EVALUATION_CONFIG
    ).factor_windows["open3m_v1"]
    identity = {
        "run_id": source_run_id,
        "revision": source_revision,
        "output_root": str(root.resolve()),
        "evaluation_ids": list(EXPECTED_EVALUATIONS),
        "factor_windows": {
            window.window_id: {
                "output_token": window.output_token,
                "spec_hash": window.spec_hash,
            }
        },
    }
    root.mkdir(parents=True)
    (root / "RUN_IDENTITY.json").write_text(
        json.dumps(identity),
        encoding="utf-8",
    )
    run_root = root / "reports" / "study_runs" / source_run_id
    guard_manifest = run_root / "guards" / "calibration.guard.json"
    guard_manifest.parent.mkdir(parents=True)
    guard_manifest.write_text(
        json.dumps(
            {
                "git_revision": source_revision,
                "exit_code": 0,
                "termination_reason": None,
                "guard_error": None,
                "watchdog": {"triggered": False},
            }
        ),
        encoding="utf-8",
    )
    pointer = (
        run_root
        / "guards"
        / f"q2_calibration_panel_{source_revision[:8]}.manifest_path"
    )
    pointer.write_text(str(guard_manifest.resolve()), encoding="utf-8")
    boundary = run_root / "evidence" / "intraday_scope_boundary.json"
    boundary.parent.mkdir(parents=True)
    boundary.write_text(
        json.dumps(
            {
                "status": "complete",
                "reason": (
                    "scope_narrowed_to_intraday_only_without_interrupting_calibration"
                ),
                "source_run_id": source_run_id,
                "source_revision": source_revision,
                "calibration_natural_completion": True,
                "old_orchestration": {"next_stage_started": False},
            }
        ),
        encoding="utf-8",
    )
    liquidity_root = root / "calibration" / "liquidity"
    liquidity_root.mkdir(parents=True)
    pd.DataFrame(
        {"code": ["000001"], "liquidity_group": ["mid"]}
    ).to_parquet(
        liquidity_root / "liquidity_group_2026q2_calibweek_v1.parquet",
        index=False,
    )
    pd.DataFrame(
        {
            "date": ["2026-04-01"],
            "code": ["000001"],
            "liquidity_group": ["mid"],
        }
    ).to_parquet(
        liquidity_root / "liquidity_group_2026q2_dates_v1.parquet",
        index=False,
    )
    (liquidity_root / "MANIFEST.json").write_text(
        json.dumps({"status": "complete"}),
        encoding="utf-8",
    )
    reference_root = root / "anchors" / "raw" / "reference"
    reference_root.mkdir(parents=True)
    (reference_root / "manifest.md").write_text(
        "accepted L1 reference\n",
        encoding="utf-8",
    )
    (reference_root / "batch_manifest.jsonl").write_text(
        '{"status":"accepted"}\n',
        encoding="utf-8",
    )
    (reference_root / "preflight.parquet").write_bytes(b"preflight")
    for day in pd.date_range("2026-03-23", "2026-03-27", freq="D"):
        date = day.date().isoformat()
        scratch = root.parent / f"scratch-{date}"
        metadata = {
            "factor_window_id": window.window_id,
            "factor_window_token": window.output_token,
            "factor_window_spec_hash": window.spec_hash,
            "return_labels_read": False,
        }
        calibration = write_calibration_fragment(
            scratch,
            run_id=source_run_id,
            date=date,
            code="000001",
            result=CalibrationSufficientResult(
                rows=pa.Table.from_pandas(
                    pd.DataFrame(
                        [
                            {
                                "date": date,
                                "code": "000001",
                                "side": "B",
                                "cancel_order_id": 1,
                                "cancel_seq": 1,
                                "cancel_event_qty": 100.0,
                                "replacement_submit_qty": 100.0,
                                "abs_delta_t_seconds": 1.0,
                                "abs_delta_event_count": 1.0,
                                "abs_log_qty_ratio_cancelled": 0.0,
                                "price_distance_spread_units": 0.0,
                                "cancel_spread_ticks_pre": 1.0,
                                "cancel_ts": pd.Timestamp(
                                    f"{date} 09:31:00"
                                ),
                            }
                        ]
                    ),
                    preserve_index=False,
                ),
                candidate_hash=f"candidate-{date}",
                training_rows_before_qty=1,
                training_rows_after_qty=1,
                dropped_nontraining_rows=0,
            ),
            artifact_metadata=metadata,
        )
        activity = write_hist_observation_fragments(
            scratch,
            run_id=source_run_id,
            date=date,
            code="000001",
            primitives=empty_hist_observation_primitives(
                window,
                included_kinds=("activity",),
            ),
            artifact_metadata=metadata,
        )
        placebo = write_placebo_fragments(
            scratch,
            run_id=source_run_id,
            date=date,
            code="000001",
            artifact=empty_placebo_sufficient(),
            artifact_metadata=metadata,
        )
        merge_day_fragments(
            (calibration, *activity, *placebo),
            output_root=root,
            scratch_root=scratch,
            date=date,
            window_token=window.output_token,
            window_id=window.window_id,
            window_spec_hash=window.spec_hash,
        )


def _fake_parameter_build(*, local_root: Path, **_kwargs) -> None:
    root = local_root / "calibration" / "open3m_v1" / "parameters"
    root.mkdir(parents=True)
    parameter = root / "params_frozen.yaml"
    parameter.write_text("schema_version: test\n", encoding="utf-8")
    (root / "PARAMETER_CALIBRATION.md").write_text("test\n", encoding="utf-8")
    (root / "parameter_distributions.png").write_bytes(b"png")
    (root / "PARAMETER_MANIFEST.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "files": {
                    "params_frozen.yaml": {"sha256": _sha256(parameter)}
                },
            }
        ),
        encoding="utf-8",
    )


def _fake_observation_build(*, local_root: Path, **_kwargs) -> None:
    root = (
        local_root
        / "calibration"
        / "open3m_v1"
        / "historical"
        / "observations"
    )
    root.mkdir(parents=True)
    pd.DataFrame({"date": ["2026-03-23"]}).to_parquet(
        root / "activity.parquet",
        index=False,
    )
    (root / "MANIFEST.json").write_text(
        json.dumps({"status": "complete"}),
        encoding="utf-8",
    )


def _fake_baseline_build(*, local_root: Path, window, **_kwargs) -> None:
    root = hist_baseline_frozen_root(
        local_root,
        window_token=window.output_token,
    )
    root.mkdir(parents=True)
    baseline = root / "activity.parquet"
    reference = root / "activity_size_references.parquet"
    pd.DataFrame({"value": [1.0]}).to_parquet(baseline, index=False)
    pd.DataFrame({"value": [1.0]}).to_parquet(reference, index=False)
    (root / "MANIFEST.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "baseline_kinds": ["activity"],
                "tables": {
                    "activity": {
                        "baseline_sha256": _sha256(baseline),
                        "size_reference_sha256": _sha256(reference),
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def _fake_runtime_validation(
    local_root: Path,
    *,
    window,
    required_kinds,
    **_kwargs,
):
    parameter = (
        local_root
        / "calibration"
        / window.window_id
        / "parameters"
        / "params_frozen.yaml"
    )
    parameter_manifest = parameter.parent / "PARAMETER_MANIFEST.json"
    baseline_manifest = (
        hist_baseline_frozen_root(
            local_root,
            window_token=window.output_token,
        )
        / "MANIFEST.json"
    )
    return {
        "pending_parameter_set_count": 0,
        "required_baseline_kinds": list(required_kinds),
        "parameter_manifest_path": parameter_manifest,
        "parameter_manifest_sha256": _sha256(parameter_manifest),
        "params_frozen_path": parameter,
        "params_frozen_sha256": _sha256(parameter),
        "baseline_manifest_path": baseline_manifest,
        "baseline_manifest_sha256": _sha256(baseline_manifest),
    }


def test_runtime_bundle_reads_committed_source_without_copying_day_buckets(
    tmp_path,
    monkeypatch,
) -> None:
    module = _load_module()
    source_run_id = "formal_source_test"
    source_revision = "c7fecb6102e82efe87c5e203de71fd45931f9732"
    source = tmp_path / "source"
    _write_source(
        source,
        source_run_id=source_run_id,
        source_revision=source_revision,
    )
    source_inventory_before = {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    }
    local_root = tmp_path / "local-runtime"
    runtime_root = tmp_path / "published-runtime"
    target_revision = "a" * 40
    monkeypatch.setattr(module, "git_revision", lambda: target_revision)
    monkeypatch.setattr(module, "_run_parameter_build", _fake_parameter_build)
    monkeypatch.setattr(
        module,
        "_run_hist_observation_build",
        _fake_observation_build,
    )
    monkeypatch.setattr(module, "_run_baseline_build", _fake_baseline_build)
    monkeypatch.setattr(
        module,
        "_validate_runtime_artifacts",
        _fake_runtime_validation,
    )

    manifest = module.prepare_runtime_bundle(
        source_output_root=source,
        source_run_id=source_run_id,
        source_revision=source_revision,
        target_revision=target_revision,
        local_staging_root=local_root,
        runtime_bundle_root=runtime_root,
        study_config=STUDY_CONFIG,
        evaluation_config=EVALUATION_CONFIG,
        registry=REGISTRY,
    )

    assert manifest["status"] == "complete"
    assert manifest["pending_parameter_set_count"] == 0
    assert manifest["copied_source_day_bucket_files"] == 0
    assert manifest["contains_raw_l2_rows"] is False
    assert manifest["source_reference"]["path"] == str(
        source / "anchors" / "raw" / "reference"
    )
    assert {
        row["relative_path"]
        for row in manifest["source_reference"]["artifacts"]
    } == {
        "anchors/raw/reference/manifest.md",
        "anchors/raw/reference/batch_manifest.jsonl",
        "anchors/raw/reference/preflight.parquet",
    }
    assert len(manifest["source_day_manifests"]) == 5
    assert all(
        set(day["selected_component_kinds"])
        == {"calibration_sufficient", "hist_activity_observations"}
        for day in manifest["source_day_manifests"]
    )
    allowed_prefixes = (
        "calibration/open3m_v1/parameters/",
        "hist_baselines/hist_baseline_v1/win_0930_0933/frozen/",
    )
    local_files = {
        path.relative_to(local_root).as_posix()
        for path in local_root.rglob("*")
        if path.is_file()
    }
    assert "RUNTIME_BUNDLE.json" in local_files
    assert all(
        path == "RUNTIME_BUNDLE.json"
        or path.startswith(allowed_prefixes)
        for path in local_files
    )
    assert not any(
        token in path
        for path in local_files
        for token in ("derived_day_buckets", "placebo", "observations")
    )
    published_files = {
        path.relative_to(runtime_root).as_posix()
        for path in runtime_root.rglob("*")
        if path.is_file()
    }
    assert published_files == local_files
    for relative in local_files:
        assert _sha256(local_root / relative) == _sha256(runtime_root / relative)
    assert {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    } == source_inventory_before
