from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest


REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "import_intraday_interval_panel_seed.py"
BUSINESS = "a429f9f99b2e5a1475ea39d9529f64003461b423"
SOURCE_REVISION = "405cfc8c08a96b544e43badf3b5aec1ea1237bf3"
TARGET_REVISION = "425ae552d814dd58cc29a3d2129b12513da990ff"


def _module():
    spec = importlib.util.spec_from_file_location("panel_recovery", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _prefix() -> tuple[str, ...]:
    return tuple(
        sorted(
            [f"2025-prefix-{value:03d}" for value in range(232)]
            + ["2025-11-26"]
        )
    )


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def _write_day(root: Path, day: str) -> dict[str, Path]:
    module = _module()
    paths = module._day_paths(root, day)
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
    expected = ["000001", "000002"]
    available = ["000001"]
    no_evidence = ["000002"]
    formal_columns = ["factor_1__win_0930_0933"]
    pd.DataFrame(
        {
            "date": [day, day],
            "code": expected,
            formal_columns[0]: [1.0, float("nan")],
        }
    ).to_parquet(paths["panel"], index=False)
    pd.DataFrame(
        {
            "code": available,
            "date": [day],
            "provider": ["DorisL2"],
            "schema_version": ["formal_l2_availability_v1"],
        }
    ).to_parquet(paths["availability"], index=False)
    label_spec = "350a7e18f0ef104b06af469b96022d51e9a2305850526e79106e262ac874090a"
    pd.DataFrame(
        {
            "code": expected,
            "date": [day, day],
            "label_schema_version": ["v1", "v1"],
            "label_spec_hash": [label_spec, label_spec],
            "code_revision": ["a" * 64, "a" * 64],
            "anchor_price": [1.0, float("nan")],
            "return_bps": [2.0, float("nan")],
        }
    ).to_parquet(paths["label"], index=False)
    telemetry = {key: "stable" for key in module.PANEL_FINGERPRINT_FIELDS}
    telemetry.update(
        {
            "date": day,
            "phase": "evaluation",
            "schema_version": "formal_panel_runner_v3",
            "status": "success",
            "factor_window_id": "open3m_v1",
            "factor_window_token": "win_0930_0933",
            "factor_window_spec_hash": "1" * 64,
            "frozen_gate_bundle_hash": "2" * 64,
            "candidate_gate_config_hash": "3" * 64,
            "engine_config_hash": module.PRECALIBRATION_ENGINE_CONFIG_HASH,
            "registry_hash": "5" * 64,
            "rendered_catalog_hash": "6" * 64,
            "expected_codes": expected,
            "expected_codes_hash": module._codes_hash(expected),
            "available_codes": available,
            "available_codes_hash": module._codes_hash(available),
            "no_evidence_codes": no_evidence,
            "no_evidence_codes_hash": module._codes_hash(no_evidence),
            "formal_columns": formal_columns,
            "formal_columns_hash": module._codes_hash(formal_columns),
            "output_rows": 2,
            "panel_parquet_sha256": module._sha256(paths["panel"]),
            "availability_parquet_sha256": module._sha256(paths["availability"]),
            "multi_window_execution": {
                "schema_version": "formal_multiwindow_runner_v2",
                "evaluation_ids": [module.EVALUATION_ID],
                "evaluation_config_hash": "7" * 64,
            },
        }
    )
    telemetry["fingerprint"] = module._canonical_sha256(
        {key: telemetry.get(key) for key in module.PANEL_FINGERPRINT_FIELDS}
    )
    _write_json(paths["panel_telemetry"], telemetry)
    _write_json(
        paths["availability_manifest"],
        {
            "schema_version": "formal_l2_availability_v1",
            "status": "success",
            "date": day,
            "parquet_sha256": module._sha256(paths["availability"]),
            "candidate_code_count": 2,
            "candidate_codes_hash": module._codes_hash(expected),
            "available_code_count": 1,
            "available_codes_hash": module._codes_hash(available),
            "no_evidence_code_count": 1,
            "no_evidence_codes_hash": module._codes_hash(no_evidence),
        },
    )
    manifest = {key: "stable" for key in module.LABEL_FINGERPRINT_FIELDS}
    manifest.update(
        {
            "date": day,
            "schema_version": "intraday-vwap-d1-0933-0944-0945-v1",
            "status": "success",
            "label_family_id": module.LABEL_FAMILY_ID,
            "factor_window_id": "open3m_v1",
            "label_spec_hash": label_spec,
            "code_revision": "a" * 64,
            "expected_codes": expected,
            "expected_code_count": 2,
            "expected_codes_hash": module._codes_hash(expected),
            "output_rows": 2,
            "parquet_sha256": module._sha256(paths["label"]),
            "price_columns": ["anchor_price"],
            "return_columns": ["return_bps"],
        }
    )
    manifest["fingerprint"] = module._canonical_sha256(
        {key: manifest.get(key) for key in module.LABEL_FINGERPRINT_FIELDS}
    )
    _write_json(paths["label_manifest"], manifest)
    return paths


def test_recovery_contract_accepts_exactly_232_days():
    module = _module()
    prefix = _prefix()
    recovery = module.validate_recovery_date_contract(
        prefix_dates=prefix,
        artifact_dates=[day for day in prefix if day != "2025-11-26"],
    )
    assert len(recovery) == 232
    assert "2025-11-26" not in recovery


@pytest.mark.parametrize("mutation", ["missing", "extra"])
def test_recovery_contract_rejects_missing_or_extra_dates(mutation):
    module = _module()
    prefix = _prefix()
    dates = [day for day in prefix if day != "2025-11-26"]
    dates = dates[1:] if mutation == "missing" else [*dates, "2025-extra"]
    with pytest.raises(ValueError, match="extra or missing"):
        module.validate_recovery_date_contract(
            prefix_dates=prefix, artifact_dates=dates
        )


def test_recovery_day_validates_all_six_artifacts(tmp_path):
    module = _module()
    root = tmp_path / "durable" / "algobench"
    _write_day(root, "2025-01-02")
    files, compatibility = module._validate_day_artifacts(
        source_root=root,
        day="2025-01-02",
        require_regular_source=True,
    )
    assert set(files) == {
        "panel", "panel_telemetry", "availability",
        "availability_manifest", "label", "label_manifest",
    }
    assert all(value["sha256"] for value in files.values())
    assert compatibility["frozen_parameter_bundle_hash"] == "2" * 64


def test_fixed_history_engine_hash_is_bound_to_exact_replay_segment():
    module = _module()
    contract = {
        "calibration_exclusion": {
            "start": "2026-03-23",
            "end": "2026-03-27",
        },
        "frozen_baseline_replay_through_date": "2026-03-27",
    }
    pre = module.validate_fixed_history_engine_config_hash(
        day="2025-11-26",
        observed_hash=module.PRECALIBRATION_ENGINE_CONFIG_HASH,
        contract=contract,
    )
    post = module.validate_fixed_history_engine_config_hash(
        day="2026-04-01",
        observed_hash=module.POSTCALIBRATION_ENGINE_CONFIG_HASH,
        contract=contract,
    )
    assert pre["frozen_calibration_replay_through_date"] == "2026-03-27"
    assert post["frozen_calibration_replay_through_date"] == ""
    with pytest.raises(ValueError, match="engine config hash mismatch"):
        module.validate_fixed_history_engine_config_hash(
            day="2026-04-01",
            observed_hash=module.PRECALIBRATION_ENGINE_CONFIG_HASH,
            contract=contract,
        )


def test_recovery_suffix_count_preserves_131_and_reports_unified_363():
    module = _module()
    payload = {
        "source_seed_date_count": 131,
        "recovery_seed_date_count": 232,
        "reused_date_count": 363,
    }
    module._apply_suffix_provenance(
        payload,
        suffix={
            "source_position": "suffix",
            "reused_date_count": 131,
        },
        recovery_dates=("2025-01-02",),
    )
    assert payload["source_suffix_reused_date_count"] == 131
    assert payload["reused_date_count"] == 363


def _accepted_label_implementation(module, tmp_path, monkeypatch):
    root = tmp_path / "accepted-source"
    path = root / "algobench" / "intraday_labels.py"
    path.parent.mkdir(parents=True)
    path.write_bytes(subprocess.check_output(
        ["git", "cat-file", "blob", module.EXECUTION_COMPATIBILITY_BLOB], cwd=REPO))
    assert module._git_blob_sha1(path) == module.EXECUTION_COMPATIBILITY_BLOB
    monkeypatch.setattr(module, "SRC", root)
    monkeypatch.setattr(module, "intraday_label_code_revision", lambda: module.EXECUTION_LABEL_CODE_REVISION)


def test_label_resume_contract_binds_363_legacy_dates_to_current_patch(tmp_path, monkeypatch):
    module = _module()
    _accepted_label_implementation(module, tmp_path, monkeypatch)
    source = tuple(f"2026-source-{value:03d}" for value in range(131))
    recovery = tuple(f"2025-recovery-{value:03d}" for value in range(232))
    contract = module._build_label_resume_compatibility_contract(
        target_execution_revision=TARGET_REVISION,
        source_dates=source,
        recovery_dates=recovery,
        compatibility={
            "label_code_revision": module.BUSINESS_LABEL_CODE_REVISION,
        },
    )
    assert contract["compatible_date_count"] == 363
    assert contract["source_seed_date_count"] == 131
    assert contract["recovery_seed_date_count"] == 232
    assert contract["legacy_label_code_revision"] != contract[
        "target_label_code_revision"
    ]
    with pytest.raises(ValueError, match="identity mismatch"):
        module._build_label_resume_compatibility_contract(
            target_execution_revision=TARGET_REVISION,
            source_dates=source,
            recovery_dates=recovery,
            compatibility={"label_code_revision": "0" * 64},
        )


def test_label_resume_guard_accepts_only_manifest_bound_legacy_fingerprint(
    tmp_path, monkeypatch,
):
    module = _module()
    _accepted_label_implementation(module, tmp_path, monkeypatch)
    day = "2025-01-02"
    source_dates = tuple(f"2026-source-{value:03d}" for value in range(131))
    recovery_dates = (day,) + tuple(
        f"2025-recovery-{value:03d}" for value in range(231)
    )
    reused = tuple(sorted((*source_dates, *recovery_dates)))
    contract = module._build_label_resume_compatibility_contract(
        target_execution_revision=TARGET_REVISION,
        source_dates=source_dates,
        recovery_dates=recovery_dates,
        compatibility={
            "label_code_revision": module.BUSINESS_LABEL_CODE_REVISION,
        },
    )
    source_root = tmp_path / "immutable" / "algobench"
    target_root = tmp_path / "target" / "algobench"
    source_label = source_root / "label.parquet"
    source_manifest = source_root / "label.manifest.json"
    source_label.parent.mkdir(parents=True)
    source_label.write_bytes(b"immutable legacy label\n")
    expected = {
        "date": day,
        "label_family_id": module.LABEL_FAMILY_ID,
        "factor_window_id": "open3m_v1",
        "schema_version": "intraday-vwap-d1-0933-0944-0945-v1",
        "label_spec_hash": "3" * 64,
        "code_revision": module.EXECUTION_LABEL_CODE_REVISION,
        "expected_codes_hash": "4" * 64,
        "expected_code_count": 2,
        "query_data_time_upper_bound": f"{day} 09:45:00",
    }
    expected["fingerprint"] = module._canonical_sha256(expected)
    legacy_payload = {
        **expected,
        "code_revision": module.BUSINESS_LABEL_CODE_REVISION,
    }
    legacy_payload.pop("fingerprint")
    legacy_fingerprint = module._canonical_sha256(legacy_payload)
    _write_json(
        source_manifest,
        {
            **legacy_payload,
            "fingerprint": legacy_fingerprint,
            "output_rows": 2,
        },
    )
    paths = module._day_paths(target_root, day)
    paths["label"].parent.mkdir(parents=True)
    try:
        paths["label"].symlink_to(source_label)
        paths["label_manifest"].symlink_to(source_manifest)
    except OSError as exc:
        pytest.skip(f"file symlinks are unavailable: {exc}")

    def declaration(source_path: Path, target_path: Path) -> dict[str, object]:
        return {
            "source_path": str(source_path),
            "source_sha256": module._sha256(source_path),
            "source_bytes": source_path.stat().st_size,
            "target_path": str(target_path),
            "target_is_symlink": True,
            "target_sha256": module._sha256(source_path),
            "target_bytes": source_path.stat().st_size,
        }

    artifacts = []
    for value in reused:
        files = (
            {
                "label": declaration(source_label, paths["label"]),
                "label_manifest": declaration(
                    source_manifest, paths["label_manifest"]
                ),
            }
            if value == day
            else {
                "label": {"target_path": str(target_root / value / "label")},
                "label_manifest": {
                    "target_path": str(target_root / value / "manifest")
                },
            }
        )
        artifacts.append(
            {
                "date": value,
                "source_root": str(source_root),
                "files": files,
            }
        )
    seed_path = tmp_path / "PANEL_SEED_IMPORT.json"
    _write_json(
        seed_path,
        {
            "schema_version": module.SCHEMA_VERSION,
            "status": "complete",
            "target_output_root": str(target_root),
            "target_execution_revision": TARGET_REVISION,
            "reused_date_count": 363,
            "reused_dates": list(reused),
            "source_seed_dates": list(source_dates),
            "recovery_seed_dates": list(recovery_dates),
            "label_resume_compatibility_contract": contract,
            "artifacts": artifacts,
        },
    )
    observed_legacy = []

    def original(
        shard,
        manifest_path,
        *,
        expected,
        expected_rows,
        spec,
    ):
        observed_legacy.append(expected)
        return (
            expected["code_revision"]
            == module.BUSINESS_LABEL_CODE_REVISION
            and expected["fingerprint"] == legacy_fingerprint
            and expected_rows == 2
        )

    label_module = SimpleNamespace(
        intraday_label_code_revision=(
            lambda: module.EXECUTION_LABEL_CODE_REVISION
        ),
        _completed_shard_matches=original,
    )
    guard = module.SeededLabelResumeCompatibilityGuard(
        seed_manifest=seed_path,
        target_output_root=target_root,
        label_module=label_module,
    )
    guard.install()
    try:
        assert label_module._completed_shard_matches(
            paths["label"],
            paths["label_manifest"],
            expected=expected,
            expected_rows=2,
            spec=object(),
        )
        changed = {**expected, "expected_code_count": 3}
        changed["fingerprint"] = module._canonical_sha256(
            {key: changed[key] for key in module.LABEL_FINGERPRINT_FIELDS}
        )
        with pytest.raises(ValueError, match="differs beyond code revision"):
            label_module._completed_shard_matches(
                paths["label"],
                paths["label_manifest"],
                expected=changed,
                expected_rows=2,
                spec=object(),
            )
    finally:
        label_module._completed_shard_matches = guard._original
    assert len(observed_legacy) == 1
    assert guard.accepted_dates == {day}


def test_recovery_rejects_changed_shard_hash(tmp_path):
    module = _module()
    root = tmp_path / "durable" / "algobench"
    paths = _write_day(root, "2025-01-02")
    with paths["panel"].open("ab") as handle:
        handle.write(b"changed")
    with pytest.raises((ValueError, OSError)):
        module._validate_day_artifacts(
            source_root=root,
            day="2025-01-02",
            require_regular_source=True,
        )


def test_recovery_rejects_label_panel_manifest_mismatch(tmp_path):
    module = _module()
    root = tmp_path / "durable" / "algobench"
    paths = _write_day(root, "2025-01-02")
    manifest = json.loads(paths["label_manifest"].read_text(encoding="utf-8"))
    manifest["expected_codes"] = ["000001"]
    _write_json(paths["label_manifest"], manifest)
    with pytest.raises(ValueError, match="label manifest"):
        module._validate_day_artifacts(
            source_root=root,
            day="2025-01-02",
            require_regular_source=True,
        )


def test_recovery_failure_ledger_rejects_more_than_one_event(tmp_path):
    module = _module()
    event = {**module.EXPECTED_FAILURE, "schema_version": "consumer-failure-event-v1"}
    ledger = tmp_path / "failures.jsonl"
    ledger.write_text(
        json.dumps(event) + "\n" + json.dumps(event) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="single approved failure"):
        module._validate_failure_ledger(ledger)


def test_scheduler_contract_binds_the_exact_failed_consumer(tmp_path):
    module = _module()
    prefix = _prefix()
    scheduler = tmp_path / "scheduler.jsonl"
    records = [
        {"record_type": "run"},
        *(
            {
                "record_type": "date",
                "date": day,
                "status": "failed" if day == "2025-11-26" else "done",
            }
            for day in prefix
        ),
        {
            "record_type": "task",
            "date": "2025-11-26",
            "code": "000909",
            "consumer": (
                "intraday_label_"
                "intraday_vwap_0944_0945_from_0933_v1"
            ),
            "status": "failed",
        },
    ]
    scheduler.write_text(
        "".join(json.dumps(record) + "\n" for record in records),
        encoding="utf-8",
    )
    evidence = module._validate_scheduler_ledger(
        scheduler,
        prefix_dates=prefix,
        recovery_dates=[day for day in prefix if day != "2025-11-26"],
    )
    assert evidence["date_status_counts"] == {"done": 232, "failed": 1}
    assert evidence["failed_tasks"][0]["consumer"].startswith(
        "intraday_label_"
    )


def test_recovery_rejects_overlapping_and_hot_scratch_roots(tmp_path):
    module = _module()
    source = tmp_path / "source"
    with pytest.raises(ValueError, match="overlap"):
        module._validate_root_policy(
            recovery_run_root=source,
            target_output_root=source / "target",
            require_durable_source=False,
        )
    with pytest.raises(ValueError, match="hot scratch"):
        module._validate_root_policy(
            recovery_run_root=Path("/home/wenjie/hdd-store/scratch/failed"),
            target_output_root=Path("/home/wenjie/hdd-store/outputs/new"),
            require_durable_source=True,
        )


@pytest.mark.parametrize(
    "business,source,target",
    [
        ("b" * 40, SOURCE_REVISION, TARGET_REVISION),
        (BUSINESS, "c" * 40, TARGET_REVISION),
        (BUSINESS, SOURCE_REVISION, SOURCE_REVISION),
    ],
)
def test_recovery_rejects_revision_contract_mismatch(business, source, target):
    module = _module()
    with pytest.raises(ValueError, match="revision|cross-revision"):
        module.validate_recovery_revision_contract(
            business_revision=business,
            source_execution_revision=source,
            target_execution_revision=target,
        )


def test_resume_integration_is_131_plus_232_plus_one_without_l2_recompute(
    tmp_path,
):
    module = _module()
    prefix = _prefix()
    recovery = tuple(day for day in prefix if day != "2025-11-26")
    source = tuple(f"2026-source-{value:03d}" for value in range(131))
    target = tmp_path / "target"
    immutable = tmp_path / "immutable.bin"
    immutable.write_bytes(b"immutable\n")
    for day in (*recovery, *source):
        for path in module._day_paths(target, day).values():
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                path.symlink_to(immutable)
            except OSError as exc:
                pytest.skip(f"file symlinks are unavailable: {exc}")
    for path in module._day_paths(target, "2025-11-26").values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"newly computed\n")
    publication = module.validate_published_recovery_resume(
        target_output_root=target,
        prefix_dates=prefix,
        source_dates=source,
        recovery_dates=recovery,
        newly_processed_dates=("2025-11-26",),
    )
    counts = module.validate_panel_resume_summary(
        summary=(
            "formal-fixed-history dates=364 segments=2 windows=1 "
            "processed=1 skipped=363 failed=0"
        ),
        prefix_dates=prefix,
        source_dates=source,
        recovery_dates=recovery,
        newly_processed_dates=("2025-11-26",),
        processed_dates=publication["processed_dates"],
        skipped_dates=publication["skipped_dates"],
    )
    availability, _ = module.availability_paths(target, recovery[0])
    assert availability.is_symlink()
    assert counts["processed"] == 1
    assert counts["skipped"] == 363
    assert counts["failed"] == 0
    assert counts["unified_total_date_count"] == 364


def test_completed_source_links_require_its_bound_backing_manifest(tmp_path):
    module = _module()
    source = tmp_path / "completed" / "algobench"
    backing = tmp_path / "backing" / "algobench"
    continuation = tmp_path / "completed" / "continuations" / "completed"
    day = "2026-01-05"
    files = {}
    for name, logical in module._day_paths(source, day).items():
        actual = module._day_paths(backing, day)[name]
        actual.parent.mkdir(parents=True, exist_ok=True)
        actual.write_bytes(f"{day} {name}\n".encode())
        logical.parent.mkdir(parents=True, exist_ok=True)
        try:
            logical.symlink_to(actual)
        except OSError as exc:
            pytest.skip(f"file symlinks are unavailable: {exc}")
        files[name] = {
            "source_path": str(actual.resolve()),
            "source_sha256": module._sha256(actual),
            "source_bytes": actual.stat().st_size,
            "target_path": str(logical),
            "target_is_symlink": True,
        }
    _write_json(
        continuation / "PANEL_SEED_IMPORT.json",
        {
            "schema_version": "intraday-interval-panel-seed-import-v1",
            "status": "complete",
            "business_revision": BUSINESS,
            "source_output_root": str(backing.resolve()),
            "source_artifacts_immutable": True,
            "reused_date_count": 1,
            "reused_dates": [day],
            "artifacts": [{"date": day, "files": files}],
        },
    )
    roots, provenance = module._validated_completed_source_backing_roots(
        source=source.resolve(),
        continuation=continuation.resolve(),
        source_dates=(day,),
        business_revision=BUSINESS,
        require_durable_source=False,
    )
    assert roots == (source.resolve(), backing.resolve())
    assert provenance["lineage_depth"] == 1
    assert provenance["levels"][0]["backing_date_count"] == 1
    files["panel"]["source_sha256"] = "0" * 64
    _write_json(
        continuation / "PANEL_SEED_IMPORT.json",
        {
            "schema_version": "intraday-interval-panel-seed-import-v1",
            "status": "complete",
            "business_revision": BUSINESS,
            "source_output_root": str(backing.resolve()),
            "source_artifacts_immutable": True,
            "reused_date_count": 1,
            "reused_dates": [day],
            "artifacts": [{"date": day, "files": files}],
        },
    )
    with pytest.raises(ValueError, match="backing changed"):
        module._validated_completed_source_backing_roots(
            source=source.resolve(),
            continuation=continuation.resolve(),
            source_dates=(day,),
            business_revision=BUSINESS,
            require_durable_source=False,
        )
