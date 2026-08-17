from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from algobench.ml.contracts import ContractError, load_contract_bundle
import algobench.ml.family_execution as family_execution
from algobench.ml.execution_contracts import family_resource_policy, make_task_spec
from algobench.ml.family_execution import (
    FAMILY_ADAPTER_REGISTRY,
    FROZEN_PREDICTIVE_FAMILIES,
    TaskInvocation,
    build_unified_execution_plan,
    family_adapter_registry_record,
    run_unified_family_execution,
)


CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


def _complete_value(family: str, delay: float = 0.0) -> dict[str, object]:
    time.sleep(delay)
    return {"status": "complete", "family": family, "value": family[::-1]}


def _fail_once_atomic(marker: str, family: str) -> dict[str, object]:
    path = Path(marker)
    try:
        with path.open("x", encoding="ascii") as handle:
            handle.write("first\n")
        raise RuntimeError("injected retry")
    except FileExistsError:
        return _complete_value(family)


def _always_fail() -> None:
    raise RuntimeError("injected terminal failure")


def _task(family: str, order: int):
    policy = family_resource_policy(family)
    return make_task_spec(
        order=order,
        stage=FAMILY_ADAPTER_REGISTRY[family].batch,
        family=family,
        selection_context={"kind": "integration_contract", "family": family},
        outer_fold="outer_00",
        inner_fold="inner_00",
        H=40,
        base_config={"family": family},
        base_config_path="configs/candidates.yaml",
        seed=20260804,
        checkpoint_group=None,
        input_hashes={"contract": "a" * 64},
        dependencies=(),
        resource_request=policy.request,
        estimated_cost=policy.estimated_cost,
        producer_revision="b" * 40,
        candidate=f"{family}:candidate",
        max_concurrency=policy.max_concurrency,
    )


def _invocation(family: str, order: int, function=_complete_value, args=None):
    return TaskInvocation(
        _task(family, order),
        function,
        tuple(args if args is not None else (family,)),
        adapter_api_version=FAMILY_ADAPTER_REGISTRY[family].api_version,
    )


def _contract():
    return {"runtime_compute": load_contract_bundle(CONFIG_DIR).stages["runtime_compute"]}


def test_registry_is_complete_single_scheduler_and_resource_safe() -> None:
    record = family_adapter_registry_record()
    assert tuple(FAMILY_ADAPTER_REGISTRY) == FROZEN_PREDICTIVE_FAMILIES
    assert record["family_count"] == 16
    assert record["scheduler_count"] == 1
    assert all(item["nested_scheduler"] is False for item in record["families"])
    assert FAMILY_ADAPTER_REGISTRY["raw_ridge"].to_dict()["max_concurrency"] == 10
    assert FAMILY_ADAPTER_REGISTRY["random_forest"].to_dict()["max_concurrency"] == 12
    assert FAMILY_ADAPTER_REGISTRY["pspline_gam"].to_dict()["resource_request"]["memory_bytes"] == 16 * 1024**3
    assert FAMILY_ADAPTER_REGISTRY["pspline_gam"].to_dict()["max_concurrency"] == 1
    assert FAMILY_ADAPTER_REGISTRY["ae_ridge"].to_dict()["resource_request"]["gpu_tokens"] == 0


def test_excluded_rf_adapter_is_audit_only_without_calibrated_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = family_execution.family_resource_policy

    def no_rf_policy(family: str):
        if family == "random_forest":
            raise ContractError("calibrated resource policy is absent for random_forest")
        return original(family)

    monkeypatch.setattr(family_execution, "family_resource_policy", no_rf_policy)
    registration = FAMILY_ADAPTER_REGISTRY["random_forest"]
    registration.validate()
    assert registration.to_dict()["resource_request"] is None
    assert registration.to_dict()["max_concurrency"] == 0


def test_unified_plan_is_static_dense_and_rejects_nested_scheduler() -> None:
    families = ("raw_ridge", "random_forest", "pspline_gam", "ae_ridge")
    plan = build_unified_execution_plan(
        tuple(_invocation(family, 99 - index) for index, family in enumerate(reversed(families))),
        expected_families=families,
    )
    assert plan.graph.total_units == len(families)
    assert tuple(task.family for task in plan.graph.tasks) == families
    assert tuple(task.order for task in plan.graph.tasks) == tuple(range(len(families)))
    assert plan.inventory_record()["static"] is True
    bad = TaskInvocation(
        _task("raw_ridge", 0), _complete_value, ("raw_ridge",),
        adapter_api_version=FAMILY_ADAPTER_REGISTRY["raw_ridge"].api_version,
        uses_nested_scheduler=True,
    )
    with pytest.raises(ContractError, match="scheduler-free"):
        build_unified_execution_plan((bad,), expected_families=("raw_ridge",))


def test_unified_execution_retries_reduces_and_publishes_each_family(tmp_path: Path) -> None:
    families = ("raw_ridge", "random_forest", "pspline_gam", "ae_ridge")
    marker = tmp_path / "retry.marker"
    invocations = []
    for index, family in enumerate(families):
        if family == "random_forest":
            invocations.append(_invocation(
                family, index, _fail_once_atomic, (str(marker), family),
            ))
        else:
            invocations.append(_invocation(
                family, index, _complete_value, (family, 0.003 * (len(families) - index)),
            ))
    plan = build_unified_execution_plan(invocations, expected_families=families)
    result = run_unified_family_execution(
        plan,
        _contract(),
        output_root=tmp_path / "output",
        scratch_root=tmp_path / "scratch",
        business_revision="b" * 40,
    )
    payload = json.loads(result.result_path.read_text(encoding="utf-8"))
    assert payload["status"] == "complete"
    assert payload["development_complete"] is True
    assert payload["restricted_label_roles_opened"] == []
    assert [item["family"] for item in payload["family_results"]] == list(families)
    assert any(event["event"] == "retry" for event in result.scheduler_events)
    for family in families:
        family_result = json.loads(
            (tmp_path / "output/families" / family / "FAMILY_RESULT.json").read_text(
                encoding="utf-8"
            )
        )
        assert family_result["status"] == "complete"
        assert family_result["atomic_publish"] is True
        assert family_result["restricted_label_roles_opened"] == []


def test_failure_never_publishes_complete_development(tmp_path: Path) -> None:
    plan = build_unified_execution_plan(
        (_invocation("raw_ridge", 0, _always_fail, ()),),
        expected_families=("raw_ridge",),
    )
    with pytest.raises(RuntimeError, match="terminal"):
        run_unified_family_execution(
            plan,
            _contract(),
            output_root=tmp_path / "failed-output",
            scratch_root=tmp_path / "failed-scratch",
            business_revision="b" * 40,
            retry_limit=0,
        )
    assert not (tmp_path / "failed-output/DEVELOPMENT_RESULT.json").exists()
    failure = json.loads(
        (tmp_path / "failed-output/DEVELOPMENT_FAILURE.json").read_text(encoding="utf-8")
    )
    assert failure["development_complete"] is False
    assert failure["eligible_as_parent"] is False
    assert failure["family_results_published"] == []
