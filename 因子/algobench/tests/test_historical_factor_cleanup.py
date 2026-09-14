from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts/execute_historical_factor_cleanup.py"


def _load_cleanup():
    spec = importlib.util.spec_from_file_location("historical_factor_cleanup", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_supplementary_duplicate_selection_keeps_formal_cae_copy() -> None:
    cleanup = _load_cleanup()
    review = {
        "duplicate_etag_candidates": [
            {
                "size": 12,
                "etag": '"etag"',
                "keys": [
                    "outputs/sirui/ml-no-rf-development/run/diagnostics/CAE_K1_SEED1.npz",
                    "outputs/sirui/ml-norf-performance-v2/a/diagnostics/CAE_K1_SEED1.npz",
                    "outputs/sirui/ml-norf-performance-v2/b/diagnostics/CAE_K1_SEED1.npz",
                ],
            }
        ]
    }

    groups = cleanup._supplementary_duplicate_groups(review, ["ml_cae"])

    assert len(groups) == 1
    assert "/ml-no-rf-development/" in groups[0]["canonical_key"]
    assert len(groups[0]["duplicate_keys"]) == 2


def test_calibration_residual_rule_preserves_final_contracts() -> None:
    cleanup = _load_cleanup()
    root = cleanup.CALIBRATION_PROCESS_ROOTS[0]

    assert cleanup._is_calibration_process_residual(
        f"{root}/INTRADAY_FEASIBILITY_RESULT.json"
    )
    assert cleanup._is_calibration_process_residual(
        f"{root}/algobench/panel_win0930_0933/shards/date=2026-03-23.parquet"
    )
    assert not cleanup._is_calibration_process_residual(
        f"{root}/fixed_candidate_policy_report.json"
    )
    assert not cleanup._is_calibration_process_residual(f"{root}/kernel_scales.json")


def test_object_payload_records_symlink_identity_and_resolved_content(
    tmp_path: Path,
) -> None:
    cleanup = _load_cleanup()
    target = tmp_path / "target.json"
    target.write_bytes(b'{"status":"success"}')
    link = tmp_path / "link.json"
    link_target = str(target.resolve())
    try:
        link.symlink_to(link_target)
    except OSError as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")
    encoded = link_target.encode("utf-8")
    row = {
        "key": "link.json",
        "size": len(encoded),
        "etag": hashlib.md5(encoded).hexdigest(),
    }

    payload, metadata = cleanup._read_object_payload(tmp_path, row)

    assert payload == target.read_bytes()
    assert metadata["source_link_state"] == "resolved"
    assert metadata["source_sha256"] == hashlib.sha256(encoded).hexdigest()
    assert metadata["resolved_source_sha256"] == hashlib.sha256(payload).hexdigest()
