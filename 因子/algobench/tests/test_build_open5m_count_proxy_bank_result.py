from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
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


def test_phase_result_contract_uses_frozen_family_sizes() -> None:
    builder = _load_builder()
    registry = load_count_proxy_registry(REGISTRY_PATH)

    assert len(registry.formal_factor_ids) == 515
    assert len(registry.diagnostic_factor_ids) == 5
    assert len(registry.factor_ids) == 520
    assert builder.phase_family_counts(registry) == {
        "cph01_cancel_phase_kernel_energy": 4,
        "cph02_cancel_phase_cross_cycle_coherence": 4,
        "cph03_cancel_phase_cross_fitted_total_variation": 4,
        "cph04_cancel_phase_kernel_attention_energy": 4,
        "cph05_cancel_phase_cross_order_kernel_energy": 4,
        "cph06_cancel_phase_sharp_kernel_energy": 2,
        "cph07_cancel_phase_cross_order_sharp_kernel_energy": 2,
    }


def test_result_builder_requires_complete_full_history_interval_contract(
    tmp_path: Path,
) -> None:
    builder = _load_builder()
    contract = tmp_path / "INTERVAL_CONTRACT.json"
    contract.write_text(
        json.dumps(
            {
                "actual_start": "2025-01-02",
                "actual_end": "2025-01-03",
                "trading_date_count": 2,
                "trading_dates": ["2025-01-02", "2025-01-03"],
            }
        ),
        encoding="utf-8",
    )
    assert builder._expected_interval_dates(
        run_kind="full_history",
        start="2025-01-02",
        end="2026-06-30",
        interval_contract_path=contract,
    ) == ("2025-01-02", "2025-01-03")

    with pytest.raises(ValueError, match="requires an interval contract"):
        builder._expected_interval_dates(
            run_kind="full_history",
            start="2025-01-02",
            end="2026-06-30",
            interval_contract_path=None,
        )
