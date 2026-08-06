#!/usr/bin/env python3
"""Validate the frozen open5m runtime and build its one-day interval contract."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Sequence

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
for value in (SCRIPTS_ROOT, ALGOBENCH_SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

import build_intraday_interval_contract  # noqa: E402
from algobench.formal_engine import load_frozen_gate_bundle  # noqa: E402
from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)
from algobench.formal_study import load_formal_study  # noqa: E402
from intraday_interval_contract import (  # noqa: E402
    FIXED_HISTORY_EVALUATION_MODE,
    load_interval_contract,
)


SCHEMA_VERSION = "open5m-benchmark-runtime-validation-v1"
RUNTIME_SCHEMA_VERSION = "formal_response_runtime_bundle_v1"
STUDY_ID = "formal_logic_intraday_open5m_2025_2026h1_v1"
EVALUATION_ID = "intraday_open5m_vwap0944_0945_v1"
WINDOW_ID = "open5m_v1"
WINDOW_TOKEN = "win_0930_0935"
BENCHMARK_DATE = "2026-04-01"


def _sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_object(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _yaml_object(path: Path) -> dict[str, object]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"YAML object required: {path}")
    return payload


def _atomic_json(path: str | Path, payload: Mapping[str, object]) -> Path:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return target


def _runtime_artifact(
    runtime_root: Path,
    declaration: Mapping[str, object],
) -> tuple[Path, str]:
    relative = Path(str(declaration.get("relative_path", "")))
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"unsafe runtime artifact path: {relative}")
    target = (runtime_root / relative).resolve()
    if not target.is_relative_to(runtime_root) or not target.is_file():
        raise ValueError(f"runtime artifact is missing: {target}")
    expected = str(declaration.get("sha256", ""))
    if len(expected) != 64 or _sha256(target) != expected:
        raise ValueError(f"runtime artifact hash mismatch: {target}")
    return target, expected


def validate_runtime(
    *,
    runtime_bundle_root: str | Path,
    study_config: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
    revision: str,
) -> dict[str, object]:
    runtime_root = Path(runtime_bundle_root).expanduser().resolve()
    study_path = Path(study_config).expanduser().resolve()
    evaluation_path = Path(evaluation_config).expanduser().resolve()
    registry_path = Path(registry).expanduser().resolve()
    manifest_path = runtime_root / "RUNTIME_BUNDLE.json"
    manifest = _json_object(manifest_path)
    study = load_formal_study(study_path)
    specs = load_formal_evaluation_specs(evaluation_path)
    if (
        study.study_id != STUDY_ID
        or study.evaluation_ids != (EVALUATION_ID,)
        or study.evaluation_config != evaluation_path
        or study.registry != registry_path
    ):
        raise ValueError("open5m benchmark study identity mismatch")
    evaluation = specs.evaluation(EVALUATION_ID)
    window = specs.factor_windows[evaluation.factor_window_id]
    if window.window_id != WINDOW_ID or window.output_token != WINDOW_TOKEN:
        raise ValueError("open5m benchmark window identity mismatch")
    expected_paths = {
        "study_config": study_path,
        "evaluation_config": evaluation_path,
        "registry": registry_path,
    }
    if (
        manifest.get("schema_version") != RUNTIME_SCHEMA_VERSION
        or manifest.get("status") != "complete"
        or manifest.get("target_revision") != revision
        or Path(str(manifest.get("runtime_bundle_root", ""))).expanduser().resolve()
        != runtime_root
        or manifest.get("factor_window_id") != WINDOW_ID
        or manifest.get("factor_window_token") != WINDOW_TOKEN
        or manifest.get("factor_window_spec_hash") != window.spec_hash
        or manifest.get("pending_parameter_set_count") != 0
        or manifest.get("pending_calibration_specification_count") != 0
        or manifest.get("contains_raw_l2_rows") is not False
        or manifest.get("copied_source_day_bucket_files") != 0
        or manifest.get("contains_derived_day_buckets") is not False
    ):
        raise ValueError("open5m runtime manifest identity mismatch")
    for key, source in expected_paths.items():
        if (
            Path(str(manifest.get(key, ""))).expanduser().resolve() != source
            or manifest.get(f"{key}_sha256") != _sha256(source)
        ):
            raise ValueError(f"runtime {key} binding mismatch")
    inventory = manifest.get("runtime_files")
    if (
        not isinstance(inventory, list)
        or manifest.get("runtime_file_count") != len(inventory)
        or len(inventory) != 5
    ):
        raise ValueError("runtime file inventory mismatch")
    inventory_bytes = 0
    inventory_paths: set[str] = set()
    for row in inventory:
        if not isinstance(row, Mapping):
            raise ValueError("runtime file inventory row is invalid")
        path, digest = _runtime_artifact(runtime_root, row)
        relative = path.relative_to(runtime_root).as_posix()
        if relative in inventory_paths or digest != row.get("sha256"):
            raise ValueError("runtime file inventory is not unique")
        inventory_paths.add(relative)
        size = path.stat().st_size
        if int(row.get("bytes", -1)) != size:
            raise ValueError(f"runtime artifact size mismatch: {path}")
        inventory_bytes += size
    if inventory_bytes != int(manifest.get("runtime_bytes", -1)):
        raise ValueError("runtime byte inventory mismatch")
    parameter_declaration = manifest.get("params_frozen")
    baseline_declaration = manifest.get("baseline_manifest")
    if not isinstance(parameter_declaration, Mapping) or not isinstance(
        baseline_declaration, Mapping
    ):
        raise ValueError("runtime parameter or baseline declaration is missing")
    parameter_path, parameter_sha = _runtime_artifact(
        runtime_root, parameter_declaration
    )
    baseline_path, baseline_sha = _runtime_artifact(
        runtime_root, baseline_declaration
    )
    frozen = _yaml_object(parameter_path)
    bundle = load_frozen_gate_bundle(parameter_path, window_spec=window)
    provenance = frozen.get("provenance")
    binding = _yaml_object(study_path).get("frozen_parameter_binding")
    source_frozen = manifest.get("source_frozen_parameters")
    if not isinstance(provenance, Mapping) or not isinstance(binding, Mapping):
        raise ValueError("frozen parameter provenance or study binding is missing")
    if not isinstance(source_frozen, Mapping):
        raise ValueError("source frozen parameter declaration is missing")
    source_frozen_path = Path(
        str(source_frozen.get("path", ""))
    ).expanduser().resolve()
    if (
        not source_frozen_path.is_file()
        or source_frozen.get("sha256") != _sha256(source_frozen_path)
    ):
        raise ValueError("source frozen parameter artifact mismatch")
    expected_binding = {
        "schema_version": "intraday_fixed_candidate_policy_binding_v1",
        "status": "frozen",
        "calibration_revision": frozen.get("calibration_business_revision"),
        "quantity_gate_fraction": bundle.gate.quantity_gate_fraction,
        "ordinary_price_hard_gate": False,
        "price_semantics_version": "continuous_price_no_hard_gate_v1",
        "candidate_policy_hash": frozen.get("candidate_policy_hash"),
        "fixed_policy_report_sha256": provenance.get(
            "fixed_policy_report_sha256"
        ),
        "kernel_scale_report_sha256": provenance.get(
            "kernel_scale_report_sha256"
        ),
        "candidate_hash": bundle.candidate_hash,
        "frozen_parameters_sha256": str(source_frozen.get("sha256", "")),
        "bundle_sha256": bundle.bundle_sha256,
    }
    mismatches = {
        key: {"expected": expected, "observed": binding.get(key)}
        for key, expected in expected_binding.items()
        if binding.get(key) != expected
    }
    if mismatches:
        raise ValueError(f"frozen study/runtime binding mismatch: {mismatches}")
    if parameter_sha != source_frozen.get("sha256"):
        raise ValueError("runtime frozen parameter copy mismatch")
    return {
        "manifest": {"path": str(manifest_path), "sha256": _sha256(manifest_path)},
        "runtime_file_count": len(inventory),
        "runtime_bytes": inventory_bytes,
        "params_frozen": {"path": str(parameter_path), "sha256": parameter_sha},
        "baseline_manifest": {"path": str(baseline_path), "sha256": baseline_sha},
        "candidate_hash": bundle.candidate_hash,
        "bundle_sha256": bundle.bundle_sha256,
        "factor_window_spec_hash": window.spec_hash,
    }


def _link_read_only_runtime_inputs(
    *,
    runtime_bundle_root: str | Path,
    output_root: str | Path,
    revision: str,
) -> dict[str, object]:
    runtime_root = Path(runtime_bundle_root).expanduser().resolve()
    target_root = Path(output_root).expanduser().resolve()
    manifest_path = runtime_root / "RUNTIME_BUNDLE.json"
    manifest = _json_object(manifest_path)
    baseline_declaration = manifest.get("baseline_manifest")
    liquidity_rows = manifest.get("source_liquidity_artifacts")
    reference = manifest.get("source_reference")
    source_frozen = manifest.get("source_frozen_parameters")
    if not all(
        isinstance(value, Mapping)
        for value in (baseline_declaration, reference, source_frozen)
    ) or not isinstance(liquidity_rows, list):
        raise ValueError("runtime link declarations are incomplete")
    baseline_manifest, _baseline_sha = _runtime_artifact(
        runtime_root, baseline_declaration
    )
    liquidity_file = next(
        (
            Path(str(row.get("path", ""))).expanduser().resolve()
            for row in liquidity_rows
            if isinstance(row, Mapping)
            and str(row.get("relative_path", "")).endswith(
                "liquidity_group_2026q2_dates_v1.parquet"
            )
        ),
        None,
    )
    reference_root = Path(str(reference.get("path", ""))).expanduser().resolve()
    if liquidity_file is None or not liquidity_file.is_file():
        raise ValueError("runtime liquidity artifact is missing")
    if not reference_root.is_dir():
        raise ValueError("runtime reference root is missing")
    sources = {
        target_root
        / "hist_baselines"
        / "hist_baseline_v1"
        / WINDOW_TOKEN
        / "frozen": baseline_manifest.parent,
        target_root / "calibration" / "liquidity": liquidity_file.parent,
        target_root / "anchors" / "raw" / "reference": reference_root,
        target_root / "RUNTIME_BUNDLE.json": manifest_path,
    }
    linked: dict[str, dict[str, str]] = {}
    for target, source in sources.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"runtime benchmark link already exists: {target}")
        target.symlink_to(source, target_is_directory=source.is_dir())
        if target.resolve() != source.resolve():
            raise RuntimeError(f"runtime benchmark link mismatch: {target}")
        linked[target.relative_to(target_root).as_posix()] = {
            "source": str(source),
            "source_sha256": _sha256(source) if source.is_file() else "directory",
        }
    handoff = {
        "schema_version": "intraday_calibration_handoff_v2",
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revision": revision,
        "return_labels_read": False,
        "imports": {
            "window_id": WINDOW_ID,
            "window_token": WINDOW_TOKEN,
            "runtime_bundle": str(runtime_root),
            "runtime_manifest_sha256": _sha256(manifest_path),
        },
        "source": {
            "run_id": manifest.get("source_run_id"),
            "revision": manifest.get("source_revision"),
            "output_root": manifest.get("source_output_root"),
        },
        "frozen_parameters_root": str(
            Path(str(source_frozen.get("path", ""))).expanduser().resolve().parent
        ),
        "frozen_parameter_sha256": source_frozen.get("sha256"),
        "interday_calibration_artifacts": {"imported": False},
    }
    handoff_path = _atomic_json(target_root / "CALIBRATION_HANDOFF.json", handoff)
    return {
        "links": linked,
        "calibration_handoff": {
            "path": str(handoff_path),
            "sha256": _sha256(handoff_path),
        },
    }


def validate_and_build(
    *,
    config: str | Path,
    study_config: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
    business_revision: str,
    runtime_bundle_root: str | Path,
    output_root: str | Path,
    data_completeness: str | Path,
    panel_readiness: str | Path,
    interval_contract_output: str | Path,
) -> dict[str, object]:
    runtime = validate_runtime(
        runtime_bundle_root=runtime_bundle_root,
        study_config=study_config,
        evaluation_config=evaluation_config,
        registry=registry,
        revision=business_revision,
    )
    runtime_binding = _link_read_only_runtime_inputs(
        runtime_bundle_root=runtime_bundle_root,
        output_root=output_root,
        revision=business_revision,
    )
    contract = build_intraday_interval_contract.build_contract(
        config_path=config,
        study_config=study_config,
        evaluation_config=evaluation_config,
        registry=registry,
        business_revision=business_revision,
        requested_start=BENCHMARK_DATE,
        requested_end=BENCHMARK_DATE,
        evaluation_mode=FIXED_HISTORY_EVALUATION_MODE,
        data_completeness_evidence=data_completeness,
        panel_readiness_evidence=panel_readiness,
    )
    contract_path = _atomic_json(interval_contract_output, contract)
    loaded = load_interval_contract(
        contract_path,
        study_config=study_config,
        evaluation_config=evaluation_config,
        registry=registry,
        business_revision=business_revision,
    )
    if (
        loaded.get("actual_start") != BENCHMARK_DATE
        or loaded.get("actual_end") != BENCHMARK_DATE
        or loaded.get("trading_date_count") != 1
    ):
        raise ValueError("single-day interval contract identity mismatch")
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "business_revision": business_revision,
        "benchmark_date": BENCHMARK_DATE,
        "study_id": STUDY_ID,
        "evaluation_id": EVALUATION_ID,
        "factor_window_id": WINDOW_ID,
        "factor_window_token": WINDOW_TOKEN,
        "runtime": runtime,
        "runtime_binding": runtime_binding,
        "interval_contract": {
            "path": str(contract_path),
            "sha256": _sha256(contract_path),
        },
        "notebook_included": False,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--runtime-bundle-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--data-completeness", type=Path, required=True)
    parser.add_argument("--panel-readiness", type=Path, required=True)
    parser.add_argument("--interval-contract-output", type=Path, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = validate_and_build(
        config=args.config,
        study_config=args.study_config,
        evaluation_config=args.evaluation_config,
        registry=args.registry,
        business_revision=args.business_revision,
        runtime_bundle_root=args.runtime_bundle_root,
        output_root=args.output_root,
        data_completeness=args.data_completeness,
        panel_readiness=args.panel_readiness,
        interval_contract_output=args.interval_contract_output,
    )
    target = _atomic_json(args.json_output, payload)
    print(json.dumps({"path": str(target), "sha256": _sha256(target)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
