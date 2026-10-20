from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_labels_d1_1030.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("build_labels_d1_1030_cli", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_cli_defaults_and_forwards_fixed_scheduler_settings(monkeypatch) -> None:
    module = _load_module()
    captured: dict[str, object] = {}
    cfg = SimpleNamespace(
        output_root=Path("/tmp/output"),
        vwap_source="rqdata",
        config_hash="config",
    )
    batch = SimpleNamespace(
        fingerprint="batch",
        anchor_date=pd.Timestamp("2026-07-01"),
    )
    result = SimpleNamespace(
        dates=(),
        processed_dates=(),
        skipped_dates=(),
        scheduler_dates=(),
    )
    def load_config(path, *, output_root):
        assert output_root is None
        return cfg
    monkeypatch.setattr(module, "load_formal_label_config", load_config)
    monkeypatch.setattr(module, "load_rqdata_price_batch", lambda value: batch)
    monkeypatch.setattr(
        module,
        "read_rqdata_vwap_audit",
        lambda output_root: {"passed": True},
    )

    def fake_run_formal_label_build(**kwargs):
        captured.update(kwargs)
        return result

    monkeypatch.setattr(
        module,
        "run_formal_label_build",
        fake_run_formal_label_build,
    )

    assert module.main([]) == 0
    assert {
        key: captured[key]
        for key in (
            "extract_workers",
            "compute_workers",
            "parser_threads_per_stream",
            "emit_stock_day_progress",
        )
    } == {
        "extract_workers": 4,
        "compute_workers": 8,
        "parser_threads_per_stream": 8,
        "emit_stock_day_progress": True,
    }
