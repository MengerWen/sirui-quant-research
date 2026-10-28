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
    spec = importlib.util.spec_from_file_location("f40_resource_pipeline_test", ROOT / "scripts/benchmark_open5m_f40_resource_pipeline.py")
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


@pytest.mark.parametrize("change", [None, "weight", "eligible", "count", "matching", "duplicate"])
def test_complete_stage_comparison_checks_exact_supports_receipts_and_stock_audits(tmp_path, change):
    run = WeightedSupportRun(np.array([1., 2.]), np.array([.5, .5]), 3)
    other = run
    if change == "weight":
        other = WeightedSupportRun(run.values.copy(), np.array([np.nextafter(.5, 1.), .5]), 3)
    elif change == "eligible":
        other = WeightedSupportRun(run.values.copy(), run.weights.copy(), 4)
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    row = {"code": "000001", "matching_sha256": "a" * 64, "candidates": 7,
           "worker_pid": 1, "worker_wall_seconds": 10., "worker_process_peak_rss_bytes": 1}
    a.write_text(json.dumps(row) + "\n")
    row.update(worker_pid=2, worker_wall_seconds=5., worker_process_peak_rss_bytes=2)
    if change == "matching":
        row["matching_sha256"] = "b" * 64
    b.write_text((json.dumps(row) + "\n") * (2 if change == "duplicate" else 1))
    receipt = {"counts": {"candidates": 7}, "eligible": {"theta40_L": 3}, "completed_stocks": 1,
               "parameters": {"lambda40": .1}, "facts_sha256": "c" * 64, "identity_sha256": "d" * 64}
    actual = {**receipt, "counts": {"candidates": 8}} if change == "count" else receipt
    args = (({"theta40_L": run}, a, receipt), ({"theta40_L": other}, b, actual))
    if change:
        with pytest.raises(ValueError):
            module().compare_stage(*args)
    else:
        assert module().compare_stage(*args)["passed"]


def test_daily_episode_audit_is_compared_without_stock_keys(tmp_path):
    run = WeightedSupportRun(np.array([1.]), np.array([1.]), 1)
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    row = {"date": "2024-12-30", "source_day_pack_sha256": "a" * 64, "completed_stocks": 2848}
    a.write_text(json.dumps(row) + "\n")
    b.write_text(json.dumps(row) + "\n")
    receipt = {"counts": {}, "completed_stocks": 2848}
    assert module().compare_stage(({"episode": run}, a, receipt), ({"episode": run}, b, receipt))["passed"]
    row["source_day_pack_sha256"] = "b" * 64
    b.write_text(json.dumps(row) + "\n")
    assert module().compare_stage(({"episode": run}, a, receipt), ({"episode": run}, b, receipt))["passed"]
    row["completed_stocks"] -= 1
    b.write_text(json.dumps(row) + "\n")
    with pytest.raises(ValueError, match="stock audit"):
        module().compare_stage(({"episode": run}, a, receipt), ({"episode": run}, b, receipt))


@pytest.mark.parametrize("change", [None, "date", "revision", "acceptance"])
def test_canary_validates_complete_two_date_container(tmp_path, monkeypatch, change):
    module()
    import _open5m_structural_canary_sources as source
    root = tmp_path / "collection"
    (root / "daily_supports").mkdir(parents=True)
    dates = sorted(source.DATES)
    (root / "daily_supports/manifest.json").write_text(json.dumps({"dates": dates}))
    (root / "run_summary.json").write_text(json.dumps({"business_revision": "revision" if change != "revision" else "other"}))
    (root / "business_correctness.json").write_text(json.dumps({
        "passed": change != "acceptance", "dates": dates if change != "date" else dates[:1]}))
    checked = []
    def validate(path, **kwargs):
        checked.append(kwargs)
        return {}, [{"date": day, "sha256": day} for day in dates]
    monkeypatch.setattr(source, "validate_daily_manifest", validate)
    if change:
        with pytest.raises(ValueError, match="acceptance"):
            source.validated_canary_rows([root, root], "revision")
    else:
        rows = source.validated_canary_rows([root, root], "revision")
        assert [row["date"] for row in rows] == dates
        assert len(checked) == 1
        assert checked[0]["expected_dates"] == tuple(dates)


def test_stage_date_schedule_uses_serial_anchor_and_two_date_cost_and_match():
    sys.path.insert(0, str(ROOT / "scripts"))
    from calibrate_open5m_f40_stages import stage_concurrency
    assert [stage_concurrency(stage, 2) for stage in ("episode", "anchor", "cost", "match_1")] == [2, 1, 2, 2]
    assert stage_concurrency("anchor", 2, {"anchor": 2}) == 2
    with pytest.raises(ValueError, match="date budget"):
        stage_concurrency("cost", 2, {"cost": 3})


def test_anchor_workers_reserve_one_archive_cpu_per_active_date():
    from calibrate_open5m_f40_stages import stage_workers
    assert [stage_workers('anchor',16,n) for n in (1,2,3)]==[15,14,13]
    assert stage_workers('cost',16,3)==16
    assert stage_workers('anchor',8,3)==8
