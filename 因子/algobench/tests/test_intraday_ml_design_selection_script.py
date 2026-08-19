from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from algobench.ml.contracts import ContractError


ROOT = Path(__file__).resolve().parents[3]


def _module():
    path = ROOT / "scripts/build_intraday_ml_design_selection.py"
    spec = importlib.util.spec_from_file_location("design_selection_script_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _candidate(family: str) -> dict[str, object]:
    return {
        "base_config": {"id": "B01"}, "base_id": "B01",
        "candidate_id": f"{family}__abc", "candidate_order": 1,
        "checkpoint": None, "family": family, "half_life_H": 60,
        "hyperparameters": {},
    }


def test_accepts_exact_v1_and_v2_full_development_selection_schemas(
    tmp_path: Path,
) -> None:
    module = _module()
    v1 = tmp_path / "v1.json"
    v1.write_text(json.dumps({
        "schema_version": "intraday_ml_full_development_final_config_v1",
        "selection_universe_end": "2026-03-20", "validation_dates": [],
        "selections": [{
            "acceptance_set": [], "candidate": _candidate("raw_ridge"),
            "diagnostics": {}, "family": "raw_ridge",
            "indices_sha256": "i", "observed_best": "raw_ridge__abc",
            "parsimony_heuristic": False, "seed": 1,
            "selected_candidate_id": "raw_ridge__abc",
        }],
    }), encoding="utf-8")
    v2 = tmp_path / "v2.json"
    v2.write_text(json.dumps({
        "schema_version": "intraday_ml_full_development_final_config_v2",
        "batch": "structural_predictive", "selections": [{
            "candidate": _candidate("pcr_ridge"), "family": "pcr_ridge",
            "final_acceptance_set": [], "final_observed_best": "pcr_ridge__abc",
            "outer_fold_id": None, "selected_candidate_id": "pcr_ridge__abc",
            "selection_indices_sha256": "i", "status": "selected",
        }],
    }), encoding="utf-8")
    assert module._final_config_candidates(v1)[0]["family"] == "raw_ridge"
    assert module._final_config_candidates(v2)[0]["family"] == "pcr_ridge"


def test_rejects_nonselected_v2_record(tmp_path: Path) -> None:
    module = _module()
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({
        "schema_version": "intraday_ml_full_development_final_config_v2",
        "batch": "structural_predictive", "selections": [{
            "candidate": _candidate("pcr_ridge"), "family": "pcr_ridge",
            "final_acceptance_set": [], "final_observed_best": "pcr_ridge__abc",
            "outer_fold_id": "outer_1", "selected_candidate_id": "pcr_ridge__abc",
            "selection_indices_sha256": "i", "status": "selected",
        }],
    }), encoding="utf-8")
    with pytest.raises(ContractError, match="selected candidate identity"):
        module._final_config_candidates(path)


def test_non_equivalent_ae_seed_replay_fails_representation_gates_closed() -> None:
    module = _module()
    gates = {
        "representation_gates": {
            "pcr_ridge": True, "weighted_pls": True,
            "ae_ridge": True, "raw_plus_ae_ridge": True,
        },
        "evidence": {
            family: {"passed": True} for family in (
                "pcr_ridge", "weighted_pls", "ae_ridge", "raw_plus_ae_ridge",
            )
        },
    }
    module._apply_seed_replay_eligibility(gates, {
        "selection_eligible": False, "audit_sha256": "a" * 64,
    })
    assert gates["representation_gates"] == {
        "pcr_ridge": True, "weighted_pls": True,
        "ae_ridge": False, "raw_plus_ae_ridge": False,
    }
    assert gates["evidence"]["ae_ridge"]["stochastic_seed_evidence_status"] == (
        "failed_closed_non_equivalent_replay"
    )
    assert gates["stochastic_seed_evidence_policy"]["replay_selection_eligible"] is False
