from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
from types import ModuleType


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/benchmark_intraday_ml_ae_gpu.py"


def _load_script():
    if os.name == "nt":
        sys.modules.setdefault("resource", ModuleType("resource"))
    spec = importlib.util.spec_from_file_location("benchmark_intraday_ml_ae_gpu_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cpu_worker_hides_cuda_before_importing_torch(monkeypatch) -> None:
    module = _load_script()
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")

    assert module.configure_worker_device_visibility("cpu") == ""
    assert os.environ["CUDA_VISIBLE_DEVICES"] == ""


def test_cuda_worker_preserves_admin_device_mapping(monkeypatch) -> None:
    module = _load_script()
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "3")

    assert module.configure_worker_device_visibility("cuda:0") == "3"
    assert os.environ["CUDA_VISIBLE_DEVICES"] == "3"
