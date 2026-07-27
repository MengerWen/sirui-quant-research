from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

from algobench.formal_engine import (
    PreregisterCatalog,
    required_historical_baseline_kinds,
)
from algobench.formal_pair_reducers import (
    TRANSFORM_PAIR_LOGICS,
    _is_response_logic,
)
from algobench.formal_scorers import build_formal_scorer_registry
from algobench.formal_study import load_formal_study


REPO_ROOT = Path(__file__).resolve().parents[3]
RUNNER = REPO_ROOT / "scripts" / "run_2026q2_intraday_continuation.sh"
CANARY = REPO_ROOT / "scripts" / "run_formal_response_canary.sh"
CANARY_COMPARATOR = (
    REPO_ROOT / "scripts" / "compare_formal_response_canaries.py"
)
CANARY_SELECTION = (
    REPO_ROOT / "scripts" / "freeze_formal_response_canary_inventory.py"
)
HANDOFF = REPO_ROOT / "scripts" / "import_intraday_calibration_handoff.py"
PERFORMANCE_PLAN = (
    REPO_ROOT
    / "PLAN"
    / "2026-07-24-2026Q2日内正式因子Scorer与Response全流程性能优化实施计划.md"
)
STUDY_CONFIG = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_2026q2.yaml"
)
FEASIBILITY_STUDY_CONFIG = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v2.yaml"
)
FEASIBILITY_REGISTRY = (
    REPO_ROOT
    / "PLAN"
    / "factor_preregister_2026q2_intraday_feasibility_v2.yaml"
)


def _load_handoff():
    spec = importlib.util.spec_from_file_location(
        "import_intraday_calibration_handoff",
        HANDOFF,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {HANDOFF}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_intraday_runner_executes_only_the_selected_formal_binding():
    text = RUNNER.read_text(encoding="utf-8")

    assert "--evaluation-id intraday_open3m_vwap0944_0945_v1" in text
    assert "formal_evaluation_intraday_2026q2_v1.yaml" in text
    assert "factor_preregister_2026q2_intraday.yaml" in text
    assert "build_idio_decomposition.py" not in text
    assert "build_nonrandom_placebo.py" not in text
    assert "--formal-label-config" not in text
    assert "scripts/fetch_l1_turnover.py" not in text
    assert "scripts/build_liquidity_groups.py" not in text
    assert "q2_calibration_panel" not in text
    assert "--watchdog-timeout 7200" in text
    assert "--watchdog-cpu-progress" in text
    assert "--watchdog-cpu-min-delta-seconds 1" in text


def test_v2_feasibility_binding_is_intraday_only_and_loadable():
    study = load_formal_study(FEASIBILITY_STUDY_CONFIG)

    assert study.study_id == "formal_logic_intraday_feasibility_2026q2_v2"
    assert study.evaluation_ids == (
        "intraday_open3m_vwap0944_0945_v1",
    )
    assert study.registry == FEASIBILITY_REGISTRY.resolve()
    assert study.scope_inventory.active_window_tokens == ("win_0930_0933",)


def test_response_canary_is_label_free_fresh_and_uses_all_registered_specs():
    text = CANARY.read_text(encoding="utf-8")

    assert "SIRUI_RUNTIME_BUNDLE_ROOT" in text
    assert "SIRUI_SOURCE_CALIBRATION_OUTPUT_ROOT" not in text
    assert "SIRUI_SOURCE_CALIBRATION_RUN_ID" not in text
    assert "SIRUI_SOURCE_CALIBRATION_REVISION" not in text
    assert "test ! -e \"$STUDY_ROOT\"" in text
    assert "test ! -e \"$SCRATCH_ROOT\"" in text
    assert '[[ "$STUDY_ROOT" == /tmp/* ]]' in text
    assert '[[ "$SCRATCH_ROOT" == /tmp/* ]]' in text
    assert "--start \"$SIRUI_CANARY_DATE\"" in text
    assert "--end \"$SIRUI_CANARY_DATE\"" in text
    assert "--codes \"$SIRUI_CANARY_CODES\"" in text
    assert "--phase evaluation" in text
    assert "--no-build-labels" in text
    assert "--capture-exactness-evidence" in text
    assert "--materialized-day-limit 1" in text
    assert "--compute-queue-depth 18" in text
    assert "--frozen-parameters-root \"$SIRUI_RUNTIME_BUNDLE_ROOT\"" in text
    assert "import_intraday_calibration_handoff.py" not in text
    assert "CALIBRATION_HANDOFF.json" not in text
    assert 'ln -s "$REFERENCE_ROOT" "$ROOT/anchors/raw/reference"' in text
    assert ".source_reference.artifacts" in text
    assert "RUNTIME_BUNDLE.json" in text
    assert "pending_parameter_set_count" in text
    assert "factor_preregister_2026q2_intraday.yaml" in text
    assert "--evaluation-id intraday_open3m_vwap0944_0945_v1" in text
    assert "--specification" not in text
    assert "date=$SIRUI_CANARY_DATE" in text
    assert "test ! -e \"$EVALUATION_BUCKET\"" in text


def test_response_acceptance_scope_is_small_only_and_uses_open3m_panel():
    comparator = CANARY_COMPARATOR.read_text(encoding="utf-8")
    selection = CANARY_SELECTION.read_text(encoding="utf-8")

    assert 'window_token: str = "win_0930_0933"' in comparator
    assert 'default="win_0930_0933"' in comparator
    assert 'choices=("small",)' in selection
    assert "002811" not in selection
    assert '"medium"' not in selection


def test_response_performance_plan_has_no_medium_canary_gate():
    text = PERFORMANCE_PLAN.read_text(encoding="utf-8")

    assert "002811" not in text
    assert "medium-stock-comparison" not in text
    assert "### Task 13：完整 2026-04-01 单日真实验收" in text
    assert "### Task 14：用户 Gate 和 Q2 启动准备" in text
    assert "### Task 15：" not in text


def test_intraday_active_response_inventory_is_dynamic_and_baseline_free():
    study = load_formal_study(STUDY_CONFIG)
    registry = build_formal_scorer_registry()
    catalog = PreregisterCatalog.from_path(
        study.registry,
        frozen_parameters_path=None,
    )
    specifications = catalog.supported_specifications(registry)
    pair_transforms = tuple(
        specification
        for specification in specifications
        if specification.base_logic in TRANSFORM_PAIR_LOGICS
        and specification.matching != "match_na"
    )
    response_transforms = tuple(
        specification
        for specification in pair_transforms
        if _is_response_logic(specification.base_logic)
    )

    assert len(specifications) == 58
    assert sum(len(item.record_ids) for item in specifications) == 174
    assert len(pair_transforms) == 15
    assert len(response_transforms) == 9
    assert all(
        not specification.specification_id.startswith("f50_")
        for specification in specifications
    )
    assert required_historical_baseline_kinds(catalog, registry) == (
        "activity",
    )


def test_source_guard_evidence_requires_natural_success(tmp_path):
    module = _load_handoff()
    revision = "a" * 40
    run_id = "source-run"
    source_root = tmp_path / "algobench"
    guard_root = source_root / "reports" / "study_runs" / run_id / "guards"
    guard_root.mkdir(parents=True)
    manifest = tmp_path / "guard.json"
    manifest.write_text(
        json.dumps(
            {
                "git_revision": revision,
                "exit_code": 0,
                "termination_reason": None,
                "guard_error": None,
                "watchdog": {"triggered": False},
            }
        ),
        encoding="utf-8",
    )
    pointer = guard_root / f"q2_calibration_panel_{revision[:8]}.manifest_path"
    pointer.write_text(str(manifest), encoding="utf-8")

    evidence = module._guard_evidence(source_root, run_id, revision)

    assert evidence["natural_completion"] is True
    assert evidence["exit_code"] == 0


def test_handoff_links_only_calibration_dates_under_an_independent_window_root(
    tmp_path,
):
    module = _load_handoff()
    source = tmp_path / "source" / "win_0930_0933"
    target = tmp_path / "target" / "win_0930_0933"
    dates = ("2026-03-23", "2026-03-24")
    for day in dates:
        day_root = source / f"date={day}"
        day_root.mkdir(parents=True)
        (day_root / "manifest.json").write_text("{}", encoding="utf-8")

    imported_file_count = module._import_window_dates(source, target, dates)

    assert imported_file_count == len(dates)
    assert target.is_dir()
    assert not target.is_symlink()
    assert tuple(path.name for path in sorted(target.iterdir())) == tuple(
        f"date={day}" for day in dates
    )
    for day in dates:
        target_day = target / f"date={day}"
        assert target_day.is_dir()
        assert not target_day.is_symlink()
        source_manifest = source / f"date={day}" / "manifest.json"
        target_manifest = target_day / "manifest.json"
        assert source_manifest.read_bytes() == target_manifest.read_bytes()
        assert source_manifest.resolve() != target_manifest.resolve()
    q2_day = target / "date=2026-04-01"
    q2_day.mkdir()
    assert q2_day.resolve().is_relative_to(target.resolve())
    assert not (source / q2_day.name).exists()
