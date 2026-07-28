from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "validate_intraday_candidate_gate_canary.py"


def _module():
    spec = importlib.util.spec_from_file_location("canary_validator", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    output = tmp_path / "output"
    pair = (
        output
        / "algobench"
        / "pair_candidates"
        / "win_0930_0933"
        / "code=000001"
        / "date=2026-03-25"
    )
    pair.mkdir(parents=True)
    frame = pd.DataFrame(
        {
            "cancel_ts": pd.to_datetime(
                ["2026-03-25 09:31:00", "2026-03-25 09:32:00"]
            ),
            "replacement_submit_ts": pd.to_datetime(
                ["2026-03-25 09:31:02", "2026-03-25 09:32:01"]
            ),
            "qty_gate_distance_fraction": [0.2, 0.5],
            "qty_reference_selected": ["cancelled", "residual"],
            "price_gate_lane": ["limit_tick", "special_or_marketable"],
            "price_gate_distance_ticks": [2.0, float("nan")],
            "replacement_marketability": [float("nan"), 0.8],
            "abs_delta_t_seconds": [2.0, 1.0],
        }
    )
    component = pair / "components.parquet"
    frame.to_parquet(component, index=False)
    (pair / "manifest.json").write_text(
        json.dumps({"artifact_schema_version": "pair_candidates_v4"}),
        encoding="utf-8",
    )
    audit = pd.DataFrame(
        {
            "shock_ts": pd.to_datetime(
                ["2026-03-25 09:31:01.000", "2026-03-25 09:32:00.500"]
            ),
            "shock_seq": [9, 19],
            "action_ts": pd.to_datetime(
                ["2026-03-25 09:31:02.000", "2026-03-25 09:32:01.000"]
            ),
            "action_seq": [10, 20],
        }
    )
    audit.to_parquet(output / "response_window_audit.parquet", index=False)
    study = tmp_path / "study.yaml"
    study.write_text("study_id: fixture\n", encoding="utf-8")
    result = {
        "status": "completed",
        "study_config_sha256": __import__("hashlib").sha256(
            study.read_bytes()
        ).hexdigest(),
        "pair_schema": "pair_candidates_v4",
        "pair_candidate_window_events": None,
        "candidate_gate": {
            "quantity_gate_fraction": 1.0,
            "limit_price_gate_ticks": 10,
            "calibration_sweep_only": True,
        },
        "response_window": {
            "lookback_seconds": [1.0],
            "lower_inclusive": True,
            "upper_exclusive": True,
            "same_timestamp_lower_sequence_included": True,
            "validated": True,
        },
        "placebo_absence": {
            "confirmed": True,
            "active_placebo_dependencies": 0,
            "active_calib_placebo_records": 0,
        },
        "frozen_parameters_root": None,
        "frozen_parameters_sha256": None,
    }
    result_path = output / "INTRADAY_FEASIBILITY_RESULT.json"
    result_path.write_text(json.dumps(result), encoding="utf-8")
    return output, study, component


def test_validator_accepts_valid_v3_gate_and_response_canary(tmp_path: Path) -> None:
    module = _module()
    assert module.CANARY_MAX_PAIR_ROWS == 10_000_000
    assert module.CANARY_MAX_PAIR_BYTES == 536_870_912
    output, study, component = _fixture(tmp_path)
    payload = module.validate(output, study)
    assert payload["status"] == "pass"
    assert payload["pair_rows"] == 2
    assert all(payload["checks"].values())

    invalid = pd.read_parquet(component)
    invalid.loc[0, "abs_delta_t_seconds"] = 3.01
    invalid.to_parquet(component, index=False)
    payload = module.validate(output, study)
    assert payload["status"] == "fail"
    assert any("abs_delta_t" in value for value in payload["failures"])


def test_validator_derives_abs_delta_from_real_v3_timestamp_columns(
    tmp_path: Path,
) -> None:
    module = _module()
    output, study, component = _fixture(tmp_path)
    frame = pd.read_parquet(component).drop(columns=["abs_delta_t_seconds"])
    frame.to_parquet(component, index=False)

    payload = module.validate(output, study)
    assert payload["status"] == "pass"
    assert payload["pair_rows"] == 2
    assert payload["checks"]["pair_abs_delta_t_lte_3s"] is True

    invalid = pd.read_parquet(component)
    invalid.loc[0, "replacement_submit_ts"] = pd.Timestamp(
        "2026-03-25 09:31:03.001"
    )
    invalid.to_parquet(component, index=False)
    payload = module.validate(output, study)
    assert payload["status"] == "fail"
    assert any("abs_delta_t" in value for value in payload["failures"])


def test_validator_resolves_generation_manifest_at_stock_day_root(
    tmp_path: Path,
) -> None:
    module = _module()
    output, study, component = _fixture(tmp_path)
    stock_day_root = component.parent
    generation = stock_day_root / "generations" / "fixture-generation"
    generation.mkdir(parents=True)
    component.replace(generation / component.name)
    manifest_path = stock_day_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["generation_id"] = generation.name
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    payload = module.validate(output, study)
    assert payload["status"] == "pass"
    assert payload["pair_rows"] == 2


def test_validator_rejects_response_upper_boundary_and_placebo_path(
    tmp_path: Path,
) -> None:
    module = _module()
    output, study, _ = _fixture(tmp_path)
    audit_path = output / "response_window_audit.parquet"
    audit = pd.read_parquet(audit_path)
    audit.loc[0, "shock_ts"] = audit.loc[0, "action_ts"]
    audit.to_parquet(audit_path, index=False)
    (output / "placebo-artifact.json").write_text("{}", encoding="utf-8")
    payload = module.validate(output, study)
    assert payload["status"] == "fail"
    assert any("response shock" in value for value in payload["failures"])
    assert any("placebo paths" in value for value in payload["failures"])
