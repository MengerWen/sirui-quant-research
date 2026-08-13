from __future__ import annotations

import importlib.util
from pathlib import Path


ROOT = Path(__file__).parents[3]
SCRIPT = ROOT / "scripts/run_intraday_ml_scheduler_core_canary.py"


def _module():
    spec = importlib.util.spec_from_file_location("scheduler_core_canary", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_canary_has_static_two_mode_inventory_with_twelve_distinct_costs() -> None:
    module = _module()
    graphs = {
        mode: module._build_graph(mode, revision="a" * 40, base_cpu_seconds=0.01)
        for mode, _ in module.MODES
    }
    assert module.MODES == (("serial", 1), ("resource_aware", 12))
    assert len(module.CANARY_FAMILIES) == 12
    assert all(graph.total_units == 12 for graph in graphs.values())
    assert len({task.estimated_cost for task in graphs["serial"].tasks}) == 12
    assert [task.identity_payload() for task in graphs["serial"].tasks] == [
        task.identity_payload() for task in graphs["resource_aware"].tasks
    ]
    assert all(task.resource_request.gpu_tokens == 0 for task in graphs["serial"].tasks)


def test_comparison_is_observational_and_fail_closed() -> None:
    module = _module()
    graphs = {
        mode: module._build_graph(mode, revision="a" * 40, base_cpu_seconds=0.01)
        for mode, _ in module.MODES
    }
    workload_ids = [
        str(task.selection_context["workload_id"]) for task in graphs["serial"].tasks
    ]
    summary = {
        "result_order": workload_ids,
        "result_hashes": {item: f"hash:{item}" for item in workload_ids},
        "retry_verified": True, "heartbeat_verified": True,
        "token_audit": {"passed": True}, "lpt_verified": True,
        "wall_seconds": 10.0,
    }
    comparison = module._comparison(
        summary, {**summary, "wall_seconds": 5.0}, revision="a" * 40,
        cgroup={"cgroup": "/canary"}, graphs=graphs,
    )
    assert comparison["status"] == "pass"
    assert comparison["observational_comparison_only"] is True
    assert comparison["result_order_equal"] is True
    assert comparison["result_hashes_equal"] is True
    assert comparison["different_positive_cost_count"] == 12
    failed = module._comparison(
        summary,
        {**summary, "result_hashes": {**summary["result_hashes"], workload_ids[0]: "changed"}},
        revision="a" * 40, cgroup={"cgroup": "/canary"}, graphs=graphs,
    )
    assert failed["status"] == "fail"


def test_heartbeat_is_required_only_after_one_full_cadence() -> None:
    module = _module()
    assert module._heartbeat_audit(11.9, 30.0, []) == {
        "due": False, "observed_count": 0, "verified": True,
        "disposition": "not_due",
    }
    missing = module._heartbeat_audit(30.0, 30.0, [])
    assert missing["due"] is True and missing["verified"] is False
    observed = module._heartbeat_audit(
        70.0, 30.0, [{"pid": 123, "task_id": "serial:task"}],
    )
    assert observed["verified"] is True and observed["disposition"] == "observed"
