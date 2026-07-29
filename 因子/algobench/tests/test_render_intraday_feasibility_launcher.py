from __future__ import annotations

import importlib.util
from pathlib import Path
import shlex
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "render_intraday_feasibility_launcher.py"


def _module():
    spec = importlib.util.spec_from_file_location("intraday_launcher", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_renderer_is_exact_guarded_and_shell_safe() -> None:
    module = _module()
    hostile = "/tmp/run with space/'quote;$(touch nope)"
    contract = module.LauncherContract(
        task_name="canary",
        business_revision="a" * 40,
        server_repo_path="/home/wenjie/hdd-store/sirui-quant-research",
        output_root=hostile,
        persistent_scratch_root="/tmp/persist with space",
        hot_scratch_root="/tmp/hot;false",
        study_config="因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v2.yaml",
        start="2026-03-25",
        end="2026-03-25",
        mode="bounded_debug",
        build_labels=False,
        canary_manifest="/tmp/canary ' manifest.json",
        runtime_cache_root="/tmp/runtime cache",
    )
    rendered = module.render_launcher(contract)

    assert rendered.startswith("#!/usr/bin/env bash\nset -Eeuo pipefail\n")
    assert f"OUTPUT_ROOT={shlex.quote(hostile)}" in rendered
    assert "source scripts/server-env.sh" in rendered
    assert "RUNTIME_CACHE_ROOT='/tmp/runtime cache'" in rendered
    assert 'test -f "$RUNTIME_CACHE_ROOT/READY"' in rendered
    assert 'test -f "$RUNTIME_CACHE_ROOT/REVISION"' in rendered
    assert 'test -f "$RUNTIME_CACHE_ROOT/TREE"' in rendered
    assert (
        'test "$(cat "$RUNTIME_CACHE_ROOT/REVISION")" = "$BUSINESS_REVISION"'
        in rendered
    )
    assert 'export SIRUI_REPO_ROOT="$RUNTIME_CACHE_ROOT/repo"' in rendered
    assert "--runtime-cache-root" in rendered
    assert 'test "$(git branch --show-current)" = "main"' in rendered
    assert 'test -z "$(git status --porcelain)"' in rendered
    assert 'test "$(git rev-parse HEAD)" = "$BUSINESS_REVISION"' in rendered
    assert 'test "$(git rev-parse origin/main)" = "$BUSINESS_REVISION"' in rendered
    assert 'test ! -e "$OUTPUT_ROOT"' in rendered
    assert "--no-resume" in rendered
    assert "\n  --resume" not in rendered
    assert "--memory-max 100G" in rendered
    assert "--lock-name heavy_task" in rendered
    assert "--watchdog-timeout 7200" in rendered
    assert "--watchdog-cpu-progress" in rendered
    assert rendered.count("--watchdog-path") >= 3
    assert (
        'export SIRUI_GUARD_RUNTIME_ROOT="$HOT_SCRATCH_ROOT/guard-runtime"'
        in rendered
    )
    assert "export SIRUI_HOT_SCRATCH_WARNING_BYTES=4294967296" in rendered
    assert "export SIRUI_HOT_SCRATCH_HARD_LIMIT_BYTES=8589934592" in rendered
    assert '--watchdog-path "$HOT_SCRATCH_ROOT"' in rendered
    assert (
        'find "$HOT_SCRATCH_ROOT" -mindepth 1 -depth -type d -empty -delete'
        in rendered
    )
    assert rendered.index('if [[ "$BUSINESS_EXIT_CODE" -eq 0 ]]') < rendered.index(
        "--finalize"
    )
    assert 'if [[ "$BUSINESS_EXIT_CODE" -ne 0 ]]' in rendered
    assert '--business-exit-code "$BUSINESS_EXIT_CODE"' in rendered
    assert "printenv" not in rendered and "\nenv\n" not in rendered
    assert "<PLACEHOLDER>" not in rendered
    assert "__BUSINESS_REVISION__" not in rendered


def test_renderer_registers_fixed_policy_tasks_and_report_finalizer() -> None:
    module = _module()

    assert "single_day_fixed_policy" in module.TASK_NAMES
    assert "five_day_kernel_calibration" in module.TASK_NAMES
    contract = module.LauncherContract(
        task_name="single_day_fixed_policy",
        business_revision="a" * 40,
        server_repo_path="/repo",
        output_root="/out",
        persistent_scratch_root="/persist",
        hot_scratch_root="/hot",
        study_config="study.yaml",
        start="2026-03-25",
        end="2026-03-25",
        mode="sufficient_stream",
        build_labels=False,
    )
    rendered = module.render_launcher(contract)

    assert "build_fixed_candidate_policy_report.py" in rendered
    assert "--guard-pointer \"$GUARD_POINTER\"" in rendered
    assert "$OUTPUT_ROOT/fixed_candidate_policy_report.json" in rendered


def test_renderer_rejects_non_exact_revision_and_missing_canary_manifest() -> None:
    module = _module()
    values = dict(
        task_name="canary",
        business_revision="bad",
        server_repo_path="/repo",
        output_root="/out",
        persistent_scratch_root="/persist",
        hot_scratch_root="/hot",
        study_config="study.yaml",
        start="2026-03-25",
        end="2026-03-25",
        mode="bounded_debug",
        build_labels=False,
    )
    with pytest.raises(ValueError, match="business_revision"):
        module.LauncherContract(**values).validate()
    values["business_revision"] = "b" * 40
    with pytest.raises(ValueError, match="canary requires"):
        module.LauncherContract(**values).validate()
    with pytest.raises(ValueError, match="runtime_cache_root"):
        module.LauncherContract(
            **values,
            canary_manifest="/canary.json",
            runtime_cache_root="relative/cache",
        ).validate()


def test_evaluation_smoke_requires_one_day_labels_and_canary_manifest() -> None:
    module = _module()
    values = dict(
        task_name="evaluation_smoke",
        business_revision="b" * 40,
        server_repo_path="/repo",
        output_root="/out",
        persistent_scratch_root="/persist",
        hot_scratch_root="/hot",
        study_config="study.yaml",
        start="2026-04-01",
        end="2026-04-01",
        mode="sufficient_stream",
        build_labels=True,
        canary_manifest="/evidence/CANARY_MANIFEST.json",
        frozen_parameters_root="/frozen",
    )
    module.LauncherContract(**values).validate()

    without_manifest = dict(values, canary_manifest=None)
    with pytest.raises(ValueError, match="evaluation_smoke requires --canary-manifest"):
        module.LauncherContract(**without_manifest).validate()

    without_labels = dict(values, build_labels=False)
    with pytest.raises(ValueError, match="evaluation_smoke requires --build-labels"):
        module.LauncherContract(**without_labels).validate()

    multiple_days = dict(values, end="2026-04-02")
    with pytest.raises(ValueError, match="evaluation_smoke requires exactly one day"):
        module.LauncherContract(**multiple_days).validate()


def test_canary_selector_uses_closed_open_factor_window() -> None:
    wrapper = (
        REPO_ROOT
        / "scripts"
        / "run_intraday_feasibility_server_task.sh"
    ).read_text(encoding="utf-8")

    assert "data_time>='{day} 09:30:00'" in wrapper
    assert "data_time<'{day} 09:33:00'" in wrapper


def test_evaluation_full_records_three_fail_closed_stages() -> None:
    wrapper = (
        REPO_ROOT
        / "scripts"
        / "run_intraday_feasibility_server_task.sh"
    ).read_text(encoding="utf-8")

    assert "stage_begin panel_labels" in wrapper
    assert "stage_begin factor_evaluation" in wrapper
    assert "stage_begin output_validation" in wrapper
    assert "scripts/evaluate_formal_factors.py" in wrapper
    assert "scripts/validate_intraday_study_outputs.py" in wrapper
    assert wrapper.index("stage_begin panel_labels") < wrapper.index(
        "stage_begin factor_evaluation"
    ) < wrapper.index("stage_begin output_validation")
