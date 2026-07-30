from __future__ import annotations

import importlib.util
from pathlib import Path
import shlex
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = (
    REPO_ROOT
    / "scripts"
    / "render_intraday_feasibility_resume_launcher.py"
)
BUSINESS_REVISION = "a429f9f99b2e5a1475ea39d9529f64003461b423"


def _module():
    spec = importlib.util.spec_from_file_location(
        "render_intraday_feasibility_resume_launcher",
        SCRIPT,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _contract(module, **overrides):
    values = {
        "business_revision": BUSINESS_REVISION,
        "execution_revision": "b" * 40,
        "server_repo_path": "/home/wenjie/hdd-store/sirui-quant-research",
        "source_output_root": (
            "/home/wenjie/hdd-store/outputs/sirui/"
            "open3m-continuous-feasibility/"
            "open3m_evaluation_full_20260729T205508Z_a429f9f9"
        ),
        "source_scratch_root": (
            "/home/wenjie/hdd-store/scratch/sirui/"
            "open3m-continuous-feasibility/"
            "open3m_evaluation_full_20260729T205508Z_a429f9f9"
        ),
        "source_hot_root": (
            "/tmp/sirui-open3m-continuous-feasibility-"
            "open3m_evaluation_full_20260729T205508Z_a429f9f9"
        ),
        "continuation_id": (
            "open3m_evaluation_full_resume_20260730T010203Z_"
            "a429f9f9_bbbbbbbb"
        ),
        "continuation_root": (
            "/home/wenjie/hdd-store/outputs/sirui/"
            "open3m-continuous-feasibility/"
            "open3m_evaluation_full_20260729T205508Z_a429f9f9/"
            "continuations/open3m_evaluation_full_resume_"
            "20260730T010203Z_a429f9f9_bbbbbbbb"
        ),
        "persistent_scratch_root": (
            "/home/wenjie/hdd-store/scratch/sirui/"
            "open3m-continuous-feasibility/"
            "open3m_evaluation_full_resume_"
            "20260730T010203Z_a429f9f9_bbbbbbbb"
        ),
        "hot_scratch_root": (
            "/tmp/sirui-open3m-resume-open3m_evaluation_full_resume_"
            "20260730T010203Z_a429f9f9_bbbbbbbb"
        ),
        "study_config": (
            "/home/wenjie/hdd-store/sirui-quant-research/"
            "因子/algobench/configs/"
            "formal_logic_intraday_feasibility_2026q2_v4.yaml"
        ),
        "task17_readiness": (
            "/home/wenjie/hdd-store/scratch/sirui/"
            "open3m-continuous-feasibility/"
            "open3m_task17_readiness_20260729T205312Z_a429f9f9/"
            "TASK17_READINESS.json"
        ),
        "notebook_local_root": (
            "/home/wenjie/sirui-notebook-cache/"
            "open3m_evaluation_full_resume_"
            "20260730T010203Z_a429f9f9_bbbbbbbb"
        ),
    }
    values.update(overrides)
    return module.ResumeLauncherContract(**values)


def test_resume_renderer_is_exact_guarded_and_shell_safe() -> None:
    module = _module()
    continuation_id = _contract(module).continuation_id
    hostile = (
        "/tmp/resume with space/'quote;$(touch nope)/" + continuation_id
    )
    contract = _contract(
        module,
        persistent_scratch_root=hostile,
        hot_scratch_root="/tmp/hot;false-" + continuation_id,
    )

    rendered = module.render_launcher(contract)

    assert rendered.startswith("#!/usr/bin/env bash\nset -Eeuo pipefail\n")
    assert f"PERSISTENT_SCRATCH_ROOT={shlex.quote(hostile)}" in rendered
    assert "source scripts/server-env.sh" in rendered
    assert 'test "$(git branch --show-current)" = main' in rendered
    assert 'test -z "$(git status --porcelain)"' in rendered
    assert 'test "$(git rev-parse HEAD)" = "$EXECUTION_REVISION"' in rendered
    assert (
        'test "$(git rev-parse origin/main)" = "$EXECUTION_REVISION"'
        in rendered
    )
    assert "git diff --exit-code" in rendered
    assert 'test -d "$SOURCE_OUTPUT"' in rendered
    assert 'test -d "$SOURCE_SCRATCH"' in rendered
    assert 'test ! -e "$CONTINUATION_ROOT"' in rendered
    assert 'test ! -e "$PERSISTENT_SCRATCH_ROOT"' in rendered
    assert 'test ! -e "$HOT_SCRATCH_ROOT"' in rendered
    assert ".resume-launcher-owned" in rendered
    assert rendered.count("scripts/run_guarded.py") == 2
    assert "--memory-max 100G" in rendered
    assert "--lock-name heavy_task" in rendered
    assert "--watchdog-timeout 7200" in rendered
    assert "--watchdog-cpu-progress" in rendered
    assert '--watchdog-path "$FORMAL_LOG"' in rendered
    assert '--watchdog-path "$SOURCE_OUTPUT"' in rendered
    assert '--watchdog-path "$PERSISTENT_SCRATCH_ROOT"' in rendered
    assert '--watchdog-path "$HOT_SCRATCH_ROOT"' in rendered
    assert "run_intraday_feasibility_resume_server_task.sh" in rendered
    assert "--task evaluation_full_resume" in rendered
    assert "--resume" in rendered
    assert "--no-resume" not in rendered


def test_resume_renderer_builds_three_round_doris_4_evidence() -> None:
    module = _module()
    rendered = module.render_launcher(_contract(module))

    assert "build_doris_recovery_evidence()" in rendered
    assert "for round in 1 2 3" in rendered
    assert "sleep 45" in rendered
    for endpoint in ("192.168.204.21", "192.168.204.22"):
        assert endpoint in rendered
    assert "/api/bootstrap" in rendered
    assert "doris_4_bootstrap_code_plus_direct_fe_sql_v1" in rendered
    assert "--host=\"$endpoint\"" in rendered
    assert "SELECT 1;" in rendered
    assert "SHOW FRONTENDS;" in rendered
    assert "table_date_check_count" in rendered
    assert "2026-06-03 2026-06-15 2026-06-30" in rendered
    assert "--doris-recovery-evidence" in rendered


def test_resume_renderer_audits_before_guard_and_always_finalizes() -> None:
    module = _module()
    rendered = module.render_launcher(_contract(module))
    source_index = rendered.index(
        "scripts/build_intraday_resume_source_evidence.py"
    )
    readiness_index = rendered.index(
        "scripts/build_intraday_resume_readiness.py"
    )
    guard_index = rendered.index("scripts/run_guarded.py")
    notebook_index = rendered.index(
        "scripts/build_formal_notebooks.py",
        guard_index,
    )
    result_index = rendered.rindex("scripts/build_intraday_resume_result.py")

    assert (
        source_index
        < readiness_index
        < guard_index
        < notebook_index
        < result_index
    )
    assert "RESUME_SOURCE_EVIDENCE.json" in rendered
    assert "INTRADAY_RESUME_READINESS.json" in rendered
    assert "INTRADAY_RESUME_READINESS.md" in rendered
    assert "RESUME_POST_PANEL_EVIDENCE.json" in rendered
    assert "INTRADAY_FEASIBILITY_RESUME_RESULT.json" in rendered
    assert "cp --no-clobber -- \"$0\"" in rendered
    assert (
        'find "$HOT_SCRATCH_ROOT" -mindepth 1 -depth '
        "-type d -empty -delete"
    ) in rendered
    assert '--business-exit-code "$BUSINESS_EXIT_CODE"' in rendered
    assert 'if [[ "$BUSINESS_EXIT_CODE" -ne 0 ]]' in rendered
    assert 'exit "$BUSINESS_EXIT_CODE"' in rendered
    assert 'exit "$FINALIZER_EXIT_CODE"' in rendered
    assert rendered.count("build_intraday_resume_result.py") == 2


def test_resume_renderer_publishes_single_binding_notebooks() -> None:
    module = _module()
    rendered = module.render_launcher(_contract(module))

    assert "scripts/formal_study_control.py prepare" in rendered
    assert "scripts/formal_study_control.py complete" in rendered
    assert "VALIDATION_COMPATIBILITY_PATCH_SHA256" in rendered
    assert "--compatibility-patch-sha256" in rendered
    assert (
        'export SIRUI_FORMAL_OUTPUT_ROOT="$SOURCE_OUTPUT/algobench"'
        in rendered
    )
    assert (
        'export SIRUI_EXPECTED_REVISION="$BUSINESS_REVISION"'
        in rendered
    )
    assert 'export SIRUI_EVALUATION_MANIFEST_HASHES=' in rendered
    assert (
        'export SIRUI_FORMAL_STUDY_RESULT_PATH="$PRE_NOTEBOOK_RESULT"'
        in rendered
    )
    assert "factor_preregister_2026q2_intraday_feasibility_v4.yaml" in rendered
    assert "formal_evaluation_intraday_2026q2_v1.yaml" in rendered
    assert "--execute" in rendered
    assert '--output-root "$NOTEBOOK_TARGET_ROOT"' in rendered
    assert '--staging-root "$NOTEBOOK_LOCAL_STAGING_ROOT"' in rendered
    assert 'export SIRUI_NOTEBOOK_LOCAL_CACHE_ROOT=' in rendered
    assert 'export JUPYTER_RUNTIME_DIR=' in rendered
    assert 'export IPYTHONDIR=' in rendered
    assert 'export XDG_CACHE_HOME=' in rendered
    assert 'export MPLCONFIGDIR=' in rendered
    assert '(.executed == 165)' in rendered
    assert '(.failed == 0)' in rendered
    assert "formal_notebooks.tar.gz" in rendered
    assert '--notebook-archive "$NOTEBOOK_ARCHIVE"' in rendered
    assert '--notebook-archive-target "$NOTEBOOK_ARCHIVE_TARGET"' in rendered
    assert "guarded_business_prepare" not in rendered
    assert "formal_study_control.patch" not in rendered
    assert "因子/algobench/research/新factors" not in rendered


def test_resume_renderer_rejects_bad_identity_and_root_aliases() -> None:
    module = _module()
    with pytest.raises(ValueError, match="business_revision"):
        _contract(module, business_revision="bad").validate()
    with pytest.raises(ValueError, match="execution_revision"):
        _contract(module, execution_revision="bad").validate()
    with pytest.raises(ValueError, match="continuation_id"):
        _contract(module, continuation_id="../../bad").validate()
    with pytest.raises(ValueError, match="distinct"):
        base = _contract(module)
        _contract(
            module,
            hot_scratch_root=base.persistent_scratch_root,
        ).validate()
    with pytest.raises(ValueError, match="absolute POSIX"):
        _contract(module, task17_readiness="relative.json").validate()


def test_resume_renderer_has_no_unresolved_placeholder() -> None:
    module = _module()
    rendered = module.render_launcher(_contract(module))

    assert "<PLACEHOLDER>" not in rendered
    assert "__BUSINESS_REVISION__" not in rendered
    assert "__EXECUTION_REVISION__" not in rendered
    assert "printenv" not in rendered


def test_resume_renderer_supports_factor_only_recovery_chain() -> None:
    module = _module()
    prior = (
        "/home/wenjie/hdd-store/outputs/sirui/"
        "open3m-continuous-feasibility/source/continuations/prior"
    )
    rendered = module.render_launcher(
        _contract(module, prior_continuation_root=prior)
    )

    assert f"PRIOR_CONTINUATION_ROOT={shlex.quote(prior)}" in rendered
    assert "--resume-from-factor-evaluation" in rendered
    assert "--prior-continuation-root" in rendered
    assert "RESULT_FORMAL_LOG" not in rendered
    assert "CANONICAL_PANEL_EVIDENCE.json" in rendered
    assert "evidence/prior_continuation" in rendered
    assert (
        '"$PRIOR_CONTINUATION_ROOT/RESUME_POST_PANEL_EVIDENCE.json"'
        in rendered
    )


def test_resume_renderer_supports_validation_only_recovery_chain() -> None:
    module = _module()
    prior = (
        "/home/wenjie/hdd-store/outputs/sirui/"
        "open3m-continuous-feasibility/source/continuations/prior"
    )
    rendered = module.render_launcher(
        _contract(
            module,
            prior_continuation_root=prior,
            panel_continuation_root=prior + "-panel",
            factor_continuation_root=prior + "-factor",
            resume_from_output_validation=True,
        )
    )

    assert "RESUME_FROM_OUTPUT_VALIDATION=1" in rendered
    assert "--resume-from-output-validation" in rendered
    assert "--control-script-sha256" in rendered
    assert "--canonical-panel-evidence" in rendered
    assert "--factor-continuation-root" in rendered


def test_resume_renderer_rejects_validation_recovery_without_prior() -> None:
    module = _module()
    with pytest.raises(ValueError, match="output-validation recovery"):
        _contract(
            module,
            resume_from_output_validation=True,
        ).validate()
