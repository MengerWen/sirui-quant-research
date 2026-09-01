from __future__ import annotations

import importlib.util
from pathlib import Path

from algobench.formal_preregister_loader import load_count_proxy_registry


REPO_ROOT = Path(__file__).resolve().parents[3]
BUILDER_PATH = REPO_ROOT / "scripts/build_open5m_count_proxy_bank_result.py"
REGISTRY_PATH = (
    REPO_ROOT / "PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml"
)


def _load_builder():
    spec = importlib.util.spec_from_file_location("phase_result_builder", BUILDER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_default_result_contract_uses_phase_overlay_and_frozen_family_sizes() -> None:
    builder = _load_builder()
    registry = load_count_proxy_registry(REGISTRY_PATH)

    assert builder.DEFAULT_REGISTRY == REGISTRY_PATH
    assert len(registry.formal_factor_ids) == 515
    assert len(registry.diagnostic_factor_ids) == 5
    assert len(registry.factor_ids) == 520
    assert builder.phase_family_counts(registry) == {
        "f136_cancel_phase_kernel_energy": 4,
        "f137_cancel_phase_cross_cycle_coherence": 4,
        "f138_cancel_phase_cross_fitted_total_variation": 4,
        "f139_cancel_phase_kernel_attention_energy": 4,
        "f140_cancel_phase_cross_order_kernel_energy": 4,
        "f141_cancel_phase_sharp_kernel_energy": 2,
        "f142_cancel_phase_cross_order_sharp_kernel_energy": 2,
    }
