from copy import deepcopy
import importlib.util
from pathlib import Path

import pytest


def comparator():
    path = Path(__file__).resolve().parents[3]/"scripts/compare_open5m_structural_observations.py"
    spec = importlib.util.spec_from_file_location("structural_observation_comparison", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("changed", [None, "f85", "coverage", "metadata", "enabled"])
def test_disabled_support_canary_checks_all_retained_arrays_counts_and_daily_boards(tmp_path, monkeypatch, changed):
    module = comparator()
    reference, actual = tmp_path/"before", tmp_path/"after"
    reference.mkdir(); actual.mkdir()
    for root in (reference, actual):
        (root/"day_pack.arrow").write_bytes(b"receipt-bound-pack")
    a = {"supports": {("f85.two_sided_best_depth", "stock", "000001"): ("sha", 3, 2)},
        "coverage": {"f85.two_sided_best_depth": {"eligible": 3}}, "date": "2025-04-02",
        "stock_metadata": {"000001": {"board": "MainBoard"}}, "universe_hash": "same",
        "facts": [{"code": "000001"}], "no_evidence_codes": []}
    b = deepcopy(a)
    for name in module.R19_ONLY_SUPPORTS:
        a["supports"][name, "support", "global"] = ("r19", 3, 2)
        a["coverage"][name] = {"eligible": 3}
    if changed == "f85": b["supports"]["f85.two_sided_best_depth", "stock", "000001"] = ("different", 3, 2)
    if changed == "coverage": b["coverage"]["f85.two_sided_best_depth"]["eligible"] = 2
    if changed == "metadata": b["stock_metadata"]["000001"]["board"] = "GEM"
    if changed == "enabled": b["supports"]["lambda_RV.v32", "support", "global"] = ("r19", 3, 2)
    monkeypatch.setattr(module, "observation_identity", lambda root: deepcopy(a if root == reference else b))
    if changed:
        with pytest.raises(ValueError):
            module.compare(reference, actual, r19_only_supports_disabled=True)
    else:
        result = module.compare(reference, actual, r19_only_supports_disabled=True)
        assert result["passed"] and result["support_count"] == 1
        assert result["disabled_r19_only_supports"] == sorted(module.R19_ONLY_SUPPORTS)
