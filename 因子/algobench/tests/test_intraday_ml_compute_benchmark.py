from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = ROOT / "scripts/benchmark_intraday_ml_compute.py"


def _module():
    spec = importlib.util.spec_from_file_location("benchmark_intraday_ml_compute", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_representative_indices_are_fixed_and_unique() -> None:
    module = _module()
    assert (module.ROOT / "PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml").is_file()
    assert module._representative_indices(3) == (0, 1, 2)
    assert module._representative_indices(10) == (2, 4, 6)
    with pytest.raises(RuntimeError, match="at least three"):
        module._representative_indices(2)


def test_fixed_task_inventory_covers_two_contexts_and_every_family() -> None:
    module = _module()
    candidate_table = yaml.safe_load(
        (ROOT / "因子/algobench/configs/intraday_ml_candidate_tables_v1.yaml").read_text(
            encoding="utf-8"
        )
    )
    subset = {
        "feature_inventory_logical_hash": "f" * 64,
        "contexts": [
            {
                "context_id": "context_1",
                "npz_path": "/scratch/context_1.npz",
                "npz_sha256": "1" * 64,
            },
            {
                "context_id": "context_2",
                "npz_path": "/scratch/context_2.npz",
                "npz_sha256": "2" * 64,
            },
        ],
    }
    first, group_counts = module._task_inventory(subset, candidate_table)
    second, repeated_counts = module._task_inventory(subset, candidate_table)
    assert first == second
    assert group_counts == repeated_counts
    assert sum(group_counts.values()) == 988
    assert len(first) == 78
    assert len({task["task_id"] for task in first}) == 78
    expected_families = set(module.PREDICTIVE_FAMILIES)
    assert {task["family"] for task in first} == expected_families
    for context in ("context_1", "context_2"):
        for family in expected_families:
            tasks = [
                task for task in first
                if task["context_id"] == context and task["family"] == family
            ]
            assert [task["representative_number"] for task in tasks] == [1, 2, 3]
    assert all(
        task["frozen_base_row"]["min_data_in_leaf"] == 500
        for task in first if task["family"] == "lightgbm"
    )
    assert all(
        task["frozen_base_row"]["base_depth"] == 2
        for task in first if task["family"] == "adaboost"
    )


def test_immutable_json_writer_refuses_overwrite(tmp_path: Path) -> None:
    module = _module()
    target = tmp_path / "artifact.json"
    module._write_new_json(target, {"value": 1})
    with pytest.raises(RuntimeError, match="already exists"):
        module._write_new_json(target, {"value": 2})
    assert target.read_text(encoding="utf-8").endswith("\n")


def test_worker_imports_the_contract_error_that_it_handles() -> None:
    source = inspect.getsource(_module().worker)
    assert "from algobench.ml.contracts import ContractError, logical_hash" in source
    assert "except ContractError as exc:" in source


def test_quick_benchmark_uses_bounded_parallel_subprocesses() -> None:
    source = inspect.getsource(_module().run_benchmark)
    assert "ThreadPoolExecutor(max_workers=args.workers)" in source
    assert "executor.map" in source
