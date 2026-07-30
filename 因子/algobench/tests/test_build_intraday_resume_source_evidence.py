from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd
import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_intraday_resume_source_evidence.py"
BUSINESS_REVISION = "a" * 40
EXPECTED_DATES = tuple(
    f"2026-04-{day:02d}" for day in range(1, 31)
) + tuple(f"2026-05-{day:02d}" for day in range(1, 31))
COMPLETE_DATES = EXPECTED_DATES[:41]
MISSING_DATES = EXPECTED_DATES[41:]
FAMILY_ID = "intraday_vwap_0944_0945_from_0933_v1"


def _module():
    spec = importlib.util.spec_from_file_location("resume_source", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _codes_hash(codes: list[str]) -> str:
    return hashlib.sha256("\n".join(codes).encode("utf-8")).hexdigest()


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _materialize_day(module, root: Path, day: str) -> None:
    bench = root / "algobench"
    codes = ["000001", "000002"]
    panel = (
        bench
        / "panel_win0930_0933"
        / "shards"
        / f"date={day}.parquet"
    )
    panel.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "date": [day, day],
            "code": codes,
            "factor_x": [1.0, 2.0],
        }
    ).to_parquet(panel, index=False)
    availability = (
        bench
        / "panel_win0930_0933"
        / "l2_availability"
        / f"date={day}"
        / "availability.parquet"
    )
    availability.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "code": codes[:1],
            "date": [day],
            "provider": ["Apache Doris"],
            "schema_version": ["formal_l2_availability_v1"],
        }
    ).to_parquet(availability, index=False)
    availability_sha = _sha256(availability)
    expected_hash = _codes_hash(codes)
    available_hash = _codes_hash(codes[:1])
    missing_hash = _codes_hash(codes[1:])
    _write_json(
        availability.with_name("availability.manifest.json"),
        {
            "schema_version": "formal_l2_availability_v1",
            "status": "success",
            "provider": "Apache Doris",
            "database": "l2",
            "source_gateway": "lv2_snapshot_workspace/src/snapshot/io.py",
            "date": day,
            "candidate_code_count": 2,
            "candidate_codes_hash": expected_hash,
            "available_code_count": 1,
            "available_codes_hash": available_hash,
            "no_evidence_code_count": 1,
            "no_evidence_codes_hash": missing_hash,
            "parquet_sha256": availability_sha,
        },
    )
    fingerprint_payload = {
        key: value
        for key, value in {
            "date": day,
            "phase": "evaluation",
            "expected_codes_hash": expected_hash,
            "universe_version": "formal_l1_universe_v1",
            "universe_fingerprint": "1" * 64,
            "engine_config_hash": "2" * 64,
            "pair_candidate_schema_version": "pair_candidates_v5",
            "candidate_gate_config_hash": "3" * 64,
            "frozen_gate_bundle_hash": "4" * 64,
            "pair_candidate_window_seconds": 3.0,
            "pair_candidate_window_events": None,
            "quantity_gate_fraction": 0.1,
            "limit_price_gate_ticks": None,
            "response_lookback_seconds": 1.0,
            "event_replay_mode": "fused",
            "response_execution_mode": "optimized",
            "train_artifact_mode": "sufficient",
            "train_artifact_schema": "calibration_sufficient_v1",
            "train_artifact_approval_status": (
                "explicit_nondefault_pending_default_approval"
            ),
            "train_artifact_config_hash": "5" * 64,
            "pair_scoring_mode": "stream",
            "l2_data_time_upper_bound": f"{day} 09:33:00",
            "l2_table_parallelism": 3,
            "derived_bucket_count": 64,
            "pair_sink_contract": {"version": "pair_sink_contract_v1"},
            "registry_hash": "6" * 64,
            "rendered_catalog_hash": "7" * 64,
            "factor_window_id": "open3m_v1",
            "factor_window_token": "win_0930_0933",
            "factor_window_spec_hash": "8" * 64,
            "scorer_registry_hash": "9" * 64,
            "historical_baseline_kinds": ["activity"],
            "formal_columns_hash": _codes_hash(["factor_x"]),
        }.items()
        if key in module.PANEL_FINGERPRINT_FIELDS
    }
    assert set(fingerprint_payload) == set(module.PANEL_FINGERPRINT_FIELDS)
    _write_json(
        panel.with_name(f"date={day}.telemetry.json"),
        {
            "schema_version": "formal_panel_runner_v3",
            "status": "success",
            **fingerprint_payload,
            "fingerprint": _canonical_sha256(fingerprint_payload),
            "formal_columns": ["factor_x"],
            "expected_codes": codes,
            "expected_codes_hash": expected_hash,
            "output_rows": 2,
            "available_codes": codes[:1],
            "available_codes_hash": available_hash,
            "no_evidence_codes": codes[1:],
            "no_evidence_codes_hash": missing_hash,
            "panel_parquet_sha256": _sha256(panel),
            "availability_parquet_sha256": availability_sha,
            "availability_schema_version": "formal_l2_availability_v1",
        },
    )
    label = (
        bench
        / "intraday_labels"
        / FAMILY_ID
        / "shards"
        / f"date={day}.parquet"
    )
    label.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "code": codes,
            "date": [day, day],
            "vwap": [1.0, 2.0],
            "ret": [0.1, 0.2],
            "label_schema_version": ["v1", "v1"],
            "label_spec_hash": ["b" * 64, "b" * 64],
            "code_revision": ["c" * 64, "c" * 64],
        }
    ).to_parquet(label, index=False)
    label_payload = {
        "date": day,
        "label_family_id": FAMILY_ID,
        "factor_window_id": "open3m_v1",
        "schema_version": "intraday_label_shard_v1",
        "label_spec_hash": "b" * 64,
        "code_revision": "c" * 64,
        "expected_codes_hash": expected_hash,
        "expected_code_count": 2,
        "query_data_time_upper_bound": f"{day} 09:45:00",
    }
    _write_json(
        label.with_name(f"date={day}.manifest.json"),
        {
            **label_payload,
            "pipeline_schema_version": "intraday_label_pipeline_v1",
            "status": "success",
            "fingerprint": _canonical_sha256(label_payload),
            "expected_codes": codes,
            "output_rows": 2,
            "parquet_sha256": _sha256(label),
            "price_columns": ["vwap"],
            "return_columns": ["ret"],
        },
    )


def _fixture(tmp_path: Path):
    module = _module()
    output = tmp_path / "source-output"
    scratch = tmp_path / "source-scratch"
    hot = tmp_path / "source-hot"
    output.mkdir()
    scratch.mkdir()
    hot.mkdir()
    manifest = {
        "schema_version": "intraday_feasibility_run_manifest_v1",
        "task": "evaluation_full",
        "business_revision": BUSINESS_REVISION,
        "local_revision": BUSINESS_REVISION,
        "start": "2026-04-01",
        "end": "2026-06-30",
        "mode": "sufficient_stream",
        "build_labels": True,
        "resume": False,
        "task_argv": ["bash", "server-task", "--no-resume"],
        "study_config_sha256": module.STUDY_CONFIG_SHA256,
        "frozen_parameters_sha256": module.FROZEN_ROOT_SHA256,
        "frozen_parameter_identity": {
            "bundle_content_sha256": module.BUNDLE_CONTENT_SHA256,
            "candidate_policy_hash": module.CANDIDATE_POLICY_SHA256,
            "candidate_hash": module.CANDIDATE_SHA256,
            "quantity_gate_fraction": 0.1,
            "ordinary_price_hard_gate": False,
            "price_semantics_version": (
                "continuous_price_no_hard_gate_v1"
            ),
            "pair_schema": "pair_candidates_v5",
        },
    }
    _write_json(output / "RUN_MANIFEST.json", manifest)
    _write_json(
        output / "INTRADAY_FEASIBILITY_RESULT.json",
        {
            "schema_version": "intraday_feasibility_result_v1",
            "task": "evaluation_full",
            "status": "failed",
            "business_status": "failed",
            "business_revision": BUSINESS_REVISION,
        },
    )
    _write_json(
        output / "EVALUATION_STAGES.json",
        {
            "schema_version": "intraday_evaluation_stages_v1",
            "status": "failed",
            "stage_order": [
                "panel_labels",
                "factor_evaluation",
                "output_validation",
            ],
            "stages": {
                "panel_labels": {
                    "status": "failed",
                    "exit_code": 1,
                    "failures": ["nonzero_exit:1"],
                }
            },
        },
    )
    guard = scratch / "original-guard.json"
    _write_json(
        guard,
        {
            "exit_code": 1,
            "killed_by_guard": False,
            "watchdog": {"triggered": False},
            "scope": {"events_delta": {"oom": 0, "oom_kill": 0}},
            "parent_slice": {"events_delta": {"oom": 0, "oom_kill": 0}},
            "resource_usage": {
                "memory_peak_bytes": 1024,
                "swap_peak_bytes": 0,
                "cpu_throttled_seconds": 0.0,
            },
        },
    )
    pointer = output / "guards" / "formal.manifest_path"
    pointer.parent.mkdir()
    pointer.write_text(str(guard), encoding="utf-8")
    formal_log = output / "logs" / "formal.log"
    formal_log.parent.mkdir()
    formal_log.write_text(
        "\n".join(
            [
                "formal-multiwindow dates=60 windows=1 "
                "processed=41 skipped=0 failed=19",
                *(f"FAILED {day}" for day in MISSING_DATES),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    samples = output / "performance" / "resource_samples.jsonl"
    samples.parent.mkdir()
    samples.write_text("{}\n", encoding="utf-8")
    for day in COMPLETE_DATES:
        _materialize_day(module, output, day)
    return module, output, scratch, hot


def _audit(module, output, scratch, hot, **kwargs):
    return module.audit_resume_source(
        mode=kwargs.pop("mode", "pre-resume"),
        source_output=output,
        source_scratch=scratch,
        source_hot=hot,
        business_revision=BUSINESS_REVISION,
        expected_dates=EXPECTED_DATES,
        **kwargs,
    )


def test_source_audit_accepts_41_complete_and_19_missing(
    tmp_path: Path,
) -> None:
    module, output, scratch, hot = _fixture(tmp_path)

    evidence = _audit(module, output, scratch, hot)

    assert evidence["status"] == "passed", evidence["failures"]
    assert evidence["reused_date_count"] == 41
    assert evidence["missing_date_count"] == 19
    assert evidence["reused_dates"] == list(COMPLETE_DATES)
    assert evidence["missing_dates"] == list(MISSING_DATES)
    assert evidence["original_failure"]["panel_stage_failed"] is True
    assert evidence["original_failure"]["resource_failure"] is False
    assert evidence["root_cause"]["verification"] == (
        "externally_observed_not_independently_verified_in_source_logs"
    )
    assert len(evidence["reused_artifacts"]) == 41 * 6


@pytest.mark.parametrize(
    "mutation",
    ("panel_parquet", "telemetry_fingerprint", "label_hash", "revision"),
)
def test_source_audit_fails_closed_on_tampering(
    tmp_path: Path,
    mutation: str,
) -> None:
    module, output, scratch, hot = _fixture(tmp_path)
    day = COMPLETE_DATES[0]
    if mutation == "panel_parquet":
        path = (
            output
            / "algobench"
            / "panel_win0930_0933"
            / "shards"
            / f"date={day}.parquet"
        )
        path.write_bytes(path.read_bytes() + b"tamper")
    elif mutation == "telemetry_fingerprint":
        path = (
            output
            / "algobench"
            / "panel_win0930_0933"
            / "shards"
            / f"date={day}.telemetry.json"
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["fingerprint"] = "0" * 64
        _write_json(path, payload)
    elif mutation == "label_hash":
        path = (
            output
            / "algobench"
            / "intraday_labels"
            / FAMILY_ID
            / "shards"
            / f"date={day}.manifest.json"
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["label_spec_hash"] = "0" * 64
        _write_json(path, payload)
    else:
        path = output / "RUN_MANIFEST.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["business_revision"] = "f" * 40
        _write_json(path, payload)

    evidence = _audit(module, output, scratch, hot)

    assert evidence["status"] == "failed"
    assert evidence["failures"]


def test_post_panel_audit_preserves_41_and_adds_19(
    tmp_path: Path,
) -> None:
    module, output, scratch, hot = _fixture(tmp_path)
    pre = _audit(module, output, scratch, hot)
    for day in MISSING_DATES:
        _materialize_day(module, output, day)

    post = _audit(
        module,
        output,
        scratch,
        hot,
        mode="post-panel",
        pre_resume_evidence=pre,
    )

    assert post["status"] == "passed", post["failures"]
    assert post["reused_artifacts_unchanged"] is True
    assert post["reused_date_count"] == 41
    assert post["processed_date_count"] == 19
    assert post["complete_date_count"] == 60
    assert post["missing_date_count"] == 0


def test_source_audit_rejects_partial_or_extra_dates(tmp_path: Path) -> None:
    module, output, scratch, hot = _fixture(tmp_path)
    partial = MISSING_DATES[0]
    path = (
        output
        / "algobench"
        / "panel_win0930_0933"
        / "shards"
        / f"date={partial}.telemetry.json"
    )
    _write_json(path, {})

    evidence = _audit(module, output, scratch, hot)

    assert evidence["status"] == "failed"
    assert any("partial_artifacts" in value for value in evidence["failures"])
