import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pytest
from algobench.formal_calibration_quantiles import WeightedSupportRun

ROOT = Path(__file__).resolve().parents[3]


def module():
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("f40_component_benchmark_test", ROOT / "scripts/benchmark_open5m_f40_components.py")
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


@pytest.mark.parametrize("changed", [None, "matching_sha256", "weight"])
def test_component_benchmark_requires_exact_supports_and_stock_matching(tmp_path, changed):
    run = WeightedSupportRun(np.array([1., 2.]), np.array([.5, .5]), 3)
    a, b = tmp_path / "single.jsonl", tmp_path / "parallel.jsonl"
    row = {"code": "000001", "matching_sha256": "a" * 64, "candidates": 7,
        "worker_pid": 1, "worker_wall_seconds": 10., "worker_process_peak_rss_bytes": 1}
    a.write_text(json.dumps(row) + "\n")
    row.update(worker_pid=2, worker_wall_seconds=5., worker_process_peak_rss_bytes=2)
    if changed == "matching_sha256":
        row[changed] = "b" * 64
    b.write_text(json.dumps(row) + "\n")
    other = run if changed != "weight" else WeightedSupportRun(run.values.copy(),
        np.array([np.nextafter(.5, 1.), .5]), 3)
    arguments = (({"theta40_L": run}, a), ({"theta40_L": other}, b))
    if changed:
        with pytest.raises(ValueError):
            module().compare_matching(*arguments)
    else:
        assert module().compare_matching(*arguments)["passed"]
