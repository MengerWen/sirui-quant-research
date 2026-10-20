from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
from types import ModuleType


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/benchmark_intraday_ml_ae_gpu.py"


def _load_script():
    resource_stub = ModuleType("resource")
    temporary_resource = os.name == "nt" and "resource" not in sys.modules
    if temporary_resource:
        sys.modules["resource"] = resource_stub
    spec = importlib.util.spec_from_file_location("benchmark_intraday_ml_ae_gpu_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    finally:
        if temporary_resource and sys.modules.get("resource") is resource_stub:
            del sys.modules["resource"]
    return module


def test_script_loader_preserves_the_process_resource_module():
    before = sys.modules.get("resource")
    _load_script()
    assert sys.modules.get("resource") is before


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
