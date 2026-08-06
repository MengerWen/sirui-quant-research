from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pandas as pd
import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intraday_interval_contract import (  # noqa: E402
    BUSINESS_REVISION,
    EVALUATION_ID,
    LABEL_FAMILY_ID,
    SCHEMA_VERSION,
    STUDY_ID,
    WINDOW_ID,
    WINDOW_TOKEN,
    dates_sha256,
    load_intraday_study_identity,
    load_interval_contract,
    sha256_file,
    validate_requested_interval,
)


STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v4.yaml"
)
EVALUATION = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_evaluation_intraday_2026q2_v1.yaml"
)
REGISTRY = (
    REPO_ROOT
    / "PLAN"
    / "factor_preregister_2026q2_intraday_feasibility_v4.yaml"
)
OPEN5M_STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_open5m_2025_2026h1_v1.yaml"
)
OPEN5M_EVALUATION = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
)


def test_open5m_interval_identity_is_config_driven_and_rejects_july():
    identity = load_intraday_study_identity(
        study_config=OPEN5M_STUDY,
        evaluation_config=OPEN5M_EVALUATION,
    )

    assert (
        identity.evaluation_id,
        identity.window_id,
        identity.window_token,
        identity.label_family_id,
    ) == (
        "intraday_open5m_vwap0944_0945_v1",
        "open5m_v1",
        "win_0930_0935",
        "intraday_vwap_0944_0945_from_0935_v1",
    )
    validate_requested_interval(
        identity,
        requested_start="2026-04-01",
        requested_end="2026-04-01",
    )
    validate_requested_interval(
        identity,
        requested_start="2025-01-02",
        requested_end="2026-06-30",
    )
    with pytest.raises(ValueError, match="2026-06-30"):
        validate_requested_interval(
            identity,
            requested_start="2025-01-02",
            requested_end="2026-07-01",
        )


def _write_contract(tmp_path: Path) -> tuple[Path, Path]:
    dates = ["2026-01-05", "2026-01-06"]
    completeness = tmp_path / "completeness.json"
    completeness.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-data-completeness-v1",
                "status": "complete",
                "latest_complete_date": dates[-1],
                "accepted_trading_date_count": len(dates),
                "accepted_trading_dates_sha256": dates_sha256(dates),
            }
        ),
        encoding="utf-8",
    )
    contract = tmp_path / "contract.json"
    contract.write_text(
        json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "status": "accepted",
                "study_id": STUDY_ID,
                "business_revision": BUSINESS_REVISION,
                "requested_start": "2026-01-01",
                "requested_end": "2026-01-06",
                "actual_start": dates[0],
                "actual_end": dates[-1],
                "trading_date_count": len(dates),
                "trading_dates": dates,
                "trading_dates_sha256": dates_sha256(dates),
                "excluded_calendar_dates": [],
                "evaluation_ids": [EVALUATION_ID],
                "factor_window": {
                    "window_id": WINDOW_ID,
                    "window_token": WINDOW_TOKEN,
                },
                "label_family_id": LABEL_FAMILY_ID,
                "base_study_config": {
                    "path": str(STUDY),
                    "sha256": sha256_file(STUDY),
                },
                "evaluation_config": {
                    "path": str(EVALUATION),
                    "sha256": sha256_file(EVALUATION),
                },
                "registry": {
                    "path": str(REGISTRY),
                    "sha256": sha256_file(REGISTRY),
                },
                "data_completeness": {
                    "path": str(completeness),
                    "sha256": sha256_file(completeness),
                },
                "business_semantics_changed": False,
                "parameter_recalibration": False,
                "factor_selection": False,
                "precalibration_period_interpretation": (
                    "retrospective_fixed_parameter_diagnostic_not_out_of_sample"
                ),
            }
        ),
        encoding="utf-8",
    )
    return contract, completeness


def _write_frozen_historical_baseline(
    tmp_path: Path,
    *,
    version_dates: list[str],
) -> Path:
    root = tmp_path / "frozen-historical-baseline"
    root.mkdir()
    activity = root / "activity.parquet"
    activity.write_bytes(b"immutable frozen activity baseline\n")
    manifest = root / "MANIFEST.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": "hist_baseline_v1",
                "status": "complete",
                "strict_prior_day": True,
                "lookup_mode": "calibration_frozen_lookup_v1",
                "bundle_hash": "bundle-sha",
                "tables": {
                    "activity": {
                        "baseline_file": activity.name,
                        "baseline_rows": 3,
                        "baseline_sha256": sha256_file(activity),
                        "version_dates": version_dates,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return manifest


def test_interval_contract_binds_only_dates_and_frozen_artifacts(tmp_path):
    contract, _ = _write_contract(tmp_path)

    payload = load_interval_contract(
        contract,
        study_config=STUDY,
        evaluation_config=EVALUATION,
        registry=REGISTRY,
    )

    assert payload["trading_dates"] == ["2026-01-05", "2026-01-06"]
    assert payload["evaluation_ids"] == [EVALUATION_ID]
    assert payload["business_semantics_changed"] is False
    assert payload["parameter_recalibration"] is False
    assert payload["factor_selection"] is False
    assert payload["sha256"] == sha256_file(contract)


def test_interval_contract_fails_closed_when_completeness_changes(tmp_path):
    contract, completeness = _write_contract(tmp_path)
    completeness.write_text("{}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="data-completeness evidence changed"):
        load_interval_contract(
            contract,
            study_config=STUDY,
            evaluation_config=EVALUATION,
            registry=REGISTRY,
        )


def test_fixed_history_contract_keeps_one_interval_and_excludes_calibration(
    tmp_path,
):
    dates = ["2026-01-05", "2026-03-20", "2026-03-30"]
    complete_dates = [
        "2026-01-05",
        "2026-03-20",
        "2026-03-23",
        "2026-03-24",
        "2026-03-25",
        "2026-03-26",
        "2026-03-27",
        "2026-03-30",
    ]
    calibration_dates = complete_dates[2:7]
    exclusions = [
        {
            "date": day,
            "reason": (
                "calibration_period_excluded_from_"
                "fixed_parameter_historical_evaluation"
            ),
        }
        for day in calibration_dates
    ]
    completeness = tmp_path / "completeness.json"
    completeness.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-data-completeness-v1",
                "status": "complete",
                "latest_complete_date": complete_dates[-1],
                "accepted_trading_date_count": len(complete_dates),
                "accepted_trading_dates_sha256": dates_sha256(complete_dates),
            }
        ),
        encoding="utf-8",
    )
    readiness = tmp_path / "readiness.json"
    readiness.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-panel-readiness-v3",
                "status": "accepted_dates_with_rejections",
                "evaluation_mode": "fixed_parameter_historical",
                "requested_start": "2026-01-05",
                "requested_end": "2026-03-30",
                "actual_start": dates[0],
                "latest_panel_ready_date": dates[-1],
                "accepted_trading_dates": dates,
                "accepted_trading_dates_sha256": dates_sha256(dates),
                "accepted_trading_date_count": len(dates),
                "excluded_trading_dates": exclusions,
                "formal_gate_modified": False,
                "business_semantics_changed": False,
            }
        ),
        encoding="utf-8",
    )
    contract = tmp_path / "contract.json"
    contract.write_text(
        json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "status": "accepted",
                "study_id": STUDY_ID,
                "business_revision": BUSINESS_REVISION,
                "evaluation_mode": "fixed_parameter_historical",
                "requested_start": "2026-01-05",
                "requested_end": "2026-03-30",
                "actual_start": dates[0],
                "actual_end": dates[-1],
                "trading_date_count": len(dates),
                "trading_dates": dates,
                "trading_dates_sha256": dates_sha256(dates),
                "excluded_calendar_dates": [],
                "excluded_trading_dates": exclusions,
                "calibration_exclusion": {
                    "start": "2026-03-23",
                    "end": "2026-03-27",
                },
                "frozen_baseline_replay_through_date": "2026-03-27",
                "evaluation_nature": (
                    "fixed_parameter_historical_evaluation_not_pure_oos"
                ),
                "evaluation_ids": [EVALUATION_ID],
                "factor_window": {
                    "window_id": WINDOW_ID,
                    "window_token": WINDOW_TOKEN,
                },
                "label_family_id": LABEL_FAMILY_ID,
                "base_study_config": {
                    "path": str(STUDY),
                    "sha256": sha256_file(STUDY),
                },
                "evaluation_config": {
                    "path": str(EVALUATION),
                    "sha256": sha256_file(EVALUATION),
                },
                "registry": {
                    "path": str(REGISTRY),
                    "sha256": sha256_file(REGISTRY),
                },
                "data_completeness": {
                    "path": str(completeness),
                    "sha256": sha256_file(completeness),
                    "accepted_trading_date_count": len(complete_dates),
                    "accepted_trading_dates_sha256": dates_sha256(
                        complete_dates
                    ),
                },
                "panel_readiness": {
                    "path": str(readiness),
                    "sha256": sha256_file(readiness),
                },
                "business_semantics_changed": False,
                "parameter_recalibration": False,
                "factor_selection": False,
                "precalibration_period_interpretation": (
                    "retrospective_fixed_parameter_backcast_not_out_of_sample"
                ),
            }
        ),
        encoding="utf-8",
    )

    payload = load_interval_contract(
        contract,
        study_config=STUDY,
        evaluation_config=EVALUATION,
        registry=REGISTRY,
    )

    assert payload["evaluation_mode"] == "fixed_parameter_historical"
    assert payload["requested_start"] == "2026-01-05"
    assert payload["trading_dates"] == dates
    assert set(calibration_dates).isdisjoint(payload["trading_dates"])
    assert payload["parameter_recalibration"] is False
    assert payload["factor_selection"] is False


def _load_script(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(
        f"{name}_interval_test",
        path,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_evaluator_split_revision_proves_business_semantic_path_empty():
    module = _load_script("evaluate_formal_factors")
    # This legacy split-revision proof is frozen to the last compatible
    # open3m control revision.  Later open5m business-source changes are
    # intentionally tested through the same-revision path instead.
    execution = "6a9a06c58bba1a814358bf2ca518fb34c2acc2f3"

    payload = module._business_semantic_provenance(
        business_revision=BUSINESS_REVISION,
        execution_revision=execution,
        checkout_revision=execution,
    )

    assert payload["semantic_diff_status"] == "empty_for_business_path"
    assert payload["algobench_src_diff_empty"] is True
    assert payload["algobench_src_control_only_diff_paths"] == [
        "因子/algobench/src/algobench/formal_quote_tick_daily_validation.py",
        "因子/algobench/src/algobench/formal_quote_tick_evidence.py",
        "因子/algobench/src/algobench/intraday_labels.py",
    ]
    assert payload["intraday_label_input_compatibility"] == {
        "path": "因子/algobench/src/algobench/intraday_labels.py",
        "status": "passed",
        "business_blob": "dac19d66cc85096d40682261b6ccb23b8db99099",
        "execution_blob": "31a46d2c182af788207d0f7595e9a4d17d905756",
    }
    assert payload["factor_lab_diff_scope"] == ["plot_formal_result_bundle"]


def test_calibration_handoff_binds_business_and_execution_revisions(
    monkeypatch,
):
    module = _load_script("import_intraday_calibration_handoff")
    execution_revision = "e" * 40
    monkeypatch.setattr(
        module,
        "git_revision",
        lambda: execution_revision,
    )

    assert (
        module.validate_revision_provenance(
            target_revision=BUSINESS_REVISION,
            execution_revision=execution_revision,
        )
        == execution_revision
    )
    with pytest.raises(
        ValueError,
        match="execution revision must match the current checkout",
    ):
        module.validate_revision_provenance(
            target_revision=BUSINESS_REVISION,
            execution_revision="f" * 40,
        )


def test_interval_runner_passes_split_revision_to_calibration_handoff():
    text = (
        SCRIPTS / "run_intraday_interval_extension_server_task.sh"
    ).read_text(encoding="utf-8")

    assert "import_intraday_interval_runtime_handoff.py" in text
    assert (
        'SOURCE_HANDOFF="$SOURCE_RUNTIME_HANDOFF_ROOT/'
        'CALIBRATION_HANDOFF.json"'
        in text
    )
    assert (
        text.count(
            '--source-output-root "$SOURCE_RUNTIME_HANDOFF_ROOT"'
        )
        == 1
    )
    assert text.count('--source-output-root "$SOURCE_OUTPUT_ROOT"') == 1
    assert '--business-revision "$BUSINESS_REVISION"' in text
    assert '--execution-revision "$EXECUTION_REVISION"' in text
    assert '--l1-validation "$EVIDENCE_ROOT/L1_REFERENCE_VALIDATION.json"' in text
    assert '--l1-guard-pointer "$GUARD_ROOT/l1_reference.manifest_path"' in text
    assert (
        '--reference-latest-complete-date "$REFERENCE_LATEST_END"'
        in text
    )
    assert '--panel-ready-end "$ACTUAL_END"' in text
    assert '--interval-contract "$INTERVAL_CONTRACT"' in text
    assert '--evaluation-config "$EVALUATION_CONFIG"' in text
    assert '--registry "$REGISTRY"' in text
    assert '--frozen-parameters-root "$FROZEN_PARAMETERS_ROOT"' in text
    assert (
        "--frozen-historical-baseline-manifest" in text
    )
    assert '--evaluation-config "$EVALUATION_CONFIG"' in text
    assert "--prior-failed-panel-run-root" in text
    assert "--startup-timeout 300" in text
    assert "BASELINE_STRICT_PRIOR_CUTOFF" not in text
    assert '--evaluation-mode "$EVALUATION_MODE"' in text
    assert '--prior-readiness-evidence "$PRIOR_READINESS_EVIDENCE"' in text


def test_fixed_history_l1_reference_bounds_nontrading_ceiling():
    module = _load_script("run_l1_fetch")
    cfg = SimpleNamespace(
        raw={
            "rqdata": {
                "start_date": "2020-01-01",
                "end_date": "2026-08-02",
            },
            "l1": {
                "start_date": "2020-01-01",
                "end_date": "2026-08-02",
                "adjusted_end_date": "2026-08-02",
                "calendar_market": "cn",
            },
        }
    )

    resolved = module._bound_reference_end_to_latest_trading_day(
        cfg,
        query_runner=lambda _sql: pd.DataFrame(
            {"date": ["2026-07-30", "2026-07-31"]}
        ),
    )

    assert resolved == "2026-07-31"
    assert cfg.raw["rqdata"]["end_date"] == resolved
    assert cfg.raw["l1"]["end_date"] == resolved
    assert cfg.raw["l1"]["adjusted_end_date"] == resolved


def _write_frozen_liquidity(
    root: Path,
    *,
    dates: list[str],
) -> None:
    root.mkdir(parents=True)
    membership = pd.DataFrame(
        {
            "code": ["000001", "000002"],
            "n_valid_dates": [5, 4],
            "turnover_rate_median": [0.1, 0.2],
            "liquidity_group": ["low", "high"],
            "unobservable_reason": [None, None],
            "calibration_start": ["2026-03-23"] * 2,
            "calibration_end": ["2026-03-27"] * 2,
        }
    )
    membership_path = (
        root / "liquidity_group_2026q2_calibweek_v1.parquet"
    )
    membership.to_parquet(membership_path, index=False)
    mapping = pd.MultiIndex.from_product(
        [dates, membership["code"]],
        names=["date", "code"],
    ).to_frame(index=False)
    mapping = mapping.merge(
        membership[
            [
                "code",
                "liquidity_group",
                "turnover_rate_median",
                "n_valid_dates",
                "unobservable_reason",
            ]
        ],
        on="code",
        how="left",
        validate="many_to_one",
    )
    mapping_path = root / "liquidity_group_2026q2_dates_v1.parquet"
    mapping.to_parquet(mapping_path, index=False)
    (root / "MANIFEST.json").write_text(
        json.dumps(
            {
                "schema_version": "liquidity-group-2026q2-calibweek-v1",
                "return_labels_read": False,
                "membership_file": membership_path.name,
                "membership_file_sha256": sha256_file(membership_path),
                "evaluation_mapping_file": mapping_path.name,
                "evaluation_mapping_file_sha256": sha256_file(mapping_path),
                "evaluation_start": dates[0],
                "evaluation_end": dates[-1],
                "group_counts": {
                    "low": 1,
                    "mid": 0,
                    "high": 1,
                    "unobservable": 0,
                },
                "q1": 0.1,
                "q2": 0.2,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def test_interval_runtime_handoff_uses_fresh_reference_and_inherited_runtime(
    tmp_path,
    monkeypatch,
):
    module = _load_script("import_intraday_interval_runtime_handoff")
    execution_revision = "e" * 40
    monkeypatch.setattr(module, "_git_revision", lambda: execution_revision)
    monkeypatch.setattr(
        module,
        "calibration_handoff_evidence",
        lambda *_args, **_kwargs: {"status": "complete"},
    )
    source = tmp_path / "source"
    target = tmp_path / "target"
    runtime = tmp_path / "runtime"
    liquidity = source / "calibration" / "liquidity"
    historical = source / "calibration" / "open3m_v1" / "historical"
    baseline = (
        runtime
        / "hist_baselines"
        / "hist_baseline_v1"
        / WINDOW_TOKEN
        / "frozen"
    )
    reference = target / "anchors" / "raw" / "reference"
    for path in (historical, baseline, reference):
        path.mkdir(parents=True)
    _write_frozen_liquidity(
        liquidity,
        dates=["2026-01-05", "2026-01-06"],
    )
    interval_contract, _ = _write_contract(tmp_path)
    baseline_manifest = baseline / "MANIFEST.json"
    baseline_manifest.write_text("{}\n", encoding="utf-8")
    (runtime / "RUNTIME_BUNDLE.json").write_text(
        json.dumps(
            {
                "baseline_manifest": {
                    "relative_path": baseline_manifest.relative_to(
                        runtime
                    ).as_posix(),
                }
            }
        ),
        encoding="utf-8",
    )
    source_handoff = source / "CALIBRATION_HANDOFF.json"
    source_handoff.write_text(
        json.dumps(
            {
                "schema_version": "intraday_calibration_handoff_v2",
                "imports": {
                    "runtime_bundle": str(runtime),
                    "window_id": WINDOW_ID,
                    "window_token": WINDOW_TOKEN,
                },
                "source": {
                    "run_id": "source-run",
                    "revision": "c" * 40,
                    "output_root": str(source),
                },
                "frozen_parameters_root": str(tmp_path / "frozen"),
                "frozen_parameter_sha256": "d" * 64,
            }
        ),
        encoding="utf-8",
    )
    for name in module.REFERENCE_FILES:
        (reference / name).write_text(f"{name}\n", encoding="utf-8")
    validation = tmp_path / "validation.json"
    validation.write_text(
        json.dumps(
            {
                "passed": True,
                "generation_count": 1,
                "output_root": str(target),
                "reference_root": str(reference),
                "datasets": {
                    name: {
                        "date_max": "2026-07-30",
                        "rows": 1,
                    }
                    for name in (
                        "daily_price",
                        "daily_price_adjusted",
                        "st_status",
                    )
                },
            }
        ),
        encoding="utf-8",
    )
    guard_manifest = tmp_path / "guard.json"
    guard_manifest.write_text(
        json.dumps(
            {
                "argv": ["python", "scripts/run_l1_fetch.py"],
                "git_revision": execution_revision,
                "exit_code": 0,
                "termination_reason": None,
                "guard_error": None,
                "watchdog": {"triggered": False},
            }
        ),
        encoding="utf-8",
    )
    pointer = tmp_path / "guard.manifest_path"
    pointer.write_text(str(guard_manifest), encoding="utf-8")
    try:
        payload = module.build_handoff(
            source_output_root=source,
            target_output_root=target,
            study_config=STUDY,
            business_revision=BUSINESS_REVISION,
            execution_revision=execution_revision,
            l1_validation=validation,
            l1_guard_pointer=pointer,
            reference_latest_complete_date="2026-07-30",
            panel_ready_end="2026-01-06",
            interval_contract=interval_contract,
            evaluation_config=EVALUATION,
            registry=REGISTRY,
        )
    except OSError as exc:
        pytest.skip(f"directory symlinks are unavailable: {exc}")

    assert payload["schema_version"] == (
        "intraday_interval_calibration_handoff_v4"
    )
    assert payload["business_revision"] == BUSINESS_REVISION
    assert payload["execution_revision"] == execution_revision
    assert payload["reference_latest_complete_date"] == "2026-07-30"
    assert payload["panel_ready_end"] == "2026-01-06"
    assert payload["target_reference"]["mode"] == (
        "fresh_interval_reference"
    )
    assert not reference.is_symlink()
    assert (
        target / "RUNTIME_BUNDLE.json"
    ).resolve() == (runtime / "RUNTIME_BUNDLE.json").resolve()
    projection = payload["liquidity_projection"]["evidence"]
    assert projection["parameter_recalibration"] is False
    assert projection["return_labels_read"] is False
    assert projection["source_overlap_rows_identical"] is True
    assert projection["trading_date_count"] == 2
    target_mapping = pd.read_parquet(
        target
        / "calibration"
        / "liquidity"
        / "liquidity_group_2026q2_dates_v1.parquet"
    )
    assert sorted(target_mapping["date"].unique()) == [
        "2026-01-05",
        "2026-01-06",
    ]
    assert len(target_mapping) == 4


def test_interval_liquidity_projection_rejects_source_overlap_change(
    tmp_path,
):
    module = _load_script("import_intraday_interval_runtime_handoff")
    source = tmp_path / "source-liquidity"
    _write_frozen_liquidity(source, dates=["2026-01-05"])
    contract_path, _ = _write_contract(tmp_path)
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    mapping_path = source / "liquidity_group_2026q2_dates_v1.parquet"
    mapping = pd.read_parquet(mapping_path)
    mapping.loc[0, "liquidity_group"] = "mid"
    mapping.to_parquet(mapping_path, index=False)
    source_manifest = json.loads(
        (source / "MANIFEST.json").read_text(encoding="utf-8")
    )
    source_manifest["evaluation_mapping_file_sha256"] = sha256_file(
        mapping_path
    )
    (source / "MANIFEST.json").write_text(
        json.dumps(source_manifest, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="changes source-period rows",
    ):
        module._write_interval_liquidity_projection(
            source_root=source,
            target_root=tmp_path / "target-liquidity",
            interval_contract=contract_path,
            contract=contract,
        )


def test_formal_control_rejects_projected_liquidity_tamper(tmp_path):
    importer = _load_script("import_intraday_interval_runtime_handoff")
    control = _load_script("formal_study_control")
    source = tmp_path / "source-liquidity"
    _write_frozen_liquidity(
        source,
        dates=["2026-01-05", "2026-01-06"],
    )
    contract_path, _ = _write_contract(tmp_path)
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    output_root = tmp_path / "output"
    try:
        projection = importer._write_interval_liquidity_projection(
            source_root=source,
            target_root=output_root / "calibration" / "liquidity",
            interval_contract=contract_path,
            contract=contract,
        )
    except OSError as exc:
        pytest.skip(f"file symlinks are unavailable: {exc}")
    payload = {"liquidity_projection": projection}

    evidence = control._interval_liquidity_projection_evidence(
        root=output_root,
        source_liquidity=source.resolve(),
        payload=payload,
        revision=BUSINESS_REVISION,
    )
    assert evidence["source_overlap_rows_identical"] is True
    target_mapping = (
        output_root
        / "calibration"
        / "liquidity"
        / "liquidity_group_2026q2_dates_v1.parquet"
    )
    frame = pd.read_parquet(target_mapping)
    frame.loc[0, "liquidity_group"] = "mid"
    frame.to_parquet(target_mapping, index=False)

    with pytest.raises(ValueError, match="artifact mismatch"):
        control._interval_liquidity_projection_evidence(
            root=output_root,
            source_liquidity=source.resolve(),
            payload=payload,
            revision=BUSINESS_REVISION,
        )


def test_panel_seed_uses_canonical_nested_availability_paths(tmp_path):
    module = _load_script("import_intraday_interval_panel_seed")

    parquet, manifest = module.availability_paths(
        tmp_path,
        "2026-04-01",
    )

    expected = (
        tmp_path
        / "panel_win0930_0933"
        / "l2_availability"
        / "date=2026-04-01"
    )
    assert parquet == expected / "availability.parquet"
    assert manifest == expected / "availability.manifest.json"


def test_quote_tick_audit_identifies_only_unresolved_zero_limits():
    module = _load_script("audit_intraday_interval_quote_ticks")
    bars = pd.DataFrame(
        {
            "date": ["2026-01-05"] * 3,
            "code": ["1", "2", "3"],
            "limit_up": [0.0, 0.0, 10.0],
            "limit_down": [0.0, 1.0, 9.0],
        }
    )

    observed = module.unresolved_exemption_identities(
        bars,
        target_date="2026-01-05",
        exemption_reasons={
            ("2026-01-05", "000002"): "ipo_first_five_days",
        },
    )

    assert observed == [
        {
            "date": "2026-01-05",
            "code": "000001",
            "zero_columns": "limit_up,limit_down",
        }
    ]


def test_fixed_history_quote_audit_skips_proven_daily_bar_failures(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_quote_ticks")
    dates = ["2026-07-16", "2026-07-17", "2026-07-31"]
    prior = tmp_path / "prior-readiness.json"
    prior.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-panel-readiness-v3",
                "status": "accepted_dates_with_rejections",
                "formal_gate_modified": False,
                "business_semantics_changed": False,
                "excluded_trading_dates": [
                    {
                        "date": "2026-07-17",
                        "reason": (
                            "formal_panel_target_daily_bar_universe_mismatch"
                        ),
                        "unresolved_missing": ["002898"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda _path: object())
    monkeypatch.setattr(
        module,
        "load_formal_dates",
        lambda _cfg, **_kwargs: dates,
    )
    monkeypatch.setattr(
        module,
        "load_formal_universe",
        lambda _cfg, selected: pd.DataFrame(
            {"date": selected, "code": ["002898"] * len(selected)}
        ),
    )

    def fake_build(_universe, selected, **_kwargs):
        captured["dates"] = tuple(selected)
        return {day: {"status": "passed"} for day in selected}

    monkeypatch.setattr(
        module.quote_evidence,
        "build_formal_quote_tick_daily_validations",
        fake_build,
    )

    payload = module.audit(
        config=tmp_path / "config.yaml",
        start=dates[0],
        end=dates[-1],
        prior_readiness_evidence=prior,
        query_runner=lambda _sql: pd.DataFrame(
            {
                "order_book_id": ["002898", "002898"],
                "date": ["2026-07-16", "2026-07-31"],
            }
        ),
    )

    assert captured["dates"] == ("2026-07-16", "2026-07-31")
    assert payload["date_count"] == 3
    assert payload["audited_trading_date_count"] == 2
    assert payload["skipped_data_failure_dates"] == [
        {
            "date": "2026-07-17",
            "reason": "formal_panel_target_daily_bar_universe_mismatch",
            "missing": ["002898"],
            "resolved_missing": [],
            "unresolved_missing": ["002898"],
            "extra": [],
        }
    ]


def test_fixed_history_quote_audit_discovers_new_daily_bar_failure(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_quote_ticks")
    dates = ["2026-07-30", "2026-07-31"]
    captured = {}
    monkeypatch.setattr(module, "load_config", lambda _path: object())
    monkeypatch.setattr(
        module,
        "load_formal_dates",
        lambda _cfg, **_kwargs: dates,
    )
    monkeypatch.setattr(
        module,
        "load_formal_universe",
        lambda _cfg, selected: pd.DataFrame(
            {
                "date": selected,
                "code": ["002898"] * len(selected),
            }
        ),
    )

    def fake_build(_universe, selected, **kwargs):
        captured["dates"] = tuple(selected)
        assert kwargs["query_runner"]("ignored").equals(
            pd.DataFrame(
                {
                    "order_book_id": ["002898"],
                    "date": ["2026-07-30"],
                }
            )
        )
        return {day: {"status": "passed"} for day in selected}

    monkeypatch.setattr(
        module.quote_evidence,
        "build_formal_quote_tick_daily_validations",
        fake_build,
    )

    payload = module.audit(
        config=tmp_path / "config.yaml",
        start=dates[0],
        end=dates[-1],
        query_runner=lambda _sql: pd.DataFrame(
            {
                "order_book_id": ["002898"],
                "date": ["2026-07-30"],
            }
        ),
    )

    assert captured["dates"] == ("2026-07-30",)
    assert payload["audited_trading_date_count"] == 1
    assert payload["skipped_data_failure_dates"] == [
        {
            "date": "2026-07-31",
            "reason": "formal_panel_target_daily_bar_universe_mismatch",
            "missing": ["002898"],
            "resolved_missing": [],
            "unresolved_missing": ["002898"],
            "extra": [],
        }
    ]


def test_stock_day_absence_audit_requires_three_empty_raw_tables(tmp_path):
    module = _load_script("audit_intraday_stock_day_absences")
    quote = tmp_path / "quote.json"
    quote.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-quote-tick-audit-v1",
                "status": "diagnostic_failures_observed",
                "start": "2026-07-16",
                "end": "2026-07-31",
                "skipped_data_failure_dates": [
                    {
                        "date": "2026-07-17",
                        "reason": (
                            "formal_panel_target_daily_bar_universe_mismatch"
                        ),
                        "missing": ["002898"],
                        "resolved_missing": [],
                        "unresolved_missing": ["002898"],
                        "extra": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def empty_counter(day, code, table):
        assert (day, code) == ("2026-07-17", "002898")
        return {
            "row_count": 0,
            "query_sha256": hashlib.sha256(table.encode()).hexdigest(),
        }

    payload = module.audit(
        quote_audit=quote,
        requested_start="2026-07-16",
        requested_end="2026-07-31",
        business_revision=BUSINESS_REVISION,
        execution_revision="e" * 40,
        raw_row_counter=empty_counter,
    )

    assert payload["status"] == "complete"
    assert payload["identity_count"] == 1
    assert payload["identities"] == [
        {
            "date": "2026-07-17",
            "code": "002898",
            "reason": "suspended_no_l1_events",
            "raw_l2": {
                table: {
                    "row_count": 0,
                    "query_sha256": hashlib.sha256(table.encode()).hexdigest(),
                }
                for table in ("order", "trade", "cancel")
            },
        }
    ]
    assert len(payload["identities_sha256"]) == 64

    with pytest.raises(ValueError, match="raw L2 rows are present"):
        module.audit(
            quote_audit=quote,
            requested_start="2026-07-16",
            requested_end="2026-07-31",
            business_revision=BUSINESS_REVISION,
            execution_revision="e" * 40,
            raw_row_counter=lambda _day, _code, table: {
                "row_count": int(table == "trade"),
                "query_sha256": "a" * 64,
            },
        )


def test_fixed_history_readiness_promotes_proven_stock_day_absence(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_panel_readiness")
    absence_module = _load_script("audit_intraday_stock_day_absences")
    config = tmp_path / "config.yaml"
    config.write_text("test: true\n", encoding="utf-8")
    baseline = _write_frozen_historical_baseline(
        tmp_path,
        version_dates=["2026-01-02"],
    )
    quote = tmp_path / "quote.json"
    quote.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-quote-tick-audit-v1",
                "status": "diagnostic_failures_observed",
                "start": "2026-07-16",
                "end": "2026-07-17",
                "date_count": 2,
                "failed_date_count": 0,
                "failed_dates": {},
                "formal_gate_modified": False,
                "catalog_modified": False,
                "skipped_data_failure_dates": [
                    {
                        "date": "2026-07-17",
                        "reason": (
                            "formal_panel_target_daily_bar_universe_mismatch"
                        ),
                        "missing": ["002898"],
                        "resolved_missing": [],
                        "unresolved_missing": ["002898"],
                        "extra": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    absence = tmp_path / "absence.json"
    absence.write_text(
        json.dumps(
            absence_module.audit(
                quote_audit=quote,
                requested_start="2026-07-16",
                requested_end="2026-07-17",
                business_revision=BUSINESS_REVISION,
                execution_revision="e" * 40,
                raw_row_counter=lambda *_args: {
                    "row_count": 0,
                    "query_sha256": "a" * 64,
                },
            )
        ),
        encoding="utf-8",
    )
    dates = ("2026-07-16", "2026-07-17")
    prior_readiness = tmp_path / "prior-readiness.json"
    prior_readiness.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-panel-readiness-v3",
                "status": "accepted_dates_with_rejections",
                "requested_start": dates[0],
                "requested_end": dates[-1],
                "accepted_trading_dates": [dates[0]],
                "accepted_trading_dates_sha256": dates_sha256([dates[0]]),
                "accepted_trading_date_count": 1,
                "excluded_trading_dates": [
                    {
                        "date": dates[-1],
                        "reason": (
                            "formal_panel_target_daily_bar_universe_mismatch"
                        ),
                        "missing": ["002898"],
                        "resolved_missing": [],
                        "unresolved_missing": ["002898"],
                        "extra": [],
                    }
                ],
                "formal_gate_modified": False,
                "business_semantics_changed": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(module, "load_config", lambda _: object())
    monkeypatch.setattr(
        module, "load_formal_dates", lambda *_args, **_kwargs: dates
    )
    monkeypatch.setattr(
        module,
        "load_formal_universe",
        lambda *_args, **_kwargs: pd.DataFrame(
            {
                "date": [*dates],
                "code": ["002898", "002898"],
                "de_listed_date": ["", ""],
            }
        ),
    )

    payload = module.audit(
        config=config,
        requested_start=dates[0],
        requested_end=dates[-1],
        accepted_end=dates[-1],
        accepted_quote_audit=quote,
        stock_day_absence_evidence=absence,
        business_revision=BUSINESS_REVISION,
        execution_revision="e" * 40,
        frozen_historical_baseline_manifest=baseline,
        evaluation_mode="fixed_parameter_historical",
        prior_readiness_evidence=prior_readiness,
        query_runner=lambda _sql: pd.DataFrame(
            {"order_book_id": ["002898"], "date": ["2026-07-16"]}
        ),
    )

    assert payload["latest_panel_ready_date"] == "2026-07-17"
    assert payload["accepted_trading_dates"] == list(dates)
    assert payload["excluded_trading_dates"] == []
    assert payload["accepted_stock_day_absences"]["identity_count"] == 1
    assert payload["accepted_stock_day_absences"]["identities"] == [
        {
            "date": "2026-07-17",
            "code": "002898",
            "reason": "suspended_no_l1_events",
        }
    ]


def test_panel_readiness_binds_accepted_prefix_and_rejected_tail(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_panel_readiness")
    config = tmp_path / "config.yaml"
    config.write_text("test: true\n", encoding="utf-8")
    baseline = _write_frozen_historical_baseline(
        tmp_path,
        version_dates=["2026-01-02"],
    )
    quote = tmp_path / "quote.json"
    quote.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-quote-tick-audit-v1",
                "status": "passed",
                "start": "2026-01-05",
                "end": "2026-01-06",
                "date_count": 2,
                "failed_date_count": 0,
                "formal_gate_modified": False,
                "catalog_modified": False,
            }
        ),
        encoding="utf-8",
    )
    dates = ("2026-01-05", "2026-01-06", "2026-01-07")
    monkeypatch.setattr(module, "load_config", lambda _: object())
    monkeypatch.setattr(module, "load_formal_dates", lambda *_args, **_kwargs: dates)
    monkeypatch.setattr(
        module,
        "load_formal_universe",
        lambda *_args, **_kwargs: pd.DataFrame(
            {
                "date": ["2026-01-07"],
                "code": ["002898"],
                "de_listed_date": [""],
            }
        ),
    )

    payload = module.audit(
        config=config,
        requested_start="2026-01-01",
        requested_end="2026-01-07",
        accepted_end="2026-01-06",
        accepted_quote_audit=quote,
        frozen_historical_baseline_manifest=baseline,
        query_runner=lambda _sql: pd.DataFrame(
            {"order_book_id": ["000001"], "date": ["2026-01-07"]}
        ),
    )

    assert payload["latest_panel_ready_date"] == "2026-01-06"
    assert payload["excluded_trading_date_count"] == 1
    assert payload["excluded_trading_dates"][0]["unresolved_missing"] == [
        "002898"
    ]
    assert payload["formal_gate_modified"] is False
    assert payload["business_semantics_changed"] is False


def test_panel_readiness_excludes_unresolved_internal_quote_date(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_panel_readiness")
    config = tmp_path / "config.yaml"
    config.write_text("test: true\n", encoding="utf-8")
    baseline = _write_frozen_historical_baseline(
        tmp_path,
        version_dates=["2026-01-02"],
    )
    quote = tmp_path / "quote.json"
    quote.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-quote-tick-audit-v1",
                "status": "diagnostic_failures_observed",
                "start": "2026-01-05",
                "end": "2026-01-07",
                "date_count": 3,
                "failed_date_count": 1,
                "failed_dates": {
                    "2026-01-06": {
                        "failures": ["exemption_unresolved"],
                        "exemption_unresolved_count": 1,
                        "unresolved_identities": [
                            {
                                "date": "2026-01-06",
                                "code": "300391",
                                "zero_columns": "limit_up,limit_down",
                            }
                        ],
                    }
                },
                "formal_gate_modified": False,
                "catalog_modified": False,
            }
        ),
        encoding="utf-8",
    )
    dates = (
        "2026-01-05",
        "2026-01-06",
        "2026-01-07",
        "2026-01-08",
    )
    monkeypatch.setattr(module, "load_config", lambda _: object())
    monkeypatch.setattr(
        module, "load_formal_dates", lambda *_args, **_kwargs: dates
    )
    monkeypatch.setattr(
        module,
        "load_formal_universe",
        lambda *_args, **_kwargs: pd.DataFrame(
            {
                "date": ["2026-01-08"],
                "code": ["002898"],
                "de_listed_date": [""],
            }
        ),
    )

    payload = module.audit(
        config=config,
        requested_start="2026-01-01",
        requested_end="2026-01-08",
        accepted_end="2026-01-07",
        accepted_quote_audit=quote,
        frozen_historical_baseline_manifest=baseline,
        query_runner=lambda _sql: pd.DataFrame(
            columns=["order_book_id", "date"]
        ),
    )

    assert payload["accepted_trading_dates"] == [
        "2026-01-05",
        "2026-01-07",
    ]
    assert [row["date"] for row in payload["excluded_trading_dates"]] == [
        "2026-01-06",
        "2026-01-08",
    ]


def test_panel_readiness_excludes_non_exemption_quote_validation_failure(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_panel_readiness")
    config = tmp_path / "config.yaml"
    config.write_text("test: true\n", encoding="utf-8")
    baseline = _write_frozen_historical_baseline(
        tmp_path,
        version_dates=["2026-01-02"],
    )
    quote = tmp_path / "quote.json"
    quote.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-quote-tick-audit-v1",
                "status": "diagnostic_failures_observed",
                "start": "2026-01-05",
                "end": "2026-01-07",
                "date_count": 3,
                "failed_date_count": 1,
                "failed_dates": {
                    "2026-01-06": {
                        "failures": ["coarser_tick_suspicion"],
                        "exemption_unresolved_count": 0,
                        "unresolved_identities": [],
                    }
                },
                "formal_gate_modified": False,
                "catalog_modified": False,
            }
        ),
        encoding="utf-8",
    )
    dates = ("2026-01-05", "2026-01-06", "2026-01-07")
    monkeypatch.setattr(module, "load_config", lambda _: object())
    monkeypatch.setattr(
        module, "load_formal_dates", lambda *_args, **_kwargs: dates
    )
    monkeypatch.setattr(
        module,
        "load_formal_universe",
        lambda *_args, **_kwargs: pd.DataFrame(
            {
                "date": [*dates],
                "code": ["000001"] * len(dates),
                "de_listed_date": [""] * len(dates),
            }
        ),
    )

    payload = module.audit(
        config=config,
        requested_start=dates[0],
        requested_end=dates[-1],
        accepted_end=dates[-1],
        accepted_quote_audit=quote,
        frozen_historical_baseline_manifest=baseline,
        evaluation_mode=module.FIXED_HISTORY_EVALUATION_MODE,
        query_runner=lambda _sql: pd.DataFrame(
            {
                "order_book_id": ["000001"] * len(dates),
                "date": [*dates],
            }
        ),
    )

    assert payload["accepted_trading_dates"] == [dates[0], dates[-1]]
    assert payload["excluded_trading_dates"] == [
        {
            "date": "2026-01-06",
            "reason": "formal_panel_quote_tick_validation_failure",
            "failures": ["coarser_tick_suspicion"],
            "exemption_unresolved_count": 0,
            "unresolved_identities": [],
        }
    ]


def test_panel_readiness_excludes_noncausal_frozen_baseline_dates(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_panel_readiness")
    config = tmp_path / "config.yaml"
    config.write_text("test: true\n", encoding="utf-8")
    baseline = _write_frozen_historical_baseline(
        tmp_path,
        version_dates=["2026-01-05", "2026-01-06"],
    )
    quote = tmp_path / "quote.json"
    quote.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-quote-tick-audit-v1",
                "status": "passed",
                "start": "2026-01-05",
                "end": "2026-01-07",
                "date_count": 3,
                "failed_date_count": 0,
                "formal_gate_modified": False,
                "catalog_modified": False,
            }
        ),
        encoding="utf-8",
    )
    dates = (
        "2026-01-05",
        "2026-01-06",
        "2026-01-07",
        "2026-01-08",
    )
    monkeypatch.setattr(module, "load_config", lambda _: object())
    monkeypatch.setattr(
        module, "load_formal_dates", lambda *_args, **_kwargs: dates
    )
    monkeypatch.setattr(
        module,
        "load_formal_universe",
        lambda *_args, **_kwargs: pd.DataFrame(
            {
                "date": ["2026-01-08"],
                "code": ["002898"],
                "de_listed_date": [""],
            }
        ),
    )

    payload = module.audit(
        config=config,
        requested_start="2026-01-01",
        requested_end="2026-01-08",
        accepted_end="2026-01-07",
        accepted_quote_audit=quote,
        frozen_historical_baseline_manifest=baseline,
        query_runner=lambda _sql: pd.DataFrame(
            columns=["order_book_id", "date"]
        ),
    )

    assert payload["schema_version"] == (
        "intraday-interval-panel-readiness-v3"
    )
    assert payload["actual_start"] == "2026-01-07"
    assert payload["accepted_trading_dates"] == ["2026-01-07"]
    assert [
        (row["date"], row["reason"])
        for row in payload["excluded_trading_dates"]
    ] == [
        (
            "2026-01-05",
            "frozen_historical_baseline_not_strictly_prior",
        ),
        (
            "2026-01-06",
            "frozen_historical_baseline_not_strictly_prior",
        ),
        (
            "2026-01-08",
            "formal_panel_target_daily_bar_universe_mismatch",
        ),
    ]
    assert payload["frozen_historical_baseline"]["activity"][
        "strict_prior_cutoff"
    ] == "2026-01-06"
    assert payload["frozen_historical_baseline"]["manifest"][
        "sha256"
    ] == sha256_file(baseline)


def test_panel_readiness_rejects_changed_frozen_baseline_file(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_panel_readiness")
    baseline = _write_frozen_historical_baseline(
        tmp_path,
        version_dates=["2026-01-02"],
    )
    (baseline.parent / "activity.parquet").write_bytes(b"changed\n")

    with pytest.raises(
        ValueError,
        match="frozen historical-baseline activity file changed",
    ):
        module._load_frozen_historical_baseline(baseline)


def _write_prior_failed_panel_run(
    tmp_path: Path,
    *,
    failure_day: str = "2026-01-06",
    failure_code: str = "300462",
) -> Path:
    run = tmp_path / "prior-panel-run"
    output = run / "algobench"
    continuation = run / "continuations" / run.name
    guards = continuation / "guards"
    logs = continuation / "logs"
    reports = output / "reports" / "guard"
    scheduler = (
        output
        / "formal_multiwindow"
        / "formal_multiwindow_runner_v2"
        / "scheduler"
    )
    for path in (guards, logs, reports, scheduler):
        path.mkdir(parents=True, exist_ok=True)
    (continuation / ".interval-run-owned").write_text(
        run.name + "\n",
        encoding="utf-8",
    )
    (continuation / "INTERVAL_CONTRACT.json").write_text(
        '{"status":"accepted"}\n',
        encoding="utf-8",
    )
    (continuation / "INTRADAY_INTERVAL_RESUME_RESULT.json").write_text(
        json.dumps(
            {
                "schema_version": (
                    "intraday-formal-interval-resume-result-v1"
                ),
                "status": "failed",
                "partial_artifacts_preserved": True,
            }
        ),
        encoding="utf-8",
    )
    log = logs / "panel_labels.log"
    log.write_text(
        (
            "[scheduler][consumer_failed] "
            f"date={failure_day} code={failure_code} "
            "consumer=intraday_label_"
            "intraday_vwap_0944_0945_from_0933_v1 "
            "pid=123 exception=AttributeError: "
            "Can only use .dt accessor with datetimelike values\n"
            "formal-multiwindow dates=3 windows=1 "
            "processed=1 skipped=1 failed=1\n"
            f"FAILED {failure_day}\n"
        ),
        encoding="utf-8",
    )
    guard = reports / "interval_panel_labels_deadbeef.json"
    guard.write_text(
        json.dumps(
            {
                "name": "interval_panel_labels_deadbeef",
                "git_revision": "e" * 40,
                "argv": [
                    "python",
                    "-u",
                    "scripts/run_formal_panel.py",
                    "--start",
                    "2026-01-05",
                    "--end",
                    "2026-01-07",
                    "--interval-contract",
                    str(continuation / "INTERVAL_CONTRACT.json"),
                    "--evaluation-id",
                    EVALUATION_ID,
                    "--output-root",
                    str(output),
                    "--build-labels",
                    "--resume",
                ],
                "exit_code": 1,
                "termination_reason": "command_nonzero_exit",
                "guard_error": None,
                "killed_by_guard": False,
                "memory_max": "100G",
                "watchdog": {"triggered": False},
                "scope": {
                    "events_delta": {"oom": 0, "oom_kill": 0}
                },
                "parent_slice": {
                    "events_delta": {"oom": 0, "oom_kill": 0}
                },
                "resource_usage": {"swap_peak_bytes": 0},
            }
        ),
        encoding="utf-8",
    )
    (guards / "panel_labels.manifest_path").write_text(
        str(guard) + "\n",
        encoding="utf-8",
    )
    (
        scheduler
        / "scheduler_2026-01-05_2026-01-07.failures.jsonl"
    ).write_text(
        json.dumps(
            {
                "schema_version": "consumer-failure-event-v1",
                "date": failure_day,
                "code": failure_code,
                "consumer": f"intraday_label_{LABEL_FAMILY_ID}",
                "exception_type": "AttributeError",
                "exception_message": (
                    "Can only use .dt accessor with datetimelike values"
                ),
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return run


def test_panel_readiness_excludes_verified_empty_label_input(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_panel_readiness")
    config = tmp_path / "config.yaml"
    config.write_text("test: true\n", encoding="utf-8")
    baseline = _write_frozen_historical_baseline(
        tmp_path,
        version_dates=["2026-01-02"],
    )
    quote = tmp_path / "quote.json"
    quote.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-quote-tick-audit-v1",
                "status": "passed",
                "start": "2026-01-05",
                "end": "2026-01-07",
                "date_count": 3,
                "failed_date_count": 0,
                "formal_gate_modified": False,
                "catalog_modified": False,
            }
        ),
        encoding="utf-8",
    )
    prior = _write_prior_failed_panel_run(tmp_path)
    dates = (
        "2026-01-05",
        "2026-01-06",
        "2026-01-07",
        "2026-01-08",
    )
    monkeypatch.setattr(module, "load_config", lambda _: object())
    monkeypatch.setattr(
        module, "load_formal_dates", lambda *_args, **_kwargs: dates
    )
    monkeypatch.setattr(
        module,
        "load_formal_universe",
        lambda *_args, **_kwargs: pd.DataFrame(
            {
                "date": ["2026-01-08"],
                "code": ["002898"],
                "de_listed_date": [""],
            }
        ),
    )

    payload = module.audit(
        config=config,
        requested_start="2026-01-01",
        requested_end="2026-01-08",
        accepted_end="2026-01-07",
        accepted_quote_audit=quote,
        frozen_historical_baseline_manifest=baseline,
        evaluation_config=EVALUATION,
        prior_failed_panel_run_root=prior,
        query_runner=lambda _sql: pd.DataFrame(
            columns=["order_book_id", "date"]
        ),
        label_trade_query_runner=lambda *_args: 0,
    )

    assert payload["accepted_trading_dates"] == [
        "2026-01-05",
        "2026-01-07",
    ]
    excluded = payload["excluded_trading_dates"]
    assert excluded[0] == {
        "date": "2026-01-06",
        "reason": "intraday_label_trade_input_absent",
        "code": "300462",
        "label_family_id": LABEL_FAMILY_ID,
        "trade_rows": 0,
        "query_data_time_intervals": [
            {
                "start_inclusive": None,
                "end_exclusive": "2026-01-06 09:33:00",
            },
            {
                "start_inclusive": "2026-01-06 09:44:00",
                "end_exclusive": "2026-01-06 09:45:00",
            },
        ],
        "business_label_code_modified": False,
    }
    retry = payload["prior_failed_panel_retry"]
    assert retry["summary"]["failed_date"] == "2026-01-06"
    assert retry["label_input_audit"] == excluded[0]
    assert retry["resource_failure"] is False
    assert retry["watchdog_triggered"] is False


def test_panel_readiness_rejects_nonempty_trade_retry_explanation(
    tmp_path,
    monkeypatch,
):
    module = _load_script("audit_intraday_interval_panel_readiness")
    config = tmp_path / "config.yaml"
    config.write_text("test: true\n", encoding="utf-8")
    baseline = _write_frozen_historical_baseline(
        tmp_path,
        version_dates=["2026-01-02"],
    )
    quote = tmp_path / "quote.json"
    quote.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-quote-tick-audit-v1",
                "status": "passed",
                "start": "2026-01-05",
                "end": "2026-01-07",
                "date_count": 3,
                "failed_date_count": 0,
                "formal_gate_modified": False,
                "catalog_modified": False,
            }
        ),
        encoding="utf-8",
    )
    prior = _write_prior_failed_panel_run(tmp_path)
    monkeypatch.setattr(module, "load_config", lambda _: object())
    monkeypatch.setattr(
        module,
        "load_formal_dates",
        lambda *_args, **_kwargs: (
            "2026-01-05",
            "2026-01-06",
            "2026-01-07",
            "2026-01-08",
        ),
    )

    with pytest.raises(
        ValueError,
        match="not explained by absent trade input",
    ):
        module.audit(
            config=config,
            requested_start="2026-01-01",
            requested_end="2026-01-08",
            accepted_end="2026-01-07",
            accepted_quote_audit=quote,
            frozen_historical_baseline_manifest=baseline,
            evaluation_config=EVALUATION,
            prior_failed_panel_run_root=prior,
            label_trade_query_runner=lambda *_args: 1,
        )


def test_retry_seed_reuses_only_contract_accepted_complete_days(
    tmp_path,
    monkeypatch,
):
    module = _load_script("import_intraday_interval_panel_seed")
    run = tmp_path / "prior"
    source = run / "algobench"
    primary = tmp_path / "primary"
    primary.mkdir()
    dates = ["2026-07-13", "2026-07-15"]
    family = "intraday_vwap_0944_0945_from_0933_v1"
    for day in dates:
        panel = source / "panel_win0930_0933" / "shards"
        availability = (
            source
            / "panel_win0930_0933"
            / "l2_availability"
            / f"date={day}"
        )
        labels = source / "intraday_labels" / family / "shards"
        for path in (panel, availability, labels):
            path.mkdir(parents=True, exist_ok=True)
        panel_path = panel / f"date={day}.parquet"
        panel_path.write_bytes(f"panel {day}\n".encode())
        (panel / f"date={day}.telemetry.json").write_text(
            json.dumps(
                {
                    "status": "success",
                    "date": day,
                    "panel_parquet_sha256": sha256_file(panel_path),
                }
            ),
            encoding="utf-8",
        )
        availability_path = availability / "availability.parquet"
        availability_path.write_bytes(f"availability {day}\n".encode())
        (availability / "availability.manifest.json").write_text(
            json.dumps(
                {
                    "status": "success",
                    "parquet_sha256": sha256_file(availability_path),
                }
            ),
            encoding="utf-8",
        )
        label_path = labels / f"date={day}.parquet"
        label_path.write_bytes(f"label {day}\n".encode())
        (labels / f"date={day}.manifest.json").write_text(
            json.dumps(
                {
                    "status": "success",
                    "parquet_sha256": sha256_file(label_path),
                }
            ),
            encoding="utf-8",
        )
    declarations = {}
    evidence_root = run / "evidence"
    evidence_root.mkdir()
    for name in (
        "failed_result",
        "interval_contract",
        "panel_log",
        "guard_pointer",
        "guard_manifest",
        "scheduler_failures",
    ):
        path = evidence_root / f"{name}.txt"
        path.write_text(name + "\n", encoding="utf-8")
        declarations[name] = {
            "path": str(path),
            "sha256": sha256_file(path),
        }
    label_audit = {
        "date": "2026-07-14",
        "reason": "intraday_label_trade_input_absent",
        "code": "300462",
        "label_family_id": family,
        "trade_rows": 0,
        "business_label_code_modified": False,
    }
    provenance = {
        "run_id": run.name,
        "run_root": str(run.resolve()),
        "output_root": str(source.resolve()),
        "continuation_root": str(
            (run / "continuations" / run.name).resolve()
        ),
        **declarations,
        "summary": {"failed": 1},
        "label_input_audit": label_audit,
        "resource_failure": False,
        "watchdog_triggered": False,
    }
    contract = {
        "trading_dates": dates,
        "excluded_trading_dates": [label_audit],
        "sha256": "a" * 64,
        "panel_readiness": {
            "payload": {"prior_failed_panel_retry": provenance}
        },
    }
    monkeypatch.setattr(
        module,
        "load_formal_study",
        lambda _path: SimpleNamespace(
            evaluation_config=EVALUATION,
            registry=REGISTRY,
        ),
    )
    monkeypatch.setattr(
        module,
        "load_interval_contract",
        lambda *_args, **_kwargs: contract,
    )
    contract_path = tmp_path / "contract.json"
    contract_path.write_text("{}\n", encoding="utf-8")

    try:
        payload = module.import_seed(
            source_output_root=primary,
            target_output_root=tmp_path / "target",
            study_config=STUDY,
            interval_contract=contract_path,
            business_revision=BUSINESS_REVISION,
            prior_failed_panel_run_root=run,
        )
    except OSError as exc:
        pytest.skip(f"file symlinks are unavailable: {exc}")

    assert payload["seed_mode"] == (
        "verified_failed_panel_complete_days"
    )
    assert payload["reused_dates"] == dates
    assert payload["reused_date_count"] == 2
    assert payload["prior_failed_panel_retry"] == provenance
    assert all(
        Path(entry["files"]["panel"]["target_path"]).is_symlink()
        for entry in payload["artifacts"]
    )


def test_completed_interval_seed_binds_final_result_and_manifests(tmp_path):
    module = _load_script("import_intraday_interval_panel_seed")
    run = (tmp_path / "completed-run").resolve()
    source = run / "algobench"
    continuation = run / "continuations" / run.name
    evaluation_path = (
        source
        / "evaluations"
        / f"evaluation={EVALUATION_ID}"
        / "manifest.json"
    )
    panel_path = source / "INTERVAL_PANEL_MANIFEST.json"
    formal_path = source / "FORMAL_STUDY_RESULT.json"
    final_path = continuation / "INTRADAY_INTERVAL_RESUME_RESULT.json"
    for path in (
        evaluation_path.parent,
        panel_path.parent,
        continuation,
    ):
        path.mkdir(parents=True, exist_ok=True)
    dates = ("2026-07-15", "2026-07-16")
    evaluation = {
        "business_revision": BUSINESS_REVISION,
        "date_range": {"observed_days": list(dates)},
    }
    evaluation_path.write_text(json.dumps(evaluation), encoding="utf-8")
    panel_path.write_text(
        json.dumps(
            {
                "status": "complete",
                "dates": list(dates),
                "date_count": len(dates),
                "factor_count": 165,
            }
        ),
        encoding="utf-8",
    )
    formal_path.write_text(
        json.dumps(
            {
                "status": "complete",
                "business_revision": BUSINESS_REVISION,
                "validations": {"evaluation_dates": list(dates)},
            }
        ),
        encoding="utf-8",
    )
    final_path.write_text(
        json.dumps(
            {
                "status": "complete",
                "business_revision": BUSINESS_REVISION,
                "output_root": str(source),
                "interval_contract": {
                    "actual_end": dates[-1],
                    "trading_date_count": len(dates),
                },
                "panel": {
                    "path": str(panel_path),
                    "sha256": sha256_file(panel_path),
                },
                "evaluation": {
                    "path": str(evaluation_path),
                    "sha256": sha256_file(evaluation_path),
                },
                "formal_result": {
                    "path": str(formal_path),
                    "sha256": sha256_file(formal_path),
                },
            }
        ),
        encoding="utf-8",
    )

    payload = module._validated_completed_interval_source(
        source=source,
        evaluation_path=evaluation_path,
        evaluation=evaluation,
        source_dates=dates,
        contract={"trading_dates": [*dates, "2026-07-17"]},
        business_revision=BUSINESS_REVISION,
    )

    assert payload["run_id"] == run.name
    assert payload["source_end"] == "2026-07-16"
    assert payload["source_date_count"] == 2
    assert set(payload["artifacts"]) == {
        "final_result",
        "panel_manifest",
        "formal_result",
        "evaluation_manifest",
    }


def test_monthly_report_keeps_explicit_excluded_months():
    module = _load_script("build_intraday_interval_report")
    rows = module._monthly_factor_rows(
        record_id="factor_001",
        daily=pd.DataFrame(
            {
                "date": ["2026-03-30", "2026-03-31"],
                "rank_ic": [0.1, -0.05],
                "n": [100, 90],
            }
        ),
        expected_months=["2026-01", "2026-02", "2026-03"],
        exclusions=[
            {
                "date": "2026-01-05",
                "reason": (
                    "frozen_historical_baseline_not_strictly_prior"
                ),
            },
            {
                "date": "2026-02-02",
                "reason": (
                    "frozen_historical_baseline_not_strictly_prior"
                ),
            },
        ],
    )

    assert [row["month"] for row in rows] == [
        "2026-01",
        "2026-02",
        "2026-03",
    ]
    assert rows[0]["availability_state"] == (
        "excluded_by_interval_contract"
    )
    assert rows[0]["trading_days"] == 0
    assert pd.isna(rows[0]["mean_rank_ic"])
    assert rows[2]["availability_state"] == "evaluated"
    assert rows[2]["valid_stock_days"] == 190
    assert rows[2]["mean_rank_ic"] == pytest.approx(0.025)


def test_interval_contract_binds_panel_readiness_evidence(tmp_path):
    dates = ["2026-01-05", "2026-01-06"]
    excluded = [
        {
            "date": "2026-01-07",
            "reason": "formal_panel_target_daily_bar_universe_mismatch",
            "missing": ["002898"],
            "resolved_missing": [],
            "unresolved_missing": ["002898"],
            "extra": [],
        }
    ]
    completeness = tmp_path / "completeness.json"
    completeness.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-data-completeness-v1",
                "status": "complete",
                "latest_complete_date": dates[-1],
                "accepted_trading_date_count": len(dates),
                "accepted_trading_dates_sha256": dates_sha256(dates),
            }
        ),
        encoding="utf-8",
    )
    readiness = tmp_path / "readiness.json"
    readiness.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-panel-readiness-v3",
                "status": "accepted_dates_with_rejections",
                "requested_start": "2026-01-01",
                "requested_end": "2026-01-07",
                "actual_start": dates[0],
                "latest_panel_ready_date": dates[-1],
                "accepted_trading_dates": dates,
                "accepted_trading_dates_sha256": dates_sha256(dates),
                "accepted_trading_date_count": len(dates),
                "data_complete_prefix_date_count": len(dates),
                "data_complete_prefix_dates_sha256": dates_sha256(dates),
                "excluded_trading_dates": excluded,
                "formal_gate_modified": False,
                "business_semantics_changed": False,
            }
        ),
        encoding="utf-8",
    )
    contract = tmp_path / "contract.json"
    contract.write_text(
        json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "status": "accepted",
                "study_id": STUDY_ID,
                "business_revision": BUSINESS_REVISION,
                "requested_start": "2026-01-01",
                "requested_end": "2026-01-07",
                "actual_start": dates[0],
                "actual_end": dates[-1],
                "trading_date_count": len(dates),
                "trading_dates": dates,
                "trading_dates_sha256": dates_sha256(dates),
                "excluded_calendar_dates": [],
                "excluded_trading_dates": excluded,
                "evaluation_ids": [EVALUATION_ID],
                "factor_window": {
                    "window_id": WINDOW_ID,
                    "window_token": WINDOW_TOKEN,
                },
                "label_family_id": LABEL_FAMILY_ID,
                "base_study_config": {
                    "path": str(STUDY),
                    "sha256": sha256_file(STUDY),
                },
                "evaluation_config": {
                    "path": str(EVALUATION),
                    "sha256": sha256_file(EVALUATION),
                },
                "registry": {
                    "path": str(REGISTRY),
                    "sha256": sha256_file(REGISTRY),
                },
                "data_completeness": {
                    "path": str(completeness),
                    "sha256": sha256_file(completeness),
                },
                "panel_readiness": {
                    "path": str(readiness),
                    "sha256": sha256_file(readiness),
                },
                "business_semantics_changed": False,
                "parameter_recalibration": False,
                "factor_selection": False,
                "precalibration_period_interpretation": (
                    "retrospective_fixed_parameter_diagnostic_not_out_of_sample"
                ),
            }
        ),
        encoding="utf-8",
    )

    payload = load_interval_contract(
        contract,
        study_config=STUDY,
        evaluation_config=EVALUATION,
        registry=REGISTRY,
    )
    assert payload["panel_readiness"]["payload"][
        "excluded_trading_dates"
    ] == excluded

    readiness.write_text("{}\n", encoding="utf-8")
    with pytest.raises(
        ValueError, match="panel-readiness evidence changed"
    ):
        load_interval_contract(
            contract,
            study_config=STUDY,
            evaluation_config=EVALUATION,
            registry=REGISTRY,
        )


def _guard_manifest(path: Path, revision: str, argv: list[str]) -> Path:
    manifest = path.with_suffix(".json")
    manifest.write_text(
        json.dumps(
            {
                "name": path.stem,
                "git_revision": revision,
                "argv": argv,
                "exit_code": 0,
                "termination_reason": None,
                "guard_error": None,
                "memory_max": "100G",
                "scope_memory_peak_bytes": 123,
                "watchdog": {"enabled": True, "triggered": False},
                "scope": {"events_delta": {"max": 0, "oom": 0, "oom_kill": 0}},
                "parent_slice": {"events_delta": {"oom_kill": 0}},
            }
        ),
        encoding="utf-8",
    )
    path.write_text(str(manifest), encoding="utf-8")
    return manifest


def test_interval_stage_evidence_requires_true_distinct_commands(tmp_path):
    control = _load_script("formal_study_control")
    revision = control.git_revision()
    run = tmp_path / "run"
    root = tmp_path / "output"
    guards = run / "guards"
    guards.mkdir(parents=True)
    root.mkdir()
    commands = {
        "l1_reference": ["python", "scripts/run_l1_fetch.py"],
        "data_completeness_requested": [
            "python",
            "scripts/audit_intraday_interval_completeness.py",
            "--requested-start",
            "2026-01-05",
            "--requested-end",
            "2026-08-02",
            "--json-output",
            str(run / "data_completeness_requested.output.json"),
        ],
        "data_completeness_accepted": [
            "python",
            "scripts/audit_intraday_interval_completeness.py",
            "--requested-start",
            "2026-01-05",
            "--requested-end",
            "2026-07-31",
            "--json-output",
            str(run / "data_completeness_accepted.output.json"),
        ],
        "quote_tick_audit": [
            "python",
            "scripts/audit_intraday_interval_quote_ticks.py",
            "--start",
            "2026-01-05",
            "--end",
            "2026-07-31",
            "--json-output",
            str(run / "quote_tick_audit.output.json"),
        ],
        "stock_day_absence_audit": [
            "python",
            "scripts/audit_intraday_stock_day_absences.py",
            "--quote-audit",
            str(run / "quote_tick_audit.output.json"),
            "--requested-start",
            "2026-01-05",
            "--requested-end",
            "2026-07-31",
            "--business-revision",
            BUSINESS_REVISION,
            "--execution-revision",
            revision,
            "--json-output",
            str(run / "stock_day_absence_audit.output.json"),
        ],
        "panel_readiness": [
            "python",
            "scripts/audit_intraday_interval_panel_readiness.py",
            "--requested-start",
            "2026-01-05",
            "--requested-end",
            "2026-07-31",
            "--accepted-end",
            "2026-07-31",
            "--stock-day-absence-evidence",
            str(run / "stock_day_absence_audit.output.json"),
            "--business-revision",
            BUSINESS_REVISION,
            "--execution-revision",
            revision,
            "--frozen-historical-baseline-manifest",
            "baseline.json",
            "--json-output",
            str(run / "panel_readiness.output.json"),
        ],
        "calibration_handoff": [
            "python",
            "scripts/import_intraday_interval_runtime_handoff.py",
        ],
        "panel_seed_import": [
            "python",
            "scripts/import_intraday_interval_panel_seed.py",
        ],
        "panel_labels": [
            "python",
            "scripts/run_formal_panel.py",
            "--start",
            "2026-01-05",
            "--end",
            "2026-07-31",
            "--interval-contract",
            "contract.json",
            "--build-labels",
            "--evaluation-id",
            EVALUATION_ID,
        ],
        "factor_evaluation": [
            "python",
            "scripts/evaluate_formal_factors.py",
            "--start",
            "2026-01-05",
            "--end",
            "2026-07-31",
            "--business-revision",
            BUSINESS_REVISION,
        ],
        "interval_report": [
            "python",
            "scripts/build_intraday_interval_report.py",
            "--interval-contract",
            "contract.json",
        ],
        "output_validation": [
            "python",
            "scripts/validate_intraday_study_outputs.py",
            "--execution-revision",
            revision,
            "--interval-contract",
            "contract.json",
        ],
        "notebooks": [
            "python",
            "scripts/build_formal_notebooks.py",
            "--execute",
            "--registry",
            "PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml",
            "--evaluation-config",
            "因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml",
        ],
    }
    declarations = {}
    for stage, argv in commands.items():
        pointer = guards / f"{stage}.manifest_path"
        manifest = _guard_manifest(pointer, revision, argv)
        output = run / f"{stage}.output.json"
        output_payload = {"status": "complete"}
        if stage in {
            "data_completeness_requested",
            "data_completeness_accepted",
        }:
            output_payload.update(
                {
                    "requested_start": "2026-01-05",
                    "requested_end": (
                        "2026-08-02"
                        if stage == "data_completeness_requested"
                        else "2026-07-31"
                    ),
                    "latest_complete_date": "2026-07-31",
                }
            )
        elif stage == "quote_tick_audit":
            output_payload.update(
                {"start": "2026-01-05", "end": "2026-07-31"}
            )
        elif stage == "stock_day_absence_audit":
            output_payload.update(
                {
                    "schema_version": (
                        "intraday-stock-day-absence-evidence-v1"
                    ),
                    "business_revision": BUSINESS_REVISION,
                    "execution_revision": revision,
                    "requested_start": "2026-01-05",
                    "requested_end": "2026-07-31",
                    "quote_audit": {
                        "path": str(run / "quote_tick_audit.output.json")
                    },
                    "identity_count": 1,
                    "identities_sha256": "b" * 64,
                }
            )
        elif stage == "panel_readiness":
            output_payload.update(
                {
                    "requested_start": "2026-01-05",
                    "requested_end": "2026-07-31",
                    "latest_panel_ready_date": "2026-07-31",
                }
            )
        output.write_text(
            json.dumps(output_payload) + "\n", encoding="utf-8"
        )
        declarations[stage] = {
            "guard_pointer": str(pointer),
            "guard_pointer_sha256": hashlib.sha256(pointer.read_bytes()).hexdigest(),
            "guard_manifest": str(manifest),
            "guard_manifest_sha256": hashlib.sha256(
                manifest.read_bytes()
            ).hexdigest(),
            "output_manifest": {
                "path": str(output),
                "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "bytes": output.stat().st_size,
            },
        }
    evidence = run / "stage-evidence.json"
    evidence.write_text(
        json.dumps(
            {
                "schema_version": "formal-intraday-interval-stage-evidence-v1",
                "status": "complete",
                "business_revision": BUSINESS_REVISION,
                "execution_revision": revision,
                "continuation_root": str(run),
                "output_root": str(root),
                "interval_contract_sha256": "a" * 64,
                "stages": declarations,
            }
        ),
        encoding="utf-8",
    )
    absence_output = run / "stock_day_absence_audit.output.json"
    absence_binding = {
        "path": str(absence_output.resolve()),
        "sha256": hashlib.sha256(absence_output.read_bytes()).hexdigest(),
        "identity_count": 1,
        "identities_sha256": "b" * 64,
    }
    interval = {
        "sha256": "a" * 64,
        "actual_start": "2026-01-05",
        "actual_end": "2026-07-31",
        "requested_end": "2026-07-31",
        "requested_start": "2026-01-05",
        "stock_day_absence_evidence": absence_binding,
    }
    result = control._interval_guard_evidence(
        evidence,
        run_dir=run,
        output_root=root,
        business_revision=BUSINESS_REVISION,
        revision_provenance={"execution_revision": revision},
        interval=interval,
    )
    assert result["resource_usage"]["guard_execution_count"] == len(commands)

    bad = json.loads(evidence.read_text(encoding="utf-8"))
    bad["stages"]["factor_evaluation"]["guard_pointer"] = bad["stages"][
        "l1_reference"
    ]["guard_pointer"]
    bad["stages"]["factor_evaluation"]["guard_pointer_sha256"] = bad["stages"][
        "l1_reference"
    ]["guard_pointer_sha256"]
    bad["stages"]["factor_evaluation"]["guard_manifest"] = bad["stages"][
        "l1_reference"
    ]["guard_manifest"]
    bad["stages"]["factor_evaluation"]["guard_manifest_sha256"] = bad["stages"][
        "l1_reference"
    ]["guard_manifest_sha256"]
    evidence.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="argv mismatch"):
        control._interval_guard_evidence(
            evidence,
            run_dir=run,
            output_root=root,
            business_revision=BUSINESS_REVISION,
            revision_provenance={"execution_revision": revision},
            interval=interval,
        )

    control_revision = "c" * 40
    split = json.loads(
        json.dumps(
            {
                "schema_version": (
                    "formal-intraday-interval-stage-evidence-v1"
                ),
                "status": "complete",
                "business_revision": BUSINESS_REVISION,
                "execution_revision": revision,
                "control_revision": control_revision,
                "continuation_root": str(run),
                "output_root": str(root),
                "interval_contract_sha256": "a" * 64,
                "stages": declarations,
            }
        )
    )
    for stage in ("output_validation", "notebooks"):
        declaration = split["stages"][stage]
        manifest_path = Path(declaration["guard_manifest"])
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["git_revision"] = control_revision
        if stage == "output_validation":
            manifest["argv"].extend(
                ["--control-revision", control_revision]
            )
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        declaration["guard_manifest_sha256"] = hashlib.sha256(
            manifest_path.read_bytes()
        ).hexdigest()
    evidence.write_text(json.dumps(split), encoding="utf-8")
    split_result = control._interval_guard_evidence(
        evidence,
        run_dir=run,
        output_root=root,
        business_revision=BUSINESS_REVISION,
        revision_provenance={
            "execution_revision": revision,
            "control_revision": control_revision,
        },
        interval=interval,
    )
    observed = {
        value["stage"]: value["git_revision"]
        for value in split_result["execution_observability"][
            "current_stage_evidence"
        ]
    }
    assert observed["factor_evaluation"] == revision
    assert observed["output_validation"] == control_revision
    assert observed["notebooks"] == control_revision
