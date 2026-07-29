from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from algobench.formal_parameter_semantics import (
    validate_intraday_feasibility_study_document,
)
from algobench.formal_study import load_formal_study


REPO_ROOT = Path(__file__).resolve().parents[3]
STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v4.yaml"
)


def test_v4_study_registers_fixed_policy_without_a_price_gate():
    config = load_formal_study(STUDY)

    assert config.study_id == "formal_logic_intraday_feasibility_2026q2_v4"
    assert config.pair_schema == "pair_candidates_v5"
    assert config.candidate_gate_schema == "fixed_candidate_policy_v1"
    assert (
        config.frozen_parameter_schema
        == "formal_kernel_params_intraday_fixed_policy_v1"
    )
    assert dict(config.candidate_policy)["quantity"]["max_fraction"] == 0.10
    assert (
        dict(config.candidate_policy)["ordinary_price"]["hard_distance_gate"]
        is False
    )
    assert config.calibration.gate_sweep_mode is False
    assert config.calibration.candidate_policy_search is False
    assert config.calibration.kernel_scale_calibration is True


@pytest.mark.parametrize(
    "forbidden",
    [
        "limit_price_gate_ticks",
        "price_gate_ticks",
        "ordinary_price_gate_ticks",
    ],
)
def test_v4_study_rejects_any_ordinary_price_hard_gate_field(forbidden):
    document = yaml.safe_load(STUDY.read_text(encoding="utf-8"))
    mutated = deepcopy(document)
    mutated["candidate_pairing"][forbidden] = 10

    with pytest.raises(ValueError, match="price hard gate"):
        validate_intraday_feasibility_study_document(
            mutated,
            phase="calibration",
        )


def test_v4_runtime_rejects_legacy_pair_and_bundle_schemas():
    document = yaml.safe_load(STUDY.read_text(encoding="utf-8"))
    legacy_pair = deepcopy(document)
    legacy_pair["pair_schema"] = "pair_candidates_v4"
    with pytest.raises(ValueError, match="pair_candidates_v5"):
        validate_intraday_feasibility_study_document(
            legacy_pair,
            phase="calibration",
        )

    legacy_bundle = deepcopy(document)
    legacy_bundle["frozen_parameter_schema"] = (
        "formal_kernel_params_intraday_gate_v3"
    )
    with pytest.raises(ValueError, match="fixed_policy"):
        validate_intraday_feasibility_study_document(
            legacy_bundle,
            phase="calibration",
        )
