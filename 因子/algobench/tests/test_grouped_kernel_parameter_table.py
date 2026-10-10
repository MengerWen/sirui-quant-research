import copy
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.formal_calibration_scope import FULL_DATES_SHA256
from algobench.formal_grouped_kernel_parameters import reconstruct_parameters, validate_full_inventory
from algobench.grouped_calibration_precheck import KERNELS
from algobench.grouped_kernel_calibration import file_sha256

ROOT = Path(__file__).resolve().parents[3]


def fixture_pack():
    pack = {"schema_version": "grouped_kernel_calibration_szse_v1", "canary": False,
            "feature_definitions": {"market_layer": {"feature": "market", "equal_to_edge": "lower_bucket"}},
            "models": {"test": {"features": ["x"], "intercept": 0., "coefficients": [1.]}},
            "kernels": {}, "boundaries": {},
            "fallback": {"levels": ["cell", "stock_only", "market_only", "shared"],
                         "missing_stock_feature": "market_only", "missing_market_feature": "stock_only",
                         "missing_both": "shared", "empty_cell": ["market_only", "shared"],
                         "empty_stock_only": ["shared"], "empty_market_only": ["shared"]}}
    rows = []
    for kernel in KERNELS:
        pack["kernels"][kernel] = {"stock_layer": {"feature": "model.test"}, "market_layer": {"k": 2}}
        pack["boundaries"][kernel] = {"stock_edges": [1.], "market_edges": [1.], "has_market_layer": True}
        for level, keys in (("cell", [(s, m) for s in range(2) for m in range(2)]),
                            ("stock_only", [(s, -1) for s in range(2)]),
                            ("market_only", [(-1, m) for m in range(2)]), ("shared", [(-1, -1)])):
            for s, m in keys:
                center = float(10 + s + m)
                rows.append({"kernel": kernel, "level": level, "stock_bucket": s, "market_bucket": m,
                             "m": center, "theta": center / np.log(2)})
    return pack, pd.DataFrame(rows)


def test_frozen_raw_prediction_lower_edges_and_missing_feature_fallback():
    pack, cells = fixture_pack()
    frame = pd.DataFrame({"date": pd.date_range("2026-04-20", periods=4),
                          "code": ["000001"] * 4, "x": [1., np.nan, 2., np.nan],
                          "market": [1., 2., np.nan, np.nan]})
    table, usage = reconstruct_parameters(frame, pack, cells)
    for kernel in KERNELS:
        assert table[kernel + "__stock_bucket"].tolist() == [0, -1, 1, -1]
        assert table[kernel + "__market_bucket"].tolist() == [0, 1, -1, -1]
        assert table[kernel + "__level"].tolist() == ["cell", "market_only", "stock_only", "shared"]
        np.testing.assert_array_equal(table[kernel], np.array([10., 10., 10., 8.]) / np.log(2))
    pack["input"] = {"stock_days": 4}
    pack["fallback_usage"] = usage
    validate_full_inventory(table, usage, pack, table.date.tolist())
    changed = copy.deepcopy(usage)
    changed[0]["stock_days"] += 1
    with pytest.raises(ValueError, match="fallback usage"):
        validate_full_inventory(table, changed, pack, table.date.tolist())


def test_empty_cell_resolves_to_available_sealed_fallback():
    pack, cells = fixture_pack()
    cells.loc[cells.level == "cell", ["m", "theta"]] = np.nan
    frame = pd.DataFrame({"date": ["2026-04-22"], "code": ["300001"], "x": [1.], "market": [1.]})
    table, _ = reconstruct_parameters(frame, pack, cells)
    assert table.theta_events__level.tolist() == ["market_only"]
    assert table.theta_events.iloc[0] == 9. / np.log(2)
    cells.loc[cells.level == "market_only", "theta"] = 123.
    with pytest.raises(ValueError, match="sealed parameter cell"):
        reconstruct_parameters(frame, pack, cells)


def test_canary_manifest_records_verified_shard_identity_and_rejects_corruption(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("parameter_table_builder", ROOT / "scripts/build_grouped_kernel_parameter_table.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.subprocess, "check_output", lambda *a, **k: "revision\n")
    pack, cells = fixture_pack()
    cell_path = tmp_path / "cells.parquet"
    cells.to_parquet(cell_path, index=False)
    dates_file = ROOT / "因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt"
    days = dates_file.read_text(encoding="utf-8").splitlines()[:2]
    panel = tmp_path / "panel.parquet"
    pd.DataFrame({"date": days, "code": ["000001"] * 2, "x": [1., 2.], "market": [1., 2.]}).to_parquet(panel)
    pack.update(panel_sha256=file_sha256(panel), files={"cells.parquet": file_sha256(cell_path)},
                input={"dates": {"sha256": FULL_DATES_SHA256}})
    pack_path = tmp_path / "pack.json"
    pack_path.write_text(json.dumps(pack), encoding="utf-8")
    args = module.parse_args(["--pack", str(pack_path), "--expected-pack-sha256", file_sha256(pack_path),
                              "--panel", str(panel), "--dates-file", str(dates_file),
                              "--output-root", str(tmp_path / "output"), "--expected-revision", "revision",
                              "--progress-path", str(tmp_path / "progress.json"), "--only-dates", *days])
    assert module.run(args) == 0
    manifest = json.loads((args.output_root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["stock_days"] == 2 and manifest["canary"] and manifest["theta_cell_equality"]
    for row in manifest["files"]:
        assert file_sha256(args.output_root / row["path"]) == row["sha256"]
        assert len(pd.read_parquet(args.output_root / row["path"])) == row["rows"]
    cell_path.write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="component hash mismatch"):
        module.run(args)
