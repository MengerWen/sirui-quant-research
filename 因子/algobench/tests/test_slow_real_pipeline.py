from __future__ import annotations

from pathlib import Path
import os
import tempfile

import pytest

from algobench.cli import _run_one
from algobench.config import load_config
from algobench.paths import flags_path, lifecycle_path


@pytest.mark.slow
def test_one_stock_day_real_pipeline():
    if os.environ.get("RUN_ALGOBENCH_SLOW") != "1":
        pytest.skip("set RUN_ALGOBENCH_SLOW=1 to run real-data smoke test")
    cfg = load_config(Path(__file__).resolve().parents[1] / "configs" / "default.yaml")
    if not cfg.dataset_root.exists():
        pytest.skip(f"dataset not found: {cfg.dataset_root}")
    raw = dict(cfg.raw)
    raw["paths"] = dict(raw["paths"])
    temp_dir = Path(tempfile.mkdtemp(prefix="algobench_slow_"))
    raw["paths"]["output_root"] = str(temp_dir / "outputs")
    from algobench.config import BenchConfig, params_hash

    test_cfg = BenchConfig(
        raw=raw,
        path=cfg.path,
        output_root=temp_dir / "outputs",
        dataset_root=cfg.dataset_root,
        lowlat_src=cfg.lowlat_src,
        snapshot_src=cfg.snapshot_src,
        config_hash=params_hash(raw),
    )
    _run_one(test_cfg, "002141", "2024-01-02", force=True)
    assert lifecycle_path(test_cfg.output_root, "002141", "2024-01-02").exists()
    assert flags_path(test_cfg.output_root, "002141", "2024-01-02").exists()
